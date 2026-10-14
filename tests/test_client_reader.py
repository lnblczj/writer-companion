"""Real SQLCipher integration, exclusively synthetic isolated databases."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import client_reader as reader
from library import LibraryError

NODE = shutil.which('node') or r'C:\Program Files\nodejs\node.exe'
DRIVER = str(reader.DRIVER_PATH)
CREATOR = r'''
const fs=require('fs'),crypto=require('crypto');
const r=JSON.parse(fs.readFileSync(0,'utf8')), b=require(r.driver);
for (const proto of [b.Database.prototype,b.Statement.prototype]) for (const k in require('events').EventEmitter.prototype) proto[k]=require('events').EventEmitter.prototype[k];
const key=crypto.createHash('md5').update(r.uid+'yuewen').digest('hex');
const db=new b.Database(r.path,b.OPEN_READWRITE|b.OPEN_CREATE,e=>{
 if(e)throw e;
 db.exec("PRAGMA key='"+key+"';"+r.sql,e=>{
  if(e)throw e;
  if(r.hold){process.stdout.write('ready\n');setTimeout(()=>db.close(),15000);}
  else db.close(e=>{if(e)throw e;process.stdout.write('created');});
 });
});
'''


def q(value):
    if value is None:
        return 'NULL'
    return "'" + str(value).replace("'", "''") + "'"


def fixture_sql(*, missing=False, bad_schema=False, image=False, wal=False):
    schema = '''
    CREATE TABLE DbVersionModels(version TEXT,dbVersion INTEGER);
    INSERT INTO DbVersionModels VALUES('5.24.0',12);
    CREATE TABLE BookModels(CBID TEXT,title TEXT,isDelete INTEGER,personalNovel INTEGER,localCBID TEXT);
    CREATE TABLE VolumeModels(CVID TEXT,CBID TEXT,localCVID TEXT,volumesort TEXT,volumename TEXT,showtitle TEXT,createtime TEXT,isDelete INTEGER);
    CREATE TABLE chapterModels(CCID TEXT,CBID TEXT,CVID TEXT,chaptertitle TEXT,content TEXT,actualwords TEXT,chaptersort TEXT,volInnerSort INTEGER,sortUuid TEXT,status TEXT,createtime TEXT,isDelete INTEGER,hasImg INTEGER,multimodal INTEGER);
    INSERT INTO BookModels VALUES('b1','甲&amp;书',0,1,'local-b1'),('b2','乙书',0,0,NULL),('deleted','删除',1,0,NULL);
    INSERT INTO VolumeModels VALUES('v1','b1','local-v1','1','卷甲','黎明','1',0),('v2','local-b1',NULL,'2','卷乙',NULL,'2',0),('trash','b1',NULL,'-10','回收站',NULL,'0',0),('other','b2',NULL,'1','别书',NULL,'0',0);
    '''
    rows = [
        ['c1','b1','v1','第11章 初遇',None if missing else '中文 &amp; 原文\n  保留空白  ','20','11',1,'1','2','1',0,0,0],
        ['c2','local-b1','local-v1','无号标题','<p>甲<b>乙</b><br/>丙</p><p>丁</p>','4','12',2,'2','1','2',0,1 if image else 0,0],
        ['c3','local-b1','v2','第12章 归来','','0','1',1,'3','1','3',0,0,0],
        ['other','b2','other','第1章 别书','不能混入','5','1',1,'4','1','1',0,0,0],
        ['trash','b1','trash','第99章 回收站','不导入','3','99',1,'5','1','4',0,0,0],
        ['deleted','b1','v1','第98章 删除','不导入','3','98',1,'6','1','4',1,0,0],
        ['status7','b1','v1','第97章 状态7','不导入','3','97',1,'7','7','4',0,0,0],
    ]
    for row in rows:
        schema += 'INSERT INTO chapterModels VALUES(' + ','.join(map(q,row)) + ');'
    if bad_schema:
        schema += "UPDATE DbVersionModels SET version='6.0.0';"
    if wal:
        schema += "PRAGMA journal_mode=WAL; PRAGMA wal_autocheckpoint=0; UPDATE chapterModels SET content='WAL中最新正文' WHERE CCID='c1';"
    return schema


@unittest.skipUnless(Path(NODE).is_file() and Path(DRIVER).is_file(), 'Node/client SQLCipher driver unavailable')
class ClientReaderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.uid = '123456789'
        self.db = self.root / reader._md5(self.uid) / 'chapter.db'
        self.db.parent.mkdir()
        self.creator = self.root / 'create-fixture.cjs'
        self.creator.write_text(CREATOR, encoding='utf-8')
        self.backend = dict(node_path=NODE, driver_path=DRIVER)

    def make(self, **kwargs):
        hold = kwargs.get('wal', False)
        payload = dict(driver=DRIVER,path=str(self.db),uid=self.uid,sql=fixture_sql(**kwargs),hold=hold)
        if hold:
            process = subprocess.Popen([NODE,str(self.creator)],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
            process.stdin.write(json.dumps(payload).encode())
            process.stdin.close()
            self.assertEqual(process.stdout.readline(), b'ready\n')
            def stop():
                process.terminate()
                process.wait(timeout=10)
                process.stdout.close()
                process.stderr.close()
            self.addCleanup(stop)
            return process
        completed = subprocess.run([NODE,str(self.creator)],input=json.dumps(payload).encode(),capture_output=True,timeout=20)
        self.assertEqual(completed.returncode,0,completed.stderr.decode(errors='replace'))

    def test_books_private_links_order_content_raw_and_readonly(self):
        self.make()
        before = self.db.read_bytes()
        books = reader.list_books(self.db,self.uid,_backend=self.backend)
        self.assertEqual([b['id'] for b in books],['b1','b2'])
        result = reader.read_book(self.db,self.uid,'b1',_backend=self.backend)
        chapters = result['chapters']
        self.assertEqual([c['client_chapter_id'] for c in chapters],['c1','c2','c3'])
        self.assertEqual([c['part'] for c in chapters],['黎明','黎明','卷乙'])
        self.assertEqual([c['number'] for c in chapters],[11,None,12])
        self.assertEqual(chapters[0]['content'],'中文 & 原文\n  保留空白  ')
        self.assertEqual(chapters[1]['content'],'甲乙\n丙\n丁')
        self.assertEqual(chapters[1]['client_raw_content'],'<p>甲<b>乙</b><br/>丙</p><p>丁</p>')
        self.assertIn('_number_key',chapters[1])
        self.assertEqual(self.db.read_bytes(),before)
        self.assertFalse(Path(str(self.db)+'-journal').exists())
        self.assertEqual(reader.read_book(self.db,self.uid,'b2',_backend=self.backend)['chapters'][0]['content'],'不能混入')

    def test_missing_local_content_rejects_whole_book(self):
        self.make(missing=True)
        with self.assertRaisesRegex(LibraryError,'尚未保存到本地'):
            reader.read_book(self.db,self.uid,'b1',_backend=self.backend)

    def test_unknown_schema_version_rejected(self):
        self.make(bad_schema=True)
        with self.assertRaisesRegex(LibraryError,'5.24.0'):
            reader.list_books(self.db,self.uid,_backend=self.backend)

    def test_images_rejected(self):
        self.make(image=True)
        with self.assertRaisesRegex(LibraryError,'图片'):
            reader.read_book(self.db,self.uid,'b1',_backend=self.backend)

    def test_wrong_account_key_and_missing_backend(self):
        self.make()
        with self.assertRaisesRegex(LibraryError,'不匹配'):
            reader.list_books(self.db,'555',_backend=self.backend)
        wrong = self.root / reader._md5('555') / 'chapter.db'
        wrong.parent.mkdir()
        wrong.write_bytes(self.db.read_bytes())
        with self.assertRaisesRegex(LibraryError,'账号不匹配'):
            reader.list_books(wrong,'555',_backend=self.backend)
        with self.assertRaisesRegex(LibraryError,'缺少'):
            reader.list_books(self.db,self.uid,_backend={**self.backend,'driver_path':str(self.root/'missing.node')})

    def test_unknown_book_and_sql_injection_is_only_value(self):
        self.make()
        with self.assertRaisesRegex(LibraryError,'作品不存在'):
            reader.read_book(self.db,self.uid,"b1' OR 1=1 --",_backend=self.backend)
        self.assertEqual(len(reader.list_books(self.db,self.uid,_backend=self.backend)),2)

    def test_wal_latest_commit_visible_without_database_or_wal_writes(self):
        self.make(wal=True)
        wal = Path(str(self.db)+'-wal')
        before_db, before_wal = self.db.read_bytes(), wal.read_bytes()
        before_shm = Path(str(self.db)+'-shm').read_bytes()
        result = reader.read_book(self.db,self.uid,'b1',_backend=self.backend)
        self.assertEqual(result['chapters'][0]['content'],'WAL中最新正文')
        self.assertEqual(self.db.read_bytes(),before_db)
        self.assertEqual(wal.read_bytes(),before_wal)
        self.assertEqual(Path(str(self.db)+'-shm').read_bytes(),before_shm)

    def test_find_and_discover_use_synthetic_metadata_only(self):
        install = self.root/'install'
        profile = install/'profiles'/reader._md5(self.uid)
        profile.mkdir(parents=True)
        (profile/'chapter.db').write_bytes(b'not read by discovery')
        appdata = self.root/'appdata'
        indexed = appdata/'authorwrite/IndexedDB/origin.indexeddb.leveldb'
        indexed.mkdir(parents=True)
        (indexed/'0001.ldb').write_bytes(b'author-123456789\x00unrelated-private-value')
        with patch.object(reader,'INSTALL_ROOT',install), patch.dict(os.environ,APPDATA=str(appdata)):
            self.assertEqual(reader.find_account(self.uid)['db_path'],str((profile/'chapter.db').resolve()))
            self.assertEqual([a['user_id'] for a in reader.discover_accounts()],[self.uid])


class TextTests(unittest.TestCase):
    def test_plain_and_formatted_content(self):
        self.assertEqual(reader._plain_text('甲\n\n 乙 '),'甲\n\n 乙 ')
        self.assertEqual(reader._plain_text('<p>甲</p><p></p><p>乙</p>'),'甲\n\n乙')

    def test_unsupported_markup_rejected(self):
        for value in ['<img src="x">','<table><tr><td>字</td></tr></table>','<script>内容</script>','<!-- hidden -->字']:
            with self.subTest(value=value), self.assertRaises(LibraryError):
                reader._plain_text(value)


if __name__ == '__main__':
    unittest.main()
