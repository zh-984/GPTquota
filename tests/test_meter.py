from copy import deepcopy
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'plugins'/'token-lens'))
from meter import Meter, TZ, _stdlib_zstd, amounts, calls, summary
from ledger import Dashboard

MAIN = '00000000-0000-0000-0000-000000000001'
HELPER = '00000000-0000-0000-0000-000000000002'


def write_log(path, identity, usage, parent=None):
    now = datetime.now(TZ).isoformat()
    def event(kind, payload):
        return json.dumps(dict(type=kind, timestamp=now, payload=payload))+'\n'
    meta = dict(id=identity,cwd='demo',thread_source='subagent' if parent else 'user',parent_thread_id=parent)
    text = event('session_meta', meta)
    text += event('event_msg',dict(type='task_started'))
    text += event('turn_context',dict(model='api/gpt-6.3-astra'))
    text += event('event_msg',dict(type='token_count', info=dict(total_token_usage=usage,last_token_usage=usage)))
    path.write_text(text, encoding='utf-8')


class LocalMeterTests(unittest.TestCase):
    def test_flat_cc_switch_pricing_above_272k_and_effort_suffix(self):
        # Match CC Switch model_pricing flat unit rates even above 272K input.
        parts, costs = amounts('gpt-6.3-astra', (272000, 200000, 0, 1000, 273000))
        self.assertEqual(parts, (72000, 200000, 0, 1000))
        self.assertAlmostEqual(float(sum(costs)), 0.696)
        parts_lg, costs_lg = amounts('gpt-6.3-astra', (300000, 200000, 0, 1000, 301000))
        self.assertEqual(parts_lg, (100000, 200000, 0, 1000))
        self.assertAlmostEqual(float(sum(costs_lg)), 0.92)
        # Suffix normalization and newly added CC Switch models.
        _, costs_suf = amounts('api/gpt-5.5-xhigh', (1000000, 0, 0, 1000000, 2000000))
        self.assertAlmostEqual(float(sum(costs_suf)), 35.0)
        _, costs_mini = amounts('gpt-5.4-mini', (1000000, 0, 0, 1000000, 2000000))
        self.assertAlmostEqual(float(sum(costs_mini)), 5.25)

    def test_main_helper_resume_and_repeat_refresh_do_not_double_count(self):
        with TemporaryDirectory() as folder:
            root=Path(folder)
            main=dict(input_tokens=1000,cached_input_tokens=800,output_tokens=100,total_tokens=1100)
            child=dict(input_tokens=200,cached_input_tokens=0,output_tokens=10,total_tokens=210)
            f=root/f'rollout-2026-01-01T00-00-00-{MAIN}.jsonl'
            write_log(f, MAIN, main)
            (root/f'rollout-2026-01-01T00-00-01-{MAIN}_resume.jsonl').write_bytes(f.read_bytes())
            write_log(root/f'rollout-2026-01-01T00-00-02-{HELPER}.jsonl',HELPER,child,MAIN)
            meter=Meter(root)
            for _ in range(2):
                snap=meter.snapshot()
                self.assertEqual(len(snap['chats']),1)
                self.assertEqual(snap['views']['today']['tokens'],1310)
                self.assertEqual(snap['views']['today']['usd'],.00792)
                self.assertEqual(snap['views']['chat']['tokens'],1310)
                self.assertEqual(snap['views']['turn']['tokens'],1310)
                self.assertEqual(snap['views']['chat']['requests'],2)

    def test_missing_segment_is_not_charged_at_current_model_rate(self):
        now=datetime.now(TZ)
        rows=list(calls([('model',now,'gpt-6.3-astra'),('count',now,((5000,0,0,0,5000),(100,0,0,0,100)))]))
        value=summary(rows)
        self.assertEqual(value['unknown'],4900)
        self.assertEqual(value['usd'],.0008)

    def test_local_mode_without_cc_never_reads_database(self):
        with TemporaryDirectory() as folder:
            dashboard=Dashboard(Path(folder)/'missing.db')
            dashboard.meter=Meter(Path(folder))
            with patch('ledger.sqlite3.connect',side_effect=AssertionError('database opened')):
                snap=dashboard.snapshot(source='local')
            self.assertEqual(snap['billingSource'],'local')
            self.assertEqual(snap['views']['today']['source'],'local')

    def test_explicit_cc_missing_does_not_fall_back_to_local_numbers(self):
        with TemporaryDirectory() as folder:
            dashboard=Dashboard(Path(folder)/'missing.db')
            dashboard.meter=Meter(Path(folder))
            local=dashboard.snapshot(source='local')
            local['views']['today']['tokens']=1234
            with patch.object(dashboard.meter,'snapshot',return_value=deepcopy(local)):
                snap=dashboard.snapshot(source='cc')
            self.assertEqual(snap['billingSource'],'cc')
            self.assertFalse(snap['ccAvailable'])
            self.assertFalse(snap['ccInstalled'])
            self.assertEqual(snap['views']['today']['tokens'],0)

    def test_explicit_cc_missing_reports_no_cc_quota_reason(self):
        with TemporaryDirectory() as folder:
            dashboard = Dashboard(Path(folder) / 'missing.db', online=True)
            dashboard.meter = Meter(Path(folder))
            snap = dashboard.snapshot(source='cc')
            self.assertFalse(snap['ccInstalled'])
            self.assertEqual(snap['quota'], {'state': 'unavailable', 'reason': 'no_cc'})

    def test_local_mode_and_auto_without_cc_read_native_quota_without_opening_db(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            sessions = root / 'sessions'
            sessions.mkdir()
            main = dict(input_tokens=1000, cached_input_tokens=800, output_tokens=100, total_tokens=1100)
            write_log(sessions / f'rollout-2026-01-01T00-00-00-{MAIN}.jsonl', MAIN, main)
            (root / 'config.toml').write_text(
                'model_provider="ts"\n[model_providers.ts]\nbase_url="https://true-sota.com/v1"\n',
                encoding='utf-8',
            )
            (root / 'auth.json').write_text('{"OPENAI_API_KEY":"native-key"}', encoding='utf-8')
            existing_db = root / 'existing.db'
            existing_db.write_bytes(b'')
            quota_sample = dict(limit=100.0, used=20.0, remaining=80.0, percent=20.0, at='01:00:00', provider='TrueSOTA', unit='USD')
            with patch.dict('os.environ', {'CODEX_HOME': str(root)}), \
                 patch('quota.fetch', return_value=quota_sample) as mocked_fetch, \
                 patch('ledger.sqlite3.connect', side_effect=AssertionError('database opened')):
                local_dash = Dashboard(existing_db, online=True)
                local_dash.meter = Meter(sessions)
                snap = local_dash.snapshot(source='local', force=True)
                self.assertEqual(snap['billingSource'], 'local')
                self.assertEqual(snap['quota']['state'], 'ready')
                self.assertEqual(snap['quota']['remaining'], 80.0)
                self.assertEqual(mocked_fetch.call_args[0][0]['key'], 'native-key')

                auto_dash = Dashboard(root / 'missing.db', online=True)
                auto_dash.meter = Meter(sessions)
                snap_auto = auto_dash.snapshot(source='auto', force=True)
                self.assertEqual(snap_auto['billingSource'], 'api_local')
                self.assertEqual(snap_auto['quotaKind'], 'api')
                self.assertTrue(snap_auto['ccMissingFallback'])
                self.assertEqual(snap_auto['quota']['state'], 'ready')

    def test_local_mode_with_loopback_proxy_reads_cc_key_without_mixing_ledger(self):
        from contextlib import closing
        import sqlite3
        with TemporaryDirectory() as folder:
            root = Path(folder)
            sessions = root / 'sessions'
            sessions.mkdir()
            main = dict(input_tokens=1000, cached_input_tokens=800, output_tokens=100, total_tokens=1100)
            write_log(sessions / f'rollout-2026-01-01T00-00-00-{MAIN}.jsonl', MAIN, main)
            (root / 'config.toml').write_text(
                'model_provider="custom"\n[model_providers.custom]\nbase_url="http://127.0.0.1:15721/v1"\n',
                encoding='utf-8',
            )
            db_path = root / 'cc-switch.db'
            with closing(sqlite3.connect(db_path)) as db:
                db.execute('create table providers (settings_config text, app_type text, is_current int)')
                db.execute('''create table proxy_request_logs (created_at,session_id,model,pricing_model,
                    input_tokens,cache_read_tokens,cache_creation_tokens,output_tokens,input_token_semantics,
                    input_cost_usd,cache_read_cost_usd,cache_creation_cost_usd,output_cost_usd,total_cost_usd,app_type)''')
                cfg = 'model_provider="cc"\n[model_providers.cc]\nbase_url="https://true-sota.com/v1"'
                settings = json.dumps(dict(config=cfg, auth=dict(OPENAI_API_KEY='cc-proxy-key')))
                db.execute("insert into providers values (?, 'codex', 1)", (settings,))
                ts = int(datetime.now(TZ).timestamp())
                db.execute('''insert into proxy_request_logs values (?,?,'gpt-6.3-astra',null,9000,0,0,999,1,
                    '8.0','0','0','1.99','9.99','codex')''', (ts, 'codex_s1'))
                db.commit()
            quota_sample = dict(limit=50.0, used=10.0, remaining=40.0, percent=20.0, at='01:55:00')
            with patch.dict('os.environ', {'CODEX_HOME': str(root)}), \
                 patch('quota.fetch', return_value=quota_sample) as mocked_fetch:
                dash = Dashboard(db_path, online=True)
                dash.meter = Meter(sessions)
                snap = dash.snapshot(source='local', force=True)
                self.assertEqual(snap['billingSource'], 'local')
                self.assertFalse(snap['ccMissingFallback'])
                self.assertEqual(snap['views']['today']['tokens'], 1100)
                self.assertEqual(snap['views']['today']['source'], 'local')
                self.assertEqual(snap['quota']['remaining'], 40.0)
                self.assertEqual(mocked_fetch.call_args[0][0]['key'], 'cc-proxy-key')

    def test_cc_mode_reads_db_provider_and_ignores_native_config(self):
        from contextlib import closing
        import sqlite3
        with TemporaryDirectory() as folder:
            root = Path(folder)
            sessions = root / 'sessions'
            sessions.mkdir()
            (root / 'config.toml').write_text(
                'model_provider="ts"\n[model_providers.ts]\nbase_url="https://true-sota.com/v1"\n',
                encoding='utf-8',
            )
            (root / 'auth.json').write_text('{"OPENAI_API_KEY":"native-key"}', encoding='utf-8')
            db_path = root / 'cc-switch.db'
            with closing(sqlite3.connect(db_path)) as db:
                db.execute('create table providers (settings_config text, app_type text, is_current int)')
                db.execute('''create table proxy_request_logs (created_at,session_id,model,pricing_model,
                    input_tokens,cache_read_tokens,cache_creation_tokens,output_tokens,input_token_semantics,
                    input_cost_usd,cache_read_cost_usd,cache_creation_cost_usd,output_cost_usd,total_cost_usd,app_type)''')
                cfg = 'model_provider="cc"\n[model_providers.cc]\nbase_url="https://true-sota.com/v1"'
                settings = json.dumps(dict(config=cfg, auth=dict(OPENAI_API_KEY='cc-key')))
                db.execute("insert into providers values (?, 'codex', 1)", (settings,))
                ts = int(datetime.now(TZ).timestamp())
                db.execute('''insert into proxy_request_logs values (?,?,'gpt-6.3-astra',null,1000,0,0,100,1,
                    '0.008','0','0','0.004','0.012','codex')''', (ts, 'codex_s1'))
                db.commit()
            quota_sample = dict(limit=50.0, used=10.0, remaining=40.0, percent=20.0, at='01:05:00')
            with patch.dict('os.environ', {'CODEX_HOME': str(root)}), \
                 patch('quota.fetch', return_value=quota_sample) as mocked_fetch:
                dash = Dashboard(db_path, online=True)
                dash.meter = Meter(sessions)
                snap_cc = dash.snapshot(source='cc', force=True)
                self.assertEqual(snap_cc['billingSource'], 'cc')
                self.assertTrue(snap_cc['ccAvailable'])
                self.assertEqual(snap_cc['views']['today']['tokens'], 1100)
                self.assertEqual(snap_cc['quota']['remaining'], 40.0)
                self.assertEqual(mocked_fetch.call_args[0][0]['key'], 'cc-key')

                mocked_fetch.reset_mock()
                with patch('ledger.sqlite3.connect', side_effect=AssertionError('database opened')):
                    snap_local = dash.snapshot(source='local', force=True)
                self.assertEqual(snap_local['billingSource'], 'local')
                self.assertEqual(mocked_fetch.call_args[0][0]['key'], 'native-key')

    def test_window_skips_stale_files_dedups_cross_month_and_caps_chats_at_30(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            sub = root / '2026' / '10'
            sub.mkdir(parents=True)
            now = datetime.now(TZ)
            day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
            old_ts = (now - timedelta(days=40)).isoformat()
            cur_ts = (day_start + timedelta(seconds=60)).isoformat()

            stale_id = '00000000-0000-0000-0000-000000000099'
            stale_path = sub / f'rollout-2026-10-01T00-00-00-{stale_id}.jsonl'
            stale_path.write_text('{bad json', encoding='utf-8')
            old_mtime = (now - timedelta(days=40)).timestamp()
            os.utime(stale_path, (old_mtime, old_mtime))

            cross_id = '00000000-0000-0000-0000-000000000088'
            cross_path = root / f'rollout-2026-10-02T00-00-00-{cross_id}.jsonl'
            def ev(ts, kind, payload):
                return json.dumps(dict(type=kind, timestamp=ts, payload=payload)) + '\n'
            u_old = dict(input_tokens=5000, cached_input_tokens=0, output_tokens=500, total_tokens=5500)
            u_new = dict(input_tokens=6000, cached_input_tokens=0, output_tokens=600, total_tokens=6600)
            cross_path.write_text(
                ev(old_ts, 'session_meta', dict(id=cross_id, cwd='cross-proj', thread_source='user')) +
                ev(old_ts, 'event_msg', dict(type='task_started')) +
                ev(old_ts, 'turn_context', dict(model='gpt-6.3-astra')) +
                ev(old_ts, 'event_msg', dict(type='token_count', info=dict(total_token_usage=u_old, last_token_usage=u_old))) +
                ev(cur_ts, 'event_msg', dict(type='task_started')) +
                ev(cur_ts, 'turn_context', dict(model='gpt-6.3-astra')) +
                ev(cur_ts, 'event_msg', dict(type='token_count', info=dict(total_token_usage=u_new, last_token_usage=dict(input_tokens=1000, cached_input_tokens=0, output_tokens=100, total_tokens=1100)))),
                encoding='utf-8',
            )

            for i in range(1, 35):
                cid = f'00000000-0000-0000-0000-{i:012d}'
                ts = (day_start + timedelta(seconds=60 - i)).isoformat()
                p = root / f'rollout-2026-12-18T00-00-00-{cid}.jsonl'
                u = dict(input_tokens=100, cached_input_tokens=0, output_tokens=10, total_tokens=110)
                p.write_text(
                    ev(ts, 'session_meta', dict(id=cid, cwd=f'proj-{i:02d}', thread_source='user')) +
                    ev(ts, 'event_msg', dict(type='task_started')) +
                    ev(ts, 'turn_context', dict(model='gpt-6.3-astra')) +
                    ev(ts, 'event_msg', dict(type='token_count', info=dict(total_token_usage=u, last_token_usage=u))),
                    encoding='utf-8',
                )

            meter = Meter(root)
            snap = meter.snapshot()
            self.assertEqual(snap['skipped'], 0)
            self.assertEqual(len(snap['files'] if 'files' in snap else meter.files), 35)
            self.assertNotIn(stale_path.resolve(), meter.files)
            self.assertEqual(len(snap['chats']), 30)
            self.assertEqual(snap['chats'][0]['name'], 'cross-proj')
            self.assertEqual(snap['chats'][1]['name'], 'proj-01')
            self.assertEqual(snap['chats'][-1]['name'], 'proj-29')
            self.assertEqual(snap['views']['chat']['tokens'], 1100)
            self.assertEqual(snap['views']['today']['tokens'], 1100 + 34 * 110)

    def test_zst_rollout_and_counter_reset_are_counted_without_losing_dedup(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            now = datetime.now(TZ)
            day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
            def ev(ts, kind, payload):
                return json.dumps(dict(type=kind, timestamp=ts, payload=payload)) + '\n'
            t1 = (day_start + timedelta(seconds=1)).isoformat()
            t2 = (day_start + timedelta(seconds=5)).isoformat()
            t3 = (day_start + timedelta(seconds=6)).isoformat()
            u1 = dict(input_tokens=1000, cached_input_tokens=0, output_tokens=100, total_tokens=1100)
            u2 = dict(input_tokens=300, cached_input_tokens=0, output_tokens=30, total_tokens=330)
            u3 = dict(input_tokens=800, cached_input_tokens=200, output_tokens=80, total_tokens=880)
            u3_last = dict(input_tokens=500, cached_input_tokens=200, output_tokens=50, total_tokens=550)

            p1_raw = (
                ev(t1, 'session_meta', dict(id=MAIN, cwd='zst-proj', thread_source='user')) +
                ev(t1, 'event_msg', dict(type='task_started')) +
                ev(t1, 'turn_context', dict(model='gpt-6.3-astra')) +
                ev(t1, 'event_msg', dict(type='token_count', info=dict(total_token_usage=u1, last_token_usage=u1)))
            ).encode('utf-8')
            p2_raw = (
                ev(t2, 'session_meta', dict(id=MAIN, cwd='zst-proj', thread_source='user')) +
                ev(t2, 'event_msg', dict(type='task_started')) +
                ev(t2, 'turn_context', dict(model='gpt-6.3-astra')) +
                ev(t2, 'event_msg', dict(type='token_count', info=dict(total_token_usage=u2, last_token_usage=u2))) +
                ev(t3, 'event_msg', dict(type='token_count', info=dict(total_token_usage=u3, last_token_usage=u3_last)))
            ).encode('utf-8')

            if _stdlib_zstd is not None:
                p1 = root / f'rollout-2026-12-06T00-19-04-{MAIN}.jsonl.zst'
                with _stdlib_zstd.open(p1, 'wb') as f:
                    f.write(p1_raw)
                p2 = root / f'rollout-2026-12-06T00-19-37-{MAIN}_{HELPER}.jsonl'
                p2.write_bytes(p2_raw)
                bad = root / f'rollout-2026-12-06T00-20-00-{HELPER}.jsonl.zst'
                bad.write_bytes(b'not-zstd')

                snap = Meter(root).snapshot()
                self.assertEqual(snap['skipped'], 1)
                self.assertEqual(snap['views']['today']['tokens'], 1980)
                self.assertEqual(snap['views']['today']['unknown'], 0)
                self.assertEqual(snap['views']['today']['requests'], 3)
                self.assertEqual(snap['chats'][0]['name'], 'zst-proj')

            # Unsupported Python fallback increments skipped cleanly.
            p_plain_zst = root / f'rollout-2026-12-06T00-21-00-{MAIN}.jsonl.zst'
            p_plain_zst.write_bytes(b'placeholder')
            with patch('meter._stdlib_zstd', None):
                snap_unsup = Meter(root).snapshot()
                self.assertGreaterEqual(snap_unsup['skipped'], 1)

    def test_account_mode_reads_rate_limits_without_db_and_auto_detects_chatgpt(self):
        from hashlib import sha256
        from quota import AuthError, normalize_rate_limits
        with TemporaryDirectory() as folder:
            root = Path(folder)
            sessions = root / 'sessions'
            sessions.mkdir()
            now = datetime.now(TZ)
            day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
            t1 = (day_start + timedelta(seconds=10)).isoformat()
            t2 = (day_start + timedelta(seconds=20)).isoformat()
            t3 = (day_start + timedelta(seconds=30)).isoformat()
            def ev(ts, kind, payload):
                return json.dumps(dict(type=kind, timestamp=ts, payload=payload)) + '\n'
            usage = dict(input_tokens=1000, cached_input_tokens=600, output_tokens=100, total_tokens=1100)
            api_usage = dict(input_tokens=5000, cached_input_tokens=0, output_tokens=500, total_tokens=5500)
            other_usage = dict(input_tokens=2000, cached_input_tokens=0, output_tokens=200, total_tokens=2200)
            rl_codex = dict(
                limit_id='codex',
                plan_type='plus',
                primary=dict(used_percent=92.0, window_minutes=300, resets_at=int((now + timedelta(hours=2)).timestamp())),
                secondary=dict(used_percent=41.0, window_minutes=10080, resets_at=int((now + timedelta(days=3)).timestamp())),
                credits=dict(has_credits=True, unlimited=False, balance='12.50'),
            )
            rl_other = dict(
                limit_id='premium',
                plan_type='plus',
                primary=dict(used_percent=10.0, window_minutes=300, resets_at=int((now + timedelta(hours=2)).timestamp())),
            )
            (sessions / f'rollout-2026-12-30T00-00-00-{MAIN}.jsonl').write_text(
                ev(t1, 'session_meta', dict(id=MAIN, cwd='acct-proj', thread_source='user', model_provider='openai', creator_account_id='acct-A')) +
                ev(t1, 'event_msg', dict(type='task_started')) +
                ev(t1, 'turn_context', dict(model='gpt-6.3-astra')) +
                ev(t1, 'event_msg', dict(type='token_count', info=dict(total_token_usage=usage, last_token_usage=usage))) +
                ev(t2, 'event_msg', dict(type='token_count', info=None, rate_limits=rl_codex)) +
                ev(t3, 'event_msg', dict(type='token_count', info=None, rate_limits=rl_other)),
                encoding='utf-8',
            )
            # Third-party API session must NOT appear in account mode.
            api_id = '00000000-0000-0000-0000-0000000000a1'
            (sessions / f'rollout-2026-12-30T00-00-01-{api_id}.jsonl').write_text(
                ev(t1, 'session_meta', dict(id=api_id, cwd='api-proj', thread_source='user', model_provider='custom')) +
                ev(t1, 'event_msg', dict(type='task_started')) +
                ev(t1, 'turn_context', dict(model='gpt-6.3-astra')) +
                ev(t1, 'event_msg', dict(type='token_count', info=dict(total_token_usage=api_usage, last_token_usage=api_usage))),
                encoding='utf-8',
            )
            # Another ChatGPT account session must be excluded when live accountId is acct-A.
            other_id = '00000000-0000-0000-0000-0000000000b2'
            (sessions / f'rollout-2026-12-30T00-00-02-{other_id}.jsonl').write_text(
                ev(t1, 'session_meta', dict(id=other_id, cwd='other-acct', thread_source='user', model_provider='openai', creator_account_id='acct-B')) +
                ev(t1, 'event_msg', dict(type='task_started')) +
                ev(t1, 'turn_context', dict(model='gpt-6.3-astra')) +
                ev(t1, 'event_msg', dict(type='token_count', info=dict(total_token_usage=other_usage, last_token_usage=other_usage))) +
                ev(t2, 'event_msg', dict(type='token_count', info=None, rate_limits=rl_codex)),
                encoding='utf-8',
            )
            (root / 'auth.json').write_text(json.dumps({'auth_mode': 'chatgpt'}), encoding='utf-8')
            existing_db = root / 'cc-switch.db'
            existing_db.write_bytes(b'')
            with patch.dict('os.environ', {'CODEX_HOME': str(root)}), \
                 patch('quota.fetch_account_limits', side_effect=AuthError('not_signed_in')), \
                 patch('ledger.sqlite3.connect', side_effect=AssertionError('database opened')):
                dash = Dashboard(existing_db, online=True)
                dash.meter = Meter(sessions)
                snap = dash.snapshot(source='auto', force=True)
                self.assertEqual(snap['billingSource'], 'account')
                self.assertNotIn('rateLimit', snap)
                # Third-party API session (5500) excluded; acct-A (1100) + acct-B (2200) seen while signed out.
                self.assertEqual(snap['views']['today']['tokens'], 3300)
                q = snap['quota']
                self.assertEqual(q['state'], 'snapshot')
                self.assertEqual(q['source'], 'log')
                self.assertEqual(q['reason'], 'not_signed_in')
                self.assertEqual(q['provider'], 'ChatGPT Plus')
                self.assertEqual([w['label'] for w in q['windows']], ['周额度', '5 小时额度'])
                self.assertEqual(q['windows'][0]['used'], 41.0)
                self.assertEqual(q['credits'], {'unlimited': False, 'balance': 12.5})

            # When live RPC reports accountId='acct-A', exclude acct-B and third-party API tokens.
            live_norm = normalize_rate_limits(
                {'rateLimits': {'planType': 'plus', 'secondary': {'usedPercent': 35, 'windowDurationMins': 10080, 'resetsAt': int((now + timedelta(days=3)).timestamp())}}},
                source='live',
            )
            acct_a_hash = sha256(b'acct-A').hexdigest()
            with patch.dict('os.environ', {'CODEX_HOME': str(root)}), \
                 patch('quota.fetch_account_limits', return_value=(live_norm, acct_a_hash)), \
                 patch('ledger.sqlite3.connect', side_effect=AssertionError('database opened')):
                dash2 = Dashboard(existing_db, online=True)
                dash2.meter = Meter(sessions)
                snap2 = dash2.snapshot(source='account', force=True)
                self.assertEqual(snap2['views']['today']['tokens'], 1100)
                self.assertEqual([c['name'] for c in snap2['chats']], ['acct-proj'])
                self.assertNotIn('accountId', snap2['quota'])
                self.assertNotIn('account_hash', snap2['quota'])

            # Custom non-OpenAI provider in config.toml disables ChatGPT auto-selection.
            (root / 'config.toml').write_text(
                'model_provider="ts"\n[model_providers.ts]\nbase_url="https://true-sota.com/v1"\n',
                encoding='utf-8',
            )
            with patch.dict('os.environ', {'CODEX_HOME': str(root)}):
                from quota import is_chatgpt_auth
                self.assertFalse(is_chatgpt_auth(root))

    def test_three_modes_isolate_api_account_and_all_local_logs(self):
        from contextlib import closing
        from hashlib import sha256
        import sqlite3
        from quota import normalize_rate_limits
        with TemporaryDirectory() as folder:
            root = Path(folder)
            sessions = root / 'sessions'
            sessions.mkdir()
            now = datetime.now(TZ)
            day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
            t1 = (day_start + timedelta(seconds=10)).isoformat()
            t2 = (day_start + timedelta(seconds=20)).isoformat()
            def ev(ts, kind, payload):
                return json.dumps(dict(type=kind, timestamp=ts, payload=payload)) + '\n'
            def write_sess(cid, cwd, provider, usage, acct=None, rl=None):
                meta = dict(id=cid, cwd=cwd, thread_source='user', model_provider=provider)
                if acct is not None:
                    meta['creator_account_id'] = acct
                body = (
                    ev(t1, 'session_meta', meta) +
                    ev(t1, 'event_msg', dict(type='task_started')) +
                    ev(t1, 'turn_context', dict(model='gpt-6.3-astra')) +
                    ev(t1, 'event_msg', dict(type='token_count', info=dict(total_token_usage=usage, last_token_usage=usage)))
                )
                if rl is not None:
                    body += ev(t2, 'event_msg', dict(type='token_count', info=None, rate_limits=rl))
                (sessions / f'rollout-2026-12-30T00-00-00-{cid}.jsonl').write_text(body, encoding='utf-8')
            rl_codex = dict(limit_id='codex', plan_type='plus', secondary=dict(used_percent=30.0, window_minutes=10080, resets_at=int((now + timedelta(days=3)).timestamp())))
            write_sess('00000000-0000-0000-0000-000000000011', 'acct-a', 'openai', dict(input_tokens=1000, cached_input_tokens=0, output_tokens=100, total_tokens=1100), acct='acct-A', rl=rl_codex)
            write_sess('00000000-0000-0000-0000-000000000012', 'acct-b', 'openai', dict(input_tokens=2000, cached_input_tokens=0, output_tokens=200, total_tokens=2200), acct='acct-B', rl=rl_codex)
            write_sess('00000000-0000-0000-0000-000000000013', 'api-relay', 'custom', dict(input_tokens=5000, cached_input_tokens=0, output_tokens=500, total_tokens=5500))
            write_sess('00000000-0000-0000-0000-000000000014', 'api-openai', 'openai', dict(input_tokens=300, cached_input_tokens=0, output_tokens=30, total_tokens=330))

            with self.assertRaises(ValueError):
                Meter(sessions).snapshot(account_only=True, api_only=True)

            db_path = root / 'cc-switch.db'
            with closing(sqlite3.connect(db_path)) as db:
                db.execute('create table providers (settings_config text, app_type text, is_current int)')
                db.execute('''create table proxy_request_logs (created_at,session_id,model,pricing_model,
                    input_tokens,cache_read_tokens,cache_creation_tokens,output_tokens,input_token_semantics,
                    input_cost_usd,cache_read_cost_usd,cache_creation_cost_usd,output_cost_usd,total_cost_usd,app_type)''')
                cfg = 'model_provider="cc"\n[model_providers.cc]\nbase_url="https://true-sota.com/v1"'
                db.execute("insert into providers values (?, 'codex', 1)", (json.dumps(dict(config=cfg, auth=dict(OPENAI_API_KEY='cc-k'))),))
                db.execute('''insert into proxy_request_logs values (?,?,'gpt-6.3-astra',null,400,0,0,40,1,
                    '0.003','0','0','0.001','0.004','codex')''', (int(now.timestamp()), 'codex_00000000-0000-0000-0000-000000000013'))
                db.commit()

            # 1) ChatGPT signed in: 'local' shows ALL logs + account quota on top; 'api_local' shows only API logs + API quota.
            (root / 'auth.json').write_text(json.dumps({'auth_mode': 'chatgpt'}), encoding='utf-8')
            live_norm = normalize_rate_limits({'rateLimits': {'planType': 'plus', 'secondary': {'usedPercent': 28, 'windowDurationMins': 10080, 'resetsAt': int((now + timedelta(days=3)).timestamp())}}}, source='live')
            with patch.dict('os.environ', {'CODEX_HOME': str(root)}), \
                 patch('quota.fetch_account_limits', return_value=(live_norm, sha256(b'acct-A').hexdigest())):
                dash = Dashboard(db_path, online=True)
                dash.meter = Meter(sessions)
                with patch('ledger.sqlite3.connect', side_effect=AssertionError('database opened')):
                    snap_all = dash.snapshot(source='local', force=True)
                    snap_acct = dash.snapshot(source='account', force=True)
                    snap_api_local = dash.snapshot(source='api_local', force=True)
                self.assertEqual(snap_all['billingSource'], 'local')
                self.assertEqual(snap_all['quotaKind'], 'account')
                self.assertEqual(snap_all['quota']['state'], 'ready')
                self.assertEqual(snap_all['views']['today']['tokens'], 9130)
                self.assertEqual(sorted(c['name'] for c in snap_all['chats']), ['acct-a', 'acct-b', 'api-openai', 'api-relay'])

                self.assertEqual(snap_acct['billingSource'], 'account')
                self.assertEqual(snap_acct['quotaKind'], 'account')
                self.assertEqual(snap_acct['views']['today']['tokens'], 1100)
                self.assertEqual([c['name'] for c in snap_acct['chats']], ['acct-a'])

                self.assertEqual(snap_api_local['billingSource'], 'api_local')
                self.assertEqual(snap_api_local['quotaKind'], 'api')
                self.assertFalse(snap_api_local['ccMissingFallback'])
                self.assertEqual(snap_api_local['views']['today']['tokens'], 5830)
                self.assertEqual(sorted(c['name'] for c in snap_api_local['chats']), ['api-openai', 'api-relay'])

                # 'api' with CC Switch installed resolves to 'cc' and filters out account chats from dropdown.
                with patch('quota.fetch', return_value=dict(limit=50.0, used=5.0, remaining=45.0, percent=10.0, at='12:00:00')):
                    snap_api_cc = dash.snapshot(source='api', force=True)
                self.assertEqual(snap_api_cc['billingSource'], 'cc')
                self.assertEqual(snap_api_cc['quotaKind'], 'api')
                self.assertEqual(snap_api_cc['views']['today']['tokens'], 440)
                self.assertEqual(sorted(c['name'] for c in snap_api_cc['chats']), ['api-openai', 'api-relay'])

                # 'api' without CC Switch falls back to 'api_local' with ccMissingFallback=True.
                dash_no_cc = Dashboard(root / 'missing.db', online=True)
                dash_no_cc.meter = Meter(sessions)
                snap_api_fallback = dash_no_cc.snapshot(source='api', force=True)
                self.assertEqual(snap_api_fallback['billingSource'], 'api_local')
                self.assertEqual(snap_api_fallback['quotaKind'], 'api')
                self.assertTrue(snap_api_fallback['ccMissingFallback'])
                self.assertEqual(snap_api_fallback['views']['today']['tokens'], 5830)

            # 2) Direct API config: 'local' switches top quota card to API balance while keeping ALL logs.
            (root / 'config.toml').write_text('model_provider="ts"\n[model_providers.ts]\nbase_url="https://true-sota.com/v1"\n', encoding='utf-8')
            (root / 'auth.json').write_text('{"OPENAI_API_KEY":"direct-k"}', encoding='utf-8')
            with patch.dict('os.environ', {'CODEX_HOME': str(root)}), \
                 patch('quota.fetch', return_value=dict(limit=20.0, used=2.0, remaining=18.0, percent=10.0, at='12:01:00')):
                dash_api = Dashboard(root / 'missing.db', online=True)
                dash_api.meter = Meter(sessions)
                snap_local_api = dash_api.snapshot(source='local', force=True)
            self.assertEqual(snap_local_api['billingSource'], 'local')
            self.assertEqual(snap_local_api['quotaKind'], 'api')
            self.assertEqual(snap_local_api['quota']['remaining'], 18.0)
            self.assertEqual(snap_local_api['views']['today']['tokens'], 9130)

    def test_helper_and_resume_inherit_parent_account_classification(self):
        from hashlib import sha256
        with TemporaryDirectory() as folder:
            root = Path(folder)
            now = datetime.now(TZ)
            day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
            t1 = (day_start + timedelta(seconds=10)).isoformat()
            t2 = (day_start + timedelta(seconds=20)).isoformat()
            def ev(ts, kind, payload):
                return json.dumps(dict(type=kind, timestamp=ts, payload=payload)) + '\n'
            parent_id = '00000000-0000-0000-0000-000000000101'
            helper_id = '00000000-0000-0000-0000-000000000102'
            api_id = '00000000-0000-0000-0000-000000000103'
            u1 = dict(input_tokens=1000, cached_input_tokens=0, output_tokens=100, total_tokens=1100)
            u2 = dict(input_tokens=1500, cached_input_tokens=0, output_tokens=150, total_tokens=1650)
            uh = dict(input_tokens=200, cached_input_tokens=0, output_tokens=20, total_tokens=220)
            ua = dict(input_tokens=400, cached_input_tokens=0, output_tokens=40, total_tokens=440)
            rl = dict(limit_id='codex', plan_type='plus', secondary=dict(used_percent=20.0, window_minutes=10080, resets_at=int((now + timedelta(days=3)).timestamp())))

            # Parent acct-A rollout
            (root / f'rollout-2026-12-30T00-00-00-{parent_id}.jsonl').write_text(
                ev(t1, 'session_meta', dict(id=parent_id, cwd='acct-parent', thread_source='user', model_provider='openai', creator_account_id='acct-A')) +
                ev(t1, 'event_msg', dict(type='task_started')) +
                ev(t1, 'turn_context', dict(model='gpt-6.3-astra')) +
                ev(t1, 'event_msg', dict(type='token_count', info=dict(total_token_usage=u1, last_token_usage=u1))) +
                ev(t1, 'event_msg', dict(type='token_count', info=None, rate_limits=rl)),
                encoding='utf-8',
            )
            # Resume continuation of same parent thread lacking rate_limits & creator_account_id
            (root / f'rollout-2026-12-30T00-00-01-{parent_id}_resume.jsonl').write_text(
                ev(t2, 'session_meta', dict(id=parent_id, cwd='acct-parent', thread_source='user', model_provider='openai')) +
                ev(t2, 'turn_context', dict(model='gpt-6.3-astra')) +
                ev(t2, 'event_msg', dict(type='token_count', info=dict(total_token_usage=u2, last_token_usage=dict(input_tokens=500, cached_input_tokens=0, output_tokens=50, total_tokens=550)))),
                encoding='utf-8',
            )
            # Subagent helper of acct-A lacking rate_limits & creator_account_id
            (root / f'rollout-2026-12-30T00-00-02-{helper_id}.jsonl').write_text(
                ev(t2, 'session_meta', dict(id=helper_id, cwd='acct-parent', thread_source='subagent', parent_thread_id=parent_id, model_provider='openai')) +
                ev(t2, 'event_msg', dict(type='task_started')) +
                ev(t2, 'turn_context', dict(model='gpt-6.3-astra')) +
                ev(t2, 'event_msg', dict(type='token_count', info=dict(total_token_usage=uh, last_token_usage=uh))),
                encoding='utf-8',
            )
            # Genuine API session
            (root / f'rollout-2026-12-30T00-00-03-{api_id}.jsonl').write_text(
                ev(t1, 'session_meta', dict(id=api_id, cwd='pure-api', thread_source='user', model_provider='custom')) +
                ev(t1, 'event_msg', dict(type='task_started')) +
                ev(t1, 'turn_context', dict(model='gpt-6.3-astra')) +
                ev(t1, 'event_msg', dict(type='token_count', info=dict(total_token_usage=ua, last_token_usage=ua))),
                encoding='utf-8',
            )

            meter = Meter(root)
            all_snap = meter.snapshot()
            api_snap = meter.snapshot(api_only=True)
            acct_a_snap = meter.snapshot(account_only=True, account_hash=sha256(b'acct-A').hexdigest())
            acct_b_snap = meter.snapshot(account_only=True, account_hash=sha256(b'acct-B').hexdigest())

            self.assertEqual(all_snap['views']['today']['tokens'], 1650 + 220 + 440)
            self.assertEqual(api_snap['views']['today']['tokens'], 440)
            self.assertEqual([c['name'] for c in api_snap['chats']], ['pure-api'])
            self.assertEqual(acct_a_snap['views']['today']['tokens'], 1650 + 220)
            self.assertEqual([c['name'] for c in acct_a_snap['chats']], ['acct-parent'])
            self.assertEqual(acct_b_snap['views']['today']['tokens'], 0)
            self.assertEqual(acct_b_snap['chats'], [])

    def test_switched_account_in_same_thread_and_auto_review_pricing(self):
        from hashlib import sha256
        # Verify gpt-5.6-luna and codex-auto-review pricing.
        parts, costs = amounts('codex-auto-review', (552887, 482622, 0, 1333, 554220))
        self.assertEqual(parts, (70265, 482622, 0, 1333))
        self.assertIsNotNone(costs)
        self.assertAlmostEqual(float(sum(costs)), 70265 * 0.20 / 1e6 + 482622 * 0.02 / 1e6 + 1333 * 1.20 / 1e6, places=6)
        _, luna_bad = amounts('gpt-5.6-luna', (1000000, 500000, 600000, 1000000, 2000000))
        self.assertIsNone(luna_bad)  # cached + cache_write > input sanity check
        _, luna_ok = amounts('gpt-5.6-luna', (2000000, 0, 1000000, 1000000, 3000000))
        self.assertAlmostEqual(float(sum(luna_ok)), 0.20 + 0.25 + 1.20, places=6)

        with TemporaryDirectory() as folder:
            root = Path(folder)
            now = datetime.now(TZ)
            day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
            t_old = (day_start - timedelta(days=2) + timedelta(hours=10)).isoformat()
            t_mid = (day_start - timedelta(days=1) + timedelta(hours=10)).isoformat()
            t_today = (day_start + timedelta(seconds=120)).isoformat()
            reset_a = int((now + timedelta(days=2)).timestamp())
            reset_b = int((now + timedelta(days=4)).timestamp())
            reset_c = int((now + timedelta(days=6)).timestamp())
            def ev(ts, kind, payload):
                return json.dumps(dict(type=kind, timestamp=ts, payload=payload)) + '\n'
            def rl(plan, reset):
                return dict(limit_id='codex', plan_type=plan, primary=dict(used_percent=20.0, window_minutes=10080, resets_at=reset))

            shared_id = '00000000-0000-0000-0000-000000000201'
            guard_b = '00000000-0000-0000-0000-000000000202'
            guard_c = '00000000-0000-0000-0000-000000000203'
            other_c_thread = '00000000-0000-0000-0000-000000000204'

            # Main thread created by acct-A (pro), continued by acct-B (prolite), then acct-C (promax) today.
            u1 = dict(input_tokens=1000, cached_input_tokens=0, output_tokens=100, total_tokens=1100)
            u2 = dict(input_tokens=3000, cached_input_tokens=0, output_tokens=300, total_tokens=3300)
            u2_last = dict(input_tokens=2000, cached_input_tokens=0, output_tokens=200, total_tokens=2200)
            u3 = dict(input_tokens=4000, cached_input_tokens=1000, output_tokens=400, total_tokens=4400)
            u3_last = dict(input_tokens=1000, cached_input_tokens=1000, output_tokens=100, total_tokens=1100)
            (root / f'rollout-2026-12-26T00-00-00-{shared_id}.jsonl').write_text(
                ev(t_old, 'session_meta', dict(id=shared_id, cwd='shared-proj', thread_source='user', model_provider='openai', creator_account_id='acct-A')) +
                ev(t_old, 'event_msg', dict(type='task_started')) +
                ev(t_old, 'turn_context', dict(model='gpt-6.3-astra')) +
                ev(t_old, 'event_msg', dict(type='token_count', info=dict(total_token_usage=u1, last_token_usage=u1), rate_limits=rl('pro', reset_a))) +
                ev(t_mid, 'event_msg', dict(type='task_started')) +
                ev(t_mid, 'turn_context', dict(model='gpt-6.3-astra')) +
                ev(t_mid, 'event_msg', dict(type='token_count', info=dict(total_token_usage=u2, last_token_usage=u2_last), rate_limits=rl('prolite', reset_b))) +
                ev(t_today, 'event_msg', dict(type='task_started')) +
                ev(t_today, 'turn_context', dict(model='gpt-6.3-astra')) +
                ev(t_today, 'event_msg', dict(type='token_count', info=dict(total_token_usage=u3, last_token_usage=u3_last), rate_limits=rl('promax', reset_c))),
                encoding='utf-8',
            )
            # Older guardian_review child created by acct-B (prolite)
            ug_b = dict(input_tokens=500, cached_input_tokens=0, output_tokens=50, total_tokens=550)
            (root / f'rollout-2026-12-30T00-00-00-{guard_b}.jsonl').write_text(
                ev(t_mid, 'session_meta', dict(id=guard_b, cwd='shared-proj', thread_source='guardian_review', parent_thread_id=shared_id, model_provider='openai', creator_account_id='acct-B')) +
                ev(t_mid, 'event_msg', dict(type='task_started')) +
                ev(t_mid, 'turn_context', dict(model='codex-auto-review')) +
                ev(t_mid, 'event_msg', dict(type='token_count', info=dict(total_token_usage=ug_b, last_token_usage=ug_b), rate_limits=rl('prolite', reset_b))),
                encoding='utf-8',
            )
            # Current guardian_review child created by acct-C (promax)
            ug_c = dict(input_tokens=600, cached_input_tokens=200, output_tokens=60, total_tokens=660)
            (root / f'rollout-2026-12-30T14-00-00-{guard_c}.jsonl').write_text(
                ev(t_mid, 'session_meta', dict(id=guard_c, cwd='shared-proj', thread_source='guardian_review', parent_thread_id=shared_id, model_provider='openai', creator_account_id='acct-C')) +
                ev(t_mid, 'event_msg', dict(type='task_started')) +
                ev(t_mid, 'turn_context', dict(model='codex-auto-review')) +
                ev(t_mid, 'event_msg', dict(type='token_count', info=dict(total_token_usage=ug_c, last_token_usage=ug_c), rate_limits=rl('promax', reset_c))),
                encoding='utf-8',
            )
            # Separate thread created by acct-A with NO acct-C activity must stay excluded.
            uo = dict(input_tokens=900, cached_input_tokens=0, output_tokens=90, total_tokens=990)
            (root / f'rollout-2026-12-30T00-00-01-{other_c_thread}.jsonl').write_text(
                ev(t_old, 'session_meta', dict(id=other_c_thread, cwd='other-pro', thread_source='user', model_provider='openai', creator_account_id='acct-A')) +
                ev(t_old, 'event_msg', dict(type='task_started')) +
                ev(t_old, 'turn_context', dict(model='gpt-6.3-astra')) +
                ev(t_old, 'event_msg', dict(type='token_count', info=dict(total_token_usage=uo, last_token_usage=uo), rate_limits=rl('pro', reset_a))),
                encoding='utf-8',
            )

            meter = Meter(root)
            snap_c = meter.snapshot(
                account_only=True,
                account_hash=sha256(b'acct-C').hexdigest(),
                account_sig=('promax', ((10080, reset_c + 2),)),  # tolerate +-2s jitter
            )
            # Only acct-C's delta today (1100, NOT cumulative 4400) + acct-C's guardian helper (660) in week!
            self.assertEqual([c['name'] for c in snap_c['chats']], ['shared-proj'])
            self.assertEqual(snap_c['views']['today']['tokens'], 1100)
            self.assertEqual(snap_c['views']['today']['unknown'], 0)
            self.assertEqual(snap_c['views']['week']['tokens'], 1100 + 660)
            self.assertEqual(snap_c['views']['week']['unknown'], 0)
            self.assertEqual(snap_c['views']['chat']['tokens'], 1100 + 660)
            self.assertEqual(snap_c['views']['turn']['tokens'], 1100)
            self.assertEqual(sorted(snap_c['views']['week']['models'].keys()), ['codex-auto-review', 'gpt-6.3-astra'])

            # Same thread also works when live account switched plan WITHOUT spawning a helper (acct-C absent from hashes).
            (root / f'rollout-2026-12-30T14-00-00-{guard_c}.jsonl').unlink()
            meter2 = Meter(root)
            snap_no_helper = meter2.snapshot(
                account_only=True,
                account_hash=sha256(b'acct-C').hexdigest(),
                account_sig=('promax', ((10080, reset_c),)),
            )
            self.assertEqual([c['name'] for c in snap_no_helper['chats']], ['shared-proj'])
            self.assertEqual(snap_no_helper['views']['today']['tokens'], 1100)
            self.assertEqual(snap_no_helper['views']['week']['tokens'], 1100)
            self.assertEqual(snap_no_helper['views']['week']['unknown'], 0)

            # Even with >512 earlier pro events in the same rollout, latest promax signature is never truncated.
            many_id = '00000000-0000-0000-0000-000000000205'
            lines = [ev(t_old, 'session_meta', dict(id=many_id, cwd='long-proj', thread_source='user', model_provider='openai', creator_account_id='acct-A'))]
            lines.append(ev(t_old, 'event_msg', dict(type='task_started')))
            lines.append(ev(t_old, 'turn_context', dict(model='gpt-6.3-astra')))
            base_dt = day_start - timedelta(days=2) + timedelta(hours=1)
            for i in range(520):
                ti = (base_dt + timedelta(seconds=i)).isoformat()
                ut = dict(input_tokens=10 * (i + 1), cached_input_tokens=0, output_tokens=i + 1, total_tokens=11 * (i + 1))
                ul = dict(input_tokens=10, cached_input_tokens=0, output_tokens=1, total_tokens=11)
                lines.append(ev(ti, 'event_msg', dict(type='token_count', info=dict(total_token_usage=ut, last_token_usage=ul), rate_limits=rl('pro', reset_a))))
            ut_final = dict(input_tokens=10 * 521, cached_input_tokens=0, output_tokens=521, total_tokens=11 * 521)
            ul_final = dict(input_tokens=10, cached_input_tokens=0, output_tokens=1, total_tokens=11)
            lines.append(ev(t_today, 'event_msg', dict(type='token_count', info=dict(total_token_usage=ut_final, last_token_usage=ul_final), rate_limits=rl('promax', reset_c))))
            (root / f'rollout-2026-12-26T00-00-01-{many_id}.jsonl').write_text(''.join(lines), encoding='utf-8')
            snap_long = Meter(root).snapshot(
                account_only=True,
                account_hash=sha256(b'acct-C').hexdigest(),
                account_sig=('promax', ((10080, reset_c),)),
            )
            self.assertEqual(sorted(c['name'] for c in snap_long['chats']), ['long-proj', 'shared-proj'])
            self.assertEqual(snap_long['views']['today']['tokens'], 1100 + 11)


if __name__=='__main__':
    unittest.main()
