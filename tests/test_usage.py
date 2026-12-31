import json
from datetime import date, datetime, timedelta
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
from quota import (
    AccountQuotaCache, AuthError, api88_balance, balance, current_key, current_target, deepseek_balance,
    detect_target, is_chatgpt_auth, local_info, local_key, mimo_balance, normalize_rate_limits,
    novita_balance, openrouter_balance, parse_account_usage, QuotaCache, siliconflow_balance,
    stepfun_balance, sub2api_balance, trusted_hosts,
)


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
        self.assertEqual(lens.INFO['version'], '1.6.6')
        self.assertEqual(lens.OPTIONS['properties']['source']['enum'], ['auto', 'local', 'api', 'api_local', 'cc', 'account'])
        with patch.object(lens.METER, 'snapshot', return_value={'ok': True}) as mocked_snap:
            res = lens.dispatch('tools/call', {'name': 'usage_refresh', 'arguments': {'chat': 'abc', 'source': 'api_local', 'force': True}})
        self.assertEqual(res['structuredContent'], {'ok': True})
        mocked_snap.assert_called_once_with('abc', 'api_local', True)

    def test_multi_provider_detection_allowlist_and_parsers(self):
        from tempfile import TemporaryDirectory
        self.assertEqual(detect_target('https://api.deepseek.com/v1', 'k')[0]['kind'], 'deepseek')
        self.assertEqual(detect_target('https://openrouter.ai/api/v1', 'k')[0]['kind'], 'openrouter')
        self.assertEqual(detect_target('https://api.siliconflow.cn/v1', 'k')[0]['kind'], 'siliconflow_cn')
        self.assertEqual(detect_target('https://api.stepfun.ai/v1', 'k')[0]['kind'], 'stepfun')
        self.assertEqual(detect_target('https://api.novita.ai/v3/openai', 'k')[0]['kind'], 'novita')
        self.assertEqual(detect_target('https://api.xiaomimimo.com/v1', 'k')[0]['kind'], 'mimo')
        self.assertEqual(detect_target('https://www.88api.net/v1', 'k')[0]['kind'], '88api')
        self.assertEqual(detect_target('https://api.openai.com/v1', 'k'), (None, 'unsupported'))
        self.assertEqual(detect_target('https://relay.example.com/v1', 'k', trusted=[]), (None, 'untrusted'))

        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'token-lens-hosts.txt').write_text(
                '# comment\nhttps://relay.example.com/v1\nhttp://bad.example.com\n192.168.1.1\nlocalhost\n',
                encoding='utf-8-sig',
            )
            with patch.dict('os.environ', {'TOKEN_LENS_TRUSTED_HOSTS': 'sub.other.dev'}):
                hosts = trusted_hosts(root)
            self.assertEqual(hosts, [('relay.example.com', None), ('sub.other.dev', None)])
            t, r = detect_target('https://relay.example.com/api/v1', 'k', label='MyRelay', trusted=hosts)
            self.assertIsNone(r)
            self.assertEqual((t['kind'], t['path'], t['provider']), ('sub2api', '/api/v1/usage', 'MyRelay'))

        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('create table providers (name text, settings_config text, meta text, app_type text, is_current int)')
        cfg = 'model_provider="r"\n[model_providers.r]\nbase_url="https://sub.custom.org/v1"'
        settings = json.dumps(dict(config=cfg, auth=dict(OPENAI_API_KEY='sub-key')))
        meta = json.dumps(dict(usage_script=dict(enabled=True, templateType='sub2api')))
        db.execute("insert into providers values ('CustomSub', ?, ?, 'codex', 1)", (settings, meta))
        target, reason = current_target(db)
        self.assertIsNone(reason)
        self.assertEqual((target['kind'], target['provider'], target['path']), ('sub2api', 'CustomSub', '/v1/usage'))

        or_res = openrouter_balance({'data': {'total_credits': 20, 'total_usage': 5.5}})
        self.assertEqual((or_res['remaining'], or_res['limit'], or_res['unit']), (14.5, 20.0, 'USD'))
        ds_res = deepseek_balance({'balance_infos': [{'currency': 'USD', 'total_balance': '0.00'}, {'currency': 'CNY', 'total_balance': '42.50'}]})
        self.assertEqual((ds_res['remaining'], ds_res['unit']), (42.5, 'CNY'))
        self.assertEqual(siliconflow_balance({'data': {'totalBalance': '18.2'}}, 'CNY')['remaining'], 18.2)
        self.assertEqual(stepfun_balance({'balance': '9.5'})['remaining'], 9.5)
        self.assertEqual(novita_balance({'availableBalance': 25000})['remaining'], 2.5)
        self.assertEqual(mimo_balance({'balance_infos': [{'currency': 'CNY', 'total_available': '12.50', 'frozen_balance': '2.50'}]})['remaining'], 10.0)
        self.assertEqual(api88_balance({'code': True, 'data': {'user_quota': {'total_available': 1000000}}})['remaining'], 2.0)
        self.assertEqual(sub2api_balance({'isValid': True, 'remaining': 12.34, 'unit': 'USD'}, 'Relay')['remaining'], 12.34)
        self.assertEqual(sub2api_balance({'isValid': True, 'remaining': 15, 'quota': {'limit': 20, 'used': 5}}, 'Relay')['remaining'], 15.0)
        self.assertEqual(sub2api_balance({'isValid': True, 'quota': {'limit': 20, 'used': 5}}, 'Relay')['remaining'], 15.0)

    def test_auth_401_sets_auth_reason(self):
        cache = QuotaCache()
        with patch('quota.fetch', side_effect=AuthError('401')):
            res = cache.get({'kind': 'deepseek', 'provider': 'DeepSeek', 'host': 'api.deepseek.com', 'port': None, 'path': '/user/balance', 'key': 'bad'}, force=True)
        self.assertEqual(res['state'], 'error')
        self.assertEqual(res['reason'], 'auth')
        self.assertEqual(res['provider'], 'DeepSeek')

    def test_normalize_rate_limits_live_and_log_without_pii(self):
        live = {
            'accountId': 'secret-account-id',
            'ordinaryUsageAllowed': False,
            'rateLimits': {
                'limitId': 'other',
                'planType': 'pro',
                'primary': {'usedPercent': 1, 'windowDurationMins': 300, 'resetsAt': 1800000000},
            },
            'rateLimitsByLimitId': {
                'codex': {
                    'limitId': 'codex',
                    'planType': 'pro',
                    'primary': {'usedPercent': 88, 'windowDurationMins': 300, 'resetsAt': 1800003600},
                    'secondary': {'usedPercent': 32, 'windowDurationMins': 10080, 'resetsAt': 1800500000},
                    'credits': {'hasCredits': True, 'unlimited': False, 'balance': '5.25'},
                }
            },
        }
        parsed = normalize_rate_limits(live, source='live', now_ts=1800000000)
        self.assertNotIn('accountId', parsed)
        self.assertEqual(parsed['provider'], 'ChatGPT Pro')
        self.assertTrue(parsed['limited'])
        self.assertEqual([w['label'] for w in parsed['windows']], ['周额度', '5 小时额度'])
        self.assertEqual((parsed['windows'][0]['used'], parsed['windows'][0]['remaining']), (32.0, 68.0))
        self.assertEqual(parsed['credits'], {'unlimited': False, 'balance': 5.25})

        log_rl = {
            'limit_id': 'codex',
            'plan_type': 'free',
            'primary': {'used_percent': 100.0, 'window_minutes': 43200, 'resets_at': 1799990000},
        }
        log_parsed = normalize_rate_limits(log_rl, source='log', captured_at=1799980000, now_ts=1800000000)
        self.assertEqual(log_parsed['provider'], 'ChatGPT Free')
        self.assertEqual(log_parsed['windows'][0]['label'], '月额度')
        self.assertTrue(log_parsed['windows'][0]['expired'])

    def test_account_quota_cache_ready_stale_signout_and_offline(self):
        cache = AccountQuotaCache()
        live = normalize_rate_limits(
            {'rateLimits': {'planType': 'plus', 'secondary': {'usedPercent': 25, 'windowDurationMins': 10080, 'resetsAt': 1800500000}}},
            source='live',
            now_ts=1800000000,
        )
        fallback = dict(at=1799990000, data={'plan_type': 'plus', 'secondary': {'used_percent': 20, 'window_minutes': 10080, 'resets_at': 1800500000}})
        self.assertEqual(cache.get(online=False, fallback=fallback)['state'], 'snapshot')
        self.assertEqual(cache.get(online=False, fallback=None)['state'], 'offline')
        with patch('quota.fetch_account_limits', return_value=live), patch('quota.monotonic', return_value=10):
            res = cache.get(online=True, fallback=fallback, force=True)
            self.assertEqual(res['state'], 'ready')
            self.assertEqual(res['windows'][0]['used'], 25.0)
        with patch('quota.fetch_account_limits', side_effect=OSError('boom')), patch('quota.monotonic', return_value=50):
            res_stale = cache.get(online=True, fallback=fallback, force=True)
            self.assertEqual(res_stale['state'], 'stale')
            self.assertEqual(res_stale['windows'][0]['used'], 25.0)
        with patch('quota.fetch_account_limits', side_effect=AuthError('not_signed_in')), patch('quota.monotonic', return_value=90):
            res_out = cache.get(online=True, fallback=fallback, force=True)
            self.assertEqual(res_out['state'], 'snapshot')
            self.assertEqual(res_out['reason'], 'not_signed_in')
            self.assertEqual(res_out['windows'][0]['used'], 20.0)
            res_none = cache.get(online=True, fallback=None)
            self.assertEqual(res_none['state'], 'unavailable')
            self.assertEqual(res_none['reason'], 'not_signed_in')
        self.assertIn('account', lens.OPTIONS['properties']['source']['enum'])

    def test_parse_account_usage_keeps_only_current_month_and_last_31_days(self):
        payload = {
            'summary': {'lifetimeTokens': 999999999},
            'dailyUsageBuckets': [
                {'startDate': '2026-11-29', 'tokens': 500000000},  # >31 days before 2026-12-30 -> excluded
                {'startDate': '2026-12-01', 'tokens': 10000000},
                {'startDate': '2026-12-25', 'tokens': 20000000},
                {'startDate': '2026-12-30T00:00:00Z', 'tokens': 5000000},
                {'startDate': '2026-12-31', 'tokens': 999},        # future -> excluded
                {'startDate': 'bad-date', 'tokens': 123},
                {'startDate': '2026-12-29', 'tokens': -1},
                {'startDate': '2026-12-28', 'tokens': True},
            ],
        }
        parsed = parse_account_usage(payload, today=date(2026, 12, 30))
        self.assertEqual(parsed, {'today': 5000000, 'week': 25000000, 'month': 35000000, 'lastDate': '2026-12-30'})
        self.assertNotIn('lifetime', parsed)
        lagged = parse_account_usage({'dailyUsageBuckets': [{'startDate': '2026-12-30', 'tokens': 5000000}]}, today=date(2026, 12, 31))
        self.assertEqual(lagged, {'today': None, 'week': 5000000, 'month': 5000000, 'lastDate': '2026-12-30'})
        self.assertIsNone(parse_account_usage({'dailyUsageBuckets': [{'startDate': '2026-10-01', 'tokens': 10}]}, today=date(2026, 12, 30)))
        self.assertIsNone(parse_account_usage({'dailyUsageBuckets': []}, today=date(2026, 12, 30)))
        self.assertIsNone(parse_account_usage({}, today=date(2026, 12, 30)))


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

    def test_ledger_only_loads_last_31_days_including_full_31_day_month(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.execute('''create table proxy_request_logs (created_at,session_id,model,pricing_model,
            input_tokens,cache_read_tokens,cache_creation_tokens,output_tokens,input_token_semantics,
            input_cost_usd,cache_read_cost_usd,cache_creation_cost_usd,output_cost_usd,total_cost_usd,app_type)''')
        today = date(2026, 12, 31)
        dec1_ts = int(datetime(2026, 12, 1, 0, 0, tzinfo=TZ).timestamp())
        nov30_ts = int(datetime(2026, 11, 30, 23, 59, tzinfo=TZ).timestamp())
        for ts in (nov30_ts, dec1_ts):
            db.execute('''insert into proxy_request_logs values (?,?,'gpt-6.3-astra',null,100,0,0,10,1,
                '0.10','0','0','0.05','0.15','codex')''', (ts, 'codex_keep'))
        snap = {'views': {'today': {}, 'week': {}, 'month': {}, 'chat': {}, 'turn': {}},
                'selected': sha256(b'keep').hexdigest()[:16]}
        apply_ledger(db, snap, today)
        self.assertEqual(snap['views']['month']['tokens'], 110)
        self.assertEqual(snap['views']['chat']['tokens'], 110)
        self.assertEqual(snap['views']['chat']['usd'], 0.15)


if __name__ == '__main__':
    unittest.main()
