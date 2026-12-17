"""Opt-in, read-only TrueSOTA balance. The app never accepts an endpoint or key from the UI."""
from datetime import datetime
from decimal import Decimal, InvalidOperation
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
from threading import Event, Lock, Thread
from time import monotonic
import tomllib
from urllib.parse import urlsplit

from meter import TZ

ENV_NAME = re.compile(r'^[A-Za-z_][A-Za-z0-9_]{0,127}$')
TTL_READY = 30
TTL_ERROR = 20
FORCE_DEBOUNCE = 5
FORCE_WAIT = 1.5


def codex_home():
    return Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')


def valid_url(url):
    if not isinstance(url, str):
        return False
    parts = urlsplit(url.strip())
    return (parts.scheme.lower() == 'https'
            and parts.netloc.lower() == 'true-sota.com'
            and parts.path.rstrip('/') in ('', '/v1')
            and not parts.query and not parts.fragment)


def is_loopback_url(url):
    if not isinstance(url, str):
        return False
    parts = urlsplit(url.strip())
    return (parts.scheme.lower() in ('http', 'https')
            and (parts.hostname or '').lower() in ('127.0.0.1', 'localhost', '::1'))


def valid_key(key):
    if not isinstance(key, str):
        return None
    key = key.strip()
    return key if key and key.isascii() and key.isprintable() and not any(c.isspace() for c in key) else None


def _active_provider(settings):
    if not isinstance(settings, dict):
        return None, None
    active = settings.get('model_provider')
    providers = settings.get('model_providers')
    if isinstance(active, str) and active.strip():
        active = active.strip()
        if isinstance(providers, dict) and isinstance(providers.get(active), dict):
            return providers[active], settings
        if active == 'openai':
            return None, settings
        return None, None
    return None, settings


def current_key(db):
    rows = db.execute("""SELECT json_extract(settings_config, '$.config'),
                                json_extract(settings_config, '$.auth.OPENAI_API_KEY')
                         FROM providers WHERE app_type='codex' AND is_current=1 LIMIT 2""").fetchall()
    if len(rows) != 1:
        return None
    config, key = rows[0]
    settings = tomllib.loads(config or '')
    provider, top = _active_provider(settings)
    table = provider if provider is not None else top
    if not isinstance(table, dict):
        return None
    base_url = table.get('base_url') or (top.get('openai_base_url') if table is top else None)
    if not valid_url(base_url):
        return None
    return valid_key(key) or valid_key(table.get('experimental_bearer_token'))


def _auth_json_key(auth):
    if not isinstance(auth, dict):
        return None
    mode = auth.get('auth_mode')
    if mode is not None:
        if str(mode).lower() not in ('apikey', 'api_key'):
            return None
    elif any(auth.get(k) is not None for k in ('personal_access_token', 'bedrock_api_key', 'bedrock_access_keys')):
        return None
    return valid_key(auth.get('OPENAI_API_KEY'))


def local_info(home=None):
    root = Path(home) if home is not None else codex_home()
    cfg_path = root / 'config.toml'
    settings = {}
    if cfg_path.is_file():
        try:
            settings = tomllib.loads(cfg_path.read_text(encoding='utf-8-sig'))
        except (OSError, UnicodeDecodeError, ValueError):
            return None, False
    provider, top = _active_provider(settings)
    if provider is not None:
        table = provider
        base_url = provider.get('base_url')
    elif isinstance(top, dict):
        table = top
        active = top.get('model_provider')
        base_url = (top.get('openai_base_url')
                    or (None if isinstance(active, str) and active.strip() else top.get('base_url'))
                    or os.environ.get('OPENAI_BASE_URL'))
    else:
        return None, False
    if is_loopback_url(base_url):
        return None, True
    if not valid_url(base_url):
        return None, False
    bearer = valid_key(table.get('experimental_bearer_token'))
    if bearer:
        return bearer, False
    env_name = table.get('env_key')
    if isinstance(env_name, str) and ENV_NAME.fullmatch(env_name):
        env_val = valid_key(os.environ.get(env_name))
        if env_val:
            return env_val, False
    if provider is not None and env_name not in (None, 'OPENAI_API_KEY') and table.get('requires_openai_auth') is not True:
        return None, False
    auth_path = root / 'auth.json'
    auth = None
    if auth_path.is_file():
        try:
            auth = json.loads(auth_path.read_text(encoding='utf-8-sig'))
        except (OSError, UnicodeDecodeError, ValueError):
            return None, False
        key = _auth_json_key(auth)
        if key:
            return key, False
    if provider is None and (auth is None or _auth_json_key(auth) is None):
        mode = auth.get('auth_mode') if isinstance(auth, dict) else None
        if mode is None or str(mode).lower() in ('apikey', 'api_key'):
            env_key = valid_key(os.environ.get('OPENAI_API_KEY'))
            if env_key:
                return env_key, False
    return None, False


