"""Author review belongs to the saved reference, not an incoming file flag."""
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from context import build_packet
from imports import backup_batches
from library import Library, LibraryError, digest


class SyncReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.lib = Library(self.root / 'library.sqlite3')
        self.book = self.lib.create_book('核对状态测试')['id']
        self.chapter = self.lib.save(dict(
            id='chapter', book_id=self.book, kind='chapter', title='第1章',
            number=1, part='', content='样例正文', revision=-1))

    def tearDown(self):
        self.lib.close()
        self.temp.cleanup()

    def candidate(self, **changes):
        return dict(kind='reference', title='人物已知', type='knowledge',
                    part='', through=1, content='旧事实', **changes)

    def reviewed_reference(self, confirmed=True):
        return self.lib.save(dict(self.candidate(), id='reference',
                                  book_id=self.book, revision=-1,
                                  confirmed=confirmed))

    def test_changed_content_without_file_flag_requires_review_and_retains_history(self):
        old = self.reviewed_reference()
        candidate = self.candidate()
        candidate['content'] = '新的事实'
        plan = self.lib.preview_sync(self.book, [candidate])
        self.assertTrue(self.lib.doc(old['id'])['confirmed'], '预览不能改变已保存状态')
        self.assertFalse(plan['ops'][0]['doc']['confirmed'])
        self.assertEqual(self.lib.apply_sync(plan), 1)
        current = self.lib.doc(old['id'])
        self.assertEqual(current['content'], '新的事实')
        self.assertFalse(current['confirmed'])
        self.assertTrue(self.lib.versions(old['id'])[0]['doc']['confirmed'])
        self.assertEqual(self.lib.versions(old['id'])[0]['doc']['content'], '旧事实')
        packet = build_packet(self.lib, self.book, self.chapter['id'])
        self.assertIn('尚待作者核对', '\n'.join(packet['warnings']))
        self.assertIn('新的事实', packet['text'])

    def test_changed_reference_ignores_incoming_confirmed_true(self):
        old = self.reviewed_reference()
        candidate = self.candidate(confirmed=True)
        candidate['content'] = '新的事实'
        self.lib.apply_sync(self.lib.preview_sync(self.book, [candidate]))
        self.assertFalse(self.lib.doc(old['id'])['confirmed'])

    def test_new_reference_cannot_claim_author_review_from_file(self):
        plan = self.lib.preview_sync(self.book, [self.candidate(confirmed=True)])
        self.assertEqual(plan['ops'][0]['action'], 'added')
        self.lib.apply_sync(plan)
        self.assertFalse(self.lib.docs(self.book, 'reference')[0]['confirmed'])

    def test_unchanged_import_does_not_set_or_clear_saved_review(self):
        for saved, incoming in [(True, False), (False, True)]:
            with self.subTest(saved=saved, incoming=incoming):
                references = self.lib.docs(self.book, 'reference')
                if references:
                    self.lib.save(dict(references[0], confirmed=saved))
                else:
                    self.reviewed_reference(saved)
                before = self.lib.doc('reference')
                versions = self.lib.versions('reference')
                plan = self.lib.preview_sync(self.book, [self.candidate(confirmed=incoming)])
                self.assertEqual(plan['ops'][0]['action'], 'unchanged')
                self.assertEqual(self.lib.apply_sync(plan), 0)
                self.assertEqual(self.lib.doc('reference'), before)
                self.assertEqual(self.lib.versions('reference'), versions)

    def test_changed_scope_requires_fresh_review(self):
        self.reviewed_reference()
        for field, value in [('through', 2), ('part', '第二部分'), ('type', 'characters')]:
            with self.subTest(field=field):
                current = self.lib.doc('reference')
                self.lib.save(dict(current, confirmed=True))
                candidate = dict(self.lib.doc('reference'))
                candidate[field] = value
                plan = self.lib.preview_sync(self.book, [candidate])
                self.assertEqual(plan['ops'][0]['action'], 'updated')
                self.lib.apply_sync(plan)
                self.assertFalse(self.lib.doc('reference')['confirmed'])

    def test_backup_restore_preserves_review_and_updated_history(self):
        self.reviewed_reference()
        candidate = self.candidate()
        candidate['content'] = '新事实待核对'
        self.lib.apply_sync(self.lib.preview_sync(self.book, [candidate]))
        raw = self.lib.backup(self.root / 'backup.json')
        restored = Library(self.root / 'restore.sqlite3')
        try:
            ids, fresh = restored.import_batches(backup_batches(raw), raw, digest('review-backup'))
            self.assertTrue(fresh)
            reference = restored.docs(ids[0], 'reference')[0]
            self.assertEqual(reference['content'], '新事实待核对')
            self.assertFalse(reference['confirmed'])
            self.assertTrue(restored.versions(reference['id'])[0]['doc']['confirmed'])
            self.assertEqual(restored.versions(reference['id'])[0]['doc']['content'], '旧事实')
        finally:
            restored.close()

    def history_backup(self):
        reference = self.reviewed_reference()
        reference = self.lib.save(dict(reference, sources=[dict(
            id=self.chapter['id'], hash=digest(self.chapter['content']))]))
        self.lib.save(dict(reference, content='资料新版本'))
        context = dict(source_hashes={self.chapter['id']: digest(self.chapter['content'])},
                       source_numbers=[1], through=1)
        draft = self.lib.save_draft(self.book, self.chapter['id'], 'memory', '旧草稿', context)
        self.lib.save(dict(draft, content='新草稿'))
        return self.lib.backup(self.root / 'history-backup.json')

    def test_backup_restores_historical_target_and_source_relationships(self):
        raw = self.history_backup()
        restored = Library(self.root / 'restore-history.sqlite3')
        try:
            ids, _ = restored.import_batches(backup_batches(raw), raw, digest('history-backup'))
            chapter = restored.docs(ids[0], 'chapter')[0]
            draft = restored.docs(ids[0], 'draft')[0]
            reference = restored.docs(ids[0], 'reference')[0]
            old_draft = restored.versions(draft['id'])[0]['doc']
            self.assertEqual(old_draft['target_id'], chapter['id'])
            self.assertEqual(old_draft['source_hashes'], {chapter['id']: digest(chapter['content'])})
            self.assertEqual(old_draft['content'], '旧草稿')
            reference_history = restored.versions(reference['id'])[0]['doc']
            self.assertEqual(reference_history['sources'], [dict(
                id=chapter['id'], hash=digest(chapter['content']))])
            self.assertEqual(reference_history['content'], '旧事实')
            self.assertEqual(reference_history['book_id'], ids[0])
            self.assertEqual(old_draft['book_id'], ids[0])
            self.assertEqual(restored.doc(old_draft['target_id'], ids[0])['content'], '样例正文')
        finally:
            restored.close()

    def test_damaged_historical_relationship_rolls_back_entire_import(self):
        raw = self.history_backup()
        batches = backup_batches(raw)
        for relationship in ['target_id', 'sources', 'source_hashes']:
            with self.subTest(relationship=relationship):
                broken = deepcopy(batches)
                history = next(v['doc'] for v in broken[0]['versions']
                               if v['doc']['kind'] == 'draft')
                history[relationship] = {'target_id': 'missing',
                                         'sources': [dict(id='missing', hash='x')],
                                         'source_hashes': {'missing': 'x'}}[relationship]
                restored = Library(self.root / (relationship + '.sqlite3'))
                try:
                    retained = restored.create_book('原有作品')
                    with self.assertRaises(LibraryError):
                        restored.import_batches(broken, raw, digest(relationship))
                    self.assertEqual(restored.books(), [retained])
                    for table in ['docs', 'versions', 'imports']:
                        self.assertEqual(restored.db.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0], 0)
                finally:
                    restored.close()


if __name__ == '__main__':
    unittest.main()
