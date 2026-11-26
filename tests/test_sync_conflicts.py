import copy
import unittest
import tempfile
from pathlib import Path
from library import Library, Conflict
from library import LibraryError
from sync_conflicts import build_sync_plan


def doc(text='基线', **fields):
    return dict(id='c1', book_id='b1', revision=1, number=1, title='起点', part='第一卷', content=text, **fields)


def context(base=None, local=None, remote=None, candidate=None):
    return dict(book_id='b1', comparison_version=1, entries=[dict(entry_id='source1', source_key='source1', base=base, local=local, remote=remote, association_candidate=candidate)])


class ClassificationTests(unittest.TestCase):
    def classify(self, b, l, r, candidate=None):
        return build_sync_plan(context(b,l,r,candidate))['entries'][0]

    def test_all_table_branches(self):
        a,b,c=doc(),doc('本地'),doc('客户端')
        for base,local,remote,status,action in [
            (a,a,a,'unchanged','confirm'),(a,a,c,'remote_updated','remote'),
            (a,b,a,'local_updated','keep'),(a,b,b,'converged','confirm'),
            (a,b,c,'conflict',None),(None,a,a,'first_review','confirm'),
            (None,b,c,'first_review',None),(None,None,c,'remote_new','remote'),
            (a,b,None,'local_only',None)]:
            with self.subTest(status=status,action=action):
                result=self.classify(base,local,remote)
                self.assertEqual((result['status'],result['default_action']),(status,action))

    def test_only_crlf_normalized(self):
        a=doc('a\r\n\r\nb ')
        self.assertEqual(self.classify(a,a,doc('a\n\nb '))['status'],'unchanged')
        for text in ['a\nb ', 'a\n\nb', 'a\r\rb ', 'a\n\nb。']:
            self.assertEqual(self.classify(a,a,doc(text))['status'],'remote_updated')

    def test_metadata_independent(self):
        for field,value in [('number',2),('title','新标题'),('part','第二卷')]:
            a=doc();remote={**a,field:value}
            self.assertEqual(self.classify(a,a,remote)['changed_fields'],[field])
            self.assertEqual(self.classify(a,a,remote)['status'],'remote_updated')

    def test_raw_only_is_format(self):
        a=doc(client_raw_content='<p>基线</p>');r={**a,'client_raw_content':'<div>基线</div>'}
        result=self.classify(a,a,r)
        self.assertEqual(result['status'],'unchanged');self.assertTrue(result['format_changed'])

    def test_candidate_never_implicitly_bound(self):
        a=doc();result=self.classify(None,None,a,a)
        self.assertEqual(result['status'],'first_review');self.assertIsNone(result['default_action'])
        self.assertIsNone(result['local']);self.assertEqual(result['association_candidate']['id'],'c1')

    def test_detached_plan_keeps_originals(self):
        source=context(doc(),doc('l'),doc('r'));original=copy.deepcopy(source)
        result=build_sync_plan(source);result['entries'][0]['remote']['content']='changed'
        self.assertEqual(source,original)

    def test_wrong_comparison_version(self):
        value=context();value['comparison_version']=2
        with self.assertRaises(LibraryError):build_sync_plan(value)

    def test_duplicate_identity(self):
        value=context(None,None,doc());value['entries']*=2
        with self.assertRaises(LibraryError):build_sync_plan(value)

    def test_empty_remote_never_deletes(self):
        result=self.classify(doc(),doc(),None)
        self.assertEqual(result['allowed_actions'],[])



class StorageInteropTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.lib=Library(Path(self.temp.name)/'test.sqlite3')
        self.book=self.lib.create_book('人工作品')
        self.bid=self.book['id'] if isinstance(self.book,dict) else self.book
        self.binding=dict(user_id='123',book_id='remote-book',db_path='synthetic')
        self.raw=dict(kind='chapter',number=1,title='起点',part='一卷',content='基线',client_chapter_id='remote-c1',client_book_id='remote-book',client_raw_content='<p>基线</p>',source='client://test/remote-book/remote-c1')
    def tearDown(self):
        self.lib.close();self.temp.cleanup()
    def plan(self, raw=None):
        return build_sync_plan(self.lib.make_sync_context(self.bid,[raw or self.raw],self.binding,'token'))
    def commit(self,plan,action,**extra):
        entry=next(e for e in plan['entries'] if e['remote'])
        return self.lib.commit_sync(plan,{entry['entry_id']:dict(action=action,**extra)},lambda:None)
    def seed(self):
        self.commit(self.plan(),'remote')
        return self.lib.docs(self.bid,'chapter')[0]
    def test_keep_advances_remote_baseline(self):
        local=self.seed();self.lib.save({**local,'content':'本地'})
        remote={**self.raw,'content':'远端'}
        plan=self.plan(remote);self.assertEqual(plan['entries'][0]['status'],'conflict')
        self.commit(plan,'keep')
        next_plan=self.plan(remote);self.assertEqual(next_plan['entries'][0]['status'],'local_updated')
        self.assertEqual(self.lib.docs(self.bid,'chapter')[0]['content'],'本地')
    def test_defer_does_not_advance(self):
        self.seed();before=self.lib.writing_export()
        self.commit(self.plan({**self.raw,'content':'远端'}),'defer')
        self.assertEqual(self.lib.writing_export(),before)
    def test_stale_local_rejects_and_keeps_baseline(self):
        local=self.seed();plan=self.plan({**self.raw,'content':'远端'});before=self.lib.writing_export()
        self.lib.save({**local,'content':'新本地'})
        with self.assertRaises(Conflict):self.commit(plan,'remote')
        self.assertEqual(self.lib.writing_export(),before)
        self.assertEqual(self.lib.docs(self.bid,'chapter')[0]['content'],'新本地')
    def test_merge_metadata_and_repeat(self):
        self.seed();remote={**self.raw,'content':'远端'}
        self.commit(self.plan(remote),'merge',merged=dict(number=2,title='合并',part='二卷',content='合并正文'))
        d=self.lib.docs(self.bid,'chapter')[0]
        self.assertEqual((d['number'],d['title'],d['part'],d['content']),(2,'合并','二卷','合并正文'))
        self.assertEqual(self.plan(remote)['entries'][0]['status'],'local_updated')

if __name__=='__main__':unittest.main()
