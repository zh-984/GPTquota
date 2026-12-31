"""Read only local usage metadata; never return transcript text or paths."""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import os
import re
from hashlib import sha256
from decimal import Decimal
try:
    from compression import zstd as _stdlib_zstd
except ImportError:
    _stdlib_zstd = None

TZ = timezone(timedelta(hours=8))
WINDOW_DAYS = 31
CHAT_LIMIT = 30
ROOT = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex') / 'sessions'
# Standard USD per million: input, cache read, cache write (30 min), output.
# Aligned with CC Switch model_pricing (https://github.com/farion1231/cc-switch)
# and OpenAI API pricing (https://developers.openai.com/api/docs/pricing).
EFFORT_SUFFIX = re.compile(r'-(?:minimal|low|medium|high|xhigh)$')
RATES = {
    'gpt-6.3-astra': (8, .40, 10, 40),
    'gpt-6.3-astra-healthcare': (8, .40, 10, 40),
    'gpt-6.2-astra': (8, .40, 10, 40),
    'gpt-6.2-astra-healthcare': (8, .40, 10, 40),
    'gpt-6.2-sol': (2, .10, 2.5, 10),
    'gpt-6.2-sol-healthcare': (2, .10, 2.5, 10),
    'gpt-6.1-sol': (2, .10, 2.5, 10),
    'gpt-6.1-sol-healthcare': (2, .10, None, 10),
    'gpt-6.1-terra': (1, .05, 1.25, 5),
    'gpt-6.1-terra-healthcare': (1, .05, 1.25, 5),
    'gpt-6-astra': (10, 1, 12.5, 50),
    'gpt-6-astra-healthcare': (10, 1, None, 50),
    'gpt-6-sol': (2, .20, 2.5, 10),
    'gpt-6-luna': (.1, .01, .125, .5),
    'gpt-6-luna-healthcare': (.1, .01, .125, .5),
    'gpt-5.6-luna': (.20, .02, .25, 1.20),
    'gpt-5.5': (5, .50, None, 30),
    'gpt-5.5-pro': (30, 0, None, 180),
    'gpt-5.4': (2.5, .25, None, 15),
    'gpt-5.4-mini': (.75, .075, None, 4.5),
    'gpt-5.4-nano': (.20, .02, None, 1.25),
    'gpt-5.4-pro': (30, 0, None, 180),
    'gpt-5.3-codex': (1.75, .175, None, 14),
    'gpt-5.3-codex-spark': (1.75, .175, None, 14),
    'gpt-5.2-codex': (1.75, .175, None, 14),
    'gpt-5.1-codex': (1.25, .125, None, 10),
    'gpt-5.1-codex-mini': (1.25, .125, None, 10),
    'gpt-5.1-codex-max': (1.25, .125, None, 10),
    'gpt-5-codex': (1.25, .125, None, 10),
    'gpt-5-codex-mini': (1.25, .125, None, 10),
    'codex-mini': (.75, .025, None, 3),
    # Codex Auto Review routes to gpt-5.6-luna (standard API equivalent rate;
    # ChatGPT plans generally exclude auto-review checks from quota limits).
    'codex-auto-review': (.20, .02, .25, 1.20),
}
KEYS = ('input_tokens', 'cached_input_tokens', 'cache_write_input_tokens', 'output_tokens', 'total_tokens')
ZERO = (0,) * len(KEYS)
ID = re.compile(r'^rollout-.*?([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})(?:_|\.)', re.I)
MARKER = re.compile(rb'"type"\s*:\s*"(session_meta|turn_context|task_started|token_count)"')


def counts(obj):
    if not isinstance(obj, dict):
        return ZERO
    return tuple(v if type(v) is int and v >= 0 else 0 for v in (obj.get(k) for k in KEYS))


