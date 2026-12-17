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
            self.assertEqual(snap['views']['today']['tokens'],0)


if __name__=='__main__':
    unittest.main()
