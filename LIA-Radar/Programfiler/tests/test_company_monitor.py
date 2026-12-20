"""Company monitoring, local alerts, and review workflow tests."""
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app import create_app, db
from app.company_monitor import (
    _classify, _is_editorial_opportunity_url, _months_before, _save_result, _website_item_links,
    _website_page_kind, _website_page_targets, get_monitor_lookback_months,
    run_company_monitor,
)
from app.material_ingest import ExtractionError
from datetime import date


RSS = """<?xml version='1.0' encoding='UTF-8'?>
<rss version='2.0'><channel><title>Test</title><item>
<title>NordSecure webinar om cloud security - Example News</title>
<link>https://source.example/webinar</link>
<description>Webinar för studenter om IT-säkerhet</description>
<pubDate>Tue, 16 Dec 2026 10:00:00 GMT</pubDate>
</item></channel></rss>"""


class CompanyMonitorTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test.db"
        self.db_patch = patch.object(db, "DB_PATH", self.db_path)
        self.db_patch.start()
        self.app = create_app()
        self.app.config.update(TESTING=True)
        self.client = self.app.test_client()
        with db.get_connection() as conn:
            self.company_id = conn.execute(
                "INSERT INTO companies (name, normalized_name) VALUES ('NordSecure AB', 'nordsecure ab')"
            ).lastrowid
        self.client.post(f"/foretag/{self.company_id}/bevakning", data={"active": "1"})

    def tearDown(self):
        self.db_patch.stop()
        self.temp_dir.cleanup()

    def test_classification_and_deduplicated_rss_collection(self):
        self.assertEqual(_classify("Student meetup", "cybersecurity"), "event")
        self.assertEqual(_classify("Säker OT Workshop", "cybersecurity"), "event")
        self.assertEqual(_classify("Junior SOC analyst", "security operations"), "opportunity")
        self.assertIsNone(_classify("Company cloud security news", ""))
        self.assertFalse(_save_result(
            self.company_id, "Company security news", "cloud security update",
            "https://example.test/news/1", None, "Example", "Test", forced_type="news",
        ))
        with patch.dict(os.environ, {"LIA_RADAR_SERPAPI_KEY": ""}), \
             patch("app.company_monitor.fetch_text", return_value=RSS), \
             patch("app.company_monitor.time.sleep"):
            result = run_company_monitor()
        self.assertEqual(result["companies_checked"], 1)
        self.assertEqual(result["feeds_checked"], 2)
        with db.get_connection() as conn:
            rows = conn.execute("SELECT * FROM company_updates").fetchall()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["update_type"], "event")
            self.assertEqual(rows[0]["status"], "new")
            self.assertEqual(rows[0]["provider"], "Google RSS · jobb/event")
            run = conn.execute("SELECT companies_checked FROM company_monitor_runs").fetchone()
            self.assertEqual(run[0], 1)

    def test_website_page_discovery_keeps_same_origin_links_only(self):
        targets = _website_page_targets("https://company.example/", [
            {"href": "/event/", "text": "Events & Webinars"},
            {"href": "/nyheter/", "text": "Company news"},
            {"href": "https://other.example/news", "text": "Company news"},
        ])
        self.assertIn("https://company.example/event/", targets)
        self.assertFalse(any("other.example" in target for target in targets))
        self.assertFalse(any("nyheter" in target for target in targets))

    def test_editorial_intern_stories_are_not_job_openings(self):
        self.assertTrue(_is_editorial_opportunity_url(
            "https://www.atea.se/kunskap/karriar/min-resa-thomas-modin/"
        ))
        self.assertFalse(_is_editorial_opportunity_url(
            "https://www.atea.se/karriar/ledigt-jobb/?id=2909&type=Country"
        ))

    def test_career_page_discovery_prioritizes_same_site_job_listings(self):
        targets = _website_page_targets("https://atea.example/", [
            {"href": "/karriar/lediga-jobb/", "text": "Hitta lediga jobb"},
            {"href": "/karriar/ledigt-jobb/?id=2909&type=Country", "text": "Spontanansökan för LIA"},
            {"href": "https://ats.example/jobs/123", "text": "LIA Security Intern"},
        ])
        self.assertEqual(targets[0], "https://atea.example/karriar/lediga-jobb/")
        self.assertNotIn("?id=2909", " ".join(targets))
        self.assertFalse(any("ats.example" in target for target in targets))
        self.assertEqual(_website_page_kind("https://atea.example/karriar/lediga-jobb/", "Lediga jobb"), "opportunity")
        links = _website_item_links("https://atea.example/karriar/lediga-jobb/", [
            {"href": "/karriar/ledigt-jobb/?id=2909&type=Country", "text": "Spontanansökan för LIA - Region Mitt"},
            {"href": "https://ats.example/jobs/123", "text": "LIA Security Intern"},
        ], "opportunity")
        self.assertEqual(links, [
            ("https://atea.example/karriar/ledigt-jobb/?id=2909&type=Country", "Spontanansökan för LIA - Region Mitt"),
            ("https://ats.example/jobs/123", "LIA Security Intern"),
        ])

    def test_website_career_crawl_stores_qualified_atea_lia_for_review(self):
        with db.get_connection() as conn:
            conn.execute("UPDATE companies SET website='https://atea.example' WHERE id=?", (self.company_id,))
            conn.commit()

        detail_url = "https://atea.example/karriar/ledigt-jobb/?id=2909&type=Country"
        story_url = "https://atea.example/kunskap/karriar/min-resa-praktikant/"
        detail_text = (
            "Praktik/LIA. Stad: Eskilstuna, Kalmar, Västerås och Örebro. Sista ansökan 2027-05-28. "
            "Studerar du it, teknik eller digitalisering och söker en LIA-plats? "
            "Vi tar emot LIA-ansökningar inom följande områden: Server/Virtualisering, Nätverk, "
            "AI, Analytics, Säkerhet, Drift/IT-support, Projektledning och Försäljning. "
            "Detta är en spontanansökan och ingen garanterad LIA-plats."
        )

        def fake_page(url, include_links=False):
            if url.rstrip("/") == "https://atea.example":
                return ("Atea", "Atea IT", "https://atea.example/", [
                    {"href": "/karriar/lediga-jobb/", "text": "Hitta ett ledigt jobb hos oss"},
                ])
            if url == "https://atea.example/karriar/lediga-jobb/":
                return ("Hitta ett ledigt jobb hos oss", "Aktuella jobb", url, [
                    {"href": "/karriar/ledigt-jobb/?id=2909&type=Country", "text": "Spontanansökan för LIA - Region Mitt"},
                    {"href": "/kunskap/karriar/min-resa-praktikant/", "text": "Från praktikant till nya möjligheter"},
                ])
            if url == detail_url:
                return ("Spontanansökan för LIA - Region Mitt", detail_text, url)
            if url == story_url:
                return ("Från praktikant till nya möjligheter",
                        "Tidigare praktikant berättar om sin LIA inom IT och säkerhet.", url)
            raise ExtractionError("not found")

        with patch.dict(os.environ, {"LIA_RADAR_SERPAPI_KEY": ""}), \
             patch("app.company_monitor.fetch_public_page", side_effect=fake_page), \
             patch("app.company_monitor._read_search_feed_query", return_value=(1, 0, 0)), \
             patch("app.company_monitor.time.sleep"):
            result = run_company_monitor(lookback_months=6)
        self.assertEqual(result["website_companies_checked"], 1)
        self.assertGreaterEqual(result["website_pages_checked"], 3)
        with db.get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM company_updates WHERE source_url=?", (detail_url,)
            ).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row["update_type"], "opportunity")
            self.assertEqual(row["status"], "new")
            self.assertEqual(row["provider"], "Company website")
            self.assertIn("Sista ansökan 2027-05-28", row["snippet"])
            self.assertIsNone(conn.execute(
                "SELECT id FROM company_updates WHERE source_url=?", (story_url,)
            ).fetchone())
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) FROM opportunities WHERE title='Spontanansökan för LIA - Region Mitt'"
            ).fetchone()[0], 0)
        radar = self.client.get("/bevakning").get_data(as_text=True)
        self.assertIn("Spontanansökan för LIA - Region Mitt", radar)
        self.assertIn("Ny · granska", radar)

    def test_company_website_candidate_appears_in_search_and_requires_review_before_save(self):
        description = (
            "LIA-ansökningar inom Server/Virtualisering, Nätverk, Säkerhet och IT-support. "
            "Spontanansökan för LIA, ingen garanterad plats."
        )
        _save_result(
            self.company_id, "Spontanansökan för LIA - Region Mitt", description,
            "https://atea.example/karriar/ledigt-jobb/?id=2909", None,
            "NordSecure AB karriärsida", "Company website", forced_type="opportunity",
        )
        page = self.client.get("/sok")
        self.assertIn("Spontanansökan för LIA - Region Mitt", page.get_data(as_text=True))
        with db.get_connection() as conn:
            signal_id = conn.execute("SELECT id FROM company_updates").fetchone()[0]
        review = self.client.get(f"/sok?track=lia&review_signal={signal_id}")
        html = review.get_data(as_text=True)
        self.assertIn('name="source_signal_id"', html)
        self.assertIn("Spara granskad möjlighet", html)
        self.assertIn("Obekräftad · granska", html)

        response = self.client.post("/add", data={
            "title": "Redigerad LIA i säkerhet",
            "company": "NordSecure AB",
            "url": "https://atea.example/karriar/ledigt-jobb/?id=2909",
            "source": "Karriärsida",
            "description": description,
            "location": "Västerås",
            "area": "Övrig IT-säkerhet",
            "opportunity_type": "LIA / Praktik",
            "source_signal_id": str(signal_id),
            "return_track": "lia",
            "return_q": "",
        })
        self.assertEqual(response.status_code, 302)
        with db.get_connection() as conn:
            self.assertEqual(conn.execute(
                "SELECT status FROM company_updates WHERE id=?", (signal_id,)
            ).fetchone()[0], "reviewed")
            saved = conn.execute(
                "SELECT title, location FROM opportunities WHERE title='Redigerad LIA i säkerhet'"
            ).fetchone()
            self.assertEqual(saved["location"], "Västerås")
        final_search = self.client.get("/sok").get_data(as_text=True)
        self.assertNotIn("Obekräftad · granska", final_search)
        self.assertIn("Redigerad LIA i säkerhet", final_search)

    def test_regular_search_button_starts_free_company_site_scan(self):
        with patch("app.routes.restart_background_collection", return_value="started") as start:
            response = self.client.post("/hamta")
        self.assertEqual(response.status_code, 302)
        start.assert_called_once_with(
            include_company_monitor=True, include_curated_sources=True, include_search_api=False,
        )

    def test_cancel_search_route_requests_cancellation(self):
        with patch("app.routes.cancel_background_collection", return_value=True) as cancel:
            response = self.client.post("/hamta/avbryt")
        self.assertEqual(response.status_code, 302)
        cancel.assert_called_once_with()

    def test_career_website_scan_does_not_require_company_watch_toggle(self):
        with db.get_connection() as conn:
            conn.execute("UPDATE companies SET website='https://atea.example' WHERE id=?", (self.company_id,))
            conn.execute("UPDATE company_monitoring SET active=0 WHERE company_id=?", (self.company_id,))
            conn.commit()
        with patch.dict(os.environ, {"LIA_RADAR_SERPAPI_KEY": ""}), \
             patch("app.company_monitor._crawl_company_website", return_value=(2, 1, [])) as crawl, \
             patch("app.company_monitor.time.sleep"):
            result = run_company_monitor(lookback_months=6)
        self.assertEqual(result["companies_checked"], 0)
        self.assertEqual(result["website_companies_checked"], 1)
        self.assertEqual(result["new_updates"], 1)
        crawl.assert_called_once()
        self.assertEqual(crawl.call_args.args[0]["name"], "NordSecure AB")

    def test_lookback_default_choices_and_date_cutoff(self):
        self.assertEqual(get_monitor_lookback_months(), 6)
        self.assertEqual(_months_before(date(2026, 3, 31), 1), date(2026, 2, 28))
        with patch("app.company_monitor._read_search_feed_query", return_value=(1, 0, 0)) as search, \
             patch("app.company_monitor.time.sleep"):
            summary = run_company_monitor(lookback_months=3)
        self.assertEqual(summary["lookback_months"], 3)
        self.assertEqual(summary["cutoff_date"], _months_before(date.today(), 3).isoformat())
        self.assertEqual(search.call_count, 2)
        self.assertTrue(all(f"after:{summary['cutoff_date']}" in call.args[2] for call in search.call_args_list))

    def test_radar_form_persists_interval_for_manual_and_scheduled_runs(self):
        radar_before = self.client.get("/bevakning").get_data(as_text=True)
        self.assertIn('name="return_to" value="/bevakning"', radar_before)
        self.assertNotIn("Nyheter &amp; artiklar", radar_before)
        self.assertNotIn("Företagsnyheter, artiklar", radar_before)
        with db.get_connection() as conn:
            conn.execute(
                """INSERT INTO company_updates
                   (company_id,update_type,title,source_name,source_url,provider,content_hash)
                   VALUES (?,?,?,?,?,?,?)""",
                (self.company_id,"news","Old article title","Test","https://example.test/article","Test","old-news-hash"),
            )
            conn.commit()
        all_updates = self.client.get("/bevakning?status=all").get_data(as_text=True)
        self.assertNotIn("Old article title", all_updates)
        summary = {"companies_checked": 1, "new_updates": 2, "errors": []}
        with patch("app.routes.run_company_monitor", return_value=summary) as run:
            response = self.client.post("/bevakning/kora", data={"lookback_months": "12", "return_to": "/"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/")
        run.assert_called_once_with(max_companies=15, lookback_months=12)
        self.assertEqual(get_monitor_lookback_months(), 12)
        page = self.client.get("/bevakning").get_data(as_text=True)
        self.assertIn('value="12" selected', page)

    def test_company_events_dashboard_has_category_status_and_sort_filters(self):
        with db.get_connection() as conn:
            conn.executemany(
                """INSERT INTO company_updates
                   (company_id,update_type,title,source_name,source_url,provider,content_hash,status,published_at)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                [
                    (self.company_id,"event","Secure meetup","Test","https://example.test/event","Test","event-filter-hash","new","2026-12-01"),
                    (self.company_id,"opportunity","Junior security analyst","Test","https://example.test/job","Test","job-filter-hash","reviewed","2026-12-02"),
                ],
            )
            conn.commit()
        with db.get_connection() as conn:
            other_company_id = conn.execute(
                "INSERT INTO companies (name,normalized_name) VALUES ('Not Watched AB','not watched ab')"
            ).lastrowid
            conn.execute(
                """INSERT INTO company_updates
                   (company_id,update_type,title,source_name,source_url,provider,content_hash,status)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (other_company_id,"event","Unwatched company event","Test","https://example.test/other","Test","unwatched-event-hash","new"),
            )
            conn.commit()
        page = self.client.get("/bevakning?status=all&type=opportunity&sort=company")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn("🔔 Företagsbevakning", html)
        self.assertIn("💼 Jobb och praktik", html)
        self.assertIn("Junior security analyst", html)
        self.assertNotIn("Secure meetup", html)
        self.assertNotIn("Unwatched company event", html)
        self.assertIn('name="type"', html)
        self.assertIn('name="sort"', html)
        all_companies = self.client.get("/bevakning?status=all&companies=all").get_data(as_text=True)
        self.assertIn("Unwatched company event", all_companies)

    def test_company_profile_shows_its_events_and_starts_a_targeted_search(self):
        with db.get_connection() as conn:
            company_id = conn.execute(
                "INSERT INTO companies (name,normalized_name) VALUES ('Profile Only AB','profile only ab')"
            ).lastrowid
            conn.execute(
                "INSERT INTO company_monitoring (company_id,active,last_checked,last_error) VALUES (?,1,'2026-12-16 08:00:00','Temporary connection issue')",
                (company_id,),
            )
            conn.execute(
                """INSERT INTO company_updates
                   (company_id,update_type,title,snippet,source_name,source_url,provider,content_hash,status)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (company_id,"opportunity","Profile-only junior role","Role details","Careers","https://profile.example/job","Test","profile-only-hash","new"),
            )
            conn.commit()
        page = self.client.get(f"/foretag/{company_id}")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn("Företagsbevakning för Profile Only AB", html)
        self.assertIn("Profile-only junior role", html)
        self.assertIn("Sök företagshändelser", html)
        self.assertIn("Temporary connection issue", html)
        self.assertNotIn("NordSecure AB ·", html)

        summary = {"new_updates": 2, "website_pages_checked": 3, "errors": []}
        with patch("app.company_routes.run_company_monitor", return_value=summary) as run:
            response = self.client.post(
                f"/foretag/{company_id}/handelser/sok", data={"lookback_months": "6"}
            )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].endswith("#foretagshandelser"))
        run.assert_called_once_with(lookback_months=6, company_ids=[company_id])

    def test_targeted_monitor_search_can_run_without_global_company_watch(self):
        with db.get_connection() as conn:
            company_id = conn.execute(
                "INSERT INTO companies (name,normalized_name) VALUES ('Manual Search AB','manual search ab')"
            ).lastrowid
            conn.commit()
        with patch("app.company_monitor._read_search_feed_query", return_value=(1, 0, 0)) as search, \
             patch("app.company_monitor.time.sleep"):
            summary = run_company_monitor(lookback_months=6, company_ids=[company_id])
        self.assertEqual(summary["companies_checked"], 1)
        self.assertEqual(search.call_count, 2)
        self.assertTrue(all(call.args[0] == company_id for call in search.call_args_list))
        self.assertEqual(summary["website_companies_checked"], 0)

    def test_company_website_crawl_finds_cuebid_style_event_listing(self):
        with db.get_connection() as conn:
            conn.execute("UPDATE companies SET website='https://cuebid.example' WHERE id=?", (self.company_id,))
            conn.commit()

        def fake_page(url, include_links=False):
            if url.rstrip("/") == "https://cuebid.example":
                return ("Cuebid", "Security services", "https://cuebid.example/", [
                    {"href": "/event/", "text": "Events & Webinars"},
                ])
            if url == "https://cuebid.example/event/":
                return ("Events & Webinars - Cuebid", "Kommande event från Cuebid", url, [
                    {"href": "/?post_type=event&p=9982", "text": "Säker OT Workshop med Cuebid och Fortinet – Malmö"},
                ])
            if "post_type=event" in url:
                return ("Säker OT Workshop – Malmö", "11 februari 2027, 09:00-14:00, Malmö", url)
            raise ExtractionError("not found")

        with patch.dict(os.environ, {"LIA_RADAR_SERPAPI_KEY": ""}), \
             patch("app.company_monitor.fetch_public_page", side_effect=fake_page), \
             patch("app.company_monitor._read_search_feed_query", return_value=(1, 0, 0)), \
             patch("app.company_monitor.time.sleep"):
            result = run_company_monitor(lookback_months=6)
        self.assertEqual(result["website_companies_checked"], 1)
        self.assertGreaterEqual(result["website_pages_checked"], 2)
        with db.get_connection() as conn:
            row = conn.execute("SELECT * FROM company_updates WHERE provider='Company website'").fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row["update_type"], "event")
            self.assertEqual(row["published_at"], "2027-02-11")
            self.assertIn("Säker OT Workshop", row["title"])
        radar = self.client.get("/bevakning").get_data(as_text=True)
        self.assertIn("Säker OT Workshop", radar)
        self.assertIn("Events &amp; Webinars", radar)

    def test_web_radar_review_and_reminder_workflow(self):
        _save_result(self.company_id, "LIA SOC role", "Junior IT security role", "https://source.example/job",
                     None, "Example News", "Google News RSS")
        page = self.client.get("/bevakning")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn("LIA SOC role", html)
        self.assertIn("NordSecure AB", html)

        with db.get_connection() as conn:
            update_id = conn.execute("SELECT id FROM company_updates").fetchone()[0]
        reminder = self.client.post(
            f"/bevakning/uppdatering/{update_id}/paminn", data={"due_date": "2027-01-15"}
        )
        self.assertEqual(reminder.status_code, 302)
        with db.get_connection() as conn:
            row = conn.execute("SELECT * FROM company_reminders").fetchone()
            self.assertEqual(row["due_date"], "2027-01-15")
            reminder_id = row["id"]
        done = self.client.post(f"/bevakning/paminnelse/{reminder_id}/klar", data={})
        self.assertEqual(done.status_code, 302)
        with db.get_connection() as conn:
            self.assertEqual(conn.execute("SELECT status FROM company_reminders").fetchone()[0], "done")

    def test_serpapi_key_is_used_without_leaking_to_error_text(self):
        response = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"organic_results": [{
                "title": "LinkedIn: LIA SOC at NordSecure",
                "snippet": "Praktik inom IT-säkerhet",
                "link": "https://www.linkedin.com/jobs/view/123",
                "date": "2 days ago",
            }]},
        )
        with patch.dict(os.environ, {"LIA_RADAR_SERPAPI_KEY": "secret-key-test"}), \
             patch("app.company_monitor.requests.get", return_value=response) as mocked:
            from app.company_monitor import _search_serpapi
            called, items = _search_serpapi('site:linkedin.com "NordSecure AB" LIA')
        self.assertTrue(called)
        self.assertEqual(len(items), 1)
        self.assertEqual(mocked.call_args.kwargs["params"]["api_key"], "secret-key-test")
        with db.get_connection() as conn:
            calls = conn.execute("SELECT calls FROM monitor_api_usage").fetchone()[0]
            self.assertEqual(calls, 1)


if __name__ == "__main__":
    unittest.main()