def parse_event(line):
    if not MARKER.search(line[:240]):
        return None, None, None
    obj = json.loads(line)
    kind, data = obj['type'], obj['payload']
    if kind == 'session_meta':
        acct_raw = data.get('creator_account_id')
        acct_hash = sha256(acct_raw.strip().encode()).hexdigest() if isinstance(acct_raw, str) and acct_raw.strip() else None
        prov_raw = data.get('model_provider')
        prov = prov_raw.strip().lower() if isinstance(prov_raw, str) and prov_raw.strip() else None
        return (('meta', data.get('thread_source') in ('guardian_review', 'subagent') or
                 isinstance(data.get('source'), dict) and 'subagent' in data['source'],
                 Path(data.get('cwd') or '').name[:36], data.get('parent_thread_id')),
                None, (prov, acct_hash))
    stamp = datetime.fromisoformat(obj['timestamp'].replace('Z', '+00:00')).astimezone(TZ)
    if kind == 'turn_context':
        model = str(data.get('model') or 'unknown').removeprefix('api/')
        return ('model', stamp, model if re.fullmatch(r'[\w.:-]{1,60}', model) else 'unknown'), None, None
    if kind == 'event_msg' and data.get('type') == 'task_started':
        return ('turn', stamp, None), None, None
    if kind == 'event_msg' and data.get('type') == 'token_count':
        info = data.get('info') or {}
        total = counts(info.get('total_token_usage'))
        row = ('count', stamp, (total, counts(info.get('last_token_usage')))) if total[-1] else None
        rl = data.get('rate_limits')
        rate = (stamp, rl) if isinstance(rl, dict) and (rl.get('primary') or rl.get('secondary')) else None
        return row, rate, None
    return None, None, None


def metadata(line):
    return parse_event(line)[0]


def _rate_sig(rl):
    if not isinstance(rl, dict) or rl.get('limit_id') not in (None, 'codex'):
        return None
    plan_raw = rl.get('plan_type') if 'plan_type' in rl else rl.get('planType')
    plan = str(plan_raw).strip().lower() if isinstance(plan_raw, str) and plan_raw.strip() else None
    wins = []
    for slot in ('primary', 'secondary'):
        w = rl.get(slot)
        if not isinstance(w, dict):
            continue
        mins = w.get('window_minutes') if 'window_minutes' in w else w.get('windowDurationMins')
        resets = w.get('resets_at') if 'resets_at' in w else w.get('resetsAt')
        if (isinstance(mins, (int, float)) and not isinstance(mins, bool) and mins > 0
                and isinstance(resets, (int, float)) and not isinstance(resets, bool) and resets > 0):
            wins.append((int(mins), int(resets)))
    if not plan and not wins:
        return None
    return plan, tuple(wins)


def _sig_matches(ev_sig, live_sig, stamp):
    if not ev_sig or not live_sig:
        return None
    ev_plan, ev_wins = ev_sig
    live_plan, live_wins = live_sig
    if ev_plan and live_plan and ev_plan != live_plan:
        return False
    if ev_wins and live_wins:
        ev_map = dict(ev_wins)
        live_map = dict(live_wins)
        matched = False
        conflict = False
        for mins, live_reset in live_map.items():
            if mins not in ev_map:
                continue
            ev_reset = ev_map[mins]
            if abs(ev_reset - live_reset) <= 60:
                matched = True
            elif stamp is not None and stamp.timestamp() >= live_reset - mins * 60:
                conflict = True
        if matched:
            return True
        if conflict:
            return False
        return None
    return True if (ev_plan and live_plan and ev_plan == live_plan) else None


