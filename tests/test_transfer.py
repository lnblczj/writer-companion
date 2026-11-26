import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from library import Library,Conflict
from transfer import build_transfer,export_package,transfer_label


class TransferTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.lib=Library(self.root/'test.sqlite3');self.addCleanup(self.lib.close)
        self.b=self.lib.create_book('虚构作品')['id']
        self.d=self.lib.save(dict(id='one',book_id=self.b,kind='chapter',number=12,title='第十二章 相遇',part='卷一',content='第一行\n\n尾行  ',revision=-1))
    def test_heading_and_body(self):
        self.assertEqual(build_transfer(self.d),'第十二章 相遇\n\n第一行\n\n尾行  ')
        self.assertEqual(build_transfer({**self.d,'title':'相遇'}),'第12章 相遇\n\n第一行\n\n尾行  ')
        self.assertTrue(build_transfer({**self.d,'title':'回顾第12章往事'}).startswith('第12章 回顾'))
    def test_export_order_and_manifest(self):
        second=self.lib.save({**self.d,'id':'two','number':2,'title':'CON<>?/\\','revision':-1})
        out=export_package([self.d,second],self.root)
        manifest=json.loads((out/'清单.json').read_text(encoding='utf-8'))
        self.assertEqual([x['number'] for x in manifest['files']],[2,12])
        for d,entry in zip([second,self.d],manifest['files']):self.assertEqual((out/entry['file']).read_text(encoding='utf-8'),build_transfer(d))
        self.assertNotEqual(out,export_package([self.d],self.root))
    def test_failed_export_no_finished_package(self):
        with patch('transfer.os.fsync',side_effect=OSError('injected disk failure')):
            with self.assertRaises(OSError):export_package([self.d],self.root)
        self.assertEqual(list(self.root.glob('章节导出-*')),[])
    def test_revision_and_status(self):
        self.lib.record_transfer(self.d,'copied')
        self.assertIn('客户端待核对',transfer_label(self.lib,self.d))
        changed=self.lib.save({**self.d,'content':'改后'})
        self.assertIn('尚未传递',transfer_label(self.lib,changed))
        with self.assertRaises(Conflict):self.lib.record_transfer(self.d,'exported')
    def test_readback_only_after_identity_binding(self):
        self.lib.record_transfer(self.d,'copied')
        binding=dict(user_id='42',book_id='book',title='test')
        raw={**self.d,'client_chapter_id':'remote','source':'client://a/book/remote'}
        p=self.lib.make_sync_context(self.b,[raw],binding,'token')
        e=p['entries'][0]
        self.lib.commit_sync(p,{e['entry_id']:dict(action='confirm',associate_id='one')},lambda:None)
        records=self.lib.transfer_records(self.b,'one')
        self.assertEqual(records[0]['verification'],'matched')
        self.assertIn('已读取核对一致',transfer_label(self.lib,self.lib.doc('one')))
        self.assertEqual(self.lib.doc('one')['revision'],self.d['revision'])
        raw['content']='客户端又改了';p=self.lib.make_sync_context(self.b,[raw],binding,'next')
        self.lib.commit_sync(p,{p['entries'][0]['entry_id']:dict(action='keep')},lambda:None)
        self.assertEqual(self.lib.transfer_records(self.b,'one')[0]['verification'],'different')

if __name__=='__main__':unittest.main()
