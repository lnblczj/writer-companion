"""Local chapter lifecycle through real Tk handlers and isolated SQLite."""
import tempfile
import subprocess
import sys
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

from library import Library
from imports import backup_batches
from ui import Companion


class LocalChapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.path = self.home / 'isolated.sqlite3'
        self.lib = Library(self.path)
        self.a = self.lib.create_book('甲')['id']
        self.b = self.lib.create_book('乙')['id']
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = Companion(self.root, self.lib, self.home)
        self.app.load_book(self.a)
        self.errors = []
        self.error_patch = patch('ui.messagebox.showerror', side_effect=lambda *a, **k: self.errors.append(a))
        self.error_patch.start()

    def tearDown(self):
        self.error_patch.stop()
        if self.root.winfo_exists():
            self.app._stop_watch()
            self.root.destroy()
        self.lib.close()
        self.tmp.cleanup()

    def new(self, n=1, title='第1章 起始', part='第一卷'):
        with patch('ui.simpledialog.askinteger', return_value=n), patch('ui.simpledialog.askstring', side_effect=[title, part]):
            return self.app.new_chapter()

    def edit(self, text='本地正文'):
        self.app.set_text(self.app.body, text)

    def test_first_chapter_edit_save_restart_and_packet(self):
        self.assertTrue(self.new())
        doc_id = self.app.target_id
        self.edit('作者的第一章\n第二行。')
        self.assertTrue(self.app.save_chapter())
        self.assertEqual(self.lib.doc(doc_id)['source'], '作者本地章节')
        self.assertEqual(self.lib.versions(doc_id)[0]['doc']['content'], '')
        self.lib.close()
        self.lib = Library(self.path)
        self.app.lib = self.lib
        self.app.load_book(self.a)
        self.assertEqual(self.app.text(self.app.body), '作者的第一章\n第二行。')
        self.assertTrue(self.app.prepare())
        self.assertIn('作者的第一章\n第二行。', self.app.packet['text'])

    def test_cancel_each_new_dialog_creates_nothing(self):
        cases = [(None, []), (1, [None]), (1, ['标题', None])]
        for n, strings in cases:
            with patch('ui.simpledialog.askinteger', return_value=n), patch('ui.simpledialog.askstring', side_effect=strings):
                self.app.new_chapter()
            self.assertEqual(self.lib.docs(self.a, 'chapter'), [])

    def test_next_number_current_volume_suggested_but_confirmed(self):
        self.assertTrue(self.new(7, '七', '第二卷'))
        with patch('ui.simpledialog.askinteger', return_value=None) as ask:
            self.app.new_chapter()
        self.assertEqual(ask.call_args.kwargs['initialvalue'], 8)
        with patch('ui.simpledialog.askinteger', return_value=8), patch('ui.simpledialog.askstring', side_effect=['八', None]) as ask:
            self.app.new_chapter()
        self.assertEqual(ask.call_args.kwargs['initialvalue'], '第二卷')
        self.assertEqual(len(self.lib.docs(self.a, 'chapter')), 1)

    def test_duplicate_chapter_refused_without_overwrite(self):
        self.new()
        self.edit('正文')
        self.app.save_chapter()
        self.assertFalse(self.new())
        self.assertEqual(len(self.lib.docs(self.a, 'chapter')), 1)
        self.assertEqual(self.lib.docs(self.a, 'chapter')[0]['content'], '正文')
        self.assertTrue(self.errors)

    def test_cancel_chapter_switch_keeps_editor_and_selection(self):
        self.new()
        first = self.app.target_id
        self.new(2, '二')
        second = self.app.target_id
        self.edit('未保存的二')
        self.app.chapters.selection_set(first)
        with patch('ui.messagebox.askyesnocancel', return_value=None):
            self.app.on_chapter()
        self.assertEqual(self.app.target_id, second)
        self.assertEqual(self.app.chapters.selection(), (second,))
        self.assertEqual(self.app.text(self.app.body), '未保存的二')

    def test_save_switch_and_discard_switch(self):
        self.new()
        first = self.app.target_id
        self.new(2, '二')
        second = self.app.target_id
        self.edit('第二章保存')
        with patch('ui.messagebox.askyesnocancel', return_value=True):
            self.app.show_chapter(first)
        self.assertEqual(self.lib.doc(second)['content'], '第二章保存')
        self.edit('第一章放弃')
        with patch('ui.messagebox.askyesnocancel', return_value=False):
            self.app.show_chapter(second)
        self.assertEqual(self.lib.doc(first)['content'], '')
        self.assertEqual(self.app.text(self.app.body), '第二章保存')

    def test_cancel_book_sync_prepare_and_close_keep_unsaved_body(self):
        self.new()
        self.edit('不能丢的正文')
        with patch('ui.messagebox.askyesnocancel', return_value=None), patch.object(self.app, 'preview_dialog') as preview:
            self.app.book_pick.current(1)
            self.app.on_book()
            self.assertEqual(self.app.book_id, self.a)
            self.app.preview_sync([])
            preview.assert_not_called()
            self.assertFalse(self.app.prepare())
            self.app.close()
        self.assertEqual(self.app.text(self.app.body), '不能丢的正文')
        self.assertTrue(self.root.winfo_exists())
        self.assertIsNone(self.app.packet)

    def test_prepare_saves_explicitly_and_uses_new_body(self):
        self.new()
        self.edit('新事实')
        with patch('ui.messagebox.askyesnocancel', return_value=True):
            self.assertTrue(self.app.prepare())
        self.assertIn('新事实', self.app.packet['text'])
        self.assertFalse(self.app.chapter_changed())

    def test_stale_save_retains_unsaved_editor_and_other_version(self):
        self.new()
        doc_id = self.app.target_id
        self.edit('我的未存修改')
        self.lib.save({**self.lib.doc(doc_id), 'content': '另一处保存'})
        self.assertFalse(self.app.save_chapter())
        self.assertEqual(self.app.text(self.app.body), '我的未存修改')
        self.assertEqual(self.lib.doc(doc_id)['content'], '另一处保存')

    def test_metadata_save_preserves_source_and_history(self):
        self.new()
        doc_id = self.app.target_id
        d = self.lib.save({**self.lib.doc(doc_id), 'source': 'D:/export/book.docx'})
        self.app.display_chapter(d)
        self.app.chapter_number.set('11')
        self.app.chapter_title.set('新标题')
        self.app.chapter_part.set('第三卷')
        self.edit('修改正文')
        with patch('ui.messagebox.askokcancel', return_value=True):
            self.assertTrue(self.app.save_chapter())
        new = self.lib.doc(doc_id)
        self.assertEqual((new['number'], new['title'], new['part']), (11, '新标题', '第三卷'))
        self.assertEqual(new['source'], 'D:/export/book.docx')
        self.assertEqual(self.lib.versions(doc_id)[0]['doc']['number'], 1)

    def test_invalid_chapter_number_is_refused_with_a_readable_message(self):
        self.new()
        doc_id = self.app.target_id
        self.edit('未存正文')
        for typed in ('', '   ', '第十一章', '1.5', '0', '100000'):
            with self.subTest(typed=typed):
                self.app.chapter_number.set(typed)
                self.assertFalse(self.app.save_chapter())
                self.assertEqual(self.errors[-1][0], '操作未完成')
                self.assertEqual(self.errors[-1][1], '章号须为 1—99999 的整数。')
        self.assertEqual(self.lib.doc(doc_id)['number'], 1)
        self.assertEqual(self.lib.doc(doc_id)['content'], '')
        self.assertEqual(self.app.text(self.app.body), '未存正文')

    def test_refresh_from_reference_save_does_not_clobber_dirty_chapter(self):
        self.new()
        self.edit('未存正文')
        r = self.lib.save(dict(id='r', kind='reference', book_id=self.a, title='资料', content='旧', type='world', revision=-1))
        self.app.show_ref(r)
        self.app.set_text(self.app.ref_editor, '新资料')
        self.assertTrue(self.app.save_ref())
        self.assertEqual(self.app.text(self.app.body), '未存正文')
        self.assertTrue(self.app.chapter_changed())

    def test_export_chapter_writes_saved_body_and_cancel_writes_nothing(self):
        self.new()
        self.edit('导出正文\n含中文。')
        path = self.home / 'chapter.txt'
        with patch('ui.messagebox.askyesnocancel', return_value=None), patch('ui.filedialog.asksaveasfilename') as dialog:
            self.app.export_chapter()
        dialog.assert_not_called()
        with patch('ui.messagebox.askyesnocancel', return_value=True), patch('ui.filedialog.asksaveasfilename', return_value=str(path)):
            self.app.export_chapter()
        self.assertEqual(path.read_text(encoding='utf-8-sig'), '导出正文\n含中文。')

    def test_empty_book_editor_disabled(self):
        self.assertEqual(str(self.app.body['state']), 'disabled')
        self.app.body.insert('1.0', '不能成为无归属正文')
        self.assertEqual(self.app.text(self.app.body), '')
        self.new()
        self.assertEqual(str(self.app.body['state']), 'normal')

    def test_imported_metadata_cancel_and_confirm_preserve_identity(self):
        self.new()
        doc_id = self.app.target_id
        d = self.lib.save({**self.lib.doc(doc_id), 'source': 'client:artificial', 'client_chapter_id': 'remote-7'})
        self.app.display_chapter(d)
        self.app.chapter_number.set('7')
        with patch('ui.messagebox.askokcancel', return_value=False):
            self.assertFalse(self.app.save_chapter())
        self.assertEqual(self.lib.doc(doc_id)['number'], 1)
        self.assertEqual(self.app.chapter_number.get(), '7')
        with patch('ui.messagebox.askokcancel', return_value=True):
            self.assertTrue(self.app.save_chapter())
        self.assertEqual(self.lib.doc(doc_id)['client_chapter_id'], 'remote-7')
        self.assertEqual(self.lib.doc(doc_id)['source'], 'client:artificial')

    def test_draft_switch_cancel_restores_picker_and_body(self):
        self.new()
        target = self.app.target_id
        first = self.lib.save_draft(self.a, target, 'continue', '草稿甲')
        self.lib.save_draft(self.a, target, 'continue', '草稿乙')
        self.app.refresh_docs()
        index = next(i for i, d in enumerate(self.app.drafts) if d['id'] == first['id'])
        self.app.draft_pick.current(index)
        self.app.on_draft()
        self.edit('未存正文')
        self.app.draft_pick.current(1 - index)
        with patch('ui.messagebox.askyesnocancel', return_value=None):
            self.app.on_draft()
        self.assertEqual(self.app.draft_pick.current(), index)
        self.assertEqual(self.app.text(self.app.response), '草稿甲')
        self.assertEqual(self.app.text(self.app.body), '未存正文')

    def test_unsaved_response_saved_before_changed_chapter_invalidates_packet(self):
        self.new()
        self.edit('原事实')
        self.app.save_chapter()
        self.app.prepare()
        self.app.set_text(self.app.response, '针对原事实的返回')
        self.edit('作者新事实')
        with patch('ui.messagebox.askyesnocancel', return_value=True):
            self.assertTrue(self.app.unsaved())
        self.assertEqual(self.lib.docs(self.a, 'draft')[0]['content'], '针对原事实的返回')
        self.assertEqual(self.lib.doc(self.app.target_id)['content'], '作者新事实')
        self.assertIsNone(self.app.packet)
        self.assertEqual(self.errors, [])

    def test_backup_restore_keeps_local_chapter_and_version(self):
        self.new(3, '第三章 本地', '第三卷')
        self.edit('第一版')
        self.app.save_chapter()
        self.edit('第二版')
        self.app.save_chapter()
        backup = self.lib.backup(self.home / 'backup.json')
        restored = Library(self.home / 'restore.sqlite3')
        try:
            ids, fresh = restored.import_batches(backup_batches(backup), backup, 'local-chapter-test')
            self.assertTrue(fresh)
            d = restored.docs(ids[0], 'chapter')[0]
            self.assertEqual((d['number'], d['title'], d['part'], d['content']), (3, '第三章 本地', '第三卷', '第二版'))
            self.assertEqual(d['source'], '作者本地章节')
            self.assertIn('第一版', [v['doc']['content'] for v in restored.versions(d['id'])])
        finally:
            restored.close()

    def test_independent_process_reads_saved_chapter_and_builds_packet(self):
        self.new(6, '第六章 独立进程', '第二卷')
        self.edit('跨进程正文\n独立读取。')
        self.app.save_chapter()
        script = '''
import sys
from library import Library
from context import build_packet
lib=Library(sys.argv[1])
try:
    d=lib.docs(sys.argv[2],'chapter')[0]
    assert d['number']==6 and d['part']=='第二卷'
    assert d['content']=='跨进程正文\\n独立读取。'
    assert d['source']=='作者本地章节'
    assert len(lib.versions(d['id']))==1
    assert d['content'] in build_packet(lib,sys.argv[2],d['id'])['text']
    print('independent_process_verified=true')
finally:
    lib.close()
'''
        result = subprocess.run([sys.executable, '-B', '-c', script, str(self.path), self.a],
                                cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('independent_process_verified=true', result.stdout)


if __name__ == '__main__':
    unittest.main()
