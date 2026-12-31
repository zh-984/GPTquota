"""Opt-in, read-only provider balance. The app never accepts an endpoint or key from the UI."""
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
import hashlib
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from threading import Event, Lock, Thread, Timer
from time import monotonic, time as wall_time
import tomllib
from urllib.parse import urlsplit

from meter import TZ, WINDOW_DAYS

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


PLAN_LABELS = {
    'free': 'ChatGPT Free',
    'go': 'ChatGPT Go',
    'plus': 'ChatGPT Plus',
    'pro': 'ChatGPT Pro',
    'prolite': 'ChatGPT Pro Lite',
    'promax': 'ChatGPT Pro Max',
    'team': 'ChatGPT Team',
    'business': 'ChatGPT Business',
    'self_serve_business_prolite': 'ChatGPT Business',
    'self_serve_business_usage_based': 'ChatGPT Business',
    'enterprise': 'ChatGPT Enterprise',
    'ent26': 'ChatGPT Enterprise',
    'enterprise_cbp_automation': 'ChatGPT Enterprise',
    'enterprise_cbp_usage_based': 'ChatGPT Enterprise',
    'edu': 'ChatGPT Edu',
    'edu_plus': 'ChatGPT Edu',
    'edu_pro': 'ChatGPT Edu',
    'sci': 'ChatGPT Science',
    'sci_plus': 'ChatGPT Science',
}


def is_chatgpt_auth(home=None):
    root = Path(home) if home is not None else codex_home()
    cfg_path = root / 'config.toml'
    if cfg_path.is_file():
        try:
            settings = tomllib.loads(cfg_path.read_text(encoding='utf-8-sig'))
        except (OSError, UnicodeDecodeError, ValueError):
            return False
        provider, top = _active_provider(settings)
        if provider is not None:
            return False
        if isinstance(top, dict):
            base_url = top.get('openai_base_url') or top.get('base_url')
            if isinstance(base_url, str) and base_url.strip():
                return False
    auth_path = root / 'auth.json'
    if not auth_path.is_file():
        return False
    try:
        auth = json.loads(auth_path.read_text(encoding='utf-8-sig'))
    except (OSError, UnicodeDecodeError, ValueError):
        return False
    return isinstance(auth, dict) and str(auth.get('auth_mode') or '').lower() == 'chatgpt'


def find_codex_exe(hint=None, home=None):
    if hint:
        p = Path(hint)
        if p.is_file():
            return str(p)
    env_bin = os.environ.get('TOKEN_LENS_CODEX_BIN')
    if env_bin and Path(env_bin).is_file():
        return str(Path(env_bin))
    for name in ('codex.exe', 'codex'):
        found = shutil.which(name)
        if found and Path(found).is_file():
            return found
    root = Path(home) if home is not None else codex_home()
    bundled = root / 'plugins' / '.plugin-appserver' / 'codex.exe'
    if bundled.is_file():
        return str(bundled)
    return None


def _window_label(minutes, slot):
    if isinstance(minutes, int) and minutes > 0:
        if minutes == 300:
            return '5 小时额度'
        if minutes == 10080:
            return '周额度'
        if minutes == 43200:
            return '月额度'
        if minutes % 1440 == 0:
            return f'{minutes // 1440} 天额度'
        if minutes % 60 == 0:
            return f'{minutes // 60} 小时额度'
        return f'{minutes} 分钟额度'
    return '主额度窗口' if slot == 'primary' else '附加额度窗口'


