import json
from datetime import date, datetime
from hashlib import sha256
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'plugins' / 'token-lens'))
import lens
from ledger import aggregate, apply_ledger
from meter import TZ
from quota import balance, current_key, local_info, local_key, QuotaCache


def sample():
    return {'mode': 'quota_limited', 'quota': {'limit': 100, 'remaining': 80, 'unit': 'USD', 'used': 20},
            'usage': {'today': {'total_tokens': 1200, 'actual_cost': '0.012', 'cost': 1},
                      'total': {'total_tokens': 10000, 'actual_cost': '0.25'}}}


class QuotaTests(unittest.TestCase):
    def test_mix_uses_actual_price_and_falls_back_when_today_empty(self):
        payload = sample()
        self.assertEqual(balance(payload)['percent'], 20)
        self.assertEqual(balance(payload)['estimate'], 8000000)
        payload['usage']['today']['actual_cost'] = 0
        self.assertEqual(balance(payload)['estimate'], 3200000)
        payload['usage']['total'] = {}
        self.assertNotIn('estimate', balance(payload))

    def test_unpriced_or_non_usd_quota(self):
        for field, v in [('limit', 0), ('unit', 'CNY'), ('used', 'NaN')]:
            payload = sample()
            payload['quota'][field] = v
            with self.assertRaises(ValueError):
                balance(payload)

    def test_no_stale_value_after_provider_switch(self):
        cache = QuotaCache()
        with patch('quota.Thread') as thread:
            cache.get('first')
            with patch('quota.fetch', return_value=balance(sample())):
                cache._read(*thread.call_args.kwargs['args'])
            self.assertEqual(cache.get('first')['state'], 'ready')
            self.assertEqual(thread.call_count, 1)
            with patch('quota.fetch', side_effect=OSError), patch('quota.monotonic',return_value=100):
                cache._read(*thread.call_args.kwargs['args'])
            with patch('quota.monotonic',return_value=110):
                self.assertEqual(cache.get('first')['state'], 'stale')
                self.assertEqual(thread.call_count, 1)
            with patch('quota.monotonic',return_value=121):
                self.assertEqual(cache.get('first')['remaining'], 80)
                self.assertEqual(thread.call_count, 2)
            self.assertNotIn('remaining', cache.get('second'))
            self.assertNotIn('remaining', cache.get(None))

    def test_only_explicit_provider_origin_can_query(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('create table providers (settings_config text, app_type text, is_current int)')
        for url, expected in [('https://true-sota.com.example/v1',None), ('http://true-sota.com',None),
                              ('https://true-sota.com/v1', 'fixture')]:
            cfg = f'model_provider="sample"\n[model_providers.sample]\nbase_url="{url}"'
            settings = json.dumps(dict(config=cfg, auth=dict(OPENAI_API_KEY='fixture')))
            db.execute('delete from providers')
            db.execute("insert into providers values (?, 'codex', 1)", (settings,))
            self.assertEqual(current_key(db), expected)

    def test_local_key_reads_codex_config_auth_env_and_bearer(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'auth.json').write_text(json.dumps({'OPENAI_API_KEY': 'fixture-auth'}), encoding='utf-8')
            (root / 'config.toml').write_text(
                'model_provider="openai"\nbase_url="https://true-sota.com/v1"\n', encoding='utf-8')
            self.assertIsNone(local_key(root))

            (root / 'config.toml').write_text(
                'model_provider="ts"\n[model_providers.ts]\nbase_url="http://true-sota.com/v1"\n', encoding='utf-8')
            self.assertIsNone(local_key(root))

            (root / 'config.toml').write_text(
                'model_provider="ts"\n[model_providers.ts]\nbase_url="https://true-sota.com/v1"\n', encoding='utf-8')
            self.assertEqual(local_key(root), 'fixture-auth')

            (root / 'auth.json').write_text(
                json.dumps({'auth_mode': 'chatgpt', 'OPENAI_API_KEY': 'stale-key'}), encoding='utf-8')
            self.assertIsNone(local_key(root))

            (root / 'auth.json').write_text(json.dumps({'OPENAI_API_KEY': 'fixture-auth'}), encoding='utf-8')
            (root / 'config.toml').write_text(
                'model_provider="ts"\n[model_providers.ts]\nbase_url="https://true-sota.com"\nenv_key="TS_TEST_KEY"\n',
                encoding='utf-8')
            with patch.dict('os.environ', {}, clear=False):
                self.assertIsNone(local_key(root))
            with patch.dict('os.environ', {'TS_TEST_KEY': 'fixture-env'}):
                self.assertEqual(local_key(root), 'fixture-env')

            (root / 'config.toml').write_text(
                'model_provider="ts"\n[model_providers.ts]\nbase_url="https://true-sota.com/v1"\nexperimental_bearer_token="fixture-bearer"\n',
                encoding='utf-8')
            self.assertEqual(local_key(root), 'fixture-bearer')

            # BOM + built-in openai_base_url + proxy detection + env fallback
            (root / 'config.toml').write_bytes(
                '\ufeffopenai_base_url = "https://true-sota.com/v1"\n'.encode('utf-8'))
            (root / 'auth.json').write_bytes(
                '\ufeff{"OPENAI_API_KEY": "fixture-bom"}\n'.encode('utf-8'))
            self.assertEqual(local_key(root), 'fixture-bom')

            (root / 'config.toml').write_text(
                'model_provider="custom"\n[model_providers.custom]\nbase_url="http://127.0.0.1:15721/v1"\n',
                encoding='utf-8')
            self.assertEqual(local_info(root), (None, True))

            (root / 'config.toml').unlink()
            (root / 'auth.json').unlink()
            with patch.dict('os.environ', {'OPENAI_BASE_URL': 'https://true-sota.com/v1', 'OPENAI_API_KEY': 'fixture-openai-env'}):
                self.assertEqual(local_key(root), 'fixture-openai-env')

    def test_force_refresh_bypasses_ttl_with_debounce_and_ignores_stale_gen(self):
        cache = QuotaCache()
        first = dict(limit=100.0, used=20.0, remaining=80.0, percent=20.0, at='01:00:00')
        second = dict(limit=100.0, used=35.0, remaining=65.0, percent=35.0, at='01:00:16')
        with patch('quota.fetch', side_effect=[first, second]) as mocked_fetch:
            with patch('quota.monotonic', return_value=10):
                res1 = cache.get('key-a', force=True)
            self.assertEqual(res1['remaining'], 80.0)
            self.assertEqual(mocked_fetch.call_count, 1)
            with patch('quota.monotonic', return_value=12):
                res2 = cache.get('key-a', force=True)
            self.assertEqual(res2['remaining'], 80.0)
            self.assertEqual(mocked_fetch.call_count, 1)
            with patch('quota.monotonic', return_value=16):
                res3 = cache.get('key-a', force=True)
            self.assertEqual(res3['remaining'], 65.0)
            self.assertEqual(mocked_fetch.call_count, 2)

        with patch('quota.Thread'):
            cache.get('key-b')
            id_b, stale_gen = cache._identity, cache._gen
            cache.get('key-c')
            cache.get('key-b')
            self.assertTrue(cache._pending)
            with patch('quota.fetch', return_value=first):
                cache._read('key-b', id_b, gen=stale_gen)
            self.assertTrue(cache._pending)
            self.assertIsNone(cache._data)

    def test_mcp_dispatch_passes_source_and_force(self):
        self.assertEqual(lens.INFO['version'], '1.2.1')
        with patch.object(lens.METER, 'snapshot', return_value={'ok': True}) as mocked_snap:
            res = lens.dispatch('tools/call', {'name': 'usage_refresh', 'arguments': {'chat': 'abc', 'source': 'local', 'force': True}})
        self.assertEqual(res['structuredContent'], {'ok': True})
        mocked_snap.assert_called_once_with('abc', 'local', True)


class LedgerTests(unittest.TestCase):
    def test_period_and_session_scopes_include_auxiliary_cost_once(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.execute('''create table proxy_request_logs (created_at,session_id,model,pricing_model,
            input_tokens,cache_read_tokens,cache_creation_tokens,output_tokens,input_token_semantics,
            input_cost_usd,cache_read_cost_usd,cache_creation_cost_usd,output_cost_usd,total_cost_usd,app_type)''')
        ts = int(datetime(2026, 5, 2, tzinfo=TZ).timestamp())
        for offset, session, app in [(-1,'codex_x','codex'),(0,'codex_x','codex'),(1,'codex_y','codex'),(2,'z','other')]:
            db.execute('''insert into proxy_request_logs values (?,?,'model',null,300000,200000,0,1000,1,
                '0.80','0.08','0','0.04','0.92',?)''', (ts+offset,session,app))
        snap = {'views':{'today':{'usd': 999}}, 'selected':sha256(b'x').hexdigest()[:16]}
        apply_ledger(db, snap, date(2026,5,2))
        views = snap['views']
        self.assertEqual(views['today']['tokens'], 602000)
        self.assertEqual(views['today']['parts'], [200000,400000,0,2000])
        self.assertEqual(views['today']['usd'], 1.84)
        self.assertEqual(views['chat']['usd'], 1.84)
        self.assertEqual(views['month']['usd'], 2.76)
        self.assertEqual(aggregate([])['tokens'], 0)


if __name__ == '__main__':
    unittest.main()