def local_key(home=None):
    return local_info(home)[0]


def number(value):
    n = Decimal(str(value))
    if not n.is_finite() or abs(n) > 10**18:
        raise ValueError('Invalid billing amount')
    return n


def balance(payload):
    quota = payload.get('quota') or {}
    if payload.get('mode') != 'quota_limited' or quota.get('unit') != 'USD':
        raise ValueError('No USD quota')
    limit, used, left = (number(quota[k]) for k in ('limit','used','remaining'))
    if limit <= 0 or used < 0 or left > limit or (not payload.get('isValid', True) and left > 0):
        raise ValueError('Inactive quota')
    result = dict(limit=float(limit), used=float(used), remaining=float(left),
                  percent=float(min(100, 100 * used / limit)), at=datetime.now(TZ).strftime('%H:%M:%S'))
    for period in ('today','total'):
        stats = (payload.get('usage') or {}).get(period) or {}
        try:
            tokens, actual = int(number(stats['total_tokens'])), number(stats['actual_cost'])
        except (KeyError, ValueError, InvalidOperation):
            continue
        if actual < 0 or tokens < 0:
            continue
        result[period] = dict(tokens=tokens, usd=float(actual))
        if tokens and actual and 'estimate' not in result:
            result.update(estimate=int(max(0, left) * tokens / actual), basis=period)
    return result


def fetch(key):
    # Fixed HTTPS origin, verified certificates, no redirects or key-bearing URLs.
    conn = http.client.HTTPSConnection('true-sota.com', timeout=15)
    try:
        conn.request('GET', '/v1/usage', headers={'Authorization': 'Bearer ' + key, 'Accept':'application/json'})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError('Usage unavailable')
        return balance(json.loads(response.read(512 * 1024), parse_float=Decimal))
    finally:
        conn.close()


class QuotaCache:
    def __init__(self):
        self._lock = Lock()
        self._identity = None
        self._gen = 0
        self._next = 0
        self._last = None
        self._data = None
        self._pending = False
        self._done = None

    def get(self, key, force=False):
        identity = hashlib.sha256(key.encode()).digest() if key else None
        done = None
        wait_event = None
        with self._lock:
            now = monotonic()
            if identity != self._identity:
                self._gen += 1
                self._identity, self._data, self._next, self._last, self._pending, self._done = (
                    identity, None, 0, None, False, None)
            if not key:
                return {'state':'unavailable'}
            can_force = force and (self._last is None or now - self._last >= FORCE_DEBOUNCE)
            due = now >= self._next or can_force
            if not self._pending and due:
                self._pending = True
                done = Event()
                self._done = done
                Thread(target=self._read, args=(key, identity, self._gen, done), daemon=True).start()
                wait_event = done if force else None
            elif force and self._pending:
                wait_event = self._done
            snapshot = self._data or {'state':'loading'}
        if wait_event is not None:
            wait_event.wait(FORCE_WAIT)
            with self._lock:
                if identity == self._identity and self._data:
                    return self._data
        return snapshot

    def _read(self, key, identity, gen=None, done=None):
        try:
            try:
                data = fetch(key)
            except Exception:
                # Never surface exceptions or raw provider responses to the client.
                data = None
            with self._lock:
                if identity != self._identity or (gen is not None and gen != self._gen):
                    return
                self._pending = False
                self._done = None
                now = monotonic()
                self._last = now
                if data:
                    self._data = dict(data, state='ready')
                elif self._data and 'remaining' in self._data:
                    self._data = dict(self._data, state='stale')
                else:
                    self._data = {'state':'error'}
                self._next = now + (TTL_READY if data else TTL_ERROR)
        finally:
            if done is not None:
                done.set()
