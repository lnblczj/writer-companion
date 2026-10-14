"""Capacity contract uses artificial content and temporary files only."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import library
from library import Library, LibraryError, atomic_json, read_json, digest
from imports import backup_batches


class BackupCapacityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.path = self.folder / 'backup.json'

    def test_multibyte_byte_boundary_and_final_newline(self):
        payload = {'正文': '汉字\n引号"'}
        size = len((json.dumps(payload, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))
        with patch.object(library, 'JSON_MAX_BYTES', size):
            atomic_json(self.path, payload)
            self.assertEqual(self.path.stat().st_size, size)
            self.assertEqual(read_json(self.path), payload)
        previous = self.path.read_bytes()
        with patch.object(library, 'JSON_MAX_BYTES', size - 1):
            with self.assertRaises(LibraryError):
                atomic_json(self.path, payload)
            with self.assertRaises(LibraryError):
                read_json(self.path)
        self.assertEqual(self.path.read_bytes(), previous)
        self.assertEqual(list(self.folder.iterdir()), [self.path])

    def test_oversize_new_output_is_not_created(self):
        with patch.object(library, 'JSON_MAX_BYTES', 30):
            with self.assertRaises(LibraryError):
                atomic_json(self.path, {'text': '文' * 100})
        self.assertFalse(self.path.exists())
        self.assertFalse(list(self.folder.iterdir()))

    def test_failure_preserves_old_file_and_removes_temp(self):
        atomic_json(self.path, {'old': True})
        previous = self.path.read_bytes()
        for operation in ['fsync', 'replace']:
            with self.subTest(operation=operation):
                with patch.object(library.os, operation, side_effect=OSError('injected failure')):
                    with self.assertRaises(OSError):
                        atomic_json(self.path, {'new': True})
                self.assertEqual(self.path.read_bytes(), previous)
                self.assertEqual(list(self.folder.iterdir()), [self.path])

    def test_serialization_failure_preserves_old_file(self):
        atomic_json(self.path, {'old': True})
        previous = self.path.read_bytes()
        with self.assertRaises(TypeError):
            atomic_json(self.path, {'bad': object()})
        self.assertEqual(self.path.read_bytes(), previous)
        self.assertEqual(list(self.folder.iterdir()), [self.path])

    def test_bom_and_invalid_json(self):
        self.path.write_text('{"正文":"甲"}', encoding='utf-8-sig')
        self.assertEqual(read_json(self.path), {'正文': '甲'})
        self.path.write_bytes(b'{broken')
        with self.assertRaises(LibraryError):
            read_json(self.path)

    def test_actual_bytes_rechecked_after_stat(self):
        self.path.write_text('"' + 'x' * 100 + '"', encoding='utf-8')
        class SmallStat:
            st_size = 1
        with patch.object(library, 'JSON_MAX_BYTES', 10), patch.object(Path, 'stat', return_value=SmallStat()):
            with self.assertRaises(LibraryError):
                read_json(self.path)

    def test_real_backup_larger_than_32_mib_restores_and_retries(self):
        source = Library(self.folder / 'source.sqlite3')
        self.addCleanup(source.close)
        book = source.create_book('容量测试作品')
        # Three UTF-8 bytes per character: the actual file exceeds the old limit.
        body = '甲' * (12 * 1024 * 1024)
        source.save(dict(id='c1', book_id=book['id'], kind='chapter', title='第1章 容量测试', number=1, part='第一卷', content=body, revision=-1))
        source.backup(self.path)
        self.assertGreater(self.path.stat().st_size, 32 * 1024 * 1024)
        self.assertLessEqual(self.path.stat().st_size, library.JSON_MAX_BYTES)
        source.close()
        raw = read_json(self.path)
        dest = Library(self.folder / 'restore.sqlite3')
        try:
            fingerprint = digest(json.dumps(raw, ensure_ascii=False, sort_keys=True))
            ids, fresh = dest.import_batches(backup_batches(raw), raw, fingerprint)
            self.assertTrue(fresh)
            self.assertEqual(dest.docs(ids[0], 'chapter')[0]['content'], body)
            again, fresh = dest.import_batches(backup_batches(raw), raw, fingerprint)
            self.assertEqual(again, ids)
            self.assertFalse(fresh)
            self.assertEqual(len(dest.books()), 1)
        finally:
            dest.close()
        reopened = Library(self.folder / 'restore.sqlite3')
        try:
            self.assertEqual(reopened.docs(ids[0], 'chapter')[0]['content'], body)
        finally:
            reopened.close()


if __name__ == '__main__':
    unittest.main()
