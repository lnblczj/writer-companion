import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from library import Library, LibraryError, Conflict, digest
from imports import backup_batches
from writing_state import comparable


class WritingStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'library.sqlite3';self.lib=Library(self.path);self.addCleanup(self.lib.close)
        self.b=self.lib.create_book('人工甲书')['id']
        self.d=self.lib.save(dict(id='c',book_id=self.b,kind='chapter',number=1,title='第一章',part='卷一',content='甲\n\n乙',revision=-1))
        self.binding=dict(user_id='123',book_id='remote',db_path='test-only',title='人工书')
        self.remote={**self.d,'client_chapter_id':'r1','client_book_id':'remote','source':'client://account/remote/r1','client_raw_content':'<p>甲</p>'}

    def context(self):return self.lib.make_sync_context(self.b,[self.remote],self.binding,'token')
    def decisions(self,p,action='remote'):
        return {p['entries'][0]['entry_id']:dict(action=action,associate_id=self.d['id'])}
    def test_initial_association_and_keep_advances_base(self):
        p=self.context();self.lib.commit_sync(p,self.decisions(p),lambda:None)
        d=self.lib.doc('c');self.lib.save({**d,'content':'本地改'})
        self.remote['content']='远端改';p=self.context()
        self.lib.commit_sync(p,self.decisions(p,'keep'),lambda:None)
        self.assertEqual(self.lib.doc('c')['content'],'本地改')
        self.assertEqual(self.lib.sync_bases(self.b)['c']['remote']['content'],'远端改')
    def test_stale_local_rejects_all(self):
        p=self.context();self.lib.save({**self.d,'content':'已变'})
        with self.assertRaises(Conflict):self.lib.commit_sync(p,self.decisions(p),lambda:None)
        self.assertEqual(self.lib.sync_bases(self.b),{})
    def test_source_failure_no_write(self):
        p=self.context()
        def fail():raise Conflict('source changed')
        with self.assertRaises(Conflict):self.lib.commit_sync(p,self.decisions(p),fail)
        self.assertEqual(self.lib.doc('c'),self.d)
    def test_recovery_invalid_edit_fields_allowed(self):
        row=self.lib.put_recovery({**self.d,'number':'1a','title':'','content':'草稿'},'s',1,0)
        self.assertEqual(row['snapshot']['number'],'1a');self.assertEqual(self.lib.doc('c'),self.d)
    def test_recovery_watermark_and_sessions(self):
        self.lib.put_recovery(self.d,'s',1,0);self.lib.put_recovery(self.d,'other',1,0)
        self.lib.discard_recovery(self.b,'c','s',2)
        self.assertIsNone(self.lib.put_recovery(self.d,'s',2,0))
        self.assertEqual([r['session_id'] for r in self.lib.list_recovery()],['other'])
    def test_recovery_previous_and_order(self):
        self.lib.put_recovery(self.d,'s',1,0)
        self.lib.put_recovery({**self.d,'content':'第二版'},'s',3,0)
        self.assertIsNone(self.lib.put_recovery(self.d,'s',2,0))
        self.assertEqual(self.lib.list_recovery()[0]['previous']['content'],self.d['content'])
    def test_save_cleanup_atomic(self):
        self.lib.put_recovery(self.d,'s',1,0)
        saved=self.lib.save_chapter_with_recovery_cleanup({**self.d,'content':'保存'},'s',1)
        self.assertEqual(saved['revision'],1);self.assertEqual(self.lib.list_recovery(),[])
        self.assertIsNone(self.lib.put_recovery(self.d,'s',1,0))
        self.lib.put_recovery(saved,'s',2,1)
        with self.assertRaises(Conflict):self.lib.save_chapter_with_recovery_cleanup(self.d,'s',2)
        self.assertEqual(len(self.lib.list_recovery()),1)
    def test_backup_v2_restore(self):
        p=self.context();self.lib.commit_sync(p,self.decisions(p),lambda:None)
        d=self.lib.doc('c');self.lib.put_recovery({**d,'content':'待恢复'},'s',1,d['revision']);self.lib.record_transfer(d,'copied')
        raw=self.lib.backup(Path(self.tmp.name)/'backup.json')
        dest=Library(Path(self.tmp.name)/'new.sqlite3');self.addCleanup(dest.close)
        ids,fresh=dest.import_batches(backup_batches(raw),raw,digest(json.dumps(raw)))
        self.assertTrue(fresh);self.assertEqual(len(dest.list_recovery(ids[0])),1)
        self.assertEqual(dest.list_recovery()[0]['snapshot']['book_id'],ids[0])
        self.assertTrue(dest.book(ids[0])['settings']['client_binding_needs_confirmation'])
        self.assertEqual(len(dest.sync_bases(ids[0])),1)
        self.assertFalse(dest.import_batches(backup_batches(raw),raw,digest(json.dumps(raw)))[1])
    def test_bad_state_rolls_back(self):
        raw=self.lib.backup(Path(self.tmp.name)/'b.json')
        raw['writing_state']['recoveries']=[dict(book_id=self.b,chapter_id='missing')]
        before=self.lib.books()
        with self.assertRaises(LibraryError):self.lib.import_batches(backup_batches(raw),raw,'bad')
        self.assertEqual(self.lib.books(),before)
    def test_v1_still_imports(self):
        raw=self.lib.backup(Path(self.tmp.name)/'b.json');raw['format']='writer-companion-v1';raw.pop('writing_state')
        self.assertTrue(self.lib.import_batches(backup_batches(raw),raw,'v1')[1])
    def test_compare_only_crlf(self):
        self.assertEqual(comparable(self.d),comparable({**self.d,'content':'甲\r\n\r\n乙'}))
        self.assertNotEqual(comparable(self.d),comparable({**self.d,'content':'甲\n乙'}))
    def test_old_schema_upgrade_backup(self):
        p=Path(self.tmp.name)/'old.sqlite3'
        old=Library(p);old.create_book('old');old.db.execute("DELETE FROM meta WHERE key='daily_writing_schema'");old.db.commit();old.close()
        upgraded=Library(p);upgraded.close()
        backup=p.with_name(p.name+'.before-daily-writing.sqlite3')
        self.assertTrue(backup.exists())
        with closing(sqlite3.connect(backup)) as db:self.assertEqual(db.execute('SELECT title FROM books').fetchone()[0],'old')

    def test_mismatched_recovery_session_rejects_atomic(self):
        self.lib.put_recovery(self.d,'session',1,0)
        raw=self.lib.backup(Path(self.tmp.name)/'b.json')
        row=raw['writing_state']['recoveries'][0];data=json.loads(row['data']);data['session_id']='wrong';row['data']=json.dumps(data)
        before=self.lib.books()
        with self.assertRaises(LibraryError):self.lib.import_batches(backup_batches(raw),raw,'broken-session')
        self.assertEqual(self.lib.books(),before)

    def test_backup_uses_consistent_snapshot_under_concurrent_commit(self):
        # WAL permits a real second connection to commit while the reader snapshot is active.
        self.lib.db.execute('PRAGMA journal_mode=WAL')
        other=Library(self.path);self.addCleanup(other.close)
        original_export=self.lib.writing_export
        def concurrent_write():
            d=other.save({**self.d,'id':'c2','number':2,'revision':-1})
            other.put_recovery(d,'parallel',1,d['revision'])
            return original_export()
        from unittest.mock import patch
        with patch.object(self.lib,'writing_export',side_effect=concurrent_write):
            raw=self.lib.backup(Path(self.tmp.name)/'consistent.json')
        self.assertEqual([d['id'] for d in raw['docs']],['c'])
        self.assertEqual(raw['writing_state']['recoveries'],[])
        self.assertEqual(len(other.docs(self.b,'chapter')),2)

    def test_late_invalid_chapter_rolls_back_body_baseline_and_binding(self):
        invalid={**self.remote,'client_chapter_id':'r2','number':2,'title':'','source':'client://account/remote/r2'}
        plan=self.lib.make_sync_context(self.b,[{**self.remote,'content':'new'},invalid],self.binding,'token')
        choices={e['entry_id']:dict(action='remote') for e in plan['entries'] if e['remote']}
        choices[plan['entries'][0]['entry_id']]['associate_id']='c'
        before='\n'.join(self.lib.db.iterdump())
        with self.assertRaises(LibraryError):self.lib.commit_sync(plan,choices,lambda:None)
        self.assertEqual('\n'.join(self.lib.db.iterdump()),before)

    def test_binding_changed_since_preview_rejects(self):
        p=self.context();self.lib.settings(self.b,{'client_binding':{'book_id':'other'}})
        before='\n'.join(self.lib.db.iterdump())
        with self.assertRaises(Conflict):self.lib.commit_sync(p,self.decisions(p),lambda:None)
        self.assertEqual('\n'.join(self.lib.db.iterdump()),before)

if __name__=='__main__':unittest.main()
