"""Read saved client snapshots through an isolated read-only SQLCipher helper."""
from __future__ import annotations
import hashlib
from contextlib import contextmanager
import html
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

from library import LibraryError, digest, uid
from imports import CHAPTER, number

MAX_OUTPUT_BYTES = 64 * 1024 * 1024
MAX_SNAPSHOT_BYTES = 512 * 1024 * 1024
INSTALL_ROOT = Path(os.environ.get('ProgramFiles', r'C:\Program Files')) / 'YuewenEdit'
DRIVER_PATH = INSTALL_ROOT / 'program/resources/app/authorwrite_5.24.0.asar.unpacked/node_modules/@journeyapps/sqlcipher/lib/binding/napi-v6-win32-x64/node_sqlite3.node'


def _md5(text):
    return hashlib.md5(text.encode('utf-8')).hexdigest()


def find_account(user_id):
    user_id = str(user_id).strip()
    if not user_id.isascii() or not user_id.isdecimal():
        raise LibraryError('请输入客户端账号 ywGuid 数字编号，不是手机号或密码。')
    roots = [INSTALL_ROOT / 'profiles']
    if os.environ.get('APPDATA'):
        roots.append(Path(os.environ['APPDATA']) / 'authorwrite')
    found = [root / _md5(user_id) / 'chapter.db' for root in roots]
    found = [file for file in found if file.is_file() and not file.is_symlink()]
    if len(found) > 1:
        raise LibraryError('安装目录和用户目录都有此账号资料库，请先核对客户端当前使用位置，不能自动猜测。')
    if not found:
        raise LibraryError('未找到此 ywGuid 的本地资料库，请先在客户端登录并保存作品。')
    return dict(user_id=user_id, db_path=str(found[0].resolve()), label=f'账号 {user_id}')


def discover_accounts():
    """Match account database names only; do not open chapter databases here."""
    appdata = Path(os.environ.get('APPDATA', ''))
    if not str(appdata) or not os.environ.get('APPDATA'):
        return []
    profile_roots = [INSTALL_ROOT / 'profiles', appdata / 'authorwrite']
    indexed_roots = [appdata / 'authorwrite/IndexedDB', INSTALL_ROOT / 'profiles/IndexedDB']
    user_ids = set()
    # IndexedDB metadata shares LevelDB files. Extract only the declared author-N
    # database-name pattern; never return or log surrounding values/credentials.
    budget = 32 * 1024 * 1024
    for root in indexed_roots:
        if not root.is_dir():
            continue
        for file in sorted(root.glob('*/*.ldb')) + sorted(root.glob('*/*.log')):
            if file.is_symlink() or not file.is_file():
                continue
            size = file.stat().st_size
            if size > budget:
                continue
            budget -= size
            data = file.read_bytes()
            user_ids.update(m.decode('ascii') for m in re.findall(rb'author-([0-9]{1,24})(?![0-9])', data))
            # IndexedDB names may use UTF-16LE within the LevelDB metadata.
            user_ids.update(m.replace(b'\x00', b'').decode('ascii') for m in re.findall(rb'a\x00u\x00t\x00h\x00o\x00r\x00-\x00((?:[0-9]\x00){1,24})', data))
    result = []
    for user_id in sorted(user_ids):
        for root in profile_roots:
            file = root / _md5(user_id) / 'chapter.db'
            if file.is_file() and not file.is_symlink():
                result.append(dict(user_id=user_id, db_path=str(file.resolve()), label=f'账号 {user_id} · {root}'))
    return result


def _file_digest(path):
    size = 0
    value = hashlib.sha256()
    with path.open('rb') as stream:
        while True:
            data = stream.read(1024 * 1024)
            if not data:
                return value.hexdigest()
            size += len(data)
            if size > MAX_SNAPSHOT_BYTES:
                raise LibraryError('客户端资料库在校验中超过快照容量上限。')
            value.update(data)


@contextmanager
def _snapshot(path):
    """Copy a stable db+WAL pair; SQLite must never open original shared memory.

    OPEN_READONLY still changes SQLite WAL reader marks in -shm. Snapshotting
    avoids those writes without immutable=1 (which would miss WAL commits).
    """
    for attempt in range(3):
        with tempfile.TemporaryDirectory(prefix='writer-client-read-') as folder:
            target = Path(folder) / path.parent.name / path.name
            target.parent.mkdir()
            originals = [path]
            wal = Path(str(path) + '-wal')
            if wal.exists():
                originals.append(wal)
            stable = False
            try:
                before = [(source.stat().st_size, source.stat().st_mtime_ns) for source in originals]
                if sum(size for size, _ in before) > MAX_SNAPSHOT_BYTES:
                    raise LibraryError('客户端资料库及日志超过 512 MiB 快照上限。')
                hashes = []
                for source in originals:
                    destination = target if source == path else Path(str(target) + '-wal')
                    digestor = hashlib.sha256()
                    written = 0
                    with source.open('rb') as src, destination.open('wb') as dst:
                        while True:
                            chunk = src.read(1024 * 1024)
                            if not chunk:
                                break
                            written += len(chunk)
                            if written > MAX_SNAPSHOT_BYTES:
                                raise LibraryError('客户端资料库在读取中超过快照容量上限。')
                            digestor.update(chunk)
                            dst.write(chunk)
                    hashes.append(digestor.hexdigest())
                after = [(source.stat().st_size, source.stat().st_mtime_ns) for source in originals]
                stable = before == after and wal.exists() == (len(originals) == 2)
                if stable:
                    stable = hashes == [_file_digest(source) for source in originals]
                # A late append/checkpoint after the hash must also invalidate.
                stable = stable and after == [(source.stat().st_size, source.stat().st_mtime_ns) for source in originals] and wal.exists() == (len(originals) == 2)
            except (FileNotFoundError, PermissionError):
                stable = False
            if stable:
                yield target
                return
        if attempt < 2:
            time.sleep(0.05)
    raise LibraryError('客户端正在保存或资料库被占用，请稍后重试；本次未读取不完整快照。')


