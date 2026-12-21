import tempfile
import unittest
from pathlib import Path
import backup


class Integrity(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(setattr, backup, 'ROOT', backup.ROOT)
        root = backup.ROOT = Path(tmp.name)
        (root/'objects').mkdir()
        (root/'known-missing.json').write_text('[]')
        self.key = 'test_key'
        self.file = root/'test_file'
        self.file.write_bytes(b'test')
        self.digest = backup.sha(self.file)
        self.row = [self.key, 4, self.digest, 'avatar', '2026-01-01']

    def test_corruption(self):
        blob = backup.ROOT/'objects'/self.digest
        self.file.rename(blob)
        row = dict(size=4, sha256=self.digest)
        backup.check_blob(row)
        blob.write_bytes(b'fail')
        with self.assertRaises(RuntimeError):
            backup.check_blob(row)

    def test_known_missing_is_exact(self):
        with self.assertRaises(RuntimeError):
            backup.reconcile([self.row], {})
        backup.write_json(backup.ROOT/'known-missing.json',
                          [backup.signature(self.key, self.digest)])
        self.assertEqual(len(backup.reconcile([self.row], {})), 1)
        with self.assertRaises(RuntimeError):
            backup.reconcile([self.row], {self.key: dict(size=4, sha256='0'*64)})
        self.row[0] = 'another'
        with self.assertRaises(RuntimeError):
            backup.reconcile([self.row], {})

    def test_deleted_indexed_snapshot(self):
        (backup.ROOT/'snapshots.log').write_text('postgres 20261216T000000Z absent\n')
        with self.assertRaises(FileNotFoundError):
            backup.verify()

    def test_missing_backup(self):
        (backup.ROOT/'snapshots.log').touch()
        with self.assertRaises(RuntimeError):
            backup.verify()

    def test_manifest_tamper(self):
        (backup.ROOT/'manifest.json').write_text('{}')
        (backup.ROOT/'SHA256').write_text('0'*64)
        with self.assertRaises(RuntimeError):
            backup.manifest(backup.ROOT)


if __name__ == '__main__':
    unittest.main()
