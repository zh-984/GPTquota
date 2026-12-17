"""Opt-in, read-only provider balance. The app never accepts an endpoint or key from the UI."""
from datetime import datetime
from decimal import Decimal, InvalidOperation
import hashlib
import http.client
import ipaddress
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
TTL_AUTH = 60
FORCE_DEBOUNCE = 5
FORCE_WAIT = 1.5
API88_QUOTA_PER_CNY = Decimal('500000')


class AuthError(ValueError):
    pass


def codex_home():
    return Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')


def _host_matches(host, candidates):
    return any(host == c or host.endswith('.' + c) for c in candidates)


def _is_ip_literal(host):
    try:
        ipaddress.ip_address(host.strip('[]'))
        return True
    except ValueError:
        return False


def _parse_https_url(url):
    if not isinstance(url, str):
        return None
    raw = url.strip()
    if not raw:
        return None
    parts = urlsplit(raw)
    if parts.scheme.lower() != 'https' or not parts.hostname or '@' in parts.netloc or parts.query or parts.fragment:
        return None
    try:
        port = parts.port
    except ValueError:
        return None
    return parts.hostname.rstrip('.').lower(), port, parts.path


def valid_url(url):
    parsed = _parse_https_url(url)
    return bool(parsed and parsed[0] == 'true-sota.com' and parsed[1] is None and parsed[2].rstrip('/') in ('', '/v1'))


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


def _normalize_trusted_entry(entry):
    raw = entry.split('#', 1)[0].strip()
    if not raw:
        return None
    if '://' in raw:
        parsed = _parse_https_url(raw)
        if not parsed:
            return None
        host, port, _ = parsed
    else:
        parsed = _parse_https_url('https://' + raw)
        if not parsed:
            return None
        host, port, _ = parsed
    if host == 'localhost' or '.' not in host or _is_ip_literal(host):
        return None
    return host, port


def trusted_hosts(home=None):
    root = Path(home) if home is not None else codex_home()
    entries = []
    hosts_file = root / 'token-lens-hosts.txt'
    if hosts_file.is_file():
        try:
            entries.extend(hosts_file.read_text(encoding='utf-8-sig').splitlines())
        except (OSError, UnicodeDecodeError):
            pass
    env_hosts = os.environ.get('TOKEN_LENS_TRUSTED_HOSTS') or ''
    if env_hosts:
        entries.extend(re.split(r'[,;\s]+', env_hosts))
    result = []
    for item in entries:
        parsed = _normalize_trusted_entry(item)
        if parsed and parsed not in result:
            result.append(parsed)
    return result


def _is_trusted_sub2api(host, port, trusted):
    if host == 'localhost' or '.' not in host or _is_ip_literal(host):
        return False
    for allow_host, allow_port in trusted:
        if (allow_port is None or allow_port == port) and (host == allow_host or host.endswith('.' + allow_host)):
            return True
    return False


