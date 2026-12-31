"""Daily-first-open release checker and safe self-updater for Token Lens."""
from datetime import datetime
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import Lock, Thread
from urllib.parse import urlsplit
import zipfile

from meter import TZ

REPO = 'zh-984/GPTquota'
API_HOST = 'api.github.com'
API_PATH = f'/repos/{REPO}/releases/latest'
ALLOWED_DOWNLOAD_HOSTS = frozenset({
    'api.github.com',
    'github.com',
    'codeload.github.com',
    'objects.githubusercontent.com',
})
REQUIRED_FILES = (
    'install.ps1',
    '.agents/plugins/marketplace.json',
    'plugins/token-lens/.codex-plugin/plugin.json',
    'plugins/token-lens/lens.py',
    'plugins/token-lens/meter.py',
    'plugins/token-lens/ledger.py',
    'plugins/token-lens/quota.py',
    'plugins/token-lens/updater.py',
    'plugins/token-lens/panel.html',
)
MAX_ZIP_BYTES = 15 * 1024 * 1024
MAX_EXTRACT_BYTES = 40 * 1024 * 1024
MAX_REDIRECTS = 5
SEMVER = re.compile(r'^[vV]?(\d+)\.(\d+)\.(\d+)$')


def _codex_home():
    return Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')


def parse_version(text):
    if not isinstance(text, str):
        return None
    m = SEMVER.fullmatch(text.strip())
    if not m:
        return None
    return tuple(int(x) for x in m.groups())


def summarize_notes(body, limit=140):
    if not isinstance(body, str) or not body.strip():
        return '包含功能优化与问题修复。'
    lines = []
    for raw in body.splitlines():
        s = raw.strip()
        if not s or s.startswith('#'):
            continue
        s = re.sub(r'^[-*+]\s+', '', s)
        s = re.sub(r'\*\*(.*?)\*\*', r'\1', s)
        s = s.replace('`', '').strip()
        if s:
            lines.append(s)
        if len(lines) >= 2:
            break
    text = '\n'.join(lines) if lines else '包含功能优化与问题修复。'
    return text if len(text) <= limit else text[:limit - 1].rstrip() + '…'


def _allowed_url(url, allowed_hosts):
    if not isinstance(url, str):
        return None
    parts = urlsplit(url.strip())
    if parts.scheme.lower() != 'https' or not parts.hostname or '@' in parts.netloc:
        return None
    try:
        port = parts.port
    except ValueError:
        return None
    if port not in (None, 443):
        return None
    host = parts.hostname.rstrip('.').lower()
    if host not in allowed_hosts:
        return None
    path = parts.path or '/'
    if parts.query:
        path = f'{path}?{parts.query}'
    return host, path


def _allowed_zip_url(url):
    parsed = _allowed_url(url, frozenset({'api.github.com', 'github.com'}))
    if not parsed:
        return False
    host, path = parsed
    if host == 'api.github.com':
        return path.startswith(f'/repos/{REPO}/zipball/')
    return path.startswith(f'/{REPO}/archive/')


def _https_get(url, *, headers, allowed_hosts, max_bytes, timeout=10):
    cur = url
    for _ in range(MAX_REDIRECTS + 1):
        parsed = _allowed_url(cur, allowed_hosts)
        if not parsed:
            raise ValueError('Disallowed update URL')
        host, path = parsed
        conn = http.client.HTTPSConnection(host, timeout=timeout)
        try:
            conn.request('GET', path, headers=headers)
            resp = conn.getresponse()
            if resp.status in (301, 302, 303, 307, 308):
                loc = resp.getheader('Location')
                resp.read(1024)
                if not loc:
                    raise OSError('Missing redirect location')
                cur = loc
                continue
            if resp.status != 200:
                raise OSError(f'HTTP {resp.status}')
            chunks, total = [], 0
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError('Response too large')
                chunks.append(chunk)
            return b''.join(chunks)
        finally:
            conn.close()
    raise OSError('Too many redirects')


