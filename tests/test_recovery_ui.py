import tkinter as tk
import unittest
from unittest.mock import patch
from recovery_ui import show_recovery


class RecoveryUITests(unittest.TestCase):
    def setUp(self):
        self.root=tk.Tk();self.root.withdraw()
        self.doc=dict(id='c',book_id='b',number=1,title='正式标题',part='一卷',content='正式内容',revision=2)
        self.row=dict(book_id='b',chapter_id='c',session_id='s',edit_seq=4,base_revision=1,saved_at='2026-10-16',snapshot=dict(self.doc,content='恢复\n\n内容\n'),previous=dict(self.doc,content='上一稿'))
        self.restored=[];self.discarded=[]
        self.dialog=show_recovery(self.root,[self.row],lambda r:self.doc,lambda r,d:self.restored.append((r,d)),lambda r:self.discarded.append(r))
        self.root.update()
    def tearDown(self):self.root.destroy()
    def test_conflict_preview_and_restore_buffer_only(self):
        self.assertIn('正式版本已改变',self.dialog.info.get())
        self.assertEqual(self.dialog.current_text['state'],'disabled')
        self.dialog.fields['number'].set('')
        self.dialog.editor.insert('end','人工合并')
        self.assertTrue(self.dialog.restore())
        self.assertEqual(self.restored[0][1]['content'],'恢复\n\n内容\n人工合并')
        self.assertEqual(self.restored[0][1]['number'],'')
        self.assertEqual(self.doc['content'],'正式内容')
    def test_previous_version_and_cancel(self):
        self.dialog.version.current(1);self.dialog.load_version()
        self.assertEqual(self.dialog.edited_doc()['content'],'上一稿')
        self.dialog.destroy();self.assertEqual(self.restored,[]);self.assertEqual(self.discarded,[])
    def test_callback_false_preserves_edited_buffer(self):
        self.dialog.on_restore=lambda *a:False
        self.dialog.editor.insert('end','保留')
        self.assertFalse(self.dialog.restore());self.assertTrue(self.dialog.winfo_exists())
        self.assertTrue(self.dialog.edited_doc()['content'].endswith('保留'))
    def test_callback_failure_preserves_window(self):
        def fail(*a):raise OSError('注入失败')
        self.dialog.on_restore=fail
        with patch('recovery_ui.messagebox.showerror') as error:
            self.assertFalse(self.dialog.restore());error.assert_called_once()
        self.assertTrue(self.dialog.winfo_exists())
    def test_discard_requires_explicit_confirmation(self):
        with patch('recovery_ui.messagebox.askokcancel',return_value=False):
            self.assertFalse(self.dialog.discard())
        self.assertEqual(self.discarded,[])
        with patch('recovery_ui.messagebox.askokcancel',return_value=True):
            self.assertTrue(self.dialog.discard())
        self.assertEqual(self.discarded[0]['session_id'],'s')

if __name__=='__main__':unittest.main()