def detect_target(base_url, key, label=None, allow_sub2api=False, trusted=None):
    if not isinstance(base_url, str) or not base_url.strip():
        return None, 'unsupported'
    if is_loopback_url(base_url):
        return None, 'proxy'
    parsed = _parse_https_url(base_url)
    if not parsed:
        return None, 'unsupported'
    host, port, path = parsed
    if _is_ip_literal(host) or host == 'localhost':
        return None, 'unsupported'

    def make(kind, provider, target_host=host, target_port=None, target_path='/'):
        if not key:
            return None, 'no_key'
        return dict(kind=kind, provider=provider, host=target_host, port=target_port, path=target_path, key=key), None

    if host == 'true-sota.com' and port is None and path.rstrip('/') in ('', '/v1'):
        return make('truesota', 'TrueSOTA', 'true-sota.com', None, '/v1/usage')
    if _host_matches(host, ('api.deepseek.com',)):
        return make('deepseek', 'DeepSeek', 'api.deepseek.com', None, '/user/balance')
    if _host_matches(host, ('openrouter.ai',)):
        return make('openrouter', 'OpenRouter', 'openrouter.ai', None, '/api/v1/credits')
    if _host_matches(host, ('api.siliconflow.cn',)):
        return make('siliconflow_cn', 'SiliconFlow', 'api.siliconflow.cn', None, '/v1/user/info')
    if _host_matches(host, ('api.siliconflow.com',)):
        return make('siliconflow_en', 'SiliconFlow', 'api.siliconflow.com', None, '/v1/user/info')
    if _host_matches(host, ('api.stepfun.com', 'api.stepfun.ai')):
        return make('stepfun', 'StepFun', 'api.stepfun.com', None, '/v1/accounts')
    if _host_matches(host, ('api.novita.ai',)):
        return make('novita', 'Novita AI', 'api.novita.ai', None, '/v3/user/balance')
    if _host_matches(host, ('api.xiaomimimo.com',)):
        return make('mimo', 'Xiaomi MiMo', 'api.xiaomimimo.com', None, '/v1/platform/balance')
    if _host_matches(host, ('88api.ai', '88api.net')):
        return make('88api', '88API', host, port, '/api/usage/token/')

    if '.' in host and not _host_matches(host, ('api.openai.com', 'chatgpt.com')):
        allow = trusted if trusted is not None else trusted_hosts()
        if allow_sub2api or _is_trusted_sub2api(host, port, allow):
            prefix = path.rstrip('/')
            usage_path = (prefix[:-3] if prefix.endswith('/v1') else prefix) + '/v1/usage'
            name = (label or '').strip()[:24] if isinstance(label, str) and label.strip() else host[:24]
            return make('sub2api', name, host, port, usage_path)
        return None, 'untrusted'
    return None, 'unsupported'


def _active_provider(settings):
    if not isinstance(settings, dict):
        return None, None
    active = settings.get('model_provider')
    providers = settings.get('model_providers')
    if isinstance(active, str) and active.strip():
        active = active.strip()
        if active == 'openai':
            return None, settings
        if isinstance(providers, dict) and isinstance(providers.get(active), dict):
            return providers[active], settings
        return None, None
    return None, settings


def current_target(db):
    cols = {row[1] for row in db.execute('PRAGMA table_info(providers)').fetchall()}
    sel_name = 'name' if 'name' in cols else 'NULL'
    sel_meta = 'meta' if 'meta' in cols else 'NULL'
    rows = db.execute(f"""SELECT {sel_name},
                                 json_extract(settings_config, '$.config'),
                                 json_extract(settings_config, '$.auth.OPENAI_API_KEY'),
                                 {sel_meta}
                          FROM providers WHERE app_type='codex' AND is_current=1 LIMIT 2""").fetchall()
    if len(rows) != 1:
        return None, 'unsupported'
    name, config, key, meta_raw = rows[0]
    settings = tomllib.loads(config or '')
    provider, top = _active_provider(settings)
    table = provider if provider is not None else top
    if not isinstance(table, dict):
        return None, 'unsupported'
    base_url = table.get('base_url') or (top.get('openai_base_url') if table is top else None)
    allow_sub2api = False
    if isinstance(meta_raw, str) and meta_raw.strip():
        try:
            meta = json.loads(meta_raw)
            script = meta.get('usage_script') if isinstance(meta, dict) else None
            allow_sub2api = (isinstance(script, dict) and bool(script.get('enabled'))
                             and script.get('templateType') == 'sub2api')
        except ValueError:
            pass
    resolved_key = valid_key(key) or valid_key(table.get('experimental_bearer_token'))
    return detect_target(base_url, resolved_key, label=name, allow_sub2api=allow_sub2api)


def current_key(db):
    target, _ = current_target(db)
    return target['key'] if target else None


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


