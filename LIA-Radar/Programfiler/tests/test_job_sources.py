"""Built-in job-source catalog and review flow tests; no live URLs are fetched."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import create_app, db
from app.collectors import job_sources
from app.material_ingest import ExtractionError


class BuiltInJobSourceTests(unittest.TestCase):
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

    def test_default_catalog_contains_requested_sources_and_respects_manual_only_modes(self):
        sources = {name: (url, mode) for name, url, mode in job_sources.DEFAULT_JOB_SOURCES}
        self.assertEqual(len(sources), 49)
        self.assertEqual(len(job_sources.DEFAULT_JOB_SOURCES), len(sources))
        self.assertEqual(sources["LinkedIn Jobs"][1], "link_only")
        self.assertEqual(sources["Google – lediga jobb i Sverige"][1], "crawl")
        self.assertEqual(sources["Arbetsförmedlingen Platsbanken"][1], "jobtech")
        self.assertEqual(sources["Trafikverket"][0], "https://www.trafikverket.se/")
        html = self.client.get("/sok").get_data(as_text=True)
        self.assertIn("valda jobb-/LIA-sidor", html)
        self.assertNotIn("Inbyggda jobbkällor", html)
        self.assertNotIn("LinkedIn Jobs", html)

    def test_public_source_candidate_is_saved_for_review_and_promoted_only_after_edit(self):
        fake_sources = (("Example Jobs", "https://jobs.example/", "crawl"),)
        listing_url = "https://jobs.example/listing/lia-soc"
        description = "LIA inom SOC, SIEM, incident response och säkerhetsarbete."

        def fake_page(url, include_links=False):
            if url == "https://jobs.example/":
                return ("Example Jobs", "Lediga roller", url, [
                    {"href": "/listing/lia-soc", "text": "LIA SOC-praktik"},
                ])
            if url == listing_url:
                return ("LIA SOC-praktik", description, url)
            raise ExtractionError("not found in fixture")

        with patch.object(job_sources, "DEFAULT_JOB_SOURCES", fake_sources), \
             patch("app.collectors.job_sources.fetch_public_page", side_effect=fake_page), \
             patch("app.collectors.job_sources.time.sleep"):
            summary = job_sources.scan_default_job_sources()
            repeated_summary = job_sources.scan_default_job_sources()
        self.assertEqual(summary["sources_checked"], 1)
        self.assertGreaterEqual(summary["candidates_found"], 1)
        self.assertEqual(repeated_summary["sources_checked"], 0)
        with db.get_connection() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM job_source_candidates").fetchone()[0], 1)

        page = self.client.get("/sok").get_data(as_text=True)
        self.assertIn("LIA SOC-praktik", page)
        self.assertIn("Obekräftad · granska", page)
        self.assertIn("Example Jobs", page)
        with db.get_connection() as conn:
            candidate_id = conn.execute("SELECT id FROM job_source_candidates").fetchone()[0]
        review = self.client.get(f"/sok?track=lia&review_source_candidate={candidate_id}")
        html = review.get_data(as_text=True)
        self.assertIn('name="source_candidate_id"', html)
        self.assertIn("Spara granskad möjlighet", html)
        response = self.client.post("/add", data={
            "title": "LIA SOC-praktik hos Exempel AB",
            "company": "Exempel AB",
            "url": listing_url,
            "source": "Jobbportal",
            "description": description,
            "location": "Stockholm",
            "area": "Blue Team",
            "opportunity_type": "LIA / Praktik",
            "source_candidate_id": str(candidate_id),
            "return_track": "lia",
            "return_q": "",
        })
        self.assertEqual(response.status_code, 302)
        with db.get_connection() as conn:
            row = conn.execute("SELECT status FROM job_source_candidates WHERE id=?", (candidate_id,)).fetchone()
            self.assertEqual(row[0], "reviewed")
            opportunity = conn.execute(
                "SELECT company, location FROM opportunities WHERE title='LIA SOC-praktik hos Exempel AB'"
            ).fetchone()
            self.assertEqual(opportunity["company"], "Exempel AB")
            self.assertEqual(opportunity["location"], "Stockholm")

    def test_link_only_sources_are_not_fetched(self):
        with patch.object(job_sources, "DEFAULT_JOB_SOURCES", (
            ("LinkedIn Jobs", "https://www.linkedin.com/jobs/", "link_only"),
        )), patch("app.collectors.job_sources.fetch_public_page") as fetch:
            summary = job_sources.scan_default_job_sources()
        self.assertEqual(summary["sources_checked"], 0)
        self.assertEqual(summary["link_only_sources"], 1)
        fetch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
