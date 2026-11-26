"""Real Tk/library integration; client payloads use artificial chapter text."""
import copy
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

from library import Library, LibraryError
from ui import Companion
from client_connection import snapshot_fingerprint


class ClientConnectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.home = Path(self.temp.name)
        self.lib = Library(self.home/'isolated.sqlite3')
        self.a = self.lib.create_book('本地甲书')['id']
        self.b = self.lib.create_book('本地乙书')['id']
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = Companion(self.root, self.lib, self.home)
        self.app.load_book(self.a)
        self.account = dict(db_path=str(self.home/'chapter.db'), user_id='123456', label='测试账号')
        self.snapshot = dict(id='remote-a', title='客户端甲书', missing=[], chapters=[dict(kind='chapter',
            title='相遇', number=None, part='远行卷', content='甲书已保存正文。\n尾行', source='作家助手只读连接',
            client_chapter_id='cc-1', client_raw_content='甲书已保存正文。\n尾行', _number_key='stable-client-key')])
        self.previews = []
        self.errors = []
        self.patches = [patch('ui.show_sync_conflicts', side_effect=self.capture_preview),
                        patch('ui.messagebox.showerror', side_effect=lambda *a,**k:self.errors.append(a))]
        for p in self.patches:p.start()

    def tearDown(self):
        for p in self.patches:p.stop()
        self.app._stop_watch()
        self.root.destroy()
        self.lib.close()
        self.temp.cleanup()

    def capture_preview(self, root, plan, commit):
        def confirm():
            decisions={}
            for e in plan['entries']:
                if e['remote'] is None:continue
                choice={'action':e['default_action'] or 'remote'}
                if e.get('association_candidate'):choice['associate_id']=e['association_candidate']['id']
                decisions[e['entry_id']]=choice
            return commit(decisions)
        self.previews.append(('sync',plan.get('heading',''),plan,confirm))

    def preview(self, snapshot=None):
        with patch('ui.simpledialog.askinteger', return_value=7):
            self.app._preview_client_snapshot(self.account,'remote-a',snapshot or self.snapshot)

    def confirm(self, latest=None):
        with patch('client_connection.client_reader.read_book', return_value=latest or self.snapshot):
            self.previews[-1][3]()

    def test_cancel_preview_writes_no_content_binding_or_mapping(self):
        before='\n'.join(self.lib.db.iterdump())
        self.preview()
        self.assertEqual('\n'.join(self.lib.db.iterdump()),before)
        self.assertIn('客户端甲书 → 本地作品：本地甲书',self.previews[-1][1])

    def test_confirm_binding_mapping_raw_content_and_restart(self):
        self.preview();self.confirm()
        d=self.lib.docs(self.a,'chapter')[0]
        self.assertEqual(d['number'],7)
        self.assertEqual(d['client_chapter_id'],'cc-1')
        self.assertEqual(d['client_raw_content'],self.snapshot['chapters'][0]['content'])
        self.lib.close();self.lib=Library(self.home/'isolated.sqlite3');self.app.lib=self.lib
        self.app.load_book(self.a)
        with patch('ui.simpledialog.askinteger', side_effect=AssertionError('mapping must be reused')):
            self.app._preview_client_snapshot(self.account,'remote-a',self.snapshot)
        self.confirm()
        self.assertEqual(self.lib.book(self.a)['settings']['client_binding']['book_id'],'remote-a')
        self.assertEqual(len(self.lib.docs(self.a,'chapter')),1)
        self.assertFalse(self.lib.versions(d['id']))

    def test_client_changes_after_preview_reject_before_any_write(self):
        self.preview()
        changed=copy.deepcopy(self.snapshot);changed['chapters'][0]['content']='客户端后来的正文'
        before='\n'.join(self.lib.db.iterdump())
        with self.assertRaisesRegex(LibraryError,'预览后已改变'):self.confirm(changed)
        self.assertEqual('\n'.join(self.lib.db.iterdump()),before)

    def test_update_retains_local_old_version_and_invalidates_packet(self):
        self.preview();self.confirm()
        d=self.lib.docs(self.a,'chapter')[0]
        self.app.packet={'target_id':d['id']}
        changed=copy.deepcopy(self.snapshot);changed['chapters'][0]['content']='新正文'
        self.preview(changed);self.confirm(changed)
        self.assertEqual(self.lib.versions(d['id'])[0]['doc']['content'],d['content'])
        self.assertIsNone(self.app.packet)

    def test_book_switch_rejects_confirm(self):
        self.preview();self.app.load_book(self.b)
        with self.assertRaisesRegex(LibraryError,'作品已改变'):self.confirm()
        self.assertFalse(self.lib.docs(self.a));self.assertFalse(self.lib.docs(self.b))

    def test_missing_cache_and_empty_book_do_not_preview(self):
        for content in [dict(self.snapshot,missing=['uncached']),dict(self.snapshot,chapters=[])]:
            with self.assertRaises(LibraryError):self.preview(content)
        self.assertFalse(self.previews);self.assertFalse(self.lib.docs(self.a))

    def test_sync_binding_uses_background_read_and_correct_book(self):
        self.preview();self.confirm();self.previews.clear()
        def immediate(owner,work,done):done(work())
        with patch.object(self.app,'_client_job',side_effect=immediate), patch('client_connection.client_reader.read_book',return_value=self.snapshot) as read:
            self.app.sync_client()
        read.assert_called_once_with(self.account['db_path'],self.account['user_id'],'remote-a')
        self.assertEqual(len(self.previews),1)

    def test_late_background_result_cannot_target_other_book(self):
        self.preview();self.confirm();self.previews.clear();jobs=[]
        with patch.object(self.app,'_client_job',side_effect=lambda *x:jobs.append(x)):
            self.app.sync_client()
        self.app.load_book(self.b);jobs[0][2](self.snapshot)
        self.assertFalse(self.previews);self.assertFalse(self.lib.docs(self.b))

    def test_unsaved_local_edit_after_preview_cancel_preserves_text(self):
        self.preview();self.confirm()
        changed=copy.deepcopy(self.snapshot);changed['chapters'][0]['content']='客户端更新'
        self.preview(changed)
        self.app.set_text(self.app.body,'本地未保存修改')
        with patch('ui.messagebox.askyesnocancel',return_value=None), patch('client_connection.client_reader.read_book',return_value=changed):
            result=self.previews[-1][3]()
        self.assertFalse(result)
        self.assertEqual(self.app.text(self.app.body),'本地未保存修改')
        self.assertEqual(self.lib.docs(self.a,'chapter')[0]['content'],self.snapshot['chapters'][0]['content'])

    def test_binding_first_time_keeps_raw_even_if_body_matches(self):
        raw=self.snapshot['chapters'][0]
        self.lib.save(dict(kind='chapter',book_id=self.a,number=7,title=raw['title'],part=raw['part'],content=raw['content'],source='旧TXT'))
        self.app.refresh_docs()
        self.preview();self.confirm()
        doc=self.lib.docs(self.a,'chapter')[0]
        self.assertEqual(doc['client_chapter_id'],'cc-1')
        self.assertEqual(doc['client_raw_content'],raw['client_raw_content'])

    def test_linked_chapter_number_change_cannot_create_duplicate(self):
        self.preview();self.confirm()
        d=self.lib.docs(self.a,'chapter')[0]
        self.lib.save({**d,'number':9});self.app.refresh_docs()
        self.preview()
        entries=self.previews[-1][2]['entries']
        self.assertEqual(entries[0]['status'],'local_updated')
        self.confirm()
        self.assertEqual(self.lib.docs(self.a,'chapter')[0]['number'],9)
        self.assertEqual(len(self.lib.docs(self.a,'chapter')),1)

    def test_snapshot_is_sensitive_to_raw_content_and_order(self):
        changed=copy.deepcopy(self.snapshot);changed['chapters'][0]['client_raw_content']='原始格式改变'
        self.assertNotEqual(snapshot_fingerprint(changed),snapshot_fingerprint(self.snapshot))


if __name__=='__main__':unittest.main()
