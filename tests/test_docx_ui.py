"""Real Tk handlers with isolated libraries; file/number dialogs are injected."""
import copy
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

from library import Library, LibraryError
from ui import Companion


class DocxUiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.db_path = self.home / 'isolated.sqlite3'
        self.lib = Library(self.db_path)
        self.a = self.lib.create_book('测试甲书')['id']
        self.b = self.lib.create_book('测试乙书')['id']
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = Companion(self.root, self.lib, self.home)
        self.app.load_book(self.a)
        self.previews = []
        self.errors = []
        self.preview_patch = patch.object(self.app, 'preview_dialog', side_effect=lambda *args: self.previews.append(args))
        self.error_patch = patch('ui.messagebox.showerror', side_effect=lambda *args, **kw: self.errors.append(args))
        self.preview_patch.start()
        self.error_patch.start()

    def tearDown(self):
        self.preview_patch.stop()
        self.error_patch.stop()
        self.app._stop_watch()
        self.root.destroy()
        self.lib.close()
        self.tmp.cleanup()

    def candidate(self, key='source-key', title='雨夜', number=None, content='第一行\n第二行'):
        return dict(kind='chapter', title=title, part='远行卷', number=number,
                    content=content, source=str(self.home / '导出.docx'), _number_key=key)

    def snapshot(self):
        return '\n'.join(self.lib.db.iterdump())

    def confirm(self):
        self.previews[-1][3]()

    def test_cancel_second_number_leaves_entire_library_unchanged(self):
        before = self.snapshot()
        with patch('ui.simpledialog.askinteger', side_effect=[7, None]) as ask:
            self.app.preview_sync([self.candidate(), self.candidate('key2', '黎明')])
        self.assertEqual(ask.call_args.kwargs['initialvalue'], 8)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.previews, [])

    def test_preview_cancel_does_not_save_numbers_or_content(self):
        before = self.snapshot()
        candidate = self.candidate()
        original = copy.deepcopy(candidate)
        with patch('ui.simpledialog.askinteger', return_value=7):
            self.app.preview_sync([candidate])
        self.assertEqual(candidate, original)
        self.assertEqual(self.snapshot(), before)
        self.assertIn('正文 · 第7章 · 远行卷 · 雨夜', self.previews[-1][1])
        self.assertIn('第一行\n第二行', self.previews[-1][1])

    def test_confirm_and_restart_reuse_mapping_with_identical_sync(self):
        with patch('ui.simpledialog.askinteger', return_value=7):
            self.app.preview_sync([self.candidate()])
        self.confirm()
        doc = self.lib.docs(self.a, 'chapter')[0]
        self.assertEqual(doc['number'], 7)
        self.assertNotIn('_number_key', doc)
        self.assertEqual(self.lib.book(self.a)['settings']['chapter_number_map'], {'source-key': 7})
        self.lib.close()
        self.lib = Library(self.db_path)
        self.app.lib = self.lib
        self.app.load_book(self.a)
        with patch('ui.simpledialog.askinteger', side_effect=AssertionError('must reuse mapping')):
            self.app.preview_sync([self.candidate()])
        self.confirm()
        self.assertEqual(len(self.lib.docs(self.a, 'chapter')), 1)
        self.assertEqual(self.lib.versions(doc['id']), [])

    def test_map_is_per_book_and_explicit_number_wins(self):
        self.lib.settings(self.a, {'chapter_number_map': {'source-key': 3}})
        self.app.load_book(self.b)
        with patch('ui.simpledialog.askinteger', return_value=9) as ask:
            self.app.preview_sync([self.candidate()])
        self.assertEqual(ask.call_count, 1)
        self.confirm()
        self.app.load_book(self.a)
        with patch('ui.simpledialog.askinteger', side_effect=AssertionError('explicit number must win')):
            self.app.preview_sync([self.candidate(number=11)])
        self.confirm()
        self.assertEqual(self.lib.docs(self.a, 'chapter')[0]['number'], 11)
        self.assertEqual(self.lib.docs(self.b, 'chapter')[0]['number'], 9)
        self.assertEqual(self.lib.book(self.a)['settings']['chapter_number_map']['source-key'], 3)

    def test_invalid_saved_numbers_require_fresh_confirmation(self):
        for invalid in [True, 0, 100000, '4', None]:
            with self.subTest(invalid=invalid):
                self.lib.settings(self.a, {'chapter_number_map': {'source-key': invalid}})
                with patch('ui.simpledialog.askinteger', return_value=None) as ask:
                    self.app.preview_sync([self.candidate()])
                self.assertEqual(ask.call_count, 1)
                self.assertEqual(self.lib.docs(self.a, 'chapter'), [])

    def test_duplicate_numbers_reject_without_saving_map(self):
        before = self.snapshot()
        with patch('ui.simpledialog.askinteger', side_effect=[2, 2]):
            with self.assertRaises(LibraryError):
                self.app.preview_sync([self.candidate(), self.candidate('other', '另一章')])
        self.assertEqual(self.snapshot(), before)

    def test_stale_plan_failure_does_not_save_mapping(self):
        old = self.lib.save(dict(kind='chapter', book_id=self.a, id='old', title='旧章',
                                 number=2, part='远行卷', content='旧文', revision=-1))
        with patch('ui.simpledialog.askinteger', return_value=2):
            self.app.preview_sync([self.candidate()])
        self.lib.save({**old, 'content': '之后改文'})
        before = self.snapshot()
        with self.assertRaises(LibraryError):
            self.confirm()
        self.assertEqual(self.snapshot(), before)

    def test_import_file_handler_allows_unmapped_and_docx_filter(self):
        with patch('ui.filedialog.askopenfilenames', return_value=('sample.docx',)) as dialog, \
             patch('ui.read_exports', return_value=[self.candidate()]) as read, \
             patch('ui.simpledialog.askinteger', return_value=8):
            self.app.import_text()
        self.assertIn('*.docx', dialog.call_args.kwargs['filetypes'][0][1])
        self.assertEqual(read.call_args.kwargs, {'kind': 'auto', 'allow_unmapped': True})
        self.confirm()
        self.assertEqual(self.lib.docs(self.a, 'chapter')[0]['number'], 8)
        self.assertEqual(self.errors, [])

    def test_bind_and_sync_handlers_preserve_confirmed_mode_and_mapping(self):
        folder = self.home / 'exports'
        folder.mkdir()
        (folder / '稿.docx').write_bytes(b'artificial-signature-only')
        self.app.import_kind.set('正文')
        before = self.snapshot()
        with patch('ui.filedialog.askdirectory', return_value=str(folder)), \
             patch('ui.folder_exports', return_value=[self.candidate()]) as read, \
             patch('ui.simpledialog.askinteger', return_value=5):
            self.app.bind_folder()
        self.assertEqual(read.call_args.kwargs, {'kind': 'chapter', 'allow_unmapped': True})
        self.assertEqual(self.snapshot(), before)
        self.confirm()
        settings = self.lib.book(self.a)['settings']
        self.assertEqual(settings['watch_folder'], str(folder))
        self.assertEqual(settings['chapter_number_map'], {'source-key': 5})
        self.app.import_kind.set('资料')
        with patch('ui.folder_exports', return_value=[self.candidate()]) as read, \
             patch('ui.simpledialog.askinteger', side_effect=AssertionError('saved number expected')):
            self.app.sync_folder()
        self.assertEqual(read.call_args.kwargs, {'kind': 'chapter', 'allow_unmapped': True})
        self.confirm()
        self.assertEqual(len(self.lib.docs(self.a, 'chapter')), 1)
        self.assertEqual(self.errors, [])

    def test_docx_change_alters_folder_signature(self):
        f = self.home / '稿.DOCX'
        before = self.app.folder_signature(self.home)
        f.write_bytes(b'one')
        added = self.app.folder_signature(self.home)
        f.write_bytes(b'longer')
        changed = self.app.folder_signature(self.home)
        self.assertNotEqual(before, added)
        self.assertNotEqual(added, changed)

    def test_source_key_change_requires_new_confirmation(self):
        self.lib.settings(self.a, {'chapter_number_map': {'source-key': 3}})
        with patch('ui.simpledialog.askinteger', return_value=None) as ask:
            self.app.preview_sync([self.candidate('changed-title-or-position')])
        self.assertEqual(ask.call_count, 1)

    def test_update_preview_has_old_new_diff_and_preserves_full_body(self):
        self.lib.save(dict(kind='chapter', book_id=self.a, id='old', title='旧章',
                           number=2, part='远行卷', content='旧句\n', revision=-1))
        new = '新句\n' + '长内容' * 45000
        self.app.preview_sync([self.candidate(number=2, content=new)])
        preview = self.previews[-1][1]
        self.assertIn('-旧句', preview)
        self.assertIn('+新句', preview)
        self.assertIn('正文展示已截取', preview)
        self.confirm()
        self.assertEqual(self.lib.docs(self.a, 'chapter')[0]['content'], new)

    def test_book_change_before_commit_rejects_without_writes(self):
        with patch('ui.simpledialog.askinteger', return_value=7):
            self.app.preview_sync([self.candidate()])
        self.app.load_book(self.b)
        before = self.snapshot()
        with self.assertRaises(LibraryError):
            self.confirm()
        self.assertEqual(self.snapshot(), before)


if __name__ == '__main__':
    unittest.main()
