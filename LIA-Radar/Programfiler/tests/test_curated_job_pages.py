"""Curated public job-page configuration and safe URL validation."""
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import create_app, db
from app.collectors import ensure_defaults, job_sources
from app.material_ingest import ExtractionError
from app.routes import _valid_job_page_url


class CuratedJobPageTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_patch = patch.object(db, "DB_PATH", Path(self.temp_dir.name) / "test.db")
        self.db_patch.start()
        self.app = create_app()
        self.app.config.update(TESTING=True)
        self.client = self.app.test_client()

    def tearDown(self):
        self.db_patch.stop()
        self.temp_dir.cleanup()

    def test_additive_source_kind_migration_backs_up_and_preserves_existing_rows(self):
        old_path = Path(self.temp_dir.name) / "older-schema.db"
        with patch.object(db, "DB_PATH", old_path):
            conn = sqlite3.connect(old_path)
            try:
                conn.execute("""CREATE TABLE job_page_sources (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    url TEXT NOT NULL UNIQUE,
                    active INTEGER NOT NULL DEFAULT 1,
                    is_builtin INTEGER NOT NULL DEFAULT 0,
                    last_checked TEXT,
                    last_result TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
                )""")
                conn.execute(
                    "INSERT INTO job_page_sources (name, url) VALUES (?, ?)",
                    ("Existing", "https://example.org/jobs"),
                )
                conn.commit()
            finally:
                conn.close()
            db.init_db()
            with db.get_connection() as conn:
                row = conn.execute(
                    "SELECT name, url, source_kind, auto_import FROM job_page_sources",
                ).fetchone()
                self.assertEqual(tuple(row), ("Existing", "https://example.org/jobs", "listing", 0))
            backups = list(old_path.parent.glob("older-schema.pre-migration-*.db"))
            self.assertEqual(len(backups), 1)
            conn = sqlite3.connect(backups[0])
            try:
                self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                old_row = conn.execute("SELECT name, url FROM job_page_sources").fetchone()
                self.assertEqual(old_row, ("Existing", "https://example.org/jobs"))
            finally:
                conn.close()

    def test_requested_manual_lia_hub_pages_are_saved_and_visible(self):
        expected = {
            "https://praktik.se/praktikplatser/tagg/cybersakerhet":
                "Praktikplatser inom Cybersäkerhet – LIA & praktik",
            "https://securitysolution.se/om-oss/karriar":
                "Karriär – Security Solution Scandinavia AB",
        }
        with db.get_connection() as conn:
            for url, title in expected.items():
                row = conn.execute(
                    "SELECT title,opportunity_type,description FROM opportunities WHERE url=?",
                    (url,),
                ).fetchone()
                self.assertIsNotNone(row)
                self.assertEqual(row["title"], title)
                self.assertEqual(row["opportunity_type"], "LIA / Praktik")
                self.assertIn("inte en verifierad enskild", row["description"])
                source = conn.execute(
                    "SELECT active,auto_import FROM job_page_sources WHERE url=?", (url,)
                ).fetchone()
                self.assertEqual(tuple(source), (1, 1))
        search = self.client.get("/sok?q=Security+Solution")
        self.assertEqual(search.status_code, 200)
        self.assertIn("Karriär – Security Solution Scandinavia AB", search.get_data(as_text=True))
        home = self.client.get("/")
        self.assertIn("Praktikplatser inom Cybersäkerhet", home.get_data(as_text=True))

    def test_failed_curated_source_can_be_retried_without_scanning_other_pages(self):
        with db.get_connection() as conn:
            source_id = conn.execute(
                "INSERT INTO job_page_sources (name,url,source_kind,active,last_result) VALUES (?,?,?,?,?)",
                ("Retry target","https://retry.example/careers","listing",1,"error"),
            ).lastrowid
            conn.commit()
        settings = self.client.get("/installningar").get_data(as_text=True)
        self.assertIn("Försök igen med sidan", settings)
        summary = {"pages_checked": 2, "candidates_found": 1, "errors": []}
        with patch("app.collectors.job_sources.scan_curated_job_pages", return_value=summary) as scan:
            response = self.client.post(
                "/installningar/forsok-igen", data={"source_kind": "job_page", "source_id": str(source_id)}
            )
        self.assertEqual(response.status_code, 302)
        scan.assert_called_once_with(source_ids=[source_id])

    def test_url_validation_requires_safe_https_page(self):
        for url in (
            "https://careers.example.org/jobs",
            "https://careers.example.org:443/jobs?team=security",
        ):
            with self.subTest(url=url):
                self.assertTrue(_valid_job_page_url(url))
        for url in (
            "http://careers.example.org/jobs",
            "//careers.example.org/jobs",
            "https://user:pass@careers.example.org/jobs",
            "https://careers.example.org:444/jobs",
            "https://careers.example.org\\@127.0.0.1/",
        ):
            with self.subTest(url=url):
                self.assertFalse(_valid_job_page_url(url))

    def test_settings_manage_curated_pages_without_touching_jobtech(self):
        with db.get_connection() as conn:
            atea_url = "https://www.atea.se/karriar/ledigt-jobb/?id=2909&type=Country"
            atea = conn.execute(
                "SELECT name, url, source_kind, auto_import, is_builtin FROM job_page_sources WHERE url=?",
                (atea_url,),
            ).fetchone()
            self.assertIsNotNone(atea)
            self.assertEqual(atea["source_kind"], "detail")
            self.assertEqual(atea["auto_import"], 1)
            self.assertEqual(atea["is_builtin"], 1)
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) FROM job_page_sources WHERE url LIKE '%praktik.se%'",
            ).fetchone()[0], 2)
            self.assertIsNone(conn.execute(
                "SELECT 1 FROM job_page_sources WHERE url LIKE '%careers.detectify.com%'",
            ).fetchone())
            conn.execute("UPDATE job_page_sources SET source_kind='listing', auto_import=0 WHERE url=?", (atea_url,))
            conn.execute("DELETE FROM settings WHERE key='atea_auto_import_authorized_v1'")
            conn.commit()
            jobtech_before = conn.execute(
                "SELECT value FROM settings WHERE key='collector_jobtech'"
            ).fetchone()[0]
        ensure_defaults()
        with db.get_connection() as conn:
            migrated_source = conn.execute(
                "SELECT source_kind, auto_import FROM job_page_sources WHERE url=?",
                ("https://www.atea.se/karriar/ledigt-jobb/?id=2909&type=Country",),
            ).fetchone()
            self.assertEqual(tuple(migrated_source), ("detail", 1))

        page = self.client.get("/installningar")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Valda jobb- och LIA-sidor", page.get_data(as_text=True))
        home = self.client.get("/").get_data(as_text=True)
        self.assertIn("Spontanansökan för LIA - Region Mitt", home)
        self.assertIn("Senaste LIA / praktik", home)
        lia_search = self.client.get("/sok?track=lia").get_data(as_text=True)
        self.assertIn("Spontanansökan för LIA - Region Mitt", lia_search)
        response = self.client.post("/installningar/jobbsidor/lagg-till", data={
            "name": "Example Careers", "url": "https://careers.example.org/jobs",
        })
        self.assertEqual(response.status_code, 302)
        with db.get_connection() as conn:
            source = conn.execute(
                "SELECT * FROM job_page_sources WHERE url=?",
                ("https://careers.example.org/jobs",),
            ).fetchone()
            self.assertIsNotNone(source)
            source_id = source["id"]

        self.client.post(f"/installningar/jobbsidor/{source_id}/spara", data={
            "name": "Example – infosec roles", "url": "https://careers.example.org/security",
        })
        with db.get_connection() as conn:
            edited = conn.execute(
                "SELECT name, url, active FROM job_page_sources WHERE id=?", (source_id,),
            ).fetchone()
            self.assertEqual(tuple(edited), ("Example – infosec roles", "https://careers.example.org/security", 1))
        self.client.post(f"/installningar/jobbsidor/{source_id}/toggle")
        with db.get_connection() as conn:
            self.assertEqual(conn.execute(
                "SELECT active FROM job_page_sources WHERE id=?", (source_id,),
            ).fetchone()[0], 0)
        self.client.post(f"/installningar/jobbsidor/{source_id}/ta-bort")
        with db.get_connection() as conn:
            conn.execute("DELETE FROM job_page_sources WHERE url=?", (
                "https://www.atea.se/karriar/ledigt-jobb/?id=2909&type=Country",
            ))
            conn.execute(
                "INSERT OR IGNORE INTO job_page_sources (name,url) VALUES (?,?)",
                ("Detectify", "https://careers.detectify.com/jobs/8500343-security-research-lia-internship-unpaid"),
            )
            conn.execute("DELETE FROM settings WHERE key='detectify_manual_source_removed_v1'")
            conn.commit()
        db.init_db()
        ensure_defaults()
        with db.get_connection() as conn:
            self.assertIsNone(conn.execute(
                "SELECT 1 FROM job_page_sources WHERE id=?", (source_id,),
            ).fetchone())
            self.assertIsNone(conn.execute(
                "SELECT 1 FROM job_page_sources WHERE url=?",
                ("https://www.atea.se/karriar/ledigt-jobb/?id=2909&type=Country",),
            ).fetchone())
            self.assertIsNone(conn.execute(
                "SELECT 1 FROM job_page_sources WHERE url LIKE '%careers.detectify.com%'",
            ).fetchone())
            self.assertEqual(conn.execute(
                "SELECT value FROM settings WHERE key='collector_jobtech'",
            ).fetchone()[0], jobtech_before)
        self.assertTrue(list(Path(self.temp_dir.name).glob("test.pre-migration-*.db")))

    def test_search_scans_only_active_curated_pages_and_queues_candidates_for_review(self):
        with db.get_connection() as conn:
            conn.execute("UPDATE job_page_sources SET active=0")
            conn.execute(
                "INSERT INTO job_page_sources (name, url) VALUES (?, ?)",
                ("Chosen source", "https://chosen.example/jobs"),
            )
            conn.commit()
        source_url = "https://chosen.example/jobs"
        detail_url = "https://chosen.example/jobs/lia-soc"
        description = "LIA inom SOC, SIEM, incident response och säkerhetsarbete."

        def fake_fetch(url, include_links=False):
            if url == source_url:
                return ("Lediga jobb", "LIA och juniorroller", source_url, [])
            if url == detail_url:
                return ("LIA SOC-praktik", description, detail_url)
            raise ExtractionError("unexpected URL")

        with (
            patch("app.collectors.job_sources.fetch_public_page", side_effect=fake_fetch) as fetch,
            patch("app.collectors.job_sources._website_page_targets", return_value=[]),
            patch("app.collectors.job_sources._website_item_links", return_value=[(detail_url, "LIA SOC-praktik")]),
            patch("app.collectors.job_sources.time.sleep"),
        ):
            summary = job_sources.scan_curated_job_pages()
        self.assertEqual(summary["configured_sources"], 1)
        self.assertEqual(summary["sources_checked"], 1)
        self.assertGreaterEqual(summary["candidates_found"], 1)
        self.assertEqual({call.args[0] for call in fetch.call_args_list}, {source_url, detail_url})
        with db.get_connection() as conn:
            candidate = conn.execute(
                "SELECT source_name, source_url, status FROM job_source_candidates",
            ).fetchone()
            self.assertEqual(candidate["source_name"], "Chosen source")
            self.assertEqual(candidate["source_url"], detail_url)
            self.assertEqual(candidate["status"], "new")
            checked = conn.execute(
                "SELECT last_result FROM job_page_sources WHERE url=?", (source_url,),
            ).fetchone()
            self.assertEqual(checked[0], "checked")

    def test_atea_direct_ad_is_scanned_and_saved_to_lia_opportunities(self):
        url = "https://www.atea.se/karriar/ledigt-jobb/?id=2909&type=Country"
        title = "Spontanansökan för LIA - Region Mitt"
        description = "Atea välkomnar din LIA-ansökan inom IT-säkerhet och nätverk till Region Mitt. Skicka in din ansökan för praktik och lärande."
        with db.get_connection() as conn:
            conn.execute("UPDATE job_page_sources SET active=0 WHERE url<>?", (url,))
            conn.commit()
        with (
            patch("app.collectors.job_sources.fetch_public_page", return_value=(title, description, url, [])) as fetch,
            patch("app.collectors.job_sources._website_page_targets") as targets,
            patch("app.collectors.job_sources.time.sleep"),
        ):
            summary = job_sources.scan_curated_job_pages()
            repeated = job_sources.scan_curated_job_pages()
        self.assertEqual(fetch.call_count, 2)
        fetch.assert_any_call(url, include_links=True)
        targets.assert_not_called()
        self.assertEqual(summary["sources_checked"], 1)
        self.assertEqual(summary["auto_imported"], 0)
        self.assertEqual(summary["auto_import_duplicates"], 1)
        self.assertEqual(summary["candidates_found"], 0)
        self.assertEqual(repeated["auto_imported"], 0)
        self.assertEqual(repeated["auto_import_duplicates"], 1)
        with db.get_connection() as conn:
            opportunity = conn.execute(
                "SELECT title, company, url, source, location, opportunity_type, status FROM opportunities WHERE url=?",
                (url,),
            ).fetchone()
            self.assertIsNotNone(opportunity)
            self.assertTrue(opportunity["title"].startswith(title))
            self.assertEqual(opportunity["company"], "Atea")
            self.assertEqual(opportunity["opportunity_type"], "LIA / Praktik")
            self.assertEqual(opportunity["status"], "Ny")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM job_source_candidates").fetchone()[0], 0)
            conn.execute(
                "UPDATE opportunities SET created_at='2020-01-01T00:00:00' WHERE url=?", (url,),
            )
            for index in range(6):
                later_url = f"https://example.org/manual-lia/{index}"
                conn.execute(
                    """INSERT INTO job_page_sources (name,url,source_kind,auto_import,active)
                       VALUES (?,?,'detail',1,1)""",
                    (f"Manual LIA source {index}", later_url),
                )
                conn.execute(
                    """INSERT INTO opportunities
                       (title, company, url, source, category, opportunity_type, content_hash, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (f"Later LIA {index}", "Example", later_url,
                     "Test", "Blue Team", "LIA / Praktik", f"later-{index}",
                     "2099-01-01T00:00:00"),
                )
            conn.commit()
        home = self.client.get("/").get_data(as_text=True)
        self.assertIn("Senaste LIA / praktik", home)
        self.assertIn(title, home)
        self.assertIn("Atea", home)
        self.assertIn("https://www.atea.se/karriar/ledigt-jobb/?id=2909&amp;type=Country", home)
        self.assertNotIn("Nya LIA-träffar att granska", home)

    def test_explicit_direct_lia_source_can_import_without_security_keyword_match(self):
        url = "https://career.example.org/jobs/lia-open"
        title = "LIA/Praktik - Öppen ansökan - Proact Sweden"
        description = "Ta kontakt för en LIA-period inom IT-infrastruktur och molntjänster."
        with db.get_connection() as conn:
            conn.execute("UPDATE job_page_sources SET active=0")
            conn.execute(
                """INSERT INTO job_page_sources (name,url,source_kind,auto_import)
                   VALUES (?,?, 'detail', 1)""",
                ("Proact — LIA/Praktik - Öppen ansökan", url),
            )
            conn.commit()
        with (
            patch("app.collectors.job_sources.fetch_public_page", return_value=(title,description,url,[])),
            patch("app.collectors.job_sources.time.sleep"),
        ):
            summary=job_sources.scan_curated_job_pages()
        self.assertEqual(summary["auto_imported"],1)
        with db.get_connection() as conn:
            row=conn.execute(
                "SELECT title,opportunity_type,category,status FROM opportunities WHERE url=?",(url,),
            ).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row["opportunity_type"],"LIA / Praktik")
            self.assertEqual(row["category"],"Övrig IT-säkerhet")
            self.assertEqual(row["status"],"Ny")

    def test_insecure_url_is_rejected(self):
        response = self.client.post("/installningar/jobbsidor/lagg-till", data={
            "name": "Nope", "url": "http://127.0.0.1/admin",
        })
        self.assertEqual(response.status_code, 302)
        with db.get_connection() as conn:
            self.assertIsNone(conn.execute(
                "SELECT 1 FROM job_page_sources WHERE url='http://127.0.0.1/admin'",
            ).fetchone())


if __name__ == "__main__":
    unittest.main()
