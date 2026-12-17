"""Opt-in, read-only TrueSOTA balance. The app never accepts an endpoint or key from the UI."""
from datetime import datetime
from decimal import Decimal, InvalidOperation
import http.client
import json
from threading import Lock, Thread
from time import monotonic
import tomllib

from meter import TZ


def current_key(db):
    rows = db.execute("""SELECT json_extract(settings_config, '$.config'),
                                json_extract(settings_config, '$.auth.OPENAI_API_KEY')
                         FROM providers WHERE app_type='codex' AND is_current=1 LIMIT 2""").fetchall()
    if len(rows) != 1:
        return None
    config, key = rows[0]
    settings = tomllib.loads(config or '')
    provider = settings.get('model_providers', {}).get(settings.get('model_provider'), {})
    if provider.get('base_url', '').rstrip('/') not in ('https://true-sota.com', 'https://true-sota.com/v1'):
        return None
    return key if isinstance(key, str) and key and key.isascii() and key.isprintable() else None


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
        self._next = 0
        self._data = None
        self._pending = False

    def get(self, key):
        import hashlib
        identity = hashlib.sha256(key.encode()).digest() if key else None
        with self._lock:
            if identity != self._identity:
                self._identity, self._data, self._next = identity, None, 0
            if not key:
                return {'state':'unavailable'}
            if not self._pending and monotonic() >= self._next:
                self._pending = True
                Thread(target=self._read, args=(key, identity), daemon=True).start()
            return self._data or {'state':'loading'}

    def _read(self, key, identity):
        try:
            data = fetch(key)
        except Exception:
            # Never surface exceptions or raw provider responses to the client.
            data = None
        with self._lock:
            self._pending = False
            if identity != self._identity:
                return
            if data:
                self._data = dict(data, state='ready')
            elif self._data and 'remaining' in self._data:
                self._data = dict(self._data, state='stale')
            else:
                self._data = {'state':'error'}
            self._next = monotonic() + (60 if data else 20)
