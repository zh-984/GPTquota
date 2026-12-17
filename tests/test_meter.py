from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'plugins'/'token-lens'))
from meter import Meter, TZ, amounts, calls, summary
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
    def test_standard_rate_matches_cc_default_even_above_272k(self):
        parts, costs=amounts('gpt-6.3-astra',(300000,200000,0,1000,301000))
        self.assertEqual(parts,(100000,200000,0,1000))
        self.assertEqual(float(sum(costs)), .92)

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
                self.assertEqual(snap_auto['billingSource'], 'local')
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


if __name__=='__main__':
    unittest.main()
