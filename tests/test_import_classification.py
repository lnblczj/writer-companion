"""Artificial exports and isolated Tk/database tests; no client manuscripts."""
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

from imports import read_exports, folder_exports
from library import Library, LibraryError
from ui import Companion

TEXT = '第一卷 起点\n第1章 出发\n甲正文。\n第二卷 归途\n第2章 回来\n乙正文。'


class ClassificationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.path = self.folder / '人物的命运.txt'
        self.path.write_text(TEXT, encoding='utf-8')

    def test_ambiguous_book_title_requires_choice(self):
        with self.assertRaisesRegex(LibraryError, '明确选择'):
            read_exports([self.path])
        with self.assertRaises(LibraryError):
            folder_exports(self.folder)

    def test_explicit_chapters_keep_numbers_volumes_and_bodies(self):
        docs = read_exports([self.path], kind='chapter')
        self.assertEqual([d['number'] for d in docs], [1, 2])
        self.assertEqual([d['part'] for d in docs], ['第一卷 起点', '第二卷 归途'])
        self.assertEqual([d['content'] for d in docs], ['甲正文。', '乙正文。'])

    def test_explicit_reference_keeps_chapter_like_headings(self):
        docs = read_exports([self.path], kind='reference')
        self.assertEqual(len(docs), 1)
        self.assertEqual(docs[0]['kind'], 'reference')
        self.assertEqual(docs[0]['type'], 'characters')
        self.assertEqual(docs[0]['content'], TEXT)
        self.assertFalse(docs[0]['confirmed'])

    def test_default_normal_chapters_and_references_remain_supported(self):
        self.path.unlink()
        chapter = self.folder / '全书.txt'
        chapter.write_text(TEXT, encoding='utf-8')
        ref = self.folder / '人物已知信息.md'
        ref.write_text('角色尚不知秘密', encoding='utf-8')
        docs = read_exports([chapter, ref])
        self.assertEqual(sum(d['kind'] == 'chapter' for d in docs), 2)
        self.assertEqual(next(d['type'] for d in docs if d['kind'] == 'reference'), 'knowledge')

    def test_numbered_filename_conflict_is_not_silently_reference(self):
        path = self.folder / '第12章 人物登场.txt'
        path.write_text('没有重复题头的正文', encoding='utf-8')
        with self.assertRaises(LibraryError):
            read_exports([path])
        self.assertEqual(read_exports([path], kind='chapter')[0]['number'], 12)

    def test_explicit_chapter_does_not_guess_missing_number(self):
        self.path.write_text('初遇\n正文', encoding='utf-8')
        with self.assertRaises(LibraryError):
            read_exports([self.path], kind='chapter')

    def test_explicit_other_reference_keeps_content(self):
        path = self.folder / '灵感.md'
        path.write_text('尚待整理', encoding='utf-8')
        doc = read_exports([path], kind='reference')[0]
        self.assertEqual((doc['type'], doc['content']), ('other', '尚待整理'))

    def test_invalid_kind_rejected(self):
        with self.assertRaises(LibraryError):
            read_exports([self.path], kind='unknown')


class ClassificationUITests(unittest.TestCase):
    def setUp(self):
        ClassificationTests.setUp(self)
        self.lib = Library(self.folder / 'test.sqlite3')
        self.a = self.lib.create_book('甲书')['id']
        self.b = self.lib.create_book('乙书')['id']
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = Companion(self.root, self.lib, self.folder)
        self.root.update()
        self.errors = []
        self.dialogs = []
        self.error_patch = patch('ui.messagebox.showerror', side_effect=lambda *a, **k: self.errors.append(a))
        self.preview_patch = patch.object(self.app, 'preview_dialog', side_effect=lambda *a: self.dialogs.append(a))
        self.error_patch.start()
        self.preview_patch.start()
        self.addCleanup(self.cleanup_ui)

    def cleanup_ui(self):
        self.preview_patch.stop()
        self.error_patch.stop()
        self.app._stop_watch()
        self.root.destroy()
        self.lib.close()

    def test_ui_ambiguity_rejected_before_preview_then_explicit_import(self):
        with patch('ui.filedialog.askopenfilenames', return_value=(str(self.path),)):
            self.app.import_text()
            self.assertTrue(self.errors)
            self.assertFalse(self.dialogs)
            self.assertFalse(self.lib.docs(self.a))
            self.app.import_kind.set('正文')
            self.app.import_text()
        self.assertFalse(self.lib.docs(self.a))  # preview only
        self.dialogs[-1][-1]()
        self.assertEqual([d['number'] for d in self.lib.docs(self.a, 'chapter')], [1, 2])
        self.assertFalse(self.lib.docs(self.a, 'reference'))

    def test_folder_mode_cancel_commit_switch_and_restart(self):
        self.app.import_kind.set('正文')
        with patch('ui.filedialog.askdirectory', return_value=str(self.folder)):
            self.app.bind_folder()
        self.assertNotIn('watch_folder', self.lib.book(self.a)['settings'])
        self.assertFalse(self.lib.docs(self.a))
        self.dialogs[-1][-1]()
        self.assertEqual(self.lib.book(self.a)['settings']['watch_import_kind'], 'chapter')
        self.app.load_book(self.b)
        self.assertEqual(self.app.import_kind.get(), '自动识别')
        self.assertNotIn('watch_folder', self.lib.book(self.b)['settings'])
        self.app.load_book(self.a)
        self.assertEqual(self.app.import_kind.get(), '正文')
        self.app.import_kind.set('资料')  # one-off choice must not change bound mode
        self.app.sync_folder()
        self.dialogs[-1][-1]()
        self.assertEqual(len(self.lib.docs(self.a, 'chapter')), 2)
        self.assertFalse(self.lib.docs(self.a, 'reference'))
        self.assertTrue(all(not self.lib.versions(d['id']) for d in self.lib.docs(self.a)))
        other = Library(self.lib.path)
        try:
            self.assertEqual(other.book(self.a)['settings']['watch_import_kind'], 'chapter')
        finally:
            other.close()

    def test_legacy_folder_defaults_to_auto(self):
        self.path.rename(self.folder / '全书.txt')
        self.lib.settings(self.a, {'watch_folder': str(self.folder)})
        self.app.load_book(self.a)
        self.app.sync_folder()
        self.dialogs[-1][-1]()
        self.assertEqual(len(self.lib.docs(self.a, 'chapter')), 2)
        self.assertEqual(self.lib.book(self.a)['settings']['watch_import_kind'], 'auto')


if __name__ == '__main__':
    unittest.main()
