import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from db_maintenance import backup_database, restore_database, verify_database


@contextmanager
def database_connection(path):
    conn = sqlite3.connect(path)
    try:
        with conn:
            yield conn
    finally:
        conn.close()


class DatabaseMaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / "main.sqlite3"
        with database_connection(self.db) as conn:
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
        with database_connection(self.db) as conn:
            conn.execute("UPDATE sample SET value='changed'")
        result = restore_database(backup, self.db)
        self.assertTrue(result["restored"])
        with database_connection(self.db) as conn:
            self.assertEqual(conn.execute("SELECT value FROM sample").fetchone()[0], "original")

    def test_corrupt_backup_is_rejected_without_touching_target(self):
        bad = self.root / "bad.sqlite3"
        bad.write_bytes(b"not a sqlite database")
        with self.assertRaises(ValueError):
            restore_database(bad, self.db)
        with database_connection(self.db) as conn:
            self.assertEqual(conn.execute("SELECT value FROM sample").fetchone()[0], "original")

    def test_restore_creates_a_pre_restore_safety_copy(self):
        backup = self.root / "backup.sqlite3"
        backup_database(self.db, backup)
        with database_connection(self.db) as conn:
            conn.execute("UPDATE sample SET value='new-current-value'")
        result = restore_database(backup, self.db)
        safety = Path(result["safety_backup"])
        self.assertTrue(safety.is_file())
        with database_connection(safety) as conn:
            self.assertEqual(conn.execute("SELECT value FROM sample").fetchone()[0], "new-current-value")
        with database_connection(self.db) as conn:
            self.assertEqual(conn.execute("SELECT value FROM sample").fetchone()[0], "original")

    def test_backup_refuses_to_overwrite_existing_file(self):
        backup = self.root / "backup.sqlite3"
        backup_database(self.db, backup)
        with self.assertRaises(FileExistsError):
            backup_database(self.db, backup)

    def test_verify_rejects_foreign_key_violations(self):
        broken = self.root / "broken-foreign-key.sqlite3"
        with database_connection(broken) as conn:
            conn.execute("PRAGMA foreign_keys=OFF")
            conn.execute("CREATE TABLE parent(id INTEGER PRIMARY KEY)")
            conn.execute("CREATE TABLE child(parent_id INTEGER REFERENCES parent(id))")
            conn.execute("INSERT INTO child(parent_id) VALUES(99)")
        result = verify_database(broken)
        self.assertFalse(result["valid"])
        self.assertEqual(result["foreign_key_errors"], 1)

    def test_same_file_backup_is_rejected(self):
        with self.assertRaises(ValueError):
            backup_database(self.db, self.db)

if __name__ == "__main__":
    unittest.main()
