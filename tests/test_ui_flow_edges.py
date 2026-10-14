"""Check packets retain their draft; failed exports cannot report success."""
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

import ui
from library import Library
from ui import Companion


class UIFlowEdgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.lib = Library(Path(self.temp.name) / 'library.sqlite3')
        book = self.lib.create_book('流程检查')
        self.lib.save(dict(id='chapter', book_id=book['id'], kind='chapter',
                           title='第1章', number=1, part='第一部分',
                           content='原正文不能改', revision=-1))
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = Companion(self.root, self.lib, self.temp.name)
        self.errors = []
        self.error_patch = patch('ui.messagebox.showerror', side_effect=lambda *a, **k: self.errors.append(a))
        self.error_patch.start()

    def tearDown(self):
        self.error_patch.stop()
        self.app._stop_watch()
        self.root.destroy()
        self.lib.close()
        self.temp.cleanup()

    def test_check_packet_can_copy_export_and_save_return(self):
        self.assertTrue(self.app.prepare())
        self.app.set_text(self.app.response, '固定待检查草稿')
        self.assertTrue(self.app.save_response())
        draft_id = self.app.draft_id
        self.app.check_draft()
        self.assertEqual(self.app.packet['draft_id'], draft_id)
        self.assertIsNone(self.app._packet_stale_reason())
        copied = []
        self.app.copy_packet()
        # F-T003-001：复制走真实系统剪贴板，必须以系统回读为准，不看 Tk 缓存。
        self.assertIn('固定待检查草稿', ui.system_read_clipboard())
        exported = Path(self.temp.name) / 'check.txt'
        with patch('ui.filedialog.asksaveasfilename', return_value=str(exported)):
            self.app.export_packet()
        self.assertIn('固定待检查草稿', exported.read_text(encoding='utf-8-sig'))
        self.app.set_text(self.app.response, '固定检查返回')
        self.assertTrue(self.app.save_response())
        self.assertEqual(self.errors, [])
        self.assertEqual(self.lib.doc('chapter')['content'], '原正文不能改')

    def test_changed_check_draft_is_refused(self):
        self.app.prepare()
        self.app.set_text(self.app.response, '固定草稿')
        self.app.save_response()
        self.app.check_draft()
        draft = self.lib.doc(self.app.draft_id)
        self.lib.save({**draft, 'content': '其他进程改变草稿'})
        self.assertFalse(self.app.save_response())
        self.assertTrue(any('已改动' in str(e) for e in self.errors))

    def test_failed_export_reports_error_instead_of_success(self):
        with patch('ui.filedialog.asksaveasfilename', return_value=str(Path(self.temp.name) / 'missing' / 'draft.txt')):
            self.app.export_text('不能丢的草稿', 'draft.txt')
        self.assertTrue(self.errors)
        self.assertNotIn('已导出', self.app.status.get())

    def test_open_data_dir_targets_active_library_not_source_data(self):
        """F-next-001：自定义 --data-dir 时按钮必须打开当前库父目录，而不是源码目录/data。"""
        opened = []
        with patch('ui.os.startfile', side_effect=lambda p: opened.append(str(p))):
            self.app.open_data_dir()
        self.assertEqual(opened, [str(self.lib.path.resolve().parent)])
        self.assertEqual(opened, [str(Path(self.temp.name).resolve())])
        self.assertEqual(self.errors, [])

    def test_open_data_dir_follows_custom_library_location(self):
        custom = Path(self.temp.name) / 'my-data'
        custom.mkdir(exist_ok=True)
        lib = Library(custom / 'library.sqlite3')
        root = tk.Tk(); root.withdraw()
        app = Companion(root, lib, self.temp.name)
        opened = []
        try:
            with patch('ui.os.startfile', side_effect=lambda p: opened.append(str(p))):
                app.open_data_dir()
            self.assertEqual(opened, [str(custom.resolve())])
            self.assertEqual(opened, [str(lib.path.resolve().parent)])
            self.assertNotEqual(opened[0], str(Path(self.temp.name).resolve()))
        finally:
            app._stop_watch(); root.destroy(); lib.close()
