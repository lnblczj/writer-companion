"""Integrated Tk callbacks, isolated data, real restart. No author/client data."""
import json
import subprocess
import sys
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch
from library import Library,digest
from imports import backup_batches
from ui import Companion,system_read_clipboard
from transfer import export_package,transfer_label


class DailyWritingFlowTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.home=Path(self.temp.name)
        self.lib=Library(self.home/'db.sqlite3');self.b=self.lib.create_book('虚构甲书')['id']
        self.d=self.lib.save(dict(id='local',book_id=self.b,kind='chapter',number=1,title='第1章 初始',part='卷一',content='原文',revision=-1,source='作者本地章节'))
        self.other=self.lib.save({**self.d,'id':'second','number':2,'title':'第2章','revision':-1})
        self.root=tk.Tk();self.root.withdraw();self.app=Companion(self.root,self.lib,self.home)
        self.app.show_chapter('local');self.errors=[]
        self.errors_patch=patch('ui.messagebox.showerror',side_effect=lambda *a,**k:self.errors.append(a));self.errors_patch.start()
    def tearDown(self):
        self.errors_patch.stop();self.app._stop_watch()
        try:self.root.destroy()
        except tk.TclError:pass
        self.lib.close();self.temp.cleanup()
    def recovery_row(self,content='恢复文本'):
        return self.lib.put_recovery({**self.d,'content':content},'old-session',1,0)
    def test_recovery_restore_save_cleans_both_sessions(self):
        self.recovery_row();dialog=self.app.open_recovery();self.assertTrue(dialog.restore())
        self.assertEqual(self.app.text(self.app.body),'恢复文本');self.assertEqual(self.lib.doc('local')['content'],'原文')
        self.assertTrue(self.app.save_chapter());self.assertEqual(self.lib.list_recovery(),[])
        self.assertEqual(self.lib.versions('local')[0]['doc']['content'],'原文')
    def test_identical_recovery_then_other_chapter_save(self):
        self.recovery_row('原文');self.app.open_recovery().restore()
        self.app.show_chapter('second');self.app.set_text(self.app.body,'第二章改动')
        self.assertTrue(self.app.save_chapter());self.assertEqual(self.lib.doc('second')['content'],'第二章改动')
        self.assertEqual(len(self.lib.list_recovery()),1) # Original other-session recovery retained, not silently discarded.
    def test_undo_to_formal_clears_current_recovery(self):
        self.app.set_text(self.app.body,'已撤销稿');self.app._capture_recovery();self.app.recovery.flush()
        self.assertEqual(len(self.lib.list_recovery()),1)
        self.app.set_text(self.app.body,'原文');self.app._capture_recovery()
        self.assertEqual(self.lib.list_recovery(),[])
    def test_close_failure_keeps_scheduler_and_buffer(self):
        self.app.set_text(self.app.body,'未落盘')
        with patch.object(self.app,'unsaved',return_value=True),patch.object(self.app.recovery,'close',side_effect=OSError('injected I/O')):
            self.app.close()
        self.assertTrue(self.root.winfo_exists());self.assertTrue(self.app.recovery_job)
        self.assertEqual(self.app.text(self.app.body),'未落盘')
    def test_discard_failure_preserves_editor(self):
        self.app.set_text(self.app.body,'未放弃')
        with patch('ui.messagebox.askyesnocancel',return_value=False),patch.object(self.app.recovery,'discard_current',side_effect=OSError('injected I/O')):
            self.assertFalse(self.app.confirm_chapter())
        self.assertEqual(self.app.text(self.app.body),'未放弃')
    def test_full_sync_recovery_transfer_restart_restore(self):
        binding=dict(user_id='123',book_id='remote-book',title='虚构客户端作品',db_path='isolated-only')
        remote={**self.d,'client_chapter_id':'remote-c1','client_book_id':'remote-book','source':'client://fake/remote-book/remote-c1','client_raw_content':'原文'}
        dialog=self.app.preview_client_sync([remote],binding,lambda:None)
        self.assertIn('虚构客户端作品',dialog.plan['heading'])
        dialog.associate.set(True);dialog.action.set('确认一致');self.assertTrue(dialog.submit())
        self.app.set_text(self.app.body,'本地新版\n\n尾行  ');self.app._capture_recovery();self.app.recovery.flush()
        self.assertEqual(self.lib.list_recovery()[0]['snapshot']['content'],'本地新版\n\n尾行  ')
        self.assertTrue(self.app.save_chapter())
        remote['content']='客户端新版'
        dialog=self.app.preview_client_sync([remote],binding,lambda:None)
        self.assertEqual(dialog.entries[0]['status'],'conflict');dialog.action.set('保留本地');self.assertTrue(dialog.submit())
        self.assertEqual(self.lib.doc('local')['content'],'本地新版\n\n尾行  ')
        previews=[]
        with patch.object(self.app,'preview_dialog',side_effect=lambda *args:previews.append(args)):self.app.copy_chapter_transfer()
        previews[0][3]();self.assertEqual(system_read_clipboard(),previews[0][1])
        doc=self.lib.doc('local');out=export_package([doc],self.home);self.assertTrue((out/'清单.json').exists())
        remote.update(content=doc['content'],client_raw_content=doc['content'])
        dialog=self.app.preview_client_sync([remote],binding,lambda:None);self.assertTrue(dialog.submit())
        self.assertIn('已读取核对一致',transfer_label(self.lib,self.lib.doc('local')))
        self.recovery_row('尚未正式保存的另一稿')
        backup=self.home/'backup.json';self.lib.backup(backup)
        # Independent process opens current library and restores backup to a separate directory.
        script="""import sys,json;from pathlib import Path;from library import Library,read_json,digest;from imports import backup_batches
source=Library(sys.argv[1]);assert source.doc('local')['content']=='本地新版\\n\\n尾行  ';source.close()
raw=read_json(sys.argv[2]);dest=Library(sys.argv[3]);ids,fresh=dest.import_batches(backup_batches(raw),raw,digest(json.dumps(raw)));assert fresh
assert dest.book(ids[0])['settings']['client_binding_needs_confirmation']
assert dest.list_recovery()[0]['snapshot']['content']=='尚未正式保存的另一稿'
assert len(dest.docs(ids[0],'chapter'))==2
assert not dest.import_batches(backup_batches(raw),raw,digest(json.dumps(raw)))[1]
dest.close();print('restart_restore_verified=true')
"""
        run=subprocess.run([sys.executable,'-B','-c',script,str(self.lib.path),str(backup),str(self.home/'restored.sqlite3')],capture_output=True,text=True,encoding='utf-8')
        self.assertEqual(run.returncode,0,run.stdout+run.stderr);self.assertIn('restart_restore_verified=true',run.stdout)

if __name__=='__main__':unittest.main()
