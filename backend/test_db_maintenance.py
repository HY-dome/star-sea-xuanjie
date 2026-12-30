import sqlite3
import tempfile
import unittest
from pathlib import Path
from db_maintenance import backup_database, restore_database, verify_database

class DatabaseMaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / "main.sqlite3"
        with sqlite3.connect(self.db) as conn:
            conn.execute("CREATE TABLE sample(value TEXT)")
            conn.execute("INSERT INTO sample VALUES('original')")

    def tearDown(self):
        self.tmp.cleanup()

    def test_backup_and_verify(self):
        backup = self.root / "backup.sqlite3"
        result = backup_database(self.db, backup)
        self.assertTrue(result["created"])
        self.assertTrue(verify_database(backup)["valid"])

    def test_restore_replaces_database_atomically(self):
        backup = self.root / "backup.sqlite3"
        backup_database(self.db, backup)
        with sqlite3.connect(self.db) as conn:
            conn.execute("UPDATE sample SET value='changed'")
        result = restore_database(backup, self.db)
        self.assertTrue(result["restored"])
        with sqlite3.connect(self.db) as conn:
            self.assertEqual(conn.execute("SELECT value FROM sample").fetchone()[0], "original")

    def test_corrupt_backup_is_rejected_without_touching_target(self):
        bad = self.root / "bad.sqlite3"
        bad.write_bytes(b"not a sqlite database")
        with self.assertRaises(ValueError):
            restore_database(bad, self.db)
        with sqlite3.connect(self.db) as conn:
            self.assertEqual(conn.execute("SELECT value FROM sample").fetchone()[0], "original")

    def test_same_file_backup_is_rejected(self):
        with self.assertRaises(ValueError):
            backup_database(self.db, self.db)

if __name__ == "__main__":
    unittest.main()