def _can_fallback_openai_env(auth):
    if auth is None or not isinstance(auth, dict):
        return True
    mode = auth.get('auth_mode')
    if mode is not None:
        return str(mode).lower() in ('apikey', 'api_key')
    return not any(auth.get(k) is not None for k in ('personal_access_token', 'bedrock_api_key', 'bedrock_access_keys'))


def local_target(home=None):
    root = Path(home) if home is not None else codex_home()
    cfg_path = root / 'config.toml'
    settings = {}
    if cfg_path.is_file():
        try:
            settings = tomllib.loads(cfg_path.read_text(encoding='utf-8-sig'))
        except (OSError, UnicodeDecodeError, ValueError):
            return None, 'unsupported'
    provider, top = _active_provider(settings)
    if provider is not None:
        table = provider
        base_url = provider.get('base_url')
        label = settings.get('model_provider')
    elif isinstance(top, dict):
        table = top
        active = top.get('model_provider')
        base_url = (top.get('openai_base_url')
                    or (None if isinstance(active, str) and active.strip() else top.get('base_url'))
                    or os.environ.get('OPENAI_BASE_URL'))
        label = None
    else:
        return None, 'unsupported'

    # Check url classification first before reading any auth files.
    trusted = trusted_hosts(root)
    probe, reason = detect_target(base_url, 'probe', label=label, trusted=trusted)
    if probe is None:
        return None, reason

    resolved_key = valid_key(table.get('experimental_bearer_token'))
    if not resolved_key:
        env_name = table.get('env_key')
        if isinstance(env_name, str) and ENV_NAME.fullmatch(env_name):
            resolved_key = valid_key(os.environ.get(env_name))
    if not resolved_key and not (
            provider is not None
            and table.get('env_key') not in (None, 'OPENAI_API_KEY')
            and table.get('requires_openai_auth') is not True):
        auth_path = root / 'auth.json'
        auth = None
        if auth_path.is_file():
            try:
                auth = json.loads(auth_path.read_text(encoding='utf-8-sig'))
            except (OSError, UnicodeDecodeError, ValueError):
                return None, 'no_key'
            if isinstance(auth, dict) and auth.get('auth_mode') is not None and str(auth.get('auth_mode')).lower() not in ('apikey', 'api_key'):
                return None, 'unsupported'
            resolved_key = _auth_json_key(auth)
        if not resolved_key and provider is None and _can_fallback_openai_env(auth):
            resolved_key = valid_key(os.environ.get('OPENAI_API_KEY'))

    if not resolved_key:
        return None, 'no_key'
    return dict(probe, key=resolved_key), None


def local_info(home=None):
    target, reason = local_target(home)
    return (target['key'] if target else None), (reason == 'proxy')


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


def sub2api_balance(payload, provider='Sub2API'):
    if not isinstance(payload, dict) or payload.get('isValid') is False:
        raise ValueError('Inactive quota')
    quota = payload.get('quota') if isinstance(payload.get('quota'), dict) else {}
    if payload.get('mode') == 'quota_limited' and quota.get('unit') == 'USD' and quota.get('remaining') is not None:
        return dict(balance(payload), unit='USD', provider=provider)
    unit = str(payload.get('unit') or quota.get('unit') or 'USD').upper()
    if unit not in ('USD', 'CNY'):
        raise ValueError('Unsupported unit')
    if 'limit' in quota and quota['limit'] is not None:
        limit = number(quota['limit'])
        if limit > 0:
            used = number(quota.get('used', 0))
            raw_left = quota.get('remaining') if quota.get('remaining') is not None else payload.get('remaining')
            left = number(raw_left) if raw_left is not None else limit - used
            if used < 0 or left > limit:
                raise ValueError('Invalid quota')
            return dict(limit=float(limit), used=float(used), remaining=float(left),
                        percent=float(min(100, 100 * used / limit)), unit=unit,
                        provider=provider, at=datetime.now(TZ).strftime('%H:%M:%S'))
    raw_left = payload.get('remaining') if payload.get('remaining') is not None else quota.get('remaining')
    if raw_left is None:
        raise ValueError('Missing remaining')
    left = number(raw_left)
    return dict(remaining=float(left), unit=unit, provider=provider, at=datetime.now(TZ).strftime('%H:%M:%S'))


