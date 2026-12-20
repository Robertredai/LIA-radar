import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import db
from app.collectors import ensure_defaults
from app.collectors.runner import import_items
from app.collectors.jobtech import QUERIES, queries_for_custom_terms


class CollectorSkipBreakdownTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.patch = patch.object(db, "DB_PATH", Path(self.temp_dir.name) / "test.db")
        self.patch.start()
        db.init_db()
        ensure_defaults()

    def tearDown(self):
        self.patch.stop()
        self.temp_dir.cleanup()

    def test_url_variants_are_deduplicated_and_job_dates_are_retained(self):
        first = {
            "title": "LIA SOC Analyst", "description": "LIA placement in SOC and SIEM.",
            "url": "https://EXAMPLE.test/job/1/?utm_source=newsletter#details",
            "publication_date": "2026-11-02", "application_deadline": "2026-12-30",
        }
        second = {
            "title": "LIA SOC Analyst", "description": "LIA placement in SOC and SIEM.",
            "url": "https://example.test/job/1?fbclid=tracking",
        }
        self.assertEqual(import_items([first], "Test source"), (1, 0, 0))
        self.assertEqual(import_items([second], "Test source"), (0, 1, 0))
        with db.get_connection() as conn:
            row = conn.execute("SELECT normalized_url,published_at,deadline_date FROM opportunities WHERE title=?", (first["title"],)).fetchone()
            self.assertEqual(row["normalized_url"], "https://example.test/job/1")
            self.assertEqual(row["published_at"], "2026-11-02")
            self.assertEqual(row["deadline_date"], "2026-12-30")

    def test_rss_import_requires_lia_signal_in_the_headline(self):
        items = [
            {"title": "Security Strategist", "description": "Our careers page also lists internships and LIA."},
            {"title": "LIA Security Analyst", "description": "Security operations and SIEM."},
        ]
        self.assertEqual(import_items(items, "RSS: Google News"), (1, 0, 1))
        with db.get_connection() as conn:
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) FROM opportunities WHERE title='Security Strategist'"
            ).fetchone()[0], 0)

    def test_custom_words_add_bounded_jobtech_queries(self):
        queries = queries_for_custom_terms({"blue": ["digital forensics", "SIEM"], "red": ["binary testing"], "other": [], "lia": [], })
        self.assertEqual(queries[:len(QUERIES)], QUERIES)
        self.assertEqual(queries[len(QUERIES):], ["binary testing"])

    def test_import_counts_new_duplicates_and_irrelevant_separately(self):
        items = [
            {"title": "LIA SOC Analyst", "description": "LIA placement in SOC and SIEM.", "url": "https://example.test/job/1"},
            {"title": "LIA SOC Analyst", "description": "LIA placement in SOC and SIEM.", "url": "https://example.test/job/1"},
            {"title": "HR Student", "description": "A role in a company with a SOC."},
            {"title": "", "description": "No title"},
        ]
        counts = import_items(items, "Test source")
        self.assertEqual(counts, (1, 1, 2))
        with db.get_connection() as conn:
            row = conn.execute("SELECT title,description FROM opportunities WHERE url=?", ("https://example.test/job/1",)).fetchone()
            self.assertEqual(row["title"], "LIA SOC Analyst")
            self.assertEqual(row["description"], "")


if __name__ == "__main__":
    unittest.main()
