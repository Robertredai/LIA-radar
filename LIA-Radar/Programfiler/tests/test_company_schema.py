"""Regression tests for the additive company-register database migration."""
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import db


STEP1_COMPANY_SCHEMA = """
CREATE TABLE companies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    normalized_name TEXT NOT NULL,
    website TEXT,
    normalized_website TEXT,
    location TEXT,
    county TEXT,
    latitude REAL,
    longitude REAL,
    coordinate_precision TEXT,
    coordinate_source TEXT,
    notes TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE company_discoveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id INTEGER REFERENCES companies(id) ON DELETE SET NULL,
    source_name TEXT,
    source_url TEXT,
    status TEXT NOT NULL,
    published_date TEXT,
    deadline_date TEXT,
    start_date TEXT,
    end_date TEXT,
    contact TEXT,
    summary TEXT,
    notes TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE company_discovery_categories (
    discovery_id INTEGER NOT NULL REFERENCES company_discoveries(id) ON DELETE CASCADE,
    category TEXT NOT NULL,
    PRIMARY KEY (discovery_id, category)
);
INSERT INTO companies (name, normalized_name) VALUES ('Old profile', 'old profile');
INSERT INTO company_discoveries (company_id, status, summary)
VALUES (1, 'historical_signal', 'Existing saved signal');
"""


LEGACY_SCHEMA = """
CREATE TABLE opportunities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    company TEXT,
    url TEXT,
    source TEXT NOT NULL DEFAULT 'Manuell',
    description TEXT,
    location TEXT,
    category TEXT,
    relevance_score INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'Ny',
    flagged INTEGER NOT NULL DEFAULT 0,
    content_hash TEXT UNIQUE,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
INSERT INTO opportunities (title, company, source, category)
VALUES ('Befintlig SOC-praktik', 'Exempelbolag', 'Manuell', 'Blue Team');
"""


class _ClosingTestConnection(sqlite3.Connection):
    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


class CompanySchemaMigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test.db"
        self.db_path.touch()
        self.db_path_patch = patch.object(db, "DB_PATH", self.db_path)
        self.db_path_patch.start()

    def tearDown(self):
        self.db_path_patch.stop()
        self.temp_dir.cleanup()

    def connect(self):
        conn = sqlite3.connect(self.db_path, factory=_ClosingTestConnection)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def test_migrates_legacy_database_without_losing_opportunities(self):
        with self.connect() as conn:
            conn.executescript(LEGACY_SCHEMA)

        db.init_db()
        db.init_db()  # Migration must be safe to run repeatedly.

        with self.connect() as conn:
            cols = {row["name"] for row in conn.execute("PRAGMA table_info(opportunities)")}
            self.assertTrue({"is_seed", "opportunity_type", "company_id", "deleted_at", "normalized_url", "published_at", "deadline_date"}.issubset(cols))
            monitor_cols = {row["name"] for row in conn.execute("PRAGMA table_info(company_monitoring)")}
            self.assertIn("last_error", monitor_cols)
            indexes = {row["name"] for row in conn.execute("PRAGMA index_list(opportunities)")}
            self.assertIn("idx_opportunities_normalized_url", indexes)
            indexes = {row["name"] for row in conn.execute("PRAGMA index_list(opportunities)")}
            self.assertIn("idx_opportunities_deleted_type", indexes)
            old_row = conn.execute(
                "SELECT title, company, category, company_id, is_seed "
                "FROM opportunities WHERE id = 1"
            ).fetchone()
            self.assertEqual(old_row["title"], "Befintlig SOC-praktik")
            self.assertEqual(old_row["company"], "Exempelbolag")
            self.assertEqual(old_row["category"], "Blue Team")
            self.assertIsNone(old_row["company_id"])
            self.assertEqual(old_row["is_seed"], 0)

            tables = {row["name"] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )}
            self.assertTrue({
                "companies", "company_discoveries", "company_discovery_categories"
            }.issubset(tables))

    def test_migrates_step1_company_tables_without_losing_saved_signal(self):
        with self.connect() as conn:
            conn.executescript(STEP1_COMPANY_SCHEMA)

        db.init_db()
        backups = list(self.db_path.parent.glob("test.pre-migration-*.db"))
        self.assertEqual(len(backups), 1)
        backup = sqlite3.connect(backups[0])
        try:
            check = backup.execute("PRAGMA integrity_check").fetchone()[0]
            self.assertEqual(check, "ok")
            self.assertEqual(backup.execute("SELECT name FROM companies WHERE id=1").fetchone()[0], "Old profile")
            backup_columns = {row[1] for row in backup.execute("PRAGMA table_info(companies)")}
            self.assertNotIn("street_address", backup_columns)
        finally:
            backup.close()
        with self.connect() as conn:
            company_cols = {row["name"] for row in conn.execute("PRAGMA table_info(companies)")}
            self.assertTrue({"street_address", "contact_name", "contact_role", "contact_email", "contact_phone"}.issubset(company_cols))
            saved_company = conn.execute("SELECT name FROM companies WHERE id=1").fetchone()
            self.assertEqual(saved_company["name"], "Old profile")
            cols = {row["name"] for row in conn.execute(
                "PRAGMA table_info(company_discoveries)"
            )}
            self.assertTrue({
                "title", "opportunity_type", "company_website", "location", "county"
            }.issubset(cols))
            saved = conn.execute(
                "SELECT company_id, status, summary, title, opportunity_type "
                "FROM company_discoveries WHERE id = 1"
            ).fetchone()
            self.assertEqual(saved["company_id"], 1)
            self.assertEqual(saved["status"], "historical_signal")
            self.assertEqual(saved["summary"], "Existing saved signal")
            self.assertIsNone(saved["title"])
            self.assertIsNone(saved["opportunity_type"])

    def test_compact_opportunity_copy_migration_backups_then_clears_descriptions(self):
        db.init_db()
        with self.connect() as conn:
            conn.execute(
                """INSERT INTO opportunities
                   (title,company,source,category,opportunity_type,description,content_hash)
                   VALUES ('LIA SOC', 'Test AB', 'Test', 'Blue Team', 'LIA / Praktik', 'Long source ad copy', 'compact-copy-test')"""
            )
            conn.execute("DELETE FROM settings WHERE key='compact_opportunity_copy_v1'")
            conn.commit()

        db.init_db()
        backups = list(self.db_path.parent.glob("test.pre-migration-*.db"))
        self.assertEqual(len(backups), 1)
        backup = sqlite3.connect(backups[0])
        try:
            self.assertEqual(backup.execute(
                "SELECT description FROM opportunities WHERE content_hash='compact-copy-test'"
            ).fetchone()[0], "Long source ad copy")
            self.assertEqual(backup.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        finally:
            backup.close()
        with self.connect() as conn:
            row = conn.execute(
                "SELECT description,notes FROM opportunities WHERE content_hash='compact-copy-test'"
            ).fetchone()
            self.assertEqual(row["description"], "")
            self.assertEqual(row["notes"], "")
            self.assertEqual(conn.execute(
                "SELECT value FROM settings WHERE key='compact_opportunity_copy_v1'"
            ).fetchone()[0], "1")

    def test_linked_opportunity_and_discovery_survive_company_removal(self):
        db.init_db()
        with self.connect() as conn:
            company_id = conn.execute(
                "INSERT INTO companies (name, normalized_name, location, county) "
                "VALUES (?, ?, ?, ?)",
                ("Test AB", "test ab", "Stockholm", "Stockholms län"),
            ).lastrowid
            discovery_id = conn.execute(
                "INSERT INTO company_discoveries "
                "(company_id, status, summary) VALUES (?, ?, ?)",
                (company_id, "historical_signal", "Äldre SOC-signal"),
            ).lastrowid
            conn.execute(
                "INSERT INTO company_discovery_categories (discovery_id, category) "
                "VALUES (?, ?)",
                (discovery_id, "Blue Team"),
            )
            conn.execute(
                "INSERT INTO opportunities (title, company_id) VALUES (?, ?)",
                ("Junior SOC", company_id),
            )
            conn.execute("DELETE FROM companies WHERE id = ?", (company_id,))

            opportunity = conn.execute(
                "SELECT company_id FROM opportunities WHERE title = 'Junior SOC'"
            ).fetchone()
            discovery = conn.execute(
                "SELECT company_id, status FROM company_discoveries WHERE id = ?",
                (discovery_id,),
            ).fetchone()
            category_count = conn.execute(
                "SELECT COUNT(*) FROM company_discovery_categories WHERE discovery_id = ?",
                (discovery_id,),
            ).fetchone()[0]

            self.assertIsNone(opportunity["company_id"])
            self.assertIsNone(discovery["company_id"])
            self.assertEqual(discovery["status"], "historical_signal")
            self.assertEqual(category_count, 1)

    def test_category_status_and_coordinate_constraints(self):
        db.init_db()
        with self.connect() as conn:
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO company_discoveries (status) VALUES ('open')"
                )
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO companies (name, normalized_name, latitude) "
                    "VALUES ('Test', 'test', 59.3)"
                )
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO companies (name, normalized_name, latitude, longitude) "
                    "VALUES ('Test', 'test', 95, 18)"
                )
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO company_discovery_categories (discovery_id, category) "
                    "VALUES (999, 'Blue Team')"
                )

            company_id = conn.execute(
                "INSERT INTO companies (name, normalized_name) VALUES ('Test', 'test')"
            ).lastrowid
            discovery_id = conn.execute(
                "INSERT INTO company_discoveries (company_id, status) "
                "VALUES (?, 'active_opportunity')",
                (company_id,),
            ).lastrowid
            conn.execute(
                "INSERT INTO company_discovery_categories (discovery_id, category) "
                "VALUES (?, 'Red Team')",
                (discovery_id,),
            )
            conn.execute("DELETE FROM company_discoveries WHERE id = ?", (discovery_id,))
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM company_discovery_categories").fetchone()[0],
                0,
            )


if __name__ == "__main__":
    unittest.main()