def openrouter_balance(payload):
    data = payload.get('data') if isinstance(payload.get('data'), dict) else payload
    limit = number(data['total_credits'])
    used = number(data['total_usage'])
    left = limit - used
    res = dict(remaining=float(left), unit='USD', provider='OpenRouter', at=datetime.now(TZ).strftime('%H:%M:%S'))
    if limit > 0 and used >= 0:
        res.update(limit=float(limit), used=float(used), percent=float(min(100, max(0, 100 * used / limit))))
    return res


def deepseek_balance(payload):
    infos = payload.get('balance_infos')
    if not isinstance(infos, list) or not infos:
        raise ValueError('Missing balance')
    rows = []
    for info in infos:
        if not isinstance(info, dict) or 'total_balance' not in info:
            continue
        bal = number(info['total_balance'])
        unit = str(info.get('currency') or 'CNY').upper()
        if unit in ('USD', 'CNY'):
            rows.append((bal, unit))
    if not rows:
        raise ValueError('No balance rows')
    positive = [r for r in rows if r[0] > 0]
    bal, unit = (positive or rows)[0]
    return dict(remaining=float(bal), unit=unit, provider='DeepSeek', at=datetime.now(TZ).strftime('%H:%M:%S'))


def siliconflow_balance(payload, unit):
    data = payload.get('data')
    if not isinstance(data, dict) or 'totalBalance' not in data:
        raise ValueError('Missing balance')
    return dict(remaining=float(number(data['totalBalance'])), unit=unit,
                provider='SiliconFlow', at=datetime.now(TZ).strftime('%H:%M:%S'))


def stepfun_balance(payload):
    if not isinstance(payload, dict) or 'balance' not in payload:
        raise ValueError('Missing balance')
    return dict(remaining=float(number(payload['balance'])), unit='CNY',
                provider='StepFun', at=datetime.now(TZ).strftime('%H:%M:%S'))


def novita_balance(payload):
    if not isinstance(payload, dict) or 'availableBalance' not in payload:
        raise ValueError('Missing balance')
    return dict(remaining=float(number(payload['availableBalance']) / Decimal('10000')), unit='USD',
                provider='Novita AI', at=datetime.now(TZ).strftime('%H:%M:%S'))


def mimo_balance(payload):
    infos = payload.get('balance_infos')
    if not isinstance(infos, list) or not infos:
        raise ValueError('Missing balance')
    for info in infos:
        if isinstance(info, dict) and 'total_available' in info:
            total = number(info['total_available'])
            frozen = number(info.get('frozen_balance', 0))
            unit = str(info.get('currency') or 'CNY').upper()
            if unit in ('USD', 'CNY'):
                return dict(remaining=float(total - frozen), unit=unit,
                            provider='Xiaomi MiMo', at=datetime.now(TZ).strftime('%H:%M:%S'))
    raise ValueError('No balance')


def api88_balance(payload):
    if not isinstance(payload, dict) or payload.get('code') is not True or not isinstance(payload.get('data'), dict):
        raise ValueError('Invalid 88API response')
    data = payload['data']
    now = datetime.now(TZ).strftime('%H:%M:%S')
    wallet = data.get('user_quota')
    if isinstance(wallet, dict) and 'total_available' in wallet:
        left = number(wallet['total_available']) / API88_QUOTA_PER_CNY
        return dict(remaining=float(left), unit='CNY', provider='88API', at=now)
    if data.get('unlimited_quota') is False and 'total_available' in data and 'total_granted' in data:
        limit = number(data['total_granted']) / API88_QUOTA_PER_CNY
        used = number(data.get('total_used', 0)) / API88_QUOTA_PER_CNY
        left = number(data['total_available']) / API88_QUOTA_PER_CNY
        if limit > 0 and used >= 0:
            return dict(limit=float(limit), used=float(used), remaining=float(left),
                        percent=float(min(100, max(0, 100 * used / limit))),
                        unit='CNY', provider='88API', at=now)
    raise ValueError('No 88API balance')


