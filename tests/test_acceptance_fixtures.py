"""样例驱动的验收用例：把 fixtures/写作样例.json 的人工参考变成可自动核验的断言。

只读该样例文件，不修改；全部数据建在本用例自己的临时库里，不接触作者 data/migration。
本文件是 E2E-002 资料包部分的机器可核验版本，不代替真实窗口的人工步骤。
"""
import json, re, tempfile, unittest
from pathlib import Path
from library import Library, LibraryError, digest, read_json
from context import build_packet
from imports import backup_batches, read_exports

FIXTURE = Path(__file__).resolve().parent / 'fixtures' / '写作样例.json'


class FixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = json.loads(FIXTURE.read_text(encoding='utf-8'))
        cls.fixture_sha = digest(FIXTURE.read_text(encoding='utf-8'))

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.lib = Library(self.root / 'library.sqlite3')
        self.books = {}
        self.docs = {}
        for batch in self.fixture['books']:
            book = self.lib.create_book(batch['title'], dict(batch.get('settings', {})))
            self.books[batch['title']] = book
            for chapter in batch['chapters']:
                doc = self.lib.save(dict(id=f"{book['id']}-c{chapter['number']}", book_id=book['id'], kind='chapter',
                                         title=chapter['title'], number=chapter['number'], content=chapter['content'],
                                         part=chapter['part'], revision=-1))
                self.docs[(batch['title'], chapter['number'])] = doc
            for ref in batch['references']:
                doc = self.lib.save(dict(id=f"{book['id']}-r-{ref['type']}-{ref['title']}", book_id=book['id'], kind='reference',
                                         title=ref['title'], content=ref['content'], type=ref['type'],
                                         through=ref.get('through'), part=ref.get('part', ''), confirmed=True, revision=-1))
                self.docs[(batch['title'], ref['title'])] = doc

    def tearDown(self):
        self.lib.close(); self.tmp.cleanup()

    def packet(self, title='核验甲书', number=8, **kw):
        return build_packet(self.lib, self.books[title]['id'], self.docs[(title, number)]['id'], **kw)

    def test_fixture_file_is_read_only_reference(self):
        self.assertEqual(digest(FIXTURE.read_text(encoding='utf-8')), self.fixture_sha,
                         '本用例不得修改人工样例文件')
        self.assertTrue(self.fixture['purpose'])

    def test_expected_packet_include_markers(self):
        expected = self.fixture['expected_packet']
        packet = self.packet(recent_count=expected['recent_count'])
        missing = [m for m in expected['include_markers'] if m not in packet['text']]
        self.assertEqual(missing, [], f'资料包缺少应包含的标记：{missing}')

    def test_expected_packet_exclude_markers(self):
        expected = self.fixture['expected_packet']
        packet = self.packet(recent_count=expected['recent_count'])
        leaked = [m for m in expected['exclude_markers'] if m in packet['text']]
        self.assertEqual(leaked, [], f'资料包泄漏了不应包含的内容：{leaked}')

    def test_expected_packet_target_and_full_text_range(self):
        expected = self.fixture['expected_packet']
        packet = self.packet(recent_count=expected['recent_count'])
        self.assertEqual(packet['through'], expected['target_number'])
        self.assertEqual(packet['source_numbers'], [6, 7, 8])
        self.assertEqual(sorted(packet['source_hashes']),
                         sorted(self.docs[('核验甲书', n)]['id'] for n in (6, 7, 8)))

    def test_reference_and_chapter_metadata_are_not_counted_as_body(self):
        # comparison_rules：导入标题行与分卷标题属于元数据，不计入正文。
        # 正文块的每一行只能是《标题》元数据行或正文本身，不得再出现一行“第8章 标题”。
        expected = self.fixture['expected_packet']
        packet = self.packet(recent_count=expected['recent_count'])
        body = packet['text'].split('【最近的完整正文】', 1)[1]
        for d in self.lib.docs(self.books['核验甲书']['id'], 'chapter'):
            stray = re.compile(r'^[ \t·:：、.。\-—－|｜]*' + re.escape(d['title']) + r'[ \t]*$', re.M)
            self.assertIsNone(stray.search(body), f"{d['title']} 的标题行被当成了正文")
        self.assertIn('《第8章 甲书核验》', body, '章标题应作为元数据行保留')
        self.assertIn('【甲书完整正文第8章】', packet['text'])
        self.assertIn('第一部分', packet['text'])

    def test_future_knowledge_warns_and_is_excluded(self):
        packet = self.packet(recent_count=3)
        self.assertNotIn('【甲书未来已知信息】', packet['text'])
        self.assertTrue(any('未来已知' in w for w in packet['warnings']), packet['warnings'])

    def test_other_book_packet_carries_no_jia_markers(self):
        packet = self.packet('核验乙书', 1, recent_count=1)
        self.assertIn('【乙书专有正文】', packet['text'])
        self.assertNotIn('【甲书总纲】', packet['text'])
        self.assertNotIn('【甲书摘要第1章】', packet['text'])

    def test_budget_refuses_without_truncating_saved_content(self):
        before = {d['id']: d['content'] for d in self.lib.docs(self.books['核验甲书']['id'])}
        with self.assertRaises(LibraryError) as ctx:
            self.packet(recent_count=3, budget=200)
        self.assertIn('超过预算', str(ctx.exception))
        after = {d['id']: d['content'] for d in self.lib.docs(self.books['核验甲书']['id'])}
        self.assertEqual(before, after, '拒绝组装不得裁剪或改写已保存正文与资料')

    def test_fixture_restores_into_a_second_empty_library(self):
        # E2E-004 的逻辑内容比较：ID 可重映射，内容必须逐项一致。
        payload = self.lib.backup(self.root / 'book-backup.json')
        other = Library(self.root / 'restored.sqlite3')
        try:
            batches = backup_batches(read_json(self.root / 'book-backup.json'))
            ids, fresh = other.import_batches(batches, payload, digest(json.dumps(payload, ensure_ascii=False, sort_keys=True)))
            self.assertTrue(fresh); self.assertEqual(len(ids), 2)
            for batch in batches:
                book = next(b for b in other.books() if b['title'] == batch['title'])
                self.assertEqual(book['settings'], batch['settings'])
                self.assertEqual([d['number'] for d in other.docs(book['id'], 'chapter')],
                                 sorted(d['number'] for d in batch['docs'] if d['kind'] == 'chapter'))
                self.assertEqual({d['title']: d['content'] for d in other.docs(book['id'], 'reference')},
                                 {d['title']: d['content'] for d in batch['docs'] if d['kind'] == 'reference'})
            ids2, fresh2 = other.import_batches(batches, payload, digest(json.dumps(payload, ensure_ascii=False, sort_keys=True)))
            self.assertFalse(fresh2); self.assertEqual(ids, ids2); self.assertEqual(len(other.books()), 2)
        finally:
            other.close()

    def test_fixture_folder_export_imports_chapters_with_volumes(self):
        # 样例的第十一/十二章经真实导出通道进入资料库：章号、分卷、正文逐字核对。
        exports = self.root / 'exports'
        for number in (11, 12):
            doc = self.docs[('核验甲书', number)]
            folder = exports / doc['part']; folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{doc['title']}.txt").write_text(doc['title'] + '\n' + doc['content'] + '\n', encoding='utf-8')
        candidates = read_exports([p for p in sorted(exports.rglob('*.txt')) if p.is_file() and not p.is_symlink()])
        self.assertEqual([c['number'] for c in candidates], [11, 12])
        self.assertEqual([c['part'] for c in candidates], ['第一部分', '第二部分'])
        self.assertEqual(candidates[0]['content'], self.docs[('核验甲书', 11)]['content'])
        self.assertEqual(candidates[1]['content'], self.docs[('核验甲书', 12)]['content'])
        plan = self.lib.preview_sync(self.books['核验甲书']['id'], candidates)
        self.assertEqual([op['action'] for op in plan['ops']], ['unchanged', 'unchanged'])


if __name__ == '__main__':
    unittest.main()