def _parse_window(raw, slot, now_ts):
    if not isinstance(raw, dict):
        return None
    pct = raw.get('usedPercent') if 'usedPercent' in raw else raw.get('used_percent')
    if pct is None:
        return None
    try:
        used_dec = number(pct)
    except (ValueError, InvalidOperation):
        return None
    used = float(min(Decimal(100), max(Decimal(0), used_dec)))
    mins = raw.get('windowDurationMins') if 'windowDurationMins' in raw else raw.get('window_minutes')
    minutes = int(mins) if isinstance(mins, (int, float)) and not isinstance(mins, bool) and mins > 0 else None
    resets_raw = raw.get('resetsAt') if 'resetsAt' in raw else raw.get('resets_at')
    resets_at = int(resets_raw) if isinstance(resets_raw, (int, float)) and not isinstance(resets_raw, bool) and resets_raw > 0 else None
    reset_text = datetime.fromtimestamp(resets_at, TZ).strftime('%m/%d %H:%M') if resets_at else ''
    return dict(
        id=slot,
        label=_window_label(minutes, slot),
        minutes=minutes,
        used=round(used, 1),
        remaining=round(max(0.0, 100.0 - used), 1),
        resetsAt=resets_at,
        resetText=reset_text,
        expired=bool(resets_at is not None and resets_at <= now_ts),
    )


def normalize_rate_limits(payload, *, source='live', captured_at=None, now_ts=None):
    if not isinstance(payload, dict):
        raise ValueError('Invalid rate limits')
    now_val = float(now_ts if now_ts is not None else wall_time())
    ordinary = payload.get('ordinaryUsageAllowed') if source == 'live' else None
    by_id = payload.get('rateLimitsByLimitId')
    bucket = None
    if isinstance(by_id, dict):
        cand = by_id.get('codex')
        if isinstance(cand, dict) and (cand.get('primary') or cand.get('secondary')):
            bucket = cand
        elif isinstance(payload.get('rateLimits'), dict):
            bucket = payload['rateLimits']
        else:
            for item in by_id.values():
                if isinstance(item, dict) and (item.get('primary') or item.get('secondary')):
                    bucket = item
                    break
    if bucket is None:
        bucket = payload['rateLimits'] if isinstance(payload.get('rateLimits'), dict) else payload
    if not isinstance(bucket, dict):
        raise ValueError('Missing rate limit bucket')
    windows = []
    for slot in ('primary', 'secondary'):
        parsed = _parse_window(bucket.get(slot), slot, now_val)
        if parsed is not None:
            windows.append(parsed)
    windows.sort(key=lambda w: w['minutes'] or 0, reverse=True)
    plan_raw = bucket.get('planType') if 'planType' in bucket else bucket.get('plan_type')
    plan = str(plan_raw).lower().strip() if isinstance(plan_raw, str) and plan_raw.strip() else None
    provider = PLAN_LABELS.get(plan, 'ChatGPT 账号')
    credits = None
    raw_credits = bucket.get('credits')
    if isinstance(raw_credits, dict):
        unlimited = bool(raw_credits.get('unlimited'))
        has_credits = bool(raw_credits.get('hasCredits') if 'hasCredits' in raw_credits else raw_credits.get('has_credits'))
        bal = None
        if raw_credits.get('balance') is not None:
            try:
                bal_dec = number(raw_credits['balance'])
                if bal_dec > 0:
                    bal = float(bal_dec)
            except (ValueError, InvalidOperation):
                pass
        if unlimited or (has_credits and bal is not None):
            credits = dict(unlimited=unlimited, balance=bal)
    reached = bucket.get('rateLimitReachedType') if 'rateLimitReachedType' in bucket else bucket.get('rate_limit_reached_type')
    spend_ctrl = bucket.get('spendControlReached') if 'spendControlReached' in bucket else bucket.get('spend_control_reached')
    limited = bool(ordinary is False or spend_ctrl is True or reached)
    if not windows and credits is None:
        raise ValueError('No quota windows')
    at_text = (datetime.fromtimestamp(captured_at, TZ).strftime('%m/%d %H:%M')
               if source == 'log' and captured_at
               else datetime.fromtimestamp(now_val, TZ).strftime('%H:%M:%S'))
    return dict(
        kind='account',
        source=source,
        provider=provider,
        planType=plan,
        windows=windows,
        credits=credits,
        limited=limited,
        at=at_text,
    )


