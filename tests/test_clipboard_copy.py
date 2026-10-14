"""F-T003-001 回归：系统剪贴板写入必须经真实回读确认，失败不得报成功。

真实 Windows 剪贴板各写一次短哨兵（系统级串行，测试内先写后读；不记录测试前的剪贴板内容）。
"""
import ctypes as C
import tempfile
import time
import tkinter as tk
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from library import Library
import ui
from ui import Companion


def system_read(retries=15):
    """只读系统剪贴板；读不到返回 None。不使用 Tk 自身缓存。"""
    for _ in range(retries):
        if ui._user32.OpenClipboard(None):
            try:
                handle = ui._user32.GetClipboardData(ui.CLIP_CF_UNICODETEXT)
                if not handle:
                    return None
                ptr = ui._kernel32.GlobalLock(handle)
                if not ptr:
                    return None
                try:
                    return C.wstring_at(ptr)
                finally:
                    ui._kernel32.GlobalUnlock(handle)
            finally:
                ui._user32.CloseClipboard()
        time.sleep(0.1)
    return None


class ClipboardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.lib = Library(Path(self.temp.name) / 'library.sqlite3')
        self.book = self.lib.create_book('剪贴板用例')
        self.root = tk.Tk(); self.root.withdraw()
        self.app = Companion(self.root, self.lib, self.temp.name)
        self.errors = []
        self.patch = patch('ui.messagebox.showerror', side_effect=lambda *a, **k: self.errors.append(a))
        self.patch.start()

    def tearDown(self):
        self.patch.stop(); self.app._stop_watch(); self.root.destroy(); self.lib.close(); self.temp.cleanup()

    def test_copy_writes_system_clipboard_and_verifies(self):
        value = '【用例哨兵】中文·换行\n第二行' + uuid.uuid4().hex
        self.app.copy(value)
        self.assertEqual(system_read(), value, '系统剪贴板应逐字等于本次复制内容')
        self.assertTrue(self.app.status.get().startswith('已复制'))
        self.assertEqual(self.errors, [])

    def test_copy_reports_failure_when_clipboard_cannot_be_opened(self):
        self.app.copy('【前置成功】' + uuid.uuid4().hex)
        success_status = self.app.status.get()
        self.assertTrue(success_status.startswith('已复制'))
        target = '【占用目标】' + uuid.uuid4().hex
        with patch.object(ui._user32, 'OpenClipboard', return_value=False):
            self.app.copy(target)
        self.assertFalse(self.app.status.get().startswith('已复制'), '被占用时不得显示已复制')
        self.assertIn('没有写入', self.app.status.get())
        self.assertNotEqual(self.app.status.get(), success_status, '失败必须替换上一次成功状态')
        self.assertNotEqual(system_read(), target, '失败时目标文字不得出现在系统剪贴板')

    def test_copy_reports_failure_when_write_fails(self):
        for attr in ('EmptyClipboard', 'SetClipboardData'):
            with self.subTest(attr=attr):
                self.app.status.set('（上一次状态）')
                target = '【写入失败目标】' + uuid.uuid4().hex
                with patch.object(ui._user32, attr, return_value=False):
                    self.app.copy(target)
                self.assertFalse(self.app.status.get().startswith('已复制'))
                self.assertIn('没有写入', self.app.status.get())
                self.assertNotEqual(system_read(), target)

    def test_retry_after_failure_succeeds(self):
        with patch.object(ui._user32, 'OpenClipboard', return_value=False):
            self.app.copy('【失败一次】' + uuid.uuid4().hex)
        self.assertFalse(self.app.status.get().startswith('已复制'))
        retry = '【重试成功】' + uuid.uuid4().hex
        self.app.copy(retry)
        self.assertTrue(self.app.status.get().startswith('已复制'))
        self.assertEqual(system_read(), retry)

    def test_empty_text_is_refused(self):
        self.app.status.set('（上一次状态）')
        self.app.copy('\n   \n')
        self.assertIn('没有可复制的内容', self.app.status.get())
        self.assertFalse(self.app.status.get().startswith('已复制'))

    def test_copy_failures_leave_database_untouched(self):
        tables = lambda: {t: [tuple(x) for x in self.lib.db.execute('SELECT * FROM ' + t)]
                          for t in ('books', 'docs', 'versions', 'imports')}
        before = tables()
        with patch.object(ui._user32, 'OpenClipboard', return_value=False):
            self.app.copy('【不写入】' + uuid.uuid4().hex)
        self.assertEqual(tables(), before)


if __name__ == '__main__':
    unittest.main()