def fetch_latest_release():
    url = f'https://{API_HOST}{API_PATH}'
    raw = _https_get(
        url,
        headers={
            'Accept': 'application/vnd.github+json',
            'User-Agent': 'TokenLens-Updater',
        },
        allowed_hosts=frozenset({API_HOST}),
        max_bytes=512 * 1024,
        timeout=8,
    )
    data = json.loads(raw.decode('utf-8'))
    if not isinstance(data, dict) or data.get('draft') or data.get('prerelease'):
        return None
    tag = str(data.get('tag_name') or '').strip()
    ver = parse_version(tag)
    zip_url = str(data.get('zipball_url') or '').strip()
    if ver is None or not _allowed_zip_url(zip_url):
        return None
    return {
        'version': '.'.join(str(x) for x in ver),
        'tag': tag,
        'summary': summarize_notes(data.get('body') or ''),
        'zipUrl': zip_url,
    }


def download_release_zip(zip_url, dest):
    if not _allowed_zip_url(zip_url):
        raise ValueError('Invalid release archive URL')
    data = _https_get(
        zip_url,
        headers={
            'Accept': 'application/vnd.github+json',
            'User-Agent': 'TokenLens-Updater',
        },
        allowed_hosts=ALLOWED_DOWNLOAD_HOSTS,
        max_bytes=MAX_ZIP_BYTES,
        timeout=30,
    )
    dest.write_bytes(data)


def extract_and_verify(zip_path, target_dir, expected_version):
    expected = parse_version(expected_version)
    if expected is None:
        raise ValueError('Invalid expected version')
    dest_root = target_dir.resolve()
    total_size = 0
    actual_size = 0
    top_dirs = set()
    with zipfile.ZipFile(zip_path, 'r') as zf:
        for info in zf.infolist():
            name = info.filename.replace('\\', '/')
            if not name or name.startswith('/') or ':' in name:
                raise ValueError('Unsafe archive path')
            parts = [p for p in name.split('/') if p]
            if any(p == '..' for p in parts):
                raise ValueError('Path traversal in archive')
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise ValueError('Symlink not allowed in archive')
            if not parts:
                continue
            top_dirs.add(parts[0])
            total_size += info.file_size
            if total_size > MAX_EXTRACT_BYTES:
                raise ValueError('Archive uncompressed size exceeded')
            out = (dest_root / Path(*parts)).resolve()
            if not out.is_relative_to(dest_root):
                raise ValueError('Extracted path escaped root')
            if info.is_dir():
                out.mkdir(parents=True, exist_ok=True)
            else:
                out.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, 'r') as src, out.open('wb') as dst:
                    while True:
                        chunk = src.read(65536)
                        if not chunk:
                            break
                        actual_size += len(chunk)
                        if actual_size > MAX_EXTRACT_BYTES:
                            raise ValueError('Archive uncompressed size exceeded')
                        dst.write(chunk)
    if len(top_dirs) != 1:
        raise ValueError('Unexpected archive layout')
    repo_root = dest_root / next(iter(top_dirs))
    for rel in REQUIRED_FILES:
        if not (repo_root / rel).is_file():
            raise ValueError(f'Missing required file: {rel}')
    plugin_meta = json.loads((repo_root / 'plugins/token-lens/.codex-plugin/plugin.json').read_text(encoding='utf-8-sig'))
    market_meta = json.loads((repo_root / '.agents/plugins/marketplace.json').read_text(encoding='utf-8-sig'))
    if plugin_meta.get('name') != 'token-lens' or market_meta.get('name') != 'local-token-lens':
        raise ValueError('Unexpected plugin manifest')
    if parse_version(plugin_meta.get('version')) != expected:
        raise ValueError('Archive version mismatch')
    return repo_root


def run_installer(repo_root):
    ps = shutil.which('powershell.exe') or shutil.which('powershell') or 'powershell.exe'
    script = repo_root / 'install.ps1'
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    proc = subprocess.run(
        [ps, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(script)],
        cwd=str(repo_root),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=60,
        creationflags=flags,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f'Installer exited with code {proc.returncode}')