def _parse_response(target, payload):
    kind = target['kind']
    if kind == 'truesota':
        return dict(balance(payload), unit='USD', provider='TrueSOTA')
    if kind == 'sub2api':
        return sub2api_balance(payload, target.get('provider') or 'Sub2API')
    if kind == 'openrouter':
        return openrouter_balance(payload)
    if kind == 'deepseek':
        return deepseek_balance(payload)
    if kind == 'siliconflow_cn':
        return siliconflow_balance(payload, 'CNY')
    if kind == 'siliconflow_en':
        return siliconflow_balance(payload, 'USD')
    if kind == 'stepfun':
        return stepfun_balance(payload)
    if kind == 'novita':
        return novita_balance(payload)
    if kind == 'mimo':
        return mimo_balance(payload)
    if kind == '88api':
        return api88_balance(payload)
    raise ValueError('Unknown provider')


def fetch(target):
    if isinstance(target, str):
        target = dict(kind='truesota', provider='TrueSOTA', host='true-sota.com', port=None, path='/v1/usage', key=target)
    # Verified HTTPS connection, no redirects or key-bearing URLs.
    conn = http.client.HTTPSConnection(target['host'], port=target.get('port'), timeout=15)
    try:
        conn.request('GET', target['path'], headers={'Authorization': 'Bearer ' + target['key'], 'Accept': 'application/json'})
        response = conn.getresponse()
        if response.status in (401, 403):
            raise AuthError('Authentication failed')
        if response.status != 200:
            raise ValueError('Usage unavailable')
        payload = json.loads(response.read(512 * 1024), parse_float=Decimal)
        return _parse_response(target, payload)
    finally:
        conn.close()


def _target_identity(target):
    if not target:
        return None
    if isinstance(target, str):
        raw = target
    else:
        raw = f"{target['kind']}|{target['host']}:{target.get('port') or ''}|{target['path']}|{target['key']}"
    return hashlib.sha256(raw.encode()).digest()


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

    def get(self, target, force=False, reason=None):
        identity = _target_identity(target)
        done = None
        wait_event = None
        with self._lock:
            now = monotonic()
            if identity != self._identity:
                self._gen += 1
                self._identity, self._data, self._next, self._last, self._pending, self._done = (
                    identity, None, 0, None, False, None)
            if not target:
                res = {'state': 'unavailable'}
                if reason:
                    res['reason'] = reason
                return res
            can_force = force and (self._last is None or now - self._last >= FORCE_DEBOUNCE)
            due = now >= self._next or can_force
            if not self._pending and due:
                self._pending = True
                done = Event()
                self._done = done
                Thread(target=self._read, args=(target, identity, self._gen, done), daemon=True).start()
                wait_event = done if force else None
            elif force and self._pending:
                wait_event = self._done
            snapshot = self._data or {'state': 'loading'}
            if isinstance(target, dict) and 'provider' not in snapshot:
                snapshot = dict(snapshot, provider=target['provider'])
        if wait_event is not None:
            wait_event.wait(FORCE_WAIT)
            with self._lock:
                if identity == self._identity and self._data:
                    return self._data
        return snapshot

    def _read(self, target, identity, gen=None, done=None):
        auth_err = False
        try:
            try:
                data = fetch(target)
            except AuthError:
                data = None
                auth_err = True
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
                    self._data = {'state': 'error'}
                    if auth_err:
                        self._data['reason'] = 'auth'
                    if isinstance(target, dict):
                        self._data['provider'] = target['provider']
                self._next = now + (TTL_READY if data else (TTL_AUTH if auth_err else TTL_ERROR))
        finally:
            if done is not None:
                done.set()
