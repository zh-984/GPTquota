"""CC Switch Codex ledger. Each view uses one source, never a sum of both."""
from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from pathlib import Path
import re
import sqlite3

from meter import TZ, Meter
from quota import QuotaCache, current_target, local_target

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
    start = min(today-timedelta(days=6), today.replace(day=1))
    at = lambda d: int(datetime.combine(d, datetime.min.time(), TZ).timestamp())
    rows = db.execute('''SELECT created_at, session_id, model, pricing_model, input_tokens,
        cache_read_tokens, cache_creation_tokens, output_tokens, input_token_semantics,
        input_cost_usd, cache_read_cost_usd, cache_creation_cost_usd, output_cost_usd,
        total_cost_usd FROM proxy_request_logs WHERE app_type='codex' AND created_at < ?
        AND (created_at >= ? OR session_id IS NOT NULL)''', (at(today+timedelta(days=1)),at(start))).fetchall()
    views = snapshot['views']
    for key, day in [('today', today), ('week', today-timedelta(days=6)), ('month',today.replace(day=1))]:
        cutoff = at(day)
        view = aggregate(r for r in rows if r['created_at'] >= cutoff)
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
    def __init__(self, db_path=DB, online=False):
        self.meter = Meter()
        self.db_path = db_path
        self.online = online
        self.cache = QuotaCache()

    def snapshot(self, selected='', source='auto', force=False):
        if source not in ('local', 'cc', 'auto'):
            raise ValueError('Unknown billing source')
        result = self.meter.snapshot(selected)
        has_cc = self.db_path.is_file()
        use_cc = source == 'cc' or source == 'auto' and has_cc
        target, reason = None, None
        if not use_cc:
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
            result['billingSource'] = 'local'
            result['ccInstalled'] = has_cc
            result['ccAvailable'] = False if not self.online else has_cc
            result['ccMissingFallback'] = (source == 'auto' and not has_cc)
            result['quota'] = self.cache.get(target, force=force, reason=reason) if self.online else {'state':'offline'}
            return result
        result['views'] = {k: aggregate([]) for k in result['views']}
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
        result['ccInstalled'] = has_cc
        result['ccAvailable'] = has_cc and not result.get('ledgerUnavailable')
        result['ccMissingFallback'] = False
        result['quota'] = self.cache.get(target, force=force, reason=reason) if self.online else {'state':'offline'}
        return result
