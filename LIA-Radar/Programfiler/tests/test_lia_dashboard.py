import hashlib
import tempfile
from datetime import date, timedelta
import unittest
from pathlib import Path
from unittest.mock import patch

from app import create_app, db


class LiaDashboardTests(unittest.TestCase):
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

    def add_opportunity(self, title, status, company, opportunity_type="LIA / Praktik", flagged=0):
        url = f"https://example.test/{title.lower().replace(' ', '-')}"
        digest = hashlib.sha256(f"{title.lower()}|{url}".encode()).hexdigest()
        with db.get_connection() as conn:
            conn.execute(
                """INSERT INTO opportunities
                   (title,company,url,source,description,category,opportunity_type,relevance_score,status,flagged,content_hash)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (title,company,url,"Test","Long source advertisement text that should stay hidden in the organizer.","Blue Team",opportunity_type,80,status,flagged,digest),
            )
            conn.commit()
            return conn.execute("SELECT id FROM opportunities WHERE url=?", (url,)).fetchone()[0]

    def test_lia_dashboard_summarizes_filters_and_organizes_only_lia(self):
        self.add_opportunity("SOC Praktik", "Ny", "A Company", flagged=1)
        self.add_opportunity("LIA Security", "Kontaktad", "B Company")
        self.add_opportunity("Junior SOC", "Ny", "C Company", opportunity_type="Juniorjobb")

        response = self.client.get("/lia")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("DIN PRAKTIKPLANERARE", html)
        self.assertIn("Alla platser", html)
        self.assertIn("SOC Praktik", html)
        self.assertIn("LIA Security", html)
        self.assertNotIn("Long source advertisement text", html)
        self.assertNotIn("Junior SOC", html)
        self.assertIn("Prioriterade", html)

        filtered = self.client.get("/lia?status=Kontaktad&q=Security")
        filtered_html = filtered.get_data(as_text=True)
        self.assertIn("LIA Security", filtered_html)
        self.assertNotIn("SOC Praktik", filtered_html)

        saved = self.client.get("/sok")
        search_html = saved.get_data(as_text=True)
        self.assertIn('href="/lia"', search_html)
        self.assertIn("LIA / praktik", search_html)
        self.assertNotIn('name="description"', search_html)

    def test_deleted_lia_opportunities_restore_and_permanently_delete(self):
        lia_id = self.add_opportunity("LIA Removed", "Ny", "Example LIA")
        removed = self.client.post(f"/delete/{lia_id}", data={"return_to": "/lia"})
        self.assertEqual(removed.status_code, 302)
        deleted = self.client.get("/lia?view=deleted")
        self.assertEqual(deleted.status_code, 200)
        self.assertIn("Återställ", deleted.get_data(as_text=True))
        self.assertIn("Radera permanent", deleted.get_data(as_text=True))

        self.assertNotIn("LIA Removed", self.client.get("/lia").get_data(as_text=True))
        restored = self.client.post(f"/mojlighet/{lia_id}/aterstall")
        self.assertEqual(restored.status_code, 302)
        self.assertIn("LIA Removed", self.client.get("/lia").get_data(as_text=True))

        removed = self.client.post(f"/delete/{lia_id}", data={"return_to": "/lia"})
        self.assertEqual(removed.status_code, 302)
        permanent = self.client.post(f"/mojlighet/{lia_id}/radera-permanent")
        self.assertEqual(permanent.status_code, 302)
        with db.get_connection() as conn:
            self.assertIsNone(conn.execute("SELECT id FROM opportunities WHERE id=?", (lia_id,)).fetchone())
        self.assertEqual(self.client.get("/juniorjobb").status_code, 404)
    def test_manual_add_form_exists_and_saves_lia_only(self):
        dashboard, opportunity_type, title = ("/lia", "LIA / Praktik", "My own LIA find")
        page = self.client.get(dashboard)
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn("＋ Lägg till möjlighet", html)
        self.assertIn("manualOpportunityPanel", html)
        response = self.client.post("/add", data={
            "title": title, "company": "My Company",
            "url": f"https://example.test/{title.replace(' ', '-')}" ,
            "source": "Manuell", "location": "Stockholm",
            "published_at": "2026-12-01", "deadline_date": "2027-01-31",
            "notes": f"Own notes for {title}", "area": "Blue Team",
            "opportunity_type": opportunity_type, "return_to": dashboard,
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], dashboard)
        with db.get_connection() as conn:
            row = conn.execute(
                "SELECT opportunity_type,company,location,notes,published_at,deadline_date FROM opportunities WHERE title=?", (title,)
            ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["opportunity_type"], opportunity_type)
        self.assertEqual(row["company"], "My Company")
        self.assertEqual(row["location"], "Stockholm")
        self.assertEqual(row["notes"], f"Own notes for {title}")
        self.assertEqual(row["published_at"], "2026-12-01")
        self.assertEqual(row["deadline_date"], "2027-01-31")
        rejected = self.client.post("/add", data={
            "title": "Removed track", "area": "Blue Team", "opportunity_type": "Juniorjobb",
        })
        self.assertEqual(rejected.status_code, 302)
        self.assertEqual(self.client.get("/juniorjobb").status_code, 404)
    def test_inbox_unifies_new_saved_and_pending_review_items(self):
        saved_id = self.add_opportunity("Inbox saved SOC", "Ny", "SavedCo")
        with db.get_connection() as conn:
            company_id = conn.execute(
                "INSERT INTO companies (name,normalized_name) VALUES ('Watched Inbox AB','watched inbox ab')"
            ).lastrowid
            conn.execute("INSERT INTO company_monitoring (company_id,active) VALUES (?,1)", (company_id,))
            candidate_id = conn.execute(
                """INSERT INTO job_source_candidates
                   (title,company,source_name,source_url,description,category,opportunity_type,relevance_score,content_hash)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                ("Inbox candidate","CandidateCo","Career page","https://candidate.example/job","LIA SOC analyst","Blue Team","LIA / Praktik",80,"inbox-candidate-hash"),
            ).lastrowid
            update_id = conn.execute(
                """INSERT INTO company_updates
                   (company_id,update_type,title,snippet,source_name,source_url,provider,content_hash,status)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (company_id,"event","Watched company webinar","Event details","News","https://watched.example/event","Test","inbox-company-hash","new"),
            ).lastrowid
            conn.commit()

        page = self.client.get("/inkorg")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn("Inbox saved SOC", html)
        self.assertIn("Inbox candidate", html)
        self.assertIn("Watched company webinar", html)

        dismissed = self.client.post(
            f"/sok/kandidat/{candidate_id}/status",
            data={"status": "dismissed", "return_to": "/inkorg"},
        )
        self.assertEqual(dismissed.status_code, 302)
        self.assertEqual(dismissed.headers["Location"], "/inkorg")
        reviewed = self.client.post(
            f"/bevakning/uppdatering/{update_id}",
            data={"status": "reviewed", "return_to": "/inkorg"},
        )
        self.assertEqual(reviewed.status_code, 302)
        prioritized = self.client.post(
            f"/status/{saved_id}", data={"status": "Intressant", "return_to": "/inkorg"}
        )
        self.assertEqual(prioritized.status_code, 302)
        self.assertEqual(prioritized.headers["Location"], "/inkorg")

    def test_opportunity_followup_reminders_appear_on_card_and_overview(self):
        lia_id = self.add_opportunity("Reminder LIA SOC", "Kontaktad", "ReminderCo")
        due_date = (date.today() + timedelta(days=2)).isoformat()
        page = self.client.get("/lia").get_data(as_text=True)
        self.assertIn("Lägg till uppföljningspåminnelse", page)
        response = self.client.post(
            f"/mojlighet/{lia_id}/paminnelse",
            data={"title": f"Följ upp {lia_id}", "due_date": due_date, "return_to": "/lia"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/lia")
        self.assertIn(f"Följ upp {lia_id}", self.client.get("/lia").get_data(as_text=True))
        overview = self.client.get("/").get_data(as_text=True)
        self.assertIn(f"Följ upp {lia_id}", overview)
        with db.get_connection() as conn:
            reminder_id = conn.execute(
                "SELECT id FROM opportunity_reminders WHERE opportunity_id=?", (lia_id,)
            ).fetchone()[0]
        done = self.client.post(
            f"/mojlighet/paminnelse/{reminder_id}/klar", data={"return_to": "/"}
        )
        self.assertEqual(done.status_code, 302)
        self.assertEqual(done.headers["Location"], "/")
        with db.get_connection() as conn:
            status = conn.execute("SELECT status FROM opportunity_reminders WHERE id=?", (reminder_id,)).fetchone()[0]
        self.assertEqual(status, "done")
    def test_inbox_search_filters_and_independent_pagination(self):
        for i in range(21):
            self.add_opportunity(f"QueueScale saved {i}", "Ny", "QueueScale employer")
        with db.get_connection() as conn:
            company_id = conn.execute(
                "INSERT INTO companies (name,normalized_name) VALUES ('QueueScale company','queuescale company')"
            ).lastrowid
            conn.execute("INSERT INTO company_monitoring (company_id,active) VALUES (?,1)", (company_id,))
            for i in range(21):
                conn.execute(
                    """INSERT INTO job_source_candidates
                       (title,company,source_name,source_url,description,category,opportunity_type,relevance_score,content_hash)
                       VALUES (?,?,?,?,?,?,?,?,?)""",
                    (f"QueueScale candidate {i}","QueueScale employer","Career page",f"https://queue.example/{i}","LIA SOC", "Blue Team", "LIA / Praktik", 80, f"queue-candidate-{i}"),
                )
                conn.execute(
                    """INSERT INTO company_updates
                       (company_id,update_type,title,snippet,source_name,source_url,provider,content_hash,status)
                       VALUES (?,?,?,?,?,?,?,?,?)""",
                    (company_id,"event",f"QueueScale company event {i}","QueueScale detail","News",f"https://queue.example/event/{i}","Test",f"queue-company-{i}","new"),
                )
            conn.commit()

        response = self.client.get("/inkorg?q=QueueScale")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertEqual(html.count("Visar 1–20 av 21"), 3)
        self.assertIn("saved_page=2", html)
        self.assertIn("jobs_page=2", html)
        self.assertIn("company_page=2", html)

        second_job_page = self.client.get("/inkorg?q=QueueScale&jobs_page=2").get_data(as_text=True)
        self.assertIn("QueueScale candidate 0", second_job_page)
        self.assertNotIn("QueueScale candidate 1</strong>", second_job_page)

        lia_id = self.add_opportunity("NeedleQueue LIA", "Ny", "NeedleQueue Co")
        with db.get_connection() as conn:
            conn.execute(
                """INSERT INTO job_source_candidates
                   (title,company,source_name,source_url,description,category,opportunity_type,relevance_score,content_hash)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                ("NeedleQueue LIA candidate","NeedleQueue Co","Career page","https://needle.example/lia","LIA SOC", "Blue Team", "LIA / Praktik", 80, "needle-lia-candidate"),
            )
            conn.commit()
        filtered = self.client.get("/inkorg?q=NeedleQueue&track=lia&area=Blue+Team&sort=oldest").get_data(as_text=True)
        self.assertIn("NeedleQueue LIA", filtered)
        self.assertIn("NeedleQueue LIA candidate", filtered)
        self.assertIn("NeedleQueue LIA", filtered)

    def test_failed_rss_and_jobtech_sources_can_be_retried_individually(self):
        with db.get_connection() as conn:
            feed_id = conn.execute(
                "INSERT INTO feeds (name,url) VALUES ('Retry feed','https://feed.example/rss')"
            ).lastrowid
            conn.execute(
                "INSERT INTO runs (source,error,finished_at) VALUES ('RSS: Retry feed','Timeout','2026-12-16 10:00:00')"
            )
            conn.execute(
                "INSERT INTO runs (source,error,finished_at) VALUES ('JobTech API (Arbetsförmedlingen)','Temporary API error','2026-12-16 09:00:00')"
            )
            conn.commit()
        settings = self.client.get("/installningar").get_data(as_text=True)
        self.assertIn("Försök igen", settings)
        self.assertIn("Försök igen med JobTech", settings)
        with patch("app.collectors.runner.retry_rss_feed", return_value={"found": 2, "imported": 1, "duplicates": 1, "error": ""}) as retry_rss:
            response = self.client.post("/installningar/forsok-igen", data={"source_kind": "rss", "feed_id": str(feed_id)})
        self.assertEqual(response.status_code, 302)
        retry_rss.assert_called_once_with(feed_id)
        with patch("app.collectors.runner.retry_jobtech_source", return_value={"found": 4, "imported": 2, "duplicates": 1, "error": ""}) as retry_jobtech:
            response = self.client.post("/installningar/forsok-igen", data={"source_kind": "jobtech"})
        self.assertEqual(response.status_code, 302)
        retry_jobtech.assert_called_once_with()

    def test_csv_export_includes_notes_and_dates(self):
        opportunity_id = self.add_opportunity("Export SOC", "Intressant", "ExportCo")
        formula_id = self.add_opportunity("=HYPERLINK", "Ny", "+ExportCo")
        with db.get_connection() as conn:
            conn.execute(
                "UPDATE opportunities SET notes='Follow up next week',published_at='2026-12-01',deadline_date='2027-01-15' WHERE id=?",
                (opportunity_id,),
            )
            conn.execute("UPDATE opportunities SET notes=? WHERE id=?", ("\t=WEBSERVICE", formula_id))
            conn.commit()
        response = self.client.get("/installningar/exportera-csv")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/csv", response.content_type)
        import csv
        from io import StringIO
        rows = list(csv.DictReader(StringIO(response.data.decode("utf-8-sig"))))
        row = next(row for row in rows if row["Rubrik"] == "Export SOC")
        self.assertEqual(row["Egna anteckningar"], "Follow up next week")
        self.assertEqual(row["Publicerad"], "2026-12-01")
        self.assertEqual(row["Sista ansökningsdag"], "2027-01-15")
        formula_row = next(row for row in rows if row["Rubrik"] == "'=HYPERLINK")
        self.assertEqual(formula_row["Företag"], "'+ExportCo")
        self.assertEqual(formula_row["Egna anteckningar"], "'\t=WEBSERVICE")

    def test_settings_backup_download_is_a_valid_sqlite_snapshot(self):
        self.add_opportunity("Backup SOC", "Ny", "BackupCo")
        response = self.client.get("/installningar/backup")
        self.assertEqual(response.status_code, 200)
        import sqlite3
        restored = sqlite3.connect(":memory:")
        restored.deserialize(response.data)
        check = restored.execute("PRAGMA integrity_check").fetchone()[0]
        self.assertEqual(check, "ok")
        self.assertEqual(restored.execute("SELECT COUNT(*) FROM opportunities WHERE title='Backup SOC'").fetchone()[0], 1)
        restored.close()

    def test_old_and_expired_opportunities_are_marked_for_review(self):
        old_id = self.add_opportunity("Old SOC opening", "Ny", "OldCo")
        expired_id = self.add_opportunity("Expired SOC opening", "Ny", "ExpiredCo")
        with db.get_connection() as conn:
            conn.execute(
                "UPDATE opportunities SET published_at='2020-01-01',deadline_date=NULL WHERE id=?",
                (old_id,),
            )
            conn.execute(
                "UPDATE opportunities SET published_at='2026-12-01',deadline_date='2020-02-01' WHERE id=?",
                (expired_id,),
            )
            conn.commit()
        html = self.client.get("/lia").get_data(as_text=True)
        self.assertIn("Sista ansökningsdag passerad", html)
        self.assertIn("Äldre annons · kontrollera att den är aktuell", html)

    def test_notes_company_linking_and_junior_route_removed(self):
        opportunity_id = self.add_opportunity("Cloud Security Internship", "Ny", "NewCo AB")
        note_response = self.client.post(
            f"/mojlighet/{opportunity_id}/anteckningar", data={"notes": "Skicka ansökan på fredag."}
        )
        self.assertEqual(note_response.status_code, 302)
        with db.get_connection() as conn:
            note = conn.execute("SELECT notes FROM opportunities WHERE id=?", (opportunity_id,)).fetchone()[0]
            self.assertEqual(note, "Skicka ansökan på fredag.")

        linked = self.client.post(
            f"/mojlighet/{opportunity_id}/foretag",
            data={"company_id": "new", "company_name": "NewCo AB", "website": "https://newco.example", "location": "Kista"},
        )
        self.assertEqual(linked.status_code, 302)
        with db.get_connection() as conn:
            opportunity = conn.execute("SELECT company_id FROM opportunities WHERE id=?", (opportunity_id,)).fetchone()
            company = conn.execute("SELECT * FROM companies WHERE id=?", (opportunity[0],)).fetchone()
        self.assertEqual(company["name"], "NewCo AB")
        self.assertEqual(company["website"], "https://newco.example")
        self.assertEqual(company["location"], "Kista")
        lia_html = self.client.get("/lia").get_data(as_text=True)
        self.assertIn("Skicka ansökan på fredag.", lia_html)
        self.assertIn("NewCo AB", lia_html)
        self.assertIn(f"/foretag/{company['id']}", lia_html)
        self.assertEqual(self.client.get("/juniorjobb").status_code, 404)
        self.assertEqual(self.client.get("/sparade").headers["Location"], "/lia")
        home = self.client.get("/").get_data(as_text=True)
        self.assertNotIn("Juniorjobb", home)
        self.assertNotIn("Mina träffar", home)
        self.assertNotIn("main.toggle_flag", home)
    def test_material_tab_only_handles_documents_and_links(self):
        response = self.client.get("/material")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("Importera material", html)
        self.assertIn("Lägg till dokument och länkar", html)
        self.assertNotIn("Importera inlägg", html)
        self.assertNotIn('name="pasted_text"', html)
        self.assertIn('name="files"', html)
        self.assertEqual(self.client.get("/foretag/importera").status_code, 404)
        menu = html[html.index('<nav class="menu">'):html.index('</nav>')]
        self.assertIn("Importera material", menu)
        self.assertNotIn("Importera inlägg", menu)


if __name__ == "__main__":
    unittest.main()