class Rollout:
    def __init__(self):
        self.size = self.offset = self.mtime = -1
        self.records = []
        self.event_sigs = {}
        self.plan_types = set()
        self.unique_sigs = {}
        self.project = ''
        self.hidden = False
        self.parent = None
        self.rate_limit = None
        self.provider = None
        self.account_hash = None

    def _ingest(self, line):
        try:
            row, rate, meta_info = parse_event(line)
        except (KeyError, ValueError, TypeError, AttributeError, RecursionError, OverflowError):
            return
        sig = _rate_sig(rate[1]) if rate is not None else None
        if sig is not None:
            if sig[0]:
                self.plan_types.add(sig[0])
            bkey = (sig[0], tuple((m, r // 60) for m, r in sig[1]))
            self.unique_sigs.pop(bkey, None)
            self.unique_sigs[bkey] = (rate[0], sig)
            if len(self.unique_sigs) > 256:
                self.unique_sigs.pop(next(iter(self.unique_sigs)))
        if row and row[0] == 'meta':
            _, self.hidden, self.project, self.parent = row
            if meta_info is not None:
                self.provider, self.account_hash = meta_info
        elif row:
            self.records.append(row)
            if row[0] == 'count' and sig is not None:
                self.event_sigs[(row[1], row[2][0])] = sig
        if rate is not None:
            stamp, rl = rate
            is_codex = rl.get('limit_id') in (None, 'codex')
            if self.rate_limit is None:
                self.rate_limit = rate
            else:
                prev_stamp, prev_rl = self.rate_limit
                prev_codex = prev_rl.get('limit_id') in (None, 'codex')
                if (is_codex and not prev_codex) or (is_codex == prev_codex and stamp >= prev_stamp):
                    self.rate_limit = rate

    def update(self, path):
        stat = path.stat()
        if (self.size, self.mtime) == (stat.st_size, stat.st_mtime_ns):
            return
        compressed = path.name.endswith('.zst')
        if compressed or stat.st_size <= self.size or self.offset < 0:
            self.__init__()
            self.offset = 0
        if compressed:
            if _stdlib_zstd is None:
                raise OSError('zstd unsupported on this Python version')
            try:
                with _stdlib_zstd.open(path, 'rb') as stream:
                    for line in stream:
                        self._ingest(line)
            except _stdlib_zstd.ZstdError as err:
                raise OSError('corrupt zstd rollout') from err
        else:
            with path.open('rb') as stream:
                stream.seek(self.offset)
                while True:
                    line = stream.readline()
                    if not line.endswith(b'\n'):
                        break  # Retry the last partial write on the next refresh.
                    self.offset = stream.tell()
                    self._ingest(line)
        self.size, self.mtime = stat.st_size, stat.st_mtime_ns


def _calls_with_meta(events):
    high = ZERO
    model = 'unknown'
    turn = 0
    seen = set()
    for kind, stamp, val in sorted(events, key=lambda x: x[1]):
        if kind == 'turn':
            turn += 1
            model = 'unknown'
        elif kind == 'model':
            model = val
        elif kind == 'count':
            total, last = val
            if (stamp, total) in seen:
                continue
            seen.add((stamp, total))
            if total == last and high[-1] and total != high:
                high = ZERO
            if total[-1] <= high[-1]:
                continue
            delta = tuple(max(0, a-b) for a,b in zip(total, high))
            high = total
            # Do not charge a missing earlier segment at a later turn's rate.
            if 0 < last[-1] < delta[-1]:
                yield (None, -1, '历史未分段', tuple(max(0, a-b) for a,b in zip(delta, last))), (stamp, total)
                delta = last
            yield (stamp, turn, model, delta), (stamp, total)


def calls(events):
    for row, _ in _calls_with_meta(events):
        yield row


def normalize_model(model):
    name = str(model or 'unknown').strip().removeprefix('api/').lower()
    if name in RATES:
        return name
    base = EFFORT_SUFFIX.sub('', name)
    return base if base in RATES else name


def amounts(model, usage):
    inp, cache, write, out, total = usage
    buckets = (max(0, inp-cache-write), cache, write, out)
    base = normalize_model(model)
    rates = RATES.get(base)
    if not rates or inp+out != total or cache+write > inp or (write and rates[2] is None):
        return buckets, None
    # Match CC Switch model_pricing flat unit rates (no inferred 272K surcharge).
    return buckets, [Decimal(n) * Decimal(str(r or 0)) / 1000000 for n, r in zip(buckets, rates)]


def summary(rows):
    rows = list(rows)
    parts = [0] * 4
    costs = [Decimal(0)] * 4
    models = defaultdict(lambda: [0, Decimal(0), 0])
    skipped = count = 0
    for stamp, turn, model, usage in rows:
        units, usd = amounts(model, usage)
        count += usage[-1]
        models[model][0] += usage[-1]
        parts = [a+b for a,b in zip(parts, units)]
        if usd is None:
            skipped += usage[-1]
            models[model][2] += usage[-1]
        else:
            models[model][1] += sum(usd)
            costs = [a+b for a,b in zip(costs, usd)]
    return dict(tokens=count, parts=parts, costs=list(map(float,costs)), usd=float(sum(costs)),
                unknown=skipped, models={k:[v[0],float(v[1]),v[2]] for k,v in models.items()},
                source='local', requests=sum(1 for r in rows if r[0]))


def walk_rollouts(root, cutoff_ts):
    if not root.is_dir():
        return [], 0
    stack = [root]
    found = []
    skipped = 0
    while stack:
        folder = stack.pop()
        try:
            with os.scandir(folder) as entries:
                items = list(entries)
        except OSError:
            skipped += 1
            continue
        for entry in items:
            try:
                if entry.is_dir(follow_symlinks=False):
                    is_junc = getattr(entry, 'is_junction', None)
                    if not (is_junc and is_junc()):
                        stack.append(Path(entry.path))
                    continue
                name = entry.name
                if not (name.startswith('rollout-') and (name.endswith('.jsonl') or name.endswith('.jsonl.zst'))):
                    continue
                match = ID.match(name)
                if not match:
                    continue
                path = Path(entry.path)
                if entry.is_symlink():
                    real = path.resolve(strict=True)
                    if not real.is_relative_to(root):
                        continue
                    mtime = real.stat().st_mtime
                else:
                    real = path
                    mtime = entry.stat(follow_symlinks=False).st_mtime
                if mtime < cutoff_ts:
                    continue
                found.append((real, match[1]))
            except (OSError, RuntimeError):
                skipped += 1
    return found, skipped


class Meter:
    def __init__(self, root=ROOT):
        self.root = root.resolve()
        self.files = {}

    def snapshot(self, selected='', account_only=False, account_hash=None, account_sig=None, api_only=False):
        if account_only and api_only:
            raise ValueError('Cannot filter both account and api')
        now = datetime.now(TZ)
        today = now.date()
        cutoff_day = today - timedelta(days=WINDOW_DAYS - 1)
        cutoff_ts = datetime.combine(cutoff_day, datetime.min.time(), TZ).timestamp()
        candidates, skipped = walk_rollouts(self.root, cutoff_ts - 86400)
        groups, names, seen, parents, helpers = defaultdict(list), {}, set(), {}, set()
        ev_sigs, ev_hashes = defaultdict(dict), defaultdict(dict)
        thread_hashes, thread_plans, thread_sig_hit = defaultdict(set), defaultdict(set), defaultdict(bool)
        rate_codex = None
        rate_any = None
        loaded = []
        thread_meta = {}
        parent_map = {}
        for real, thread_id in candidates:
            if real in seen:
                continue
            try:
                seen.add(real)
                part = self.files.setdefault(real, Rollout())
                part.update(real)
            except (OSError, RuntimeError):
                skipped += 1
                continue
            key = sha256(thread_id.encode()).hexdigest()[:16]
            loaded.append((key, part))
            if part.hidden and isinstance(part.parent, str):
                parent_map[key] = sha256(part.parent.encode()).hexdigest()[:16]
            if part.account_hash:
                thread_hashes[key].add(part.account_hash)
            if part.plan_types:
                thread_plans[key].update(part.plan_types)
            if account_sig and not thread_sig_hit[key]:
                for s_ts, s_sig in part.unique_sigs.values():
                    if _sig_matches(s_sig, account_sig, s_ts) is True:
                        thread_sig_hit[key] = True
                        break
            prev = thread_meta.get(key)
            if prev is None:
                thread_meta[key] = [part.provider, part.rate_limit is not None, part.account_hash]
            else:
                if prev[0] is None and part.provider is not None:
                    prev[0] = part.provider
                if part.rate_limit is not None:
                    prev[1] = True
                if prev[2] is None and part.account_hash is not None:
                    prev[2] = part.account_hash
        self.files = {path: obj for path, obj in self.files.items() if path in seen}

        def root_of(key):
            cur, visited = key, set()
            while cur in parent_map and cur not in visited:
                visited.add(cur)
                nxt = parent_map[cur]
                if nxt not in thread_meta:
                    break
                cur = nxt
            return cur

        def resolve_meta(key):
            prov, has_rl, ah = thread_meta.get(key, (None, False, None))
            cur, visited = key, {key}
            while prov in (None, 'openai') and not has_rl and ah is None and cur in parent_map:
                nxt = parent_map[cur]
                if nxt in visited or nxt not in thread_meta:
                    break
                visited.add(nxt)
                p_prov, p_rl, p_ah = thread_meta[nxt]
                if p_prov is not None:
                    prov = p_prov
                has_rl = has_rl or p_rl
                if ah is None and p_ah is not None:
                    ah = p_ah
                cur = nxt
            return prov, has_rl, ah

        family_hashes = {k: set(v) for k, v in thread_hashes.items()}
        for key in list(parent_map):
            if thread_hashes.get(key):
                root = root_of(key)
                family_hashes.setdefault(root, set()).update(thread_hashes[key])

        resolved = {key: resolve_meta(key) for key in thread_meta}
        event_filter_keys = {}
        for key, part in loaded:
            if account_only or api_only:
                prov, has_rl, ah = resolved[key]
                is_acct = prov == 'openai' and (has_rl or ah is not None)
                if account_only:
                    if not is_acct:
                        continue
                    if account_hash and ah:
                        own_hashes = thread_hashes.get(key, set())
                        fam_hashes = family_hashes.get(key, set()) if not part.hidden else (own_hashes or {ah})
                        plans = thread_plans.get(key, set())
                        has_live_plan_switch = (len(plans) > 1 and thread_sig_hit.get(key, False))
                        if account_hash not in fam_hashes and not has_live_plan_switch:
                            continue
                        is_multi = (len(fam_hashes) > 1 or len(plans) > 1 or ah != account_hash)
                        event_filter_keys[key] = is_multi or event_filter_keys.get(key, False)
                    elif account_hash and ah is None and account_sig:
                        event_filter_keys[key] = True
                elif api_only and is_acct:
                    continue
            if part.rate_limit is not None:
                stamp, rl = part.rate_limit
                if cutoff_day <= stamp.date() <= today:
                    if rl.get('limit_id') in (None, 'codex'):
                        if rate_codex is None or stamp >= rate_codex[0]:
                            rate_codex = (stamp, rl)
                    elif rate_any is None or stamp >= rate_any[0]:
                        rate_any = (stamp, rl)
            groups[key].extend(part.records)
            if part.event_sigs:
                ev_sigs[key].update(part.event_sigs)
            eff_ah = part.account_hash if part.account_hash is not None else (resolved[key][2] if (account_only or api_only) else None)
            for kind, s_ts, val in part.records:
                if kind == 'count' and eff_ah is not None:
                    ev_hashes[key].setdefault((s_ts, val[0]), eff_ah)
            names[key] = part.project or names.get(key) or '本地聊天'
            if part.hidden:
                helpers.add(key)
                if isinstance(part.parent, str):
                    parents[key] = sha256(part.parent.encode()).hexdigest()[:16]
        latest_rate = rate_codex or rate_any
        by_chat = {}
        for key, raw_events in groups.items():
            pairs = list(_calls_with_meta(raw_events))
            if account_only and account_hash and key in event_filter_keys:
                multi = event_filter_keys[key]
                kept = []
                sigs = ev_sigs.get(key, {})
                hashes = ev_hashes.get(key, {})
                for row, ev_key in pairs:
                    sig = sigs.get(ev_key)
                    match = _sig_matches(sig, account_sig, ev_key[0]) if account_sig else None
                    if match is True:
                        kept.append(row)
                    elif match is False:
                        continue
                    elif multi:
                        f_ah = hashes.get(ev_key)
                        if f_ah == account_hash:
                            kept.append(row)
                    else:
                        kept.append(row)
                by_chat[key] = kept
            else:
                by_chat[key] = [row for row, _ in pairs]
        active = {}
        for k, items in by_chat.items():
            if k in helpers:
                continue
            stamps = [r[0] for r in items if r[0] and cutoff_day <= r[0].date() <= today]
            if stamps:
                active[k] = max(stamps)
        recent = sorted(active, key=active.get, reverse=True)[:CHAT_LIMIT]
        options = [dict(id=k, name=names[k], seen=active[k].strftime('%m/%d %H:%M')) for k in recent]
        chosen = selected if selected in recent else next(iter(recent), '')
        own = by_chat.get(chosen, [])
        own_stamps = [r[0] for r in own if r[0] and cutoff_day <= r[0].date() <= today]
        max_own = max(own_stamps) if own_stamps else None
        starts = [s for kind, s, _ in groups.get(chosen, []) if kind == 'turn' and s.date() <= today and (max_own is None or s <= max_own)]
        start = max(starts) if starts else None
        rows = [r for r in own if r[0] and cutoff_day <= r[0].date() <= today]
        for key in helpers:
            root, visited = key, set()
            while root in parents and root not in visited:
                visited.add(root)
                root = parents[root]
            if root == chosen:
                rows.extend(r for r in by_chat.get(key, []) if r[0] and cutoff_day <= r[0].date() <= today)
        dated = [r for items in by_chat.values() for r in items if r[0] and cutoff_day <= r[0].date() <= today]
        periods = {'today': today, 'week': today - timedelta(days=6), 'month': today.replace(day=1)}
        views = {k: summary(r for r in dated if r[0].date() >= day) for k, day in periods.items()}
        views.update(chat=summary(rows), turn=summary([r for r in rows if start and r[0] >= start]))
        rates_map = dict(RATES)
        for v in views.values():
            for m in v['models']:
                if m not in rates_map:
                    resolved_rate = RATES.get(normalize_model(m))
                    if resolved_rate is not None:
                        rates_map[m] = resolved_rate
        return dict(chats=options, selected=chosen, views=views, skipped=skipped,
                    at=now.strftime('%H:%M:%S'), rates=rates_map,
                    turnStart=int(start.timestamp()) if start else None,
                    last=max(r[0] for r in rows).strftime('%m/%d %H:%M:%S') if rows else '',
                    rateLimit=dict(at=latest_rate[0].timestamp(), data=latest_rate[1]) if latest_rate else None)
