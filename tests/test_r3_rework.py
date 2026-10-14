"""F-r3-001 至 F-r3-004 返工回归：备份章号、损坏关联、原始档案幂等、整批过期同步。

只用隔离临时库，不连接作者 data/migration。
"""
import json, tempfile, unittest
from pathlib import Path
from library import Library, LibraryError, Conflict, digest
from imports import backup_batches


class ReworkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.lib = Library(self.root / 'library.sqlite3')

    def tearDown(self):
        self.lib.close(); self.tmp.cleanup()

    def chapter(self, book, number, body, title=None):
        return self.lib.save(dict(id=f'c{number}', book_id=book, kind='chapter', title=title or f'第{number}章',
                                  number=number, content=body, part='第二部分', revision=-1))

    def tables(self, lib):
        return dict(books=[dict(r) for r in lib.db.execute('SELECT * FROM books ORDER BY id')],
                    docs=[dict(r) for r in lib.db.execute('SELECT * FROM docs ORDER BY id')],
                    versions=[dict(r) for r in lib.db.execute('SELECT * FROM versions ORDER BY id')],
                    imports=[dict(r) for r in lib.db.execute('SELECT * FROM imports ORDER BY fingerprint')])

    def restore_into(self, target, raw, fingerprint):
        return target.import_batches(backup_batches(raw), raw, fingerprint)

    def archive_raw(self):
        return dict(format='novel-workbench-backup-v1', books=[dict(id='b', title='Source')],
                    docs=[dict(id='c', bookId='b', kind='chapter', title='Chapter', chapterNumber=11, content='Sample body')])

    # ---------- F-r3-001：本工具备份保留明确保存的章号 ----------
    def test_explicit_number_wins_over_ambiguous_title(self):
        book = self.lib.create_book('编号复现')['id']
        saved = self.chapter(book, 11, '正文十一', title='第十二章是上一章标题的说明')
        raw = self.lib.backup(self.root / 'number-backup.json')
        other = Library(self.root / 'number-restore.sqlite3')
        try:
            ids, fresh = self.restore_into(other, raw, digest('number'))
            self.assertTrue(fresh)
            restored = other.docs(ids[0], 'chapter')[0]
            self.assertEqual(restored['number'], 11, '明确保存的章号必须原样恢复，不能被标题改写')
            self.assertEqual(restored['title'], '第十二章是上一章标题的说明')
        finally:
            other.close()

    def test_local_backup_invalid_number_rejected(self):
        for bad in (0, 100000, '11', None, 11.5, True):
            raw = dict(format='writer-companion-v1',
                       books=[dict(id='b', title='坏备份', settings={})],
                       docs=[dict(id='c', bookId='b', kind='chapter', title='第11章', number=bad, content='正文')])
            with self.assertRaises(LibraryError, msg=f'number={bad!r} 应被拒绝'):
                backup_batches(raw)

    def test_local_backup_missing_number_rejected(self):
        raw = dict(format='writer-companion-v1', books=[dict(id='b', title='缺章号', settings={})],
                   docs=[dict(id='c', bookId='b', kind='chapter', title='第11章 有标题但无字段', content='正文')])
        with self.assertRaises(LibraryError):
            backup_batches(raw)

    def test_old_workbench_still_extracts_number_from_title(self):
        # 旧格式没有独立章号，仍按标题提取，不能被本次修复改坏。
        batches = backup_batches(self.archive_raw())
        self.assertEqual(batches[0]['docs'][0]['number'], 11)
        batches2 = backup_batches(dict(format='novel-workbench-v1', books=[dict(id='b', title='旧书')],
                                       docs=[dict(id='c', bookId='b', kind='chapter', title='第十二章 雨夜', content='正文')]))
        self.assertEqual(batches2[0]['docs'][0]['number'], 12)

    def test_local_backup_duplicate_numbers_rejected(self):
        raw = dict(format='writer-companion-v1', books=[dict(id='b', title='重复', settings={})],
                   docs=[dict(id='c1', bookId='b', kind='chapter', title='第十一章 甲', number=11, content='甲'),
                         dict(id='c2', bookId='b', kind='chapter', title='第十二章 乙', number=11, content='乙')])
        with self.assertRaises(LibraryError):
            backup_batches(raw)

    # ---------- F-r3-002：损坏关联整批拒绝并回滚 ----------
    def test_missing_current_source_rejected_and_rolled_back(self):
        book = self.lib.create_book('来源复现')['id']
        chapter = self.chapter(book, 1, '正文一')
        self.lib.save(dict(id='ref', book_id=book, kind='reference', type='knowledge', title='人物已知', content='事实',
                           through=1, confirmed=True, sources=[dict(id=chapter['id'], hash=digest(chapter['content']))]))
        raw = self.lib.backup(self.root / 'relationship-backup.json')
        raw['docs'] = [d for d in raw['docs'] if d['kind'] != 'chapter']
        target = Library(self.root / 'relationship-restore.sqlite3')
        try:
            target.create_book('已有书')
            before = self.tables(target)
            with self.assertRaises(LibraryError):
                self.restore_into(target, raw, digest('relationship'))
            self.assertEqual(self.tables(target), before, '来源缺失时四表都不得变化')
            self.assertEqual(len(target.books()), 1, '不得新增作品')
        finally:
            target.close()

    def test_missing_draft_source_hash_rejected_and_rolled_back(self):
        book = self.lib.create_book('草稿来源')['id']
        chapter = self.chapter(book, 1, '正文一')
        self.lib.save(dict(id='ref', book_id=book, kind='reference', type='knowledge', title='人物已知', content='事实',
                           through=1, confirmed=True, sources=[dict(id=chapter['id'], hash=digest(chapter['content']))]))
        self.lib.save_draft(book, chapter['id'], 'memory', '{"references":[]}',
                            dict(source_hashes={chapter['id']: digest(chapter['content'])}, source_numbers=[1], through=1))
        raw = self.lib.backup(self.root / 'hash-backup.json')
        raw['docs'] = [d for d in raw['docs'] if d['id'] != chapter['id']]
        target = Library(self.root / 'hash-restore.sqlite3')
        try:
            before = self.tables(target)
            with self.assertRaises(LibraryError):
                self.restore_into(target, raw, digest('hash'))
            self.assertEqual(self.tables(target), before)
        finally:
            target.close()

    def test_cross_book_source_reference_rejected(self):
        a = self.lib.create_book('甲')['id']; b = self.lib.create_book('乙')['id']
        other = self.chapter(b, 1, '乙的正文')
        raw = dict(format='writer-companion-v1', books=[dict(id='a', title='甲', settings={})],
                   docs=[dict(id='ref', bookId='a', kind='reference', type='knowledge', title='跨书资料', content='内容',
                              through=1, sources=[dict(id=other['id'], hash=digest(other['content']))])])
        payload = dict(raw, docs=raw['docs'])
        target = Library(self.root / 'cross-restore.sqlite3')
        try:
            before = self.tables(target)
            with self.assertRaises(LibraryError):
                self.restore_into(target, payload, digest('cross'))
            self.assertEqual(self.tables(target), before)
        finally:
            target.close()

    def test_source_pointing_at_another_book_inside_same_backup_rejected(self):
        # 备份里同时含甲、乙两书：甲的资料来源不能指向乙的正文，即使该文稿在备份中存在。
        raw = dict(format='writer-companion-v1',
                   books=[dict(id='a', title='甲', settings={}), dict(id='b', title='乙', settings={})],
                   docs=[dict(id='a-ch', bookId='a', kind='chapter', title='第1章', number=1, content='甲的正文'),
                         dict(id='b-ch', bookId='b', kind='chapter', title='第1章', number=1, content='乙的正文'),
                         dict(id='a-ref', bookId='a', kind='reference', type='knowledge', title='甲资料', content='内容',
                              through=1, sources=[dict(id='b-ch', hash=digest('乙的正文'))])])
        target = Library(self.root / 'cross-inside.sqlite3')
        try:
            before = self.tables(target)
            with self.assertRaises(LibraryError):
                self.restore_into(target, raw, digest('cross-inside'))
            self.assertEqual(self.tables(target), before, '跨作品来源必须整批拒绝')
        finally:
            target.close()

    def test_draft_target_in_another_book_rejected(self):
        raw = dict(format='writer-companion-v1',
                   books=[dict(id='a', title='甲', settings={}), dict(id='b', title='乙', settings={})],
                   docs=[dict(id='b-ch', bookId='b', kind='chapter', title='第1章', number=1, content='乙的正文'),
                         dict(id='a-draft', bookId='a', kind='draft', title='草稿', content='内容', mode='continue',
                              target_id='b-ch', sources=[], source_hashes={})])
        target = Library(self.root / 'cross-draft.sqlite3')
        try:
            before = self.tables(target)
            with self.assertRaises(LibraryError):
                self.restore_into(target, raw, digest('cross-draft'))
            self.assertEqual(self.tables(target), before)
        finally:
            target.close()

    def test_historical_cross_book_source_rejected(self):
        doc = dict(id='a-ref', bookId='a', kind='reference', type='knowledge', title='甲资料', content='旧内容',
                   through=1, sources=[dict(id='b-ch', hash='h')])
        raw = dict(format='writer-companion-v1', books=[dict(id='a', title='甲', settings={}), dict(id='b', title='乙', settings={})],
                   docs=[dict(id='a-ref', bookId='a', kind='reference', type='knowledge', title='甲资料', content='内容', through=1, sources=[]),
                         dict(id='b-ch', bookId='b', kind='chapter', title='第1章', number=1, content='乙的正文')],
                   versions=[dict(doc=doc, saved_at='2026-10-08T00:00:00+00:00')])
        target = Library(self.root / 'cross-history.sqlite3')
        try:
            before = self.tables(target)
            with self.assertRaises(LibraryError):
                self.restore_into(target, raw, digest('cross-history'))
            self.assertEqual(self.tables(target), before)
        finally:
            target.close()

    def test_failure_in_later_book_rolls_back_earlier_book(self):
        good = dict(id='g', title='好作品', settings={},
                    docs=[dict(id='gc', bookId='g', kind='chapter', title='第1章', number=1, content='正文')], versions=[])
        # 第二本作品的资料引用了本备份中不存在的正文来源：整批必须回滚，第一本也不能留下。
        bad = dict(id='x', title='坏作品', settings={},
                   docs=[dict(id='xc', bookId='x', kind='chapter', title='第1章', number=1, content='正文'),
                         dict(id='xr', bookId='x', kind='reference', title='坏资料', content='内容', type='knowledge',
                              through=1, sources=[dict(id='缺失的正文', hash=digest('x'))])], versions=[])
        other = Library(self.root / 'rollback-target.sqlite3')
        try:
            other.create_book('已有')
            before = self.tables(other)
            with self.assertRaises(LibraryError):
                other.import_batches([good, bad], dict(format='writer-companion-v1'), digest('multi'))
            self.assertEqual(self.tables(other), before, '后段失败时前段作品也必须回滚')
            self.assertEqual(len(other.books()), 1)
        finally:
            other.close()

    def test_failure_in_later_doc_rolls_back_earlier_doc(self):
        other = Library(self.root / 'rollback-doc.sqlite3')
        try:
            before = self.tables(other)
            with self.assertRaises(LibraryError):
                other.import_batches([dict(id='b', title='作品', settings={},
                                           docs=[dict(id='d1', bookId='b', kind='chapter', title='第1章', number=1, content='正文'),
                                                 dict(id='d2', bookId='b', kind='reference', title='坏资料', content='内容',
                                                      type='knowledge', through=1, sources=[dict(id='不存在', hash='h')])],
                                           versions=[])], dict(format='writer-companion-v1'), digest('doc-multi'))
            self.assertEqual(self.tables(other), before)
        finally:
            other.close()

    # ---------- F-r3-003：原始导入档案随完整备份恢复 ----------
    def test_archive_fingerprint_restored_and_retry_idempotent(self):
        raw = self.archive_raw()
        fp = digest(json.dumps(raw, ensure_ascii=False, sort_keys=True))
        source = Library(self.root / 'archive-source.sqlite3')
        try:
            source.import_batches(backup_batches(raw), raw, fp)
            whole = source.backup(self.root / 'archive-backup.json')
        finally:
            source.close()
        target = Library(self.root / 'archive-restore.sqlite3')
        try:
            self.restore_into(target, whole, digest(json.dumps(whole, ensure_ascii=False, sort_keys=True)))
            before = len(target.books())
            self.assertEqual(before, 1)
            self.assertTrue(target.db.execute('SELECT 1 FROM imports WHERE fingerprint=?', (fp,)).fetchone(),
                            '原始导入指纹必须随完整备份恢复')
            ids, fresh = target.import_batches(backup_batches(raw), raw, fp)
            self.assertFalse(fresh, '恢复后重试同一份原始JSON不得再创建作品')
            self.assertEqual(len(target.books()), before)
            self.assertEqual(len(ids), 1)
            self.assertEqual({b['title'] for b in target.books()}, {'Source'})
            # 重新备份再恢复仍幂等
            second = target.backup(self.root / 'archive-backup-2.json')
            third = Library(self.root / 'archive-restore-2.sqlite3')
            try:
                self.restore_into(third, second, digest(json.dumps(second, ensure_ascii=False, sort_keys=True)))
                self.assertEqual(len(third.books()), 1)
                self.assertTrue(third.db.execute('SELECT 1 FROM imports WHERE fingerprint=?', (fp,)).fetchone())
            finally:
                third.close()
        finally:
            target.close()

    def test_whole_backup_restore_is_idempotent(self):
        raw = self.archive_raw()
        source = Library(self.root / 'idem-source.sqlite3')
        try:
            source.import_batches(backup_batches(raw), raw, digest('idem-orig'))
            whole = source.backup(self.root / 'idem-backup.json')
        finally:
            source.close()
        target = Library(self.root / 'idem-restore.sqlite3')
        try:
            fp = digest(json.dumps(whole, ensure_ascii=False, sort_keys=True))
            ids1, fresh1 = self.restore_into(target, whole, fp)
            ids2, fresh2 = self.restore_into(target, whole, fp)
            self.assertTrue(fresh1); self.assertFalse(fresh2)
            self.assertEqual(ids1, ids2); self.assertEqual(len(target.books()), 1)
        finally:
            target.close()

    # ---------- F-r3-004：整批预览过期即拒绝 ----------
    def test_stale_unchanged_entry_rejects_whole_plan(self):
        book = self.lib.create_book('过期复现')['id']
        first = self.chapter(book, 1, '正文一')
        plan = self.lib.preview_sync(book, [first, dict(kind='chapter', title='第2章', number=2, content='正文二', part='第二部分')])
        self.assertEqual([op['action'] for op in plan['ops']], ['unchanged', 'added'])
        self.lib.save({**self.lib.doc(first['id']), 'content': '预览后修改'})
        before = self.tables(self.lib)
        with self.assertRaises(Conflict):
            self.lib.apply_sync(plan)
        self.assertEqual(self.tables(self.lib), before, '拒绝时四表都不得变化，新增章2不得写入')
        self.assertEqual(len(self.lib.docs(book, 'chapter')), 1)
        self.assertEqual(self.lib.doc(first['id'])['content'], '预览后修改', '作者更新后的正文必须保留')
        # 重新预览后可成功
        fresh = self.lib.preview_sync(book, [self.lib.doc(first['id']), dict(kind='chapter', title='第2章', number=2, content='正文二', part='第二部分')])
        self.assertEqual(self.lib.apply_sync(fresh), 1)
        self.assertEqual(len(self.lib.docs(book, 'chapter')), 2)

    def test_stale_reference_entry_rejects_whole_plan(self):
        book = self.lib.create_book('资料过期')['id']
        ref = self.lib.save(dict(id='r', book_id=book, kind='reference', title='人物已知', content='旧内容', type='knowledge', through=1, part='', confirmed=True, revision=-1))
        plan = self.lib.preview_sync(book, [dict(kind='reference', title='人物已知', content='旧内容', type='knowledge', through=1, part='')])
        self.assertEqual(plan['ops'][0]['action'], 'unchanged')
        self.lib.save({**self.lib.doc(ref['id']), 'content': '作者改过'})
        before = self.tables(self.lib)
        with self.assertRaises(Conflict):
            self.lib.apply_sync(plan)
        self.assertEqual(self.tables(self.lib), before)

    def test_unchanged_entries_do_not_add_versions(self):
        book = self.lib.create_book('未变化')['id']
        chapter = self.chapter(book, 1, '正文一')
        before = len(self.lib.versions(chapter['id']))
        plan = self.lib.preview_sync(book, [self.lib.doc(chapter['id'])])
        self.assertEqual(self.lib.apply_sync(plan), 0)
        self.assertEqual(len(self.lib.versions(chapter['id'])), before, '未变化条目不得产生新历史版本')
        self.assertEqual(self.lib.doc(chapter['id'])['content'], '正文一')

    def test_plan_for_other_book_rejected(self):
        a = self.lib.create_book('甲')['id']; b = self.lib.create_book('乙')['id']
        chapter = self.chapter(a, 1, '甲的正文')
        plan = self.lib.preview_sync(a, [self.lib.doc(chapter['id'])])
        plan['book_id'] = b
        before = self.tables(self.lib)
        with self.assertRaises(LibraryError):
            self.lib.apply_sync(plan)
        self.assertEqual(self.tables(self.lib), before)


if __name__ == '__main__':
    unittest.main()