def parse_account_usage(payload, today=None):
    if not isinstance(payload, dict):
        return None
    buckets = payload.get('dailyUsageBuckets')
    if not isinstance(buckets, list) or not buckets:
        return None
    cur_day = today if today is not None else datetime.now(TZ).date()
    cutoff_day = cur_day - timedelta(days=WINDOW_DAYS - 1)
    week_start = cur_day - timedelta(days=6)
    month_start = cur_day.replace(day=1)
    day_tot = week_tot = month_tot = 0
    has_today = False
    last_date = None
    matched = False
    for item in buckets:
        if not isinstance(item, dict):
            continue
        raw_date = item.get('startDate')
        raw_tokens = item.get('tokens')
        if not isinstance(raw_date, str) or len(raw_date) < 10:
            continue
        if not isinstance(raw_tokens, int) or isinstance(raw_tokens, bool) or raw_tokens < 0:
            continue
        day_str = raw_date[:10]
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day_str):
            continue
        try:
            d = date.fromisoformat(day_str)
        except ValueError:
            continue
        if d < cutoff_day or d > cur_day:
            continue
        matched = True
        if last_date is None or d > last_date:
            last_date = d
        if d == cur_day:
            has_today = True
            day_tot += raw_tokens
        if d >= week_start:
            week_tot += raw_tokens
        if d >= month_start:
            month_tot += raw_tokens
    if not matched:
        return None
    return dict(today=(day_tot if has_today else None), week=week_tot, month=month_tot,
                lastDate=last_date.isoformat())


def fetch_account_limits(codex_exe=None, timeout=8.0):
    exe = find_codex_exe(codex_exe)
    if not exe:
        raise FileNotFoundError('codex executable not found')
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    proc = subprocess.Popen(
        [exe, 'app-server'],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding='utf-8',
        creationflags=flags,
    )
    timer = Timer(timeout, proc.kill)
    timer.start()
    usage_timer = None
    try:
        def send(obj):
            proc.stdin.write(json.dumps(obj) + '\n')
            proc.stdin.flush()

        def recv_id(target_id):
            while True:
                line = proc.stdout.readline()
                if not line:
                    raise OSError('app-server closed')
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if isinstance(msg, dict) and msg.get('id') == target_id:
                    return msg

        send({'id': 1, 'method': 'initialize', 'params': {'clientInfo': {'name': 'token-lens', 'version': '1.6.6'}}})
        init_res = recv_id(1)
        if 'error' in init_res:
            raise OSError('initialize failed')
        send({'method': 'initialized'})
        send({'id': 2, 'method': 'account/rateLimits/read'})
        rl_res = recv_id(2)
        if 'error' in rl_res:
            err = rl_res['error'] or {}
            msg = str(err.get('message') or '').lower()
            if err.get('code') == -32600 or 'auth' in msg or 'login' in msg or 'sign in' in msg:
                raise AuthError('not_signed_in')
            raise ValueError('rpc_error')
        result = rl_res.get('result')
        if not isinstance(result, dict):
            raise ValueError('invalid result')
        normalized = normalize_rate_limits(result, source='live')
        timer.cancel()
        usage_timer = Timer(3.0, proc.kill)
        usage_timer.start()
        try:
            send({'id': 3, 'method': 'account/usage/read', 'params': None})
            usage_res = recv_id(3)
            if 'error' not in usage_res:
                acct_usage = parse_account_usage(usage_res.get('result'))
                if acct_usage is not None:
                    normalized['accountUsage'] = acct_usage
        except Exception:
            pass
        raw_aid = result.get('accountId')
        acct_hash = hashlib.sha256(raw_aid.strip().encode()).hexdigest() if isinstance(raw_aid, str) and raw_aid.strip() else None
        return normalized, acct_hash
    finally:
        timer.cancel()
        if usage_timer is not None:
            usage_timer.cancel()
        try:
            proc.terminate()
            proc.wait(timeout=2)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