def _request(action, db_path, user_id, book_id=None, *, _backend=None):
    backend = dict(_backend or {})
    user_id = str(user_id)
    path = Path(db_path).resolve()
    if not user_id.isascii() or not user_id.isdecimal() or path.parent.name != _md5(user_id) or path.name.lower() != 'chapter.db':
        raise LibraryError('资料库目录与客户端账号编号不匹配。')
    if not path.is_file():
        raise LibraryError('未找到客户端资料库，请先登录客户端并保存作品。')
    node = backend.get('node_path') or shutil.which('node') or str(Path(os.environ.get('ProgramFiles', r'C:\Program Files')) / 'nodejs/node.exe')
    driver = Path(backend.get('driver_path') or DRIVER_PATH)
    if not Path(node).is_file() or not driver.is_file():
        raise LibraryError('缺少 Node.js 或作家助手 5.24.0 SQLCipher 读取驱动。')
    payload = dict(action=action, user_id=user_id, book_id=book_id,
                   driver_path=str(driver.resolve()))
    try:
        with _snapshot(path) as snapshot:
            payload['db_path'] = str(snapshot)
            completed = subprocess.run([str(node), str(Path(__file__).with_name('client_readonly.cjs'))],
                input=json.dumps(payload, ensure_ascii=False).encode('utf-8'), stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, timeout=60, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise LibraryError('客户端只读连接器无法运行或读取超时。') from exc
    if len(completed.stdout) > MAX_OUTPUT_BYTES:
        raise LibraryError('读取结果超过 64 MiB 上限。')
    try:
        response = json.loads(completed.stdout)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise LibraryError('客户端只读连接器没有返回有效结果。') from exc
    if completed.returncode or not isinstance(response, dict) or not response.get('ok'):
        raise LibraryError(response.get('error', '客户端资料库读取失败。') if isinstance(response, dict) else '客户端资料库读取失败。')
    return response['result']


def list_books(db_path, user_id, *, _backend=None):
    books = _request('list_books', db_path, user_id, _backend=_backend)
    return [{**book, 'title': html.unescape(book.get('title') or '未命名作品')} for book in books]


class _Text(HTMLParser):
    INLINE = {'span','b','strong','em','i','u','s','strike','font','mark','a','sub','sup'}
    BLOCK = {'p','div','blockquote'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag == 'br':
            self.parts.append('\n')
        elif tag in self.BLOCK:
            if self.parts and not self.parts[-1].endswith('\n'):
                self.parts.append('\n')
        elif tag not in self.INLINE:
            raise LibraryError('客户端章节包含不支持的富文本结构：' + tag)

    def handle_endtag(self, tag):
        if tag in self.BLOCK:
            self.parts.append('\n')
        elif tag not in self.INLINE and tag != 'br':
            raise LibraryError('客户端章节包含不支持的富文本结构：' + tag)

    def handle_data(self, data):
        self.parts.append(data)

    def handle_comment(self, data):
        raise LibraryError('客户端章节包含未支持的内容标记。')

    def unknown_decl(self, data):
        raise LibraryError('客户端章节包含未支持的内容声明。')

    def handle_decl(self, decl):
        raise LibraryError('客户端章节包含未支持的内容声明。')


def _plain_text(raw):
    decoded = html.unescape(raw)
    if not re.search(r'<\s*/?\s*[A-Za-z!]', decoded):
        return decoded
    parser = _Text()
    parser.feed(decoded)
    parser.close()
    text = ''.join(parser.parts)
    return text[:-1] if text.endswith('\n') and re.search(r'</(?:p|div|blockquote)>\s*$', decoded, re.I) else text


def read_book(db_path, user_id, book_id, *, _backend=None):
    result = _request('read_book', db_path, user_id, book_id, _backend=_backend)
    if result['missing']:
        raise LibraryError(f"有 {len(result['missing'])} 章正文尚未保存到本地，请在客户端打开/下载后重试；本次未导入。")
    candidates = []
    for row in result['chapters']:
        if row.get('hasImg') or row.get('multimodal'):
            raise LibraryError('作品含图片或多模态章节，当前不能无损转换为纯文本。')
        raw = row['content']
        if not isinstance(raw, str):
            raise LibraryError('客户端章节正文格式不受支持。')
        title = html.unescape(row.get('chaptertitle') or '').strip()
        if not title:
            raise LibraryError('客户端有空章节标题，请先核对。')
        match = CHAPTER.fullmatch(title)
        n = number(match['num']) if match else None
        if n is not None and not 1 <= n <= 99999:
            raise LibraryError('客户端章节号超出 1—99999 范围。')
        part = html.unescape(row.get('part') or '')
        source = 'client://' + _md5(str(user_id)) + '/' + str(book_id) + '/' + str(row['CCID'])
        candidate = dict(id=uid('source'),kind='chapter',title=title,content=_plain_text(raw),part=part,
            source=source,number=n,status='imported',client_chapter_id=row['CCID'],client_book_id=book_id,
            client_raw_content=raw,client_status=row.get('status'))
        if n is None:
            candidate['_number_key'] = digest(source)
        candidates.append(candidate)
    return dict(id=result['id'],title=html.unescape(result['title'] or '未命名作品'),chapters=candidates,missing=[])
