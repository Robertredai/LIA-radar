"""Daily startup search behavior, isolated in a temporary database."""
import tempfile
import threading
import time
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from app import create_app, db
from app.collectors import runner


class StartupSearchTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path_patch = patch.object(db, "DB_PATH", Path(self.temp_dir.name) / "test.db")
        self.db_path_patch.start()
        self.app = create_app()
        self.app.config.update(TESTING=True)
        self.client = self.app.test_client()

    def tearDown(self):
        self.db_path_patch.stop()
        self.temp_dir.cleanup()

    def test_search_page_exposes_collection_finish_time_for_auto_refresh(self):
        state = {
            "status": "running", "message": "Sökning pågår", "started_at": "2026-12-17T08:00:00",
            "finished_at": "", "summary": {},
        }
        with patch("app.collectors.runner.get_collection_status", return_value=state):
            response = self.client.get("/sok")
        html = response.get_data(as_text=True)
        self.assertIn('data-status="running"', html)
        self.assertIn("window.location.reload()", html)
        self.assertIn("data-finished-at=", html)
        self.assertIn("data-core-finished-at=", html)
        self.assertIn("Avbryt sökning", html)

    def test_manual_restart_cancels_old_run_then_starts_new_run(self):
        first_started = threading.Event()
        second_started = threading.Event()
        calls = {"count": 0}
        summary = {"found": 1, "imported": 1, "duplicates": 0,
                   "irrelevant": 0, "skipped": 0, "errors": []}

        def controlled_run_all(*, cancel_event=None):
            calls["count"] += 1
            if calls["count"] == 1:
                first_started.set()
                cancel_event.wait(2)
            else:
                second_started.set()
            return dict(summary)

        with patch("app.collectors.runner.run_all", side_effect=controlled_run_all):
            self.assertTrue(runner.start_background_collection(
                include_company_monitor=False, include_curated_sources=False,
            ))
            self.assertTrue(first_started.wait(1))
            self.assertEqual(
                runner.restart_background_collection(
                    include_company_monitor=False, include_curated_sources=False,
                ),
                "restarting",
            )
            self.assertTrue(second_started.wait(2))
            deadline = time.monotonic() + 2
            while runner.get_collection_status()["status"] != "complete" and time.monotonic() < deadline:
                time.sleep(0.01)

        self.assertEqual(calls["count"], 2)
        self.assertEqual(runner.get_collection_status()["status"], "complete")

    def test_daily_startup_runs_normal_search_and_free_company_scan_once(self):
        summary = {"found": 2, "imported": 1, "duplicates": 0,
                   "irrelevant": 1, "skipped": 1, "errors": []}
        company_summary = {"website_companies_checked": 2, "new_updates": 1, "errors": []}
        source_summary = {"sources_checked": 5, "candidates_found": 2, "errors": []}
        # Simulate a prior-version startup search today; the new matching rules
        # should still run once after the upgrade.
        with db.get_connection() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES ('startup_search_last_date', ?)",
                (date.today().isoformat(),),
            )
            conn.commit()

        class ImmediateThread:
            def __init__(self, target, **kwargs):
                self.target = target

            def start(self):
                self.target()

        with (
            patch("app.collectors.runner.run_all", return_value=summary) as run_all,
            patch("app.collectors.job_sources.scan_curated_job_pages", return_value=source_summary) as source_scan,
            patch("app.company_monitor.run_company_monitor", return_value=company_summary) as company_scan,
            patch("app.collectors.runner.threading.Thread", ImmediateThread),
        ):
            self.assertTrue(runner.start_daily_startup_search())
            self.assertFalse(runner.start_daily_startup_search())

        run_all.assert_called_once()
        self.assertIn("cancel_event", run_all.call_args.kwargs)
        source_scan.assert_called_once()
        self.assertIn("cancel_event", source_scan.call_args.kwargs)
        company_scan.assert_called_once()
        self.assertEqual(company_scan.call_args.kwargs["max_companies"], 15)
        self.assertEqual(company_scan.call_args.kwargs["lookback_months"], 6)
        self.assertFalse(company_scan.call_args.kwargs["include_search_api"])
        self.assertTrue(company_scan.call_args.kwargs["include_search_feeds"])
        self.assertFalse(company_scan.call_args.kwargs["career_only"])
        self.assertIn("cancel_event", company_scan.call_args.kwargs)
        status = runner.get_collection_status()
        self.assertEqual(status["status"], "complete")
        self.assertTrue(status["core_finished_at"])
        self.assertIn("1 nya", status["message"])
        self.assertIn("2 kontrollerade", status["message"])
        self.assertIn("5 kontrollerade", status["message"])
        self.assertEqual(status["summary"]["curated_job_pages"], source_summary)
        self.assertEqual(status["summary"]["company_scan"], company_summary)
        with db.get_connection() as conn:
            row = conn.execute(
                "SELECT value FROM settings WHERE key='startup_search_last_date_v2'"
            ).fetchone()
            self.assertEqual(row[0], date.today().isoformat())


if __name__ == "__main__":
    unittest.main()
