import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from library import Library, Conflict
from recovery_controller import RecoveryController


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name)/'library.sqlite3'
        self.lib = Library(self.path)
        self.book = self.lib.create_book('人工甲书')
        self.doc = self.lib.save(dict(id='c1',book_id=self.book['id'],kind='chapter',number=1,title='开始',part='第一卷',content='原正文',revision=-1))
        self.controllers=[]
    def tearDown(self):
        for c in self.controllers:
            if not c.closed:
                c.close()
        self.lib.close()
        self.temp.cleanup()
    def controller(self, **kw):
        c=RecoveryController(lambda:Library(self.path), **kw)
        c.activate(self.book['id'],'c1')
        self.controllers.append(c)
        return c
    def edited(self, **kw):
        return dict(self.doc,content='中文\n\n完整恢复\n',**kw)
    def test_detached_invalid_metadata_two_versions_and_dedup(self):
        c=self.controller()
        d=self.edited(number='')
        c.update(d);d['content']='调用方已修改'
        c.flush()
        row=self.lib.list_recovery()[0]
        self.assertEqual(row['snapshot']['content'],'中文\n\n完整恢复\n')
        self.assertEqual(row['snapshot']['number'],'')
        c.update(dict(self.doc,content='第二稿'));c.flush()
        row=self.lib.list_recovery()[0]
        self.assertEqual(row['previous']['content'],'中文\n\n完整恢复\n')
        c.update(dict(self.doc,content='第二稿'));c.flush()
        self.assertEqual(c.edit_seq,2)
        self.assertEqual(self.lib.doc('c1')['content'],'原正文')
    def test_idle_and_continuous_deadline(self):
        t=[0.0];c=self.controller(clock=lambda:t[0])
        c.update(self.edited());t[0]=2;c.tick();self.assertEqual(c.jobs.unfinished_tasks,0)
        for value in range(3,16):
            t[0]=value;c.update(dict(self.doc,content=str(value)));c.tick()
        c.jobs.join();c.poll()
        self.assertEqual(self.lib.list_recovery()[0]['snapshot']['content'],'15')
        t[0]=16;c.update(dict(self.doc,content='空闲稿'));t[0]=19;c.tick();c.jobs.join();c.poll()
        self.assertEqual(self.lib.list_recovery()[0]['snapshot']['content'],'空闲稿')
    def test_sessions_discard_and_saved_watermark(self):
        a=self.controller();b=self.controller()
        a.update(self.edited());b.update(dict(self.doc,content='另进程稿'));a.flush();b.flush()
        self.assertEqual(len(self.lib.list_recovery()),2)
        a.discard_current()
        self.assertEqual(self.lib.list_recovery()[0]['session_id'],b.session_id)
        self.lib.save_chapter_with_recovery_cleanup(dict(self.doc,content='正式新稿'),b.session_id,b.edit_seq)
        b.saved()
        self.assertIsNone(self.lib.put_recovery(self.edited(),b.session_id,1,0))
        self.assertEqual(self.lib.list_recovery(),[])
        with self.assertRaises(Conflict):self.lib.save(self.edited())
    def test_late_status_suppressed_and_callback_main_thread(self):
        calls=[];c=self.controller(on_status=lambda e:calls.append((threading.get_ident(),e)))
        c.update(self.edited());c.activate('other','other');c.flush()
        self.assertEqual(calls,[])
        c.activate(self.book['id'],'c1');c.update(dict(self.doc,content='新稿'));c.flush()
        self.assertEqual(calls[0][0],threading.get_ident())
        self.assertTrue(calls[0][1]['success'])
    def test_failure_keeps_latest_and_retry(self):
        class Failing:
            def __init__(self):self.fail=True;self.inner=Library(self_path)
            def put_recovery(self,*a):
                if self.fail:self.fail=False;raise OSError('注入写入失败')
                return self.inner.put_recovery(*a)
            def close(self):self.inner.close()
        self_path=self.path
        c=RecoveryController(Failing);self.controllers.append(c);c.activate(self.book['id'],'c1')
        c.update(self.edited());events=c.flush()
        self.assertFalse(events[0]['success']);self.assertIsNotNone(c.states[c.current]['pending'])
        c.flush();self.assertEqual(len(self.lib.list_recovery()),1)
    def test_close_waits_for_write(self):
        c=self.controller();c.update(self.edited());c.close()
        self.assertFalse(c.worker.is_alive())
        self.assertEqual(len(self.lib.list_recovery()),1)
    def test_close_failure_preserves_retryable_controller(self):
        enabled=[False]
        class Store:
            def __init__(self):self.inner=Library(path)
            def put_recovery(self,*args):
                if not enabled[0]:raise OSError('注入持续失败')
                return self.inner.put_recovery(*args)
            def close(self):self.inner.close()
        path=self.path
        c=RecoveryController(Store);self.controllers.append(c)
        c.activate(self.book['id'],'c1');c.update(self.edited())
        with self.assertRaises(OSError):c.close()
        self.assertFalse(c.closed);self.assertTrue(c.worker.is_alive())
        enabled[0]=True;c.close();self.assertEqual(len(self.lib.list_recovery()),1)
    def test_old_write_after_atomic_save_cannot_resurrect(self):
        c=self.controller();c.update(self.edited())
        self.lib.save_chapter_with_recovery_cleanup(dict(self.doc,content='已保存'),c.session_id,c.edit_seq)
        c.flush();c.saved()
        self.assertEqual(self.lib.list_recovery(),[])
        self.assertEqual(self.lib.doc('c1')['content'],'已保存')
    def test_real_process_kill_and_restart(self):
        marker=Path(self.temp.name)/'ready'
        script="""
import json,sys,time
from pathlib import Path
from library import Library
from recovery_controller import RecoveryController
p, marker=sys.argv[1:]
l=Library(p);d=l.doc('c1');l.close()
c=RecoveryController(lambda:Library(p),idle_seconds=.05)
c.activate(d['book_id'],d['id'])
d.update(content='中文\\n\\n'+('长文'*10000)+'\\n',title='恢复标题',part='第二卷',number='2')
c.update(d)
while not Path(marker).exists():
 c.tick()
 r=Library(p);rows=r.list_recovery();r.close()
 if rows:Path(marker).write_text('ready')
 time.sleep(.02)
time.sleep(120)
"""
        proc=subprocess.Popen([sys.executable,'-B','-c',script,str(self.path),str(marker)])
        import time
        try:
            deadline=time.monotonic()+15
            while not marker.exists() and time.monotonic()<deadline:
                if proc.poll() is not None:self.fail('子进程提前退出')
                time.sleep(.03)
            self.assertTrue(marker.exists());proc.kill();proc.wait(timeout=5)
        finally:
            if proc.poll() is None:proc.kill();proc.wait()
        out=subprocess.check_output([sys.executable,'-B','-c',"from library import Library;import sys,json;l=Library(sys.argv[1]);r=l.list_recovery()[0];print(json.dumps(dict(row=r,formal=l.doc('c1')),ensure_ascii=True));l.close()",str(self.path)])
        result=json.loads(out)
        self.assertEqual(result['formal']['content'],'原正文')
        recovered=result['row']['snapshot']
        self.assertEqual(recovered['content'],'中文\n\n'+('长文'*10000)+'\n')
        self.assertEqual((recovered['title'],recovered['part'],recovered['number']),('恢复标题','第二卷','2'))

if __name__=='__main__':unittest.main()
