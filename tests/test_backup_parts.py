import tempfile
import unittest
from pathlib import Path

from imports import backup_batches, part_title
from library import Library, digest


class BackupPartTests(unittest.TestCase):
    def test_global_reference_scope_and_history_survive_restore(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Library(Path(folder) / 'source.sqlite3')
            restored = Library(Path(folder) / 'restored.sqlite3')
            try:
                book = source.create_book('分卷测试')
                old = source.save(dict(id='ref', book_id=book['id'], kind='reference',
                                       title='全书总纲', type='world', part='',
                                       content='旧总纲', revision=-1))
                source.save({**old, 'content': '新总纲'})
                raw = source.backup(Path(folder) / 'backup.json')
                ids, fresh = restored.import_batches(backup_batches(raw), raw, digest('scope'))
                self.assertTrue(fresh)
                ref = restored.docs(ids[0], 'reference')[0]
                self.assertEqual(ref['part'], '')
                self.assertEqual(restored.versions(ref['id'])[0]['doc']['part'], '')
                self.assertEqual(part_title({}, {}), '第一部分')
                self.assertEqual(part_title({'part': '', 'partId': 'p'}, {'p': '第二部分'}), '第二部分')
            finally:
                source.close()
                restored.close()
