"""CC Switch Codex ledger. Each view uses one source, never a sum of both."""
from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from pathlib import Path
import re
import sqlite3

from meter import TZ, WINDOW_DAYS, Meter
from quota import AccountQuotaCache, QuotaCache, current_target, is_chatgpt_auth, local_target
from updater import Updater

VERSION = '1.6.6'

DB = Path.home() / '.cc-switch' / 'cc-switch.db'
FIELDS = ('input_cost_usd', 'cache_read_cost_usd', 'cache_creation_cost_usd', 'output_cost_usd')


def money(n):
    value = Decimal(str(n or 0))
    if not value.is_finite() or value < 0:
        raise ValueError('Bad cost')
    return value


def aggregate(rows):
    parts, costs, models = [0]*4, [Decimal(0)]*4, {}
    total = Decimal(0)
    missing = requests = 0
    for row in rows:
        read, write = int(row['cache_read_tokens'] or 0), int(row['cache_creation_tokens'] or 0)
        inp = int(row['input_tokens'] or 0)
        if int(row['input_token_semantics'] or 0) == 1:
            inp = max(0, inp - read - write)
        units = [inp, read, write, int(row['output_tokens'] or 0)]
        cost = money(row['total_cost_usd'])
        count = sum(units)
        if not cost and not count:
            continue
        requests += 1
        total += cost
        parts = [a+b for a,b in zip(parts, units)]
        costs = [a+money(row[k]) for a,k in zip(costs, FIELDS)]
        model = (row['pricing_model'] or row['model'] or 'unknown').removeprefix('api/')
        name = model if re.fullmatch(r'[\w.:-]{1,60}', model) else 'unknown'
        entry = models.setdefault(name, [0,Decimal(0),0])
        entry[0] += count
        entry[1] += cost
        if not cost:
            missing += count
            entry[2] += count
    for entry in models.values():
        entry[1] = float(entry[1])
    return dict(tokens=sum(parts), parts=parts, costs=list(map(float,costs)), usd=float(total),
                models=models, unknown=missing, source='cc', requests=requests,
                exactParts=abs(sum(costs)-total)<Decimal('0.00001'))


def apply_ledger(db, snapshot, today):
    cutoff = today - timedelta(days=WINDOW_DAYS - 1)
    at = lambda d: int(datetime.combine(d, datetime.min.time(), TZ).timestamp())
    rows = db.execute('''SELECT created_at, session_id, model, pricing_model, input_tokens,
        cache_read_tokens, cache_creation_tokens, output_tokens, input_token_semantics,
        input_cost_usd, cache_read_cost_usd, cache_creation_cost_usd, output_cost_usd,
        total_cost_usd FROM proxy_request_logs WHERE app_type='codex' AND created_at >= ?
        AND created_at < ?''', (at(cutoff), at(today+timedelta(days=1)))).fetchall()
    views = snapshot['views']
    for key, day in [('today', today), ('week', today-timedelta(days=6)), ('month',today.replace(day=1))]:
        since = at(day)
        view = aggregate(r for r in rows if r['created_at'] >= since)
        if view:
            views[key] = view
    if snapshot['selected']:
        def matches(row):
            thread = (row['session_id'] or '').removeprefix('codex_')
            return sha256(thread.encode()).hexdigest()[:16] == snapshot['selected']
        views['chat'] = aggregate(r for r in rows if matches(r))
        start = snapshot.get('turnStart')
        views['turn'] = aggregate(r for r in rows if matches(r) and start is not None and r['created_at']>=start)


