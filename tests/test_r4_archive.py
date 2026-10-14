"""F-r4-001 / F-r4-002 返工回归：原始导入档案的逻辑原文、编码层与指纹冲突规则。

只用隔离临时库，不连接作者 data/migration。
"""
import copy, json, tempfile, unittest
from pathlib import Path
from library import Library, LibraryError, digest
from imports import backup_batches


def fp(raw):
    return digest(json.dumps(raw, ensure_ascii=False, sort_keys=True))


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.libs = []

    def tearDown(self):
        for lib in self.libs:
            try:
                lib.close()
            except Exception:
                pass
        self.tmp.cleanup()

    def lib(self, name):
        lib = Library(self.root / (name + '.sqlite3'))
        self.libs.append(lib)
        return lib

    def tables(self, lib):
        return {t: [tuple(x) for x in lib.db.execute('SELECT * FROM ' + t)] for t in ('books', 'docs', 'versions', 'imports')}

    def original(self):
        return dict(format='novel-workbench-backup-v1', books=[dict(id='b', title='Original')],
                    docs=[dict(id='c', bookId='b', kind='chapter', title='Chapter', chapterNumber=11, content='Sample')])

    def restore(self, lib, raw):
        return lib.import_batches(backup_batches(raw), raw, fp(raw))

    def stored(self, lib, fingerprint):
        row = lib.db.execute('SELECT original FROM imports WHERE fingerprint=?', (fingerprint,)).fetchone()
        return None if row is None else row[0]

    # ---------- F-r4-001：逻辑原文与编码层 ----------
    def test_archive_survives_two_backup_rounds_unchanged(self):
        raw = self.original(); f = fp(raw)
        a = self.lib('source'); self.restore(a, raw)
        whole1 = a.backup(self.root / 'whole1.json')
        b = self.lib('round1'); self.restore(b, whole1)
        stored1 = self.stored(b, f)
        whole2 = b.backup(self.root / 'whole2.json')
        c = self.lib('round2'); self.restore(c, whole2)
        stored2 = self.stored(c, f)
        for label, text in (('round1', stored1), ('round2', stored2)):
            decoded = json.loads(text)
            self.assertIsInstance(decoded, dict, label + ' 单次 json.loads 必须是对象')
            self.assertEqual(decoded, raw, label + ' 逻辑原文必须等于原件')
        self.assertNotIsInstance(json.loads(stored1), str, '不得出现嵌套字符串编码')
        self.assertEqual(len(stored1), len(stored2), '编码层不得逐轮增长')
        self.assertEqual(stored1, stored2, '规范文本应逐轮一致')

    def test_archive_metadata_and_mapping_preserved(self):
        raw = self.original(); f = fp(raw)
        a = self.lib('meta'); self.restore(a, raw)
        row = dict(a.db.execute('SELECT * FROM imports WHERE fingerprint=?', (f,)).fetchone())
        imported_at, book_ids = row['imported_at'], json.loads(row['book_ids'])
        whole = a.backup(self.root / 'meta.json')
        b = self.lib('meta-restore'); ids, fresh = self.restore(b, whole)
        self.assertTrue(fresh)
        new = dict(b.db.execute('SELECT * FROM imports WHERE fingerprint=?', (f,)).fetchone())
        self.assertEqual(new['imported_at'], imported_at, '导入时间属档案元数据，应保留')
        self.assertEqual(json.loads(new['book_ids']), ids, '作品关联应指向恢复出的作品')
        self.assertEqual(ids, [b.books()[0]['id']])
        self.assertNotEqual(ids, book_ids, '内部ID重映射后可变化')
        self.assertEqual(json.loads(new['original']), raw)

    # ---------- F-r4-002：输入内重复档案 ----------
    def test_contradictory_duplicate_archive_in_input_rejected(self):
        raw = self.original(); f = fp(raw)
        a = self.lib('dup-src'); self.restore(a, raw)
        whole = a.backup(self.root / 'dup.json')
        broken = copy.deepcopy(whole)
        broken['books'].append(dict(id='other', title='Other', settings={}))
        bad = copy.deepcopy(broken['imports'][0])
        bad['book_ids'] = json.dumps(['other']); bad['original'] = json.dumps({'contradictory': 'archive'})
        broken['imports'].append(bad)
        z = self.lib('dup-target'); z.create_book('Retained')
        before = self.tables(z)
        with self.assertRaises(LibraryError):
            self.restore(z, broken)
        self.assertEqual(self.tables(z), before, '矛盾重复档案必须整批回滚')

    def test_duplicate_archive_original_contradiction_rejected(self):
        raw = self.original(); f = fp(raw)
        a = self.lib('dup2-src'); self.restore(a, raw)
        whole = a.backup(self.root / 'dup2.json')
        broken = copy.deepcopy(whole)
        bad = copy.deepcopy(broken['imports'][0])
        bad['original'] = json.dumps({'different': 'content'})
        broken['imports'].append(bad)
        z = self.lib('dup2-target'); z.create_book('Retained')
        before = self.tables(z)
        with self.assertRaises(LibraryError):
            self.restore(z, broken)
        self.assertEqual(self.tables(z), before)

    def test_identical_duplicate_archive_deduplicated(self):
        raw = self.original(); f = fp(raw)
        a = self.lib('dup3-src'); self.restore(a, raw)
        whole = a.backup(self.root / 'dup3.json')
        whole['imports'].append(copy.deepcopy(whole['imports'][0]))
        z = self.lib('dup3-target')
        ids, fresh = self.restore(z, whole)
        self.assertTrue(fresh)
        rows = list(z.db.execute('SELECT fingerprint FROM imports WHERE fingerprint=?', (f,)))
        self.assertEqual(len(rows), 1, '完全一致的重复档案应去重')
        self.assertEqual(len(z.books()), 1)

    def test_json_whitespace_and_key_order_not_a_contradiction(self):
        raw = self.original(); f = fp(raw)
        a = self.lib('ws-src'); self.restore(a, raw)
        whole = a.backup(self.root / 'ws.json')
        variant = copy.deepcopy(whole['imports'][0])
        obj = json.loads(variant['original'])
        variant['original'] = json.dumps(obj, ensure_ascii=False, indent=2)
        whole['imports'].append(variant)
        z = self.lib('ws-target')
        self.restore(z, whole)
        self.assertEqual(len(z.books()), 1, '仅空白/键序差异不构成矛盾')

    def test_duplicate_archive_different_links_same_original_rejected(self):
        raw = self.original(); f = fp(raw)
        a = self.lib('lnk-src'); self.restore(a, raw)
        whole = a.backup(self.root / 'lnk.json')
        whole['books'].append(dict(id='extra', title='Extra', settings={}))
        variant = copy.deepcopy(whole['imports'][0])
        variant['book_ids'] = json.dumps(['extra'])
        whole['imports'].append(variant)
        z = self.lib('lnk-target'); z.create_book('Retained')
        before = self.tables(z)
        with self.assertRaises(LibraryError):
            self.restore(z, whole)
        self.assertEqual(self.tables(z), before, '作品关联矛盾必须拒绝')

    def test_bad_json_original_in_input_rejected_before_writing(self):
        raw = self.original(); f = fp(raw)
        a = self.lib('bad-src'); self.restore(a, raw)
        whole = a.backup(self.root / 'bad.json')
        whole['imports'][0]['original'] = '{not valid json'
        z = self.lib('bad-target'); z.create_book('Retained')
        before = self.tables(z)
        with self.assertRaises(LibraryError):
            self.restore(z, whole)
        self.assertEqual(self.tables(z), before)

    def test_late_invalid_archive_rolls_back_earlier_book(self):
        raw = self.original(); f = fp(raw)
        a = self.lib('late-src'); self.restore(a, raw)
        whole = a.backup(self.root / 'late.json')
        whole['imports'][0]['book_ids'] = json.dumps(['missing'])
        z = self.lib('late-target'); z.create_book('Retained')
        before = self.tables(z)
        with self.assertRaises(LibraryError):
            self.restore(z, whole)
        self.assertEqual(self.tables(z), before)

    # ---------- F-r4-002：目标库既有档案 ----------
    def test_existing_archive_conflicting_original_rejected(self):
        raw = self.original(); f = fp(raw)
        a = self.lib('ex-src'); self.restore(a, raw)
        whole = a.backup(self.root / 'ex.json')
        z = self.lib('ex-target')
        existing = z.create_book('Existing unrelated')
        z.db.execute('INSERT INTO imports VALUES(?,?,?,?)',
                     (f, json.dumps([existing['id']]), json.dumps({'wrong': 'original'}), 'old'))
        z.db.commit()
        before = self.tables(z)
        with self.assertRaises(LibraryError):
            self.restore(z, whole)
        self.assertEqual(self.tables(z), before, '目标既有档案原文矛盾时必须拒绝且四表不变')
        with self.assertRaises(LibraryError):
            z.import_batches(backup_batches(raw), raw, f)
        self.assertEqual(self.tables(z), before, '矛盾时原JSON重试同样拒绝')

    def test_existing_archive_same_original_is_idempotent(self):
        raw = self.original(); f = fp(raw)
        a = self.lib('exok-src'); self.restore(a, raw)
        whole = a.backup(self.root / 'exok.json')
        z = self.lib('exok-target')
        existing = z.create_book('Existing')
        # 目标已有同指纹、逻辑原文相同、关联合法的档案（重映射前的旧ID不影响判定）。
        z.db.execute('INSERT INTO imports VALUES(?,?,?,?)',
                     (f, json.dumps([existing['id']]), json.dumps(raw, ensure_ascii=False, sort_keys=True), 'kept-time'))
        z.db.commit()
        before = self.tables(z)
        ids, fresh = self.restore(z, whole)
        self.assertTrue(fresh, '本份备份整体仍是首次恢复')
        self.assertEqual(len(z.books()), 2, '只新增备份里的作品，不重复创建')
        # 该项档案已存在且原文一致：不得重复插入，也不得改挂既有作品。
        rows = list(z.db.execute('SELECT book_ids,original FROM imports WHERE fingerprint=?', (f,)))
        self.assertEqual(len(rows), 1, '原文相同的既有档案不得重复插入')
        self.assertEqual(json.loads(rows[0]['book_ids']), [existing['id']], '不得改挂或覆盖既有作品关联')
        self.assertEqual(json.loads(rows[0]['original']), raw)
        ids2, fresh2 = z.import_batches(backup_batches(raw), raw, f)
        self.assertFalse(fresh2)
        self.assertEqual(ids2, [existing['id']], '重试应回到同一既有作品')
        self.assertEqual(len(z.books()), 2)

    def test_existing_archive_with_missing_book_rejected(self):
        raw = self.original(); f = fp(raw)
        a = self.lib('exmiss-src'); self.restore(a, raw)
        whole = a.backup(self.root / 'exmiss.json')
        z = self.lib('exmiss-target')
        z.db.execute('INSERT INTO imports VALUES(?,?,?,?)',
                     (f, json.dumps(['ghost-book']), json.dumps(raw, ensure_ascii=False, sort_keys=True), 'old'))
        z.db.commit()
        before = self.tables(z)
        with self.assertRaises(LibraryError):
            self.restore(z, whole)
        self.assertEqual(self.tables(z), before, '既有档案挂到不存在的作品时不得静默接受')

    def test_original_json_retry_after_two_rounds_creates_no_duplicate(self):
        raw = self.original(); f = fp(raw)
        a = self.lib('rt-src'); self.restore(a, raw)
        whole1 = a.backup(self.root / 'rt1.json')
        b = self.lib('rt-r1'); self.restore(b, whole1)
        whole2 = b.backup(self.root / 'rt2.json')
        c = self.lib('rt-r2'); self.restore(c, whole2)
        before = len(c.books())
        ids, fresh = c.import_batches(backup_batches(raw), raw, f)
        self.assertFalse(fresh)
        self.assertEqual(len(c.books()), before, '两轮恢复后重试原JSON不得重复创建作品')
        self.assertEqual(len(ids), 1)
        self.assertEqual(json.loads(self.stored(c, f)), raw)


if __name__ == '__main__':
    unittest.main()