class Updater:
    def __init__(self, current_version, online=False, state_path=None, manifest_path=None):
        self.current_version = current_version
        self._current_tuple = parse_version(current_version) or (0, 0, 0)
        self.online = online
        self.state_path = Path(state_path) if state_path is not None else (_codex_home() / 'token-lens-update.json')
        self.manifest_path = (Path(manifest_path) if manifest_path is not None
                              else Path(__file__).resolve().parent / '.codex-plugin' / 'plugin.json')
        self._lock = Lock()
        self._file_sig = None
        self._manifest_sig = None
        self._disk_tuple = None
        self._disk_version = None
        self._last_check_date = None
        self._dismissed_date = None
        self._latest = None
        self._state = 'disabled' if not online else 'idle'
        self._error = None
        self._error_kind = None
        self._installed_version = None
        self._prompt_installed = False
        self._checking = False
        self._updating = False

    def _effective_version_locked(self):
        if self.manifest_path.is_file():
            try:
                st = self.manifest_path.stat()
                sig = (st.st_size, st.st_mtime_ns)
                if sig != self._manifest_sig:
                    meta = json.loads(self.manifest_path.read_text(encoding='utf-8-sig'))
                    self._manifest_sig = sig
                    if isinstance(meta, dict) and meta.get('name') == 'token-lens':
                        ver_t = parse_version(meta.get('version'))
                        if ver_t is not None:
                            self._disk_tuple = ver_t
                            self._disk_version = '.'.join(str(x) for x in ver_t)
                        else:
                            self._disk_tuple = self._disk_version = None
                    else:
                        self._disk_tuple = self._disk_version = None
            except (OSError, ValueError, TypeError):
                pass
        else:
            self._manifest_sig = None
            self._disk_tuple = self._disk_version = None
        if self._disk_tuple is not None and self._disk_tuple > self._current_tuple:
            return self._disk_tuple, self._disk_version, True
        return self._current_tuple, self.current_version, False

    def _today(self):
        return datetime.now(TZ).date().isoformat()

    def _load_locked(self):
        if not self.state_path.is_file():
            self._file_sig = None
            return
        try:
            st = self.state_path.stat()
            sig = (st.st_size, st.st_mtime_ns)
            if sig == self._file_sig:
                return
            data = json.loads(self.state_path.read_text(encoding='utf-8-sig'))
            self._file_sig = sig
            if not isinstance(data, dict):
                return
            self._last_check_date = data.get('lastCheckDate') if isinstance(data.get('lastCheckDate'), str) else None
            self._dismissed_date = data.get('dismissedDate') if isinstance(data.get('dismissedDate'), str) else None
            latest = data.get('latest')
            if (isinstance(latest, dict)
                    and parse_version(latest.get('version')) is not None
                    and _allowed_zip_url(latest.get('zipUrl'))):
                self._latest = {
                    'version': latest['version'],
                    'tag': str(latest.get('tag') or f"v{latest['version']}"),
                    'summary': str(latest.get('summary') or '包含功能优化与问题修复。')[:160],
                    'zipUrl': latest['zipUrl'],
                }
            else:
                self._latest = None
        except (OSError, ValueError, TypeError):
            pass

    def _save_locked(self):
        tmp_path = None
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                'lastCheckDate': self._last_check_date,
                'dismissedDate': self._dismissed_date,
                'latest': self._latest,
            }
            with NamedTemporaryFile('w', encoding='utf-8', dir=self.state_path.parent, suffix='.tmp', delete=False) as tf:
                tmp_path = Path(tf.name)
                tf.write(json.dumps(payload, ensure_ascii=False, indent=2))
            os.replace(tmp_path, self.state_path)
            tmp_path = None
            st = self.state_path.stat()
            self._file_sig = (st.st_size, st.st_mtime_ns)
        except OSError:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass

    def _status_locked(self):
        today = self._today()
        eff_t, eff_s, disk_ahead = self._effective_version_locked()
        base = {'current': self.current_version}
        if not self.online:
            return dict(base, state='disabled', prompt=False)
        if self._state == 'installed' and self._installed_version and self._prompt_installed:
            return dict(base, state='installed', version=self._installed_version, prompt=True)
        if self._updating:
            return dict(base, state='updating', version=(self._latest or {}).get('version'), prompt=True)
        if self._checking:
            return dict(base, state='checking', prompt=False)
        if self._error:
            kind = self._error_kind or 'apply'
            res = dict(base, state='error', error=self._error, errorKind=kind, prompt=True)
            if kind == 'apply' and self._latest and (parse_version(self._latest['version']) or (0, 0, 0)) > eff_t:
                res.update(version=self._latest['version'], summary=self._latest['summary'])
            return res
        if self._latest and (parse_version(self._latest['version']) or (0, 0, 0)) > eff_t:
            return dict(
                base,
                state='available',
                version=self._latest['version'],
                summary=self._latest['summary'],
                prompt=(self._dismissed_date != today),
            )
        if disk_ahead:
            return dict(base, state='installed', version=eff_s, prompt=False)
        if self._state == 'installed' and self._installed_version:
            return dict(base, state='installed', version=self._installed_version, prompt=False)
        if self._last_check_date == today and self._state == 'up_to_date':
            return dict(base, state='up_to_date', prompt=False)
        return dict(base, state='idle', prompt=False)

    def status(self):
        with self._lock:
            self._load_locked()
            return self._status_locked()

    def auto_check_if_due(self):
        if not self.online:
            return False
        with self._lock:
            self._load_locked()
            today = self._today()
            if self._checking or self._updating or self._state == 'installed':
                return False
            if self._last_check_date == today:
                return False
            self._last_check_date = today
            self._checking = True
            self._error = None
            self._error_kind = None
            self._save_locked()
            Thread(target=self._run_check, args=(False,), daemon=True).start()
            return True

    def _run_check(self, manual):
        release = None
        err = None
        try:
            release = fetch_latest_release()
        except Exception:
            err = '检查更新失败，请稍后重试。'
        with self._lock:
            self._checking = False
            self._last_check_date = self._today()
            if err:
                if manual:
                    self._error = err
                    self._error_kind = 'check'
            else:
                eff_t, eff_s, disk_ahead = self._effective_version_locked()
                if release and (parse_version(release['version']) or (0, 0, 0)) > eff_t:
                    self._latest = release
                    self._state = 'available'
                    self._prompt_installed = False
                    if manual:
                        self._dismissed_date = None
                else:
                    self._latest = None
                    if disk_ahead:
                        self._installed_version = eff_s
                        self._state = 'installed'
                        self._prompt_installed = False
                    else:
                        self._state = 'up_to_date'
                self._error = None
                self._error_kind = None
            self._save_locked()
            return self._status_locked()

    def _run_apply(self):
        with self._lock:
            latest = dict(self._latest) if self._latest else None
        if not latest:
            with self._lock:
                self._updating = False
                self._error = '暂无可安装的新版本。'
                self._error_kind = 'none'
                return self._status_locked()
        try:
            with TemporaryDirectory(prefix='token-lens-upd-') as tmp_dir:
                tmp_path = Path(tmp_dir)
                zip_path = tmp_path / f"{latest['tag']}.zip"
                extract_dir = tmp_path / 'src'
                extract_dir.mkdir(parents=True, exist_ok=True)
                download_release_zip(latest['zipUrl'], zip_path)
                repo_root = extract_and_verify(zip_path, extract_dir, latest['version'])
                run_installer(repo_root)
            with self._lock:
                self._updating = False
                self._installed_version = latest['version']
                self._latest = None
                self._error = None
                self._error_kind = None
                self._state = 'installed'
                self._prompt_installed = True
                self._save_locked()
                return self._status_locked()
        except Exception:
            with self._lock:
                self._updating = False
                self._error = '更新失败，原有版本未受影响。'
                self._error_kind = 'apply'
                return self._status_locked()

    def handle(self, action):
        if action not in ('check', 'dismiss', 'apply'):
            raise ValueError('Unknown update action')
        if not self.online:
            return {'state': 'disabled', 'current': self.current_version, 'prompt': False}
        if action == 'dismiss':
            with self._lock:
                self._load_locked()
                self._dismissed_date = self._today()
                self._error = None
                self._error_kind = None
                if self._state == 'installed':
                    self._prompt_installed = False
                    _, _, disk_ahead = self._effective_version_locked()
                    if not disk_ahead:
                        self._installed_version = None
                        self._state = 'idle'
                self._save_locked()
                return self._status_locked()
        if action == 'check':
            with self._lock:
                self._load_locked()
                if self._checking or self._updating:
                    return self._status_locked()
                self._checking = True
                self._error = None
                self._error_kind = None
                self._last_check_date = self._today()
                self._save_locked()
            return self._run_check(True)
        with self._lock:
            self._load_locked()
            if self._updating:
                return self._status_locked()
            eff_t, eff_s, disk_ahead = self._effective_version_locked()
            if not self._latest or (parse_version(self._latest['version']) or (0, 0, 0)) <= eff_t:
                if disk_ahead:
                    self._latest = None
                    self._installed_version = eff_s
                    self._state = 'installed'
                    self._prompt_installed = False
                    self._save_locked()
                else:
                    self._error = '当前已是最新版本。' if not self._latest else None
                    self._error_kind = 'none' if self._error else None
                return self._status_locked()
            self._updating = True
            self._error = None
            self._error_kind = None
            Thread(target=self._run_apply, daemon=True).start()
            return self._status_locked()