class Dashboard:
    def __init__(self, db_path=DB, online=False, codex_exe=None, updater=None):
        self.meter = Meter()
        self.db_path = db_path
        self.online = online
        self.cache = QuotaCache()
        self.account_cache = AccountQuotaCache(codex_exe)
        self.updater = updater if updater is not None else Updater(VERSION, online=online)

    def _api_quota(self, has_cc, force):
        target, reason = None, None
        if self.online:
            target, reason = local_target()
            if target is None and reason == 'proxy' and has_cc:
                try:
                    with closing(sqlite3.connect(self.db_path.as_uri()+'?mode=ro', uri=True, timeout=.3)) as db:
                        db.execute('PRAGMA query_only=ON')
                        db.execute('BEGIN')
                        target, reason = current_target(db)
                except (ValueError, TypeError, AttributeError, sqlite3.Error):
                    pass
        return self.cache.get(target, force=force, reason=reason) if self.online else {'state': 'offline'}

    def _attach_update(self, result):
        self.updater.auto_check_if_due()
        result['update'] = self.updater.status()
        return result

    def snapshot(self, selected='', source='auto', force=False):
        if source not in ('local', 'api', 'api_local', 'cc', 'account', 'auto'):
            raise ValueError('Unknown billing source')
        has_cc = self.db_path.is_file()
        if source == 'auto':
            if is_chatgpt_auth():
                resolved = 'account'
            elif has_cc:
                resolved = 'cc'
            else:
                resolved = 'api_local'
        elif source == 'api':
            resolved = 'cc' if has_cc else 'api_local'
        else:
            resolved = source
        if resolved == 'account':
            quota = self.account_cache.get(online=self.online, fallback=None, force=force)
            acct_hash = self.account_cache.current_account_hash
            acct_sig = self.account_cache.current_account_sig
            result = self.meter.snapshot(selected, account_only=True, account_hash=acct_hash, account_sig=acct_sig)
            rate_limit = result.pop('rateLimit', None)
            result['billingSource'] = 'account'
            result['quotaKind'] = 'account'
            result['ccInstalled'] = has_cc
            result['ccAvailable'] = False
            result['ccMissingFallback'] = False
            result['quota'] = self.account_cache.with_fallback(quota, rate_limit)
            return self._attach_update(result)
        if resolved == 'local':
            result = self.meter.snapshot(selected)
            rate_limit = result.pop('rateLimit', None)
            result['billingSource'] = 'local'
            result['ccInstalled'] = has_cc
            result['ccAvailable'] = False
            result['ccMissingFallback'] = False
            if is_chatgpt_auth():
                quota = self.account_cache.get(online=self.online, fallback=None, force=force)
                result['quotaKind'] = 'account'
                result['quota'] = self.account_cache.with_fallback(quota, rate_limit)
            else:
                result['quotaKind'] = 'api'
                result['quota'] = self._api_quota(has_cc, force)
            return self._attach_update(result)
        result = self.meter.snapshot(selected, api_only=True)
        result.pop('rateLimit', None)
        if resolved == 'api_local':
            result['billingSource'] = 'api_local'
            result['quotaKind'] = 'api'
            result['ccInstalled'] = has_cc
            result['ccAvailable'] = False if not self.online else has_cc
            result['ccMissingFallback'] = (source in ('auto', 'api') and not has_cc)
            result['quota'] = self._api_quota(has_cc, force)
            return self._attach_update(result)
        result['views'] = {k: aggregate([]) for k in result['views']}
        target, reason = None, None
        if not has_cc:
            result['ledgerUnavailable'] = True
            reason = 'no_cc'
        else:
            try:
                with closing(sqlite3.connect(self.db_path.as_uri()+'?mode=ro', uri=True, timeout=.3)) as db:
                    db.row_factory = sqlite3.Row
                    db.execute('PRAGMA query_only=ON')
                    db.execute('BEGIN')
                    if self.online:
                        try:
                            target, reason = current_target(db)
                        except (ValueError, TypeError, AttributeError, sqlite3.Error):
                            reason = 'db_error'
                    apply_ledger(db, result, datetime.now(TZ).date())
            except (sqlite3.Error, ValueError, TypeError, InvalidOperation, OverflowError):
                result['ledgerUnavailable'] = True
                reason = reason or 'db_error'
        result['billingSource'] = 'cc'
        result['quotaKind'] = 'api'
        result['ccInstalled'] = has_cc
        result['ccAvailable'] = has_cc and not result.get('ledgerUnavailable')
        result['ccMissingFallback'] = False
        result['quota'] = self.cache.get(target, force=force, reason=reason) if self.online else {'state':'offline'}
        return self._attach_update(result)
