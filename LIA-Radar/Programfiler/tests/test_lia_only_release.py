import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import db
from app.collectors import DEFAULT_FEEDS, ensure_defaults


class LIAOnlyReleaseMigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.patch = patch.object(db, "DB_PATH", Path(self.temp_dir.name) / "release.db")
        self.patch.start()
        db.init_db()

    def tearDown(self):
        self.patch.stop()
        self.temp_dir.cleanup()

    def test_one_time_cleanup_removes_junior_records_and_keeps_lia_and_company_data(self):
        with db.get_connection() as conn:
            company_id = conn.execute(
                "INSERT INTO companies (name,normalized_name) VALUES ('Keep Co','keep co')"
            ).lastrowid
            conn.execute(
                """INSERT INTO opportunities (title,opportunity_type,content_hash)
                   VALUES ('Old junior post','Juniorjobb',?)""",
                (hashlib.sha256(b"junior").hexdigest(),),
            )
            conn.execute(
                """INSERT INTO opportunities (title,opportunity_type,content_hash)
                   VALUES ('Keep LIA post','LIA / Praktik',?)""",
                (hashlib.sha256(b"lia").hexdigest(),),
            )
            conn.execute(
                "INSERT INTO settings (key,value) VALUES ('keywords_custom_junior','trainee')"
            )
            conn.execute(
                "INSERT INTO feeds (name,url) VALUES ('Google News – Junior SOC','https://example.test/junior.rss')"
            )
            conn.execute(
                "INSERT INTO feeds (name,url) VALUES (?,?)",
                (DEFAULT_FEEDS[0][0], "https://example.test/old-lia-junior.rss"),
            )
            conn.execute(
                """INSERT INTO opportunities (title,source,opportunity_type,content_hash)
                   VALUES ('Säkerhetsstrateg Medicinsk service','JobTech API','LIA / Praktik',?)""",
                (hashlib.sha256(b"old regular role").hexdigest(),),
            )
            conn.execute(
                """INSERT INTO opportunities (title,source,opportunity_type,content_hash)
                   VALUES ('User-entered role','Manuell','LIA / Praktik',?)""",
                (hashlib.sha256(b"manual preserved").hexdigest(),),
            )
            conn.execute(
                """INSERT INTO opportunities (title,source,url,opportunity_type,content_hash)
                   VALUES ('Specific regular job','Manuell','https://arbetsformedlingen.se/platsbanken/annonser/31859058','LIA / Praktik',?)""",
                (hashlib.sha256(b"specific regular job").hexdigest(),),
            )
            conn.execute(
                """INSERT INTO job_source_candidates
                   (title,source_name,source_url,description,category,opportunity_type,content_hash)
                   VALUES (?,?,?,?,?,?,?)""",
                ("Regular security analyst", "Career page", "https://example.test/job",
                 "Om arbetsgivaren\\nVåra LIA-sidor finns här.\\nArbetsuppgifter\\nArbeta med informationssäkerhet.",
                 "Övrig IT-säkerhet", "LIA / Praktik", hashlib.sha256(b"candidate").hexdigest()),
            )
            conn.commit()

        ensure_defaults()

        with db.get_connection() as conn:
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) FROM opportunities WHERE opportunity_type='Juniorjobb'"
            ).fetchone()[0], 0)
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) FROM opportunities WHERE title='Keep LIA post' AND opportunity_type='LIA / Praktik'"
            ).fetchone()[0], 1)
            self.assertIsNone(conn.execute(
                "SELECT id FROM opportunities WHERE title='Säkerhetsstrateg Medicinsk service'"
            ).fetchone())
            self.assertIsNotNone(conn.execute(
                "SELECT id FROM opportunities WHERE title='User-entered role'"
            ).fetchone())
            self.assertIsNone(conn.execute(
                "SELECT id FROM opportunities WHERE title='Specific regular job'"
            ).fetchone())
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) FROM job_source_candidates WHERE title='Regular security analyst'"
            ).fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM companies WHERE id=?", (company_id,)).fetchone()[0], 1)
            self.assertIsNone(conn.execute(
                "SELECT value FROM settings WHERE key='keywords_custom_junior'"
            ).fetchone())
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) FROM feeds WHERE lower(name) LIKE '%junior%'"
            ).fetchone()[0], 0)
            current_url = conn.execute(
                "SELECT url FROM feeds WHERE name=?", (DEFAULT_FEEDS[0][0],)
            ).fetchone()[0]
            self.assertEqual(current_url, DEFAULT_FEEDS[0][1])


if __name__ == "__main__":
    unittest.main()
