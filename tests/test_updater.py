import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'plugins' / 'token-lens'))
import lens
from updater import (
    REQUIRED_FILES,
    Updater,
    _allowed_zip_url,
    extract_and_verify,
    parse_version,
    summarize_notes,
)


def make_release_zip(path, version='1.7.0', plugin_name='token-lens', market_name='local-token-lens', extra=None):
    prefix = f'zh-984-GPTquota-abc123'
    with zipfile.ZipFile(path, 'w') as zf:
        for rel in REQUIRED_FILES:
            if rel.endswith('plugin.json'):
                body = json.dumps({'name': plugin_name, 'version': version})
            elif rel.endswith('marketplace.json'):
                body = json.dumps({'name': market_name})
            else:
                body = f'# {rel}'
            zf.writestr(f'{prefix}/{rel}', body)
        if extra:
            name, data = extra
            zf.writestr(name, data)


class UpdaterTests(unittest.TestCase):
    def test_parse_version_and_summary(self):
        self.assertEqual(parse_version('v1.6.0'), (1, 6, 0))
        self.assertEqual(parse_version('1.12.3'), (1, 12, 3))
        self.assertIsNone(parse_version('1.6.0-beta.1'))
        self.assertIsNone(parse_version('bad'))
        summary = summarize_notes('## 更新内容\n- 新增 **每日检查**\n- 修复 `bug`\n- 第三行跳过\n')
        self.assertEqual(summary, '新增 每日检查\n修复 bug')

    def test_allowed_zip_url_blocks_untrusted_origins(self):
        self.assertTrue(_allowed_zip_url('https://api.github.com/repos/zh-984/GPTquota/zipball/v1.7.0'))
        self.assertTrue(_allowed_zip_url('https://github.com/zh-984/GPTquota/archive/refs/tags/v1.7.0.zip'))
        self.assertFalse(_allowed_zip_url('http://api.github.com/repos/zh-984/GPTquota/zipball/v1.7.0'))
        self.assertFalse(_allowed_zip_url('https://evil.example/repos/zh-984/GPTquota/zipball/v1.7.0'))
        self.assertFalse(_allowed_zip_url('https://api.github.com/repos/other/repo/zipball/v1.7.0'))
        self.assertFalse(_allowed_zip_url('https://user@api.github.com/repos/zh-984/GPTquota/zipball/v1.7.0'))

    def test_daily_check_once_per_day_no_popup_when_current_and_dismiss(self):
        with TemporaryDirectory() as folder:
            state_file = Path(folder) / 'update.json'
            upd = Updater('1.6.0', online=True, state_path=state_file)
            same_rel = {
                'version': '1.6.0',
                'tag': 'v1.6.0',
                'summary': 'same',
                'zipUrl': 'https://api.github.com/repos/zh-984/GPTquota/zipball/v1.6.0',
            }
            with patch.object(upd, '_today', return_value='2026-12-30'), \
                 patch('updater.fetch_latest_release', return_value=same_rel) as mocked_fetch, \
                 patch('updater.Thread') as mocked_thread:
                self.assertTrue(upd.auto_check_if_due())
                self.assertEqual(mocked_thread.call_count, 1)
                status = upd._run_check(False)
                self.assertEqual(status['state'], 'up_to_date')
                self.assertFalse(status['prompt'])
                # Second open same day must NOT trigger another check.
                self.assertFalse(upd.auto_check_if_due())
                self.assertEqual(mocked_fetch.call_count, 1)

            # Next day with a newer release -> prompts once, dismiss silences that day only.
            newer_rel = {
                'version': '1.7.0',
                'tag': 'v1.7.0',
                'summary': '新功能说明',
                'zipUrl': 'https://api.github.com/repos/zh-984/GPTquota/zipball/v1.7.0',
            }
            with patch.object(upd, '_today', return_value='2026-12-31'), \
                 patch('updater.fetch_latest_release', return_value=newer_rel), \
                 patch('updater.Thread'):
                self.assertTrue(upd.auto_check_if_due())
                st_new = upd._run_check(False)
                self.assertEqual(st_new['state'], 'available')
                self.assertTrue(st_new['prompt'])
                st_dis = upd.handle('dismiss')
                self.assertEqual(st_dis['state'], 'available')
                self.assertFalse(st_dis['prompt'])
                self.assertFalse(upd.auto_check_if_due())

            # Day after dismiss: auto_check runs again and re-prompts if still outdated.
            with patch.object(upd, '_today', return_value='2027-01-01'), \
                 patch('updater.fetch_latest_release', return_value=newer_rel), \
                 patch('updater.Thread'):
                self.assertTrue(upd.auto_check_if_due())
                self.assertTrue(upd._run_check(False)['prompt'])

            # Auto check failure stays silent (no popup).
            upd_err = Updater('1.6.0', online=True, state_path=Path(folder) / 'update-err.json')
            with patch.object(upd_err, '_today', return_value='2026-12-30'), \
                 patch('updater.fetch_latest_release', side_effect=OSError('offline')):
                st_err = upd_err._run_check(False)
                self.assertFalse(st_err['prompt'])
                self.assertNotEqual(st_err['state'], 'error')

            # Offline updater never checks or prompts.
            upd_off = Updater('1.6.0', online=False, state_path=Path(folder) / 'update-off.json')
            self.assertFalse(upd_off.auto_check_if_due())
            self.assertEqual(upd_off.handle('check')['state'], 'disabled')

    def test_extract_and_verify_guards_against_traversal_and_mismatch(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            good_zip = root / 'good.zip'
            make_release_zip(good_zip, version='1.7.0')
            extracted = extract_and_verify(good_zip, root / 'ok', '1.7.0')
            self.assertTrue((extracted / 'install.ps1').is_file())

            bad_trav = root / 'trav.zip'
            make_release_zip(bad_trav, version='1.7.0', extra=('../escape.txt', 'nope'))
            with self.assertRaises(ValueError):
                extract_and_verify(bad_trav, root / 'bad1', '1.7.0')

            bad_ver = root / 'ver.zip'
            make_release_zip(bad_ver, version='1.6.9')
            with self.assertRaises(ValueError):
                extract_and_verify(bad_ver, root / 'bad2', '1.7.0')

            bad_name = root / 'name.zip'
            make_release_zip(bad_name, version='1.7.0', plugin_name='other')
            with self.assertRaises(ValueError):
                extract_and_verify(bad_name, root / 'bad3', '1.7.0')

    def test_mcp_dispatch_routes_update_action(self):
        with patch.object(lens.METER.updater, 'handle', return_value={'state': 'up_to_date', 'prompt': False}) as mocked:
            res = lens.dispatch('tools/call', {'name': 'update_action', 'arguments': {'action': 'check'}})
        self.assertEqual(res['structuredContent'], {'state': 'up_to_date', 'prompt': False})
        mocked.assert_called_once_with('check')


if __name__ == '__main__':
    unittest.main()
