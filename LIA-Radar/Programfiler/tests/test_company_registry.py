"""Company register, profiles, dedupe review, and signal-management tests."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import create_app, db


class CompanyRegistryRouteTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test.db"
        self.db_path_patch = patch.object(db, "DB_PATH", self.db_path)
        self.db_path_patch.start()
        self.app = create_app()
        self.app.config.update(TESTING=True)
        self.client = self.app.test_client()

    def tearDown(self):
        self.db_path_patch.stop()
        self.temp_dir.cleanup()

    def create_company(self, **overrides):
        data = {
            "name": "Secure North AB",
            "website": "https://securenorth.example",
            "location": "Kista",
            "county": "Stockholms län",
            "latitude": "59.403",
            "longitude": "17.944",
            "coordinate_precision": "approximate",
            "coordinate_source": "Manuellt placerad ortspunkt",
            "notes": "Testanteckning",
        }
        data.update(overrides)
        response = self.client.post("/foretag/ny", data=data)
        self.assertEqual(response.status_code, 302)
        with db.get_connection() as conn:
            return conn.execute("SELECT id FROM companies ORDER BY id DESC LIMIT 1").fetchone()[0]

    def add_discovery(self, company_id, title="SOC signal", status="historical_signal"):
        with db.get_connection() as conn:
            return conn.execute(
                "INSERT INTO company_discoveries (company_id, title, status) VALUES (?, ?, ?)",
                (company_id, title, status),
            ).lastrowid

    def test_register_search_sort_recurring_filter_and_profile(self):
        company_id = self.create_company()
        self.add_discovery(company_id, "First signal")
        self.add_discovery(company_id, "Second signal", "potential_employer")
        self.client.post("/foretag/ny", data={"name": "Different Company"})

        response = self.client.get("/foretag?q=Secure&county=Stockholms+län&sort=signals&recurring=1")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("Secure North AB", html)
        self.assertNotIn("Different Company", html)
        self.assertIn("Återkommande", html)

        profile = self.client.get(f"/foretag/{company_id}")
        self.assertEqual(profile.status_code, 200)
        self.assertIn("Företagsuppgifter", profile.get_data(as_text=True))
        self.assertIn("Second signal", profile.get_data(as_text=True))
        self.assertIn("Ungefärlig", profile.get_data(as_text=True))

    def test_company_name_match_requires_review_and_no_automatic_merge(self):
        original_id = self.create_company()
        response = self.client.post("/foretag/ny", data={"name": "SECURE   NORTH ab"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("Granska möjlig dubblett", response.get_data(as_text=True))
        with db.get_connection() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0], 1)

        response = self.client.post(
            "/foretag/ny",
            data={"name": "SECURE   NORTH ab", "duplicate_choice": str(original_id)},
        )
        self.assertEqual(response.status_code, 302)
        with db.get_connection() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0], 1)

        response = self.client.post(
            "/foretag/ny",
            data={"name": "SECURE   NORTH ab", "duplicate_choice": "separate"},
        )
        self.assertEqual(response.status_code, 302)
        with db.get_connection() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0], 2)

    def test_edit_profile_validates_coordinates_and_updates_fields(self):
        company_id = self.create_company()
        edit_page = self.client.get(f"/foretag/{company_id}/redigera")
        self.assertEqual(edit_page.status_code, 200)
        self.assertIn("Redigera företag", edit_page.get_data(as_text=True))
        response = self.client.post(
            f"/foretag/{company_id}/redigera",
            data={
                "name": "Secure North AB",
                "website": "https://secure-north.example",
                "location": "Sollentuna",
                "county": "Stockholms län",
                "latitude": "59.428",
                "longitude": "17.950",
                "coordinate_precision": "exact",
                "coordinate_source": "Manuell kontroll",
                "notes": "Uppdaterat",
            },
        )
        self.assertEqual(response.status_code, 302)
        with db.get_connection() as conn:
            row = conn.execute("SELECT * FROM companies WHERE id = ?", (company_id,)).fetchone()
            self.assertEqual(row["location"], "Sollentuna")
            self.assertEqual(row["coordinate_precision"], "exact")
            self.assertEqual(row["notes"], "Uppdaterat")

        invalid = self.client.post(
            f"/foretag/{company_id}/redigera",
            data={"name": "Secure North AB", "latitude": "59.4"},
        )
        self.assertEqual(invalid.status_code, 200)
        self.assertIn("Ange både latitud och longitud", invalid.get_data(as_text=True))

    def test_company_delete_preserves_and_unlinks_related_data(self):
        company_id = self.create_company()
        discovery_id = self.add_discovery(company_id)
        with db.get_connection() as conn:
            conn.execute(
                "INSERT INTO opportunities (title, company, company_id) VALUES (?, ?, ?)",
                ("Junior SOC", "Secure North AB", company_id),
            )

        unconfirmed = self.client.post(f"/foretag/{company_id}/ta-bort", data={})
        self.assertEqual(unconfirmed.status_code, 302)
        with db.get_connection() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0], 1)

        response = self.client.post(
            f"/foretag/{company_id}/ta-bort", data={"confirm": "yes"}
        )
        self.assertEqual(response.status_code, 302)
        with db.get_connection() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0], 0)
            self.assertIsNone(conn.execute(
                "SELECT company_id FROM company_discoveries WHERE id = ?", (discovery_id,)
            ).fetchone()[0])
            self.assertIsNone(conn.execute(
                "SELECT company_id FROM opportunities WHERE title = 'Junior SOC'"
            ).fetchone()[0])

    def test_signal_edit_category_replacement_and_confirmed_delete(self):
        company_id = self.create_company()
        discovery_id = self.add_discovery(company_id)
        with db.get_connection() as conn:
            conn.execute(
                "INSERT INTO company_discovery_categories (discovery_id, category) VALUES (?, ?)",
                (discovery_id, "Blue Team"),
            )

        edit_page = self.client.get(f"/foretag/upptackt/{discovery_id}/redigera")
        self.assertEqual(edit_page.status_code, 200)
        self.assertIn("Redigera företagssignal", edit_page.get_data(as_text=True))

        response = self.client.post(
            f"/foretag/upptackt/{discovery_id}/redigera",
            data={
                "company_id": str(company_id),
                "title": "LIA pentest praktik",
                "opportunity_type": "LIA / Praktik",
                "source_name": "Manuell källa",
                "source_url": "https://source.example/post",
                "company_website": "https://securenorth.example",
                "location": "Kista",
                "county": "Stockholms län",
                "status": "ended_opportunity",
                "published_date": "2026-01-01",
                "deadline_date": "",
                "start_date": "",
                "end_date": "",
                "contact": "",
                "summary": "Utgången LIA-möjlighet.",
                "notes": "Verifierad som avslutad.",
                "categories": ["Red Team", "Övrig IT-säkerhet"],
            },
        )
        self.assertEqual(response.status_code, 302)
        with db.get_connection() as conn:
            row = conn.execute("SELECT * FROM company_discoveries WHERE id = ?", (discovery_id,)).fetchone()
            cats = [r[0] for r in conn.execute(
                "SELECT category FROM company_discovery_categories WHERE discovery_id = ? ORDER BY category",
                (discovery_id,),
            )]
            self.assertEqual(row["status"], "ended_opportunity")
            self.assertEqual(row["title"], "LIA pentest praktik")
            self.assertEqual(cats, ["Red Team", "Övrig IT-säkerhet"])

        unconfirmed = self.client.post(f"/foretag/upptackt/{discovery_id}/ta-bort", data={})
        self.assertEqual(unconfirmed.status_code, 302)
        with db.get_connection() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM company_discoveries").fetchone()[0], 1)
        deleted = self.client.post(
            f"/foretag/upptackt/{discovery_id}/ta-bort", data={"confirm": "yes"}
        )
        self.assertEqual(deleted.status_code, 302)
        with db.get_connection() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM company_discoveries").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM company_discovery_categories").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
