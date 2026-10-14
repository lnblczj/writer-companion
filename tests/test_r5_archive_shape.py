"""F-r5-001 / F-r5-002 返工回归：档案原文必须是JSON对象，作品关联必须非空有效。

只用隔离临时库，不连接作者 data/migration。
"""
import copy, json, tempfile, unittest
from pathlib import Path
from library import Library, LibraryError, digest
from imports import backup_batches


def fp(raw):
    return digest(json.dumps(raw, ensure_ascii=False, sort_keys=True))


class ArchiveShapeTests(unittest.TestCase):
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

    def whole(self):
        raw = self.original()
        a = self.lib('shape-source'); self.restore(a, raw)
        return raw, fp(raw), a.backup(self.root / 'shape-source.json')

    def restore(self, lib, raw):
        return lib.import_batches(backup_batches(raw), raw, fp(raw))

    def assert_rejected(self, broken):
        z = self.lib('target-' + str(len(self.libs))); z.create_book('Retained')
        before = self.tables(z)
        with self.assertRaises(LibraryError):
            self.restore(z, broken)
        self.assertEqual(self.tables(z), before, '损坏档案必须整批回滚')
        self.assertEqual(len(z.books()), 1, '不得新增作品')
        return z

    # ---------- F-r5-001：作品关联必须非空 ----------
    def test_missing_links_rejected(self):
        raw, f, whole = self.whole()
        broken = copy.deepcopy(whole); broken['imports'][0].pop('book_ids')
        z = self.assert_rejected(broken)
        # 重试合法原始JSON不得返回“空列表成功”
        ids, fresh = z.import_batches(backup_batches(raw), raw, f)
        self.assertEqual(len(ids), 1)
        self.assertTrue(ids[0], 'id 必须非空，窗口回调不再 IndexError')
        self.assertTrue(fresh, '损坏档案未写入，重试应是首次导入')
        self.assertEqual(len(z.books()), 2)

    def test_empty_and_blank_links_rejected(self):
        for value in ('[]', '', None, [], 'null'):
            raw, f, whole = self.whole()
            broken = copy.deepcopy(whole); broken['imports'][0]['book_ids'] = value
            self.assert_rejected(broken)

    def test_existing_empty_links_rejected(self):
        raw, f, whole = self.whole()
        z = self.lib('existing-empty')
        z.create_book('Retained')
        z.db.execute('INSERT INTO imports VALUES(?,?,?,?)', (f, '[]', json.dumps(raw), 'old'))
        z.db.commit()
        before = self.tables(z)
        with self.assertRaises(LibraryError):
            self.restore(z, whole)
        self.assertEqual(self.tables(z), before, '既有空关联不得被当成幂等成功')
        with self.assertRaises(LibraryError):
            z.import_batches(backup_batches(raw), raw, f)

    def test_valid_links_still_idempotent(self):
        raw, f, whole = self.whole()
        z = self.lib('valid')
        ids, fresh = self.restore(z, whole)
        self.assertTrue(fresh)
        self.assertEqual(len(ids), 1)
        self.assertTrue(ids[0])
        ids2, fresh2 = self.restore(z, whole)
        self.assertFalse(fresh2)
        self.assertEqual(ids, ids2, '合法映射仍幂等')

    # ---------- F-r5-002：原文必须是JSON对象 ----------
    def test_non_object_original_texts_rejected(self):
        for value in ('null', '[]', '"sample"', '123', 'true', 'false', '3.5'):
            raw, f, whole = self.whole()
            broken = copy.deepcopy(whole); broken['imports'][0]['original'] = value
            self.assert_rejected(broken)

    def test_direct_non_object_original_rejected(self):
        raw, f, whole = self.whole()
        for value in (None, [], 'sample', 123, True):
            broken = copy.deepcopy(whole); broken['imports'][0]['original'] = value
            self.assert_rejected(broken)

    def test_bad_json_original_still_rejected(self):
        raw, f, whole = self.whole()
        broken = copy.deepcopy(whole); broken['imports'][0]['original'] = '{not valid'
        self.assert_rejected(broken)

    def test_object_original_whitespace_variant_accepted(self):
        raw, f, whole = self.whole()
        variant = copy.deepcopy(whole)
        variant['imports'][0]['original'] = json.dumps(raw, ensure_ascii=False, indent=2)
        z = self.lib('ws-variant')
        self.restore(z, variant)
        self.assertEqual(len(z.books()), 1, '对象原文的空白/键序差异仍是合法输入')
        stored = z.db.execute('SELECT original FROM imports WHERE fingerprint=?', (f,)).fetchone()[0]
        self.assertEqual(json.loads(stored), raw)

    def test_two_rounds_keep_object_original(self):
        raw, f, whole1 = self.whole()
        b = self.lib('round1'); self.restore(b, whole1)
        whole2 = b.backup(self.root / 'round2.json')
        c = self.lib('round2'); self.restore(c, whole2)
        for name, lib in (('round1', b), ('round2', c)):
            stored = lib.db.execute('SELECT original FROM imports WHERE fingerprint=?', (f,)).fetchone()[0]
            self.assertIsInstance(json.loads(stored), dict, name)
            self.assertEqual(json.loads(stored), raw, name)


if __name__ == '__main__':
    unittest.main()