def _snapshot_from_log(fallback):
    if not isinstance(fallback, dict) or not isinstance(fallback.get('data'), dict):
        return None
    try:
        return normalize_rate_limits(fallback['data'], source='log', captured_at=fallback.get('at'))
    except (ValueError, TypeError, InvalidOperation, OverflowError, OSError):
        return None


class AccountQuotaCache:
    def __init__(self, codex_exe=None):
        self._codex_exe = codex_exe
        self._lock = Lock()
        self._next = 0
        self._last = None
        self._data = None
        self._account_hash = None
        self._error_reason = None
        self._pending = False
        self._done = None

    @property
    def current_account_hash(self):
        with self._lock:
            return self._account_hash

    @property
    def current_account_sig(self):
        with self._lock:
            d = self._data
            if not d or d.get('source') != 'live':
                return None
            wins = tuple(
                (w['minutes'], w['resetsAt'])
                for w in (d.get('windows') or ())
                if isinstance(w.get('minutes'), int) and isinstance(w.get('resetsAt'), int)
            )
            return (d.get('planType'), wins)

    def with_fallback(self, quota, fallback):
        if quota.get('state') in ('ready', 'stale'):
            return quota
        snap = _snapshot_from_log(fallback)
        if not snap:
            return quota
        reason = quota.get('reason')
        if quota.get('state') == 'loading':
            reason = 'loading'
        return dict(snap, state='snapshot', reason=reason)

    def get(self, online=True, fallback=None, force=False):
        snap = _snapshot_from_log(fallback)
        if not online:
            if snap:
                return dict(snap, state='snapshot', reason='offline')
            return {'state': 'offline', 'kind': 'account', 'provider': 'ChatGPT 账号'}
        done = None
        wait_event = None
        with self._lock:
            now = monotonic()
            can_force = force and (self._last is None or now - self._last >= FORCE_DEBOUNCE)
            due = now >= self._next or can_force
            if not self._pending and due:
                self._pending = True
                done = Event()
                self._done = done
                Thread(target=self._read, args=(done,), daemon=True).start()
                wait_event = done if force else None
            elif force and self._pending:
                wait_event = self._done
            cur = self._data
            err_reason = self._error_reason
            pending = self._pending
        if wait_event is not None:
            wait_event.wait(FORCE_WAIT)
            with self._lock:
                cur = self._data
                err_reason = self._error_reason
                pending = self._pending
        if cur is not None:
            return cur
        if snap and err_reason is not None:
            return dict(snap, state='snapshot', reason=err_reason)
        if err_reason is not None:
            state = 'unavailable' if err_reason in ('not_signed_in', 'no_codex') else 'error'
            return {'state': state, 'kind': 'account', 'provider': 'ChatGPT 账号', 'reason': err_reason}
        if snap:
            return dict(snap, state='snapshot', reason='loading' if pending else None)
        return {'state': 'loading', 'kind': 'account', 'provider': 'ChatGPT 账号'}

    def _read(self, done=None):
        data = None
        acct_hash = None
        reason = None
        try:
            try:
                fetched = fetch_account_limits(self._codex_exe)
                if isinstance(fetched, tuple):
                    data, acct_hash = fetched
                else:
                    data = fetched
            except FileNotFoundError:
                reason = 'no_codex'
            except AuthError:
                reason = 'not_signed_in'
            except Exception:
                reason = 'rpc_error'
            with self._lock:
                self._pending = False
                self._done = None
                now = monotonic()
                self._last = now
                if data:
                    self._data = dict(data, state='ready')
                    self._account_hash = acct_hash
                    self._error_reason = None
                elif self._data and self._data.get('windows') and reason != 'not_signed_in':
                    self._data = dict(self._data, state='stale', reason=reason)
                    self._error_reason = reason
                else:
                    self._data = None
                    self._account_hash = None
                    self._error_reason = reason
                self._next = now + (TTL_READY if data else (TTL_AUTH if reason in ('not_signed_in', 'no_codex') else TTL_ERROR))
        finally:
            if done is not None:
                done.set()
