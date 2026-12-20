"""PDF export tests for the complete company register."""
from io import BytesIO
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pypdf import PdfReader

from app import create_app, db


class CompanyPdfExportTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path_patch = patch.object(db, "DB_PATH", Path(self.temp_dir.name) / "company-export.db")
        self.db_path_patch.start()
        self.app = create_app()
        self.app.config.update(TESTING=True)
        self.client = self.app.test_client()

    def tearDown(self):
        self.db_path_patch.stop()
        self.temp_dir.cleanup()

    def add_company(self, name, normalized_name, email, notes):
        with db.get_connection() as conn:
            conn.execute(
                """INSERT INTO companies
                   (name, normalized_name, website, normalized_website, location, county,
                    street_address, contact_name, contact_role, contact_email, contact_phone,
                    latitude, longitude, coordinate_precision, coordinate_source, notes)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    name, normalized_name, "https://example.test", "example.test", "Kista",
                    "Stockholms län", "Testgatan 1", "Åsa Öberg", "Säkerhetschef", email,
                    "+46 8 555 0100", 59.403, 17.944, "approximate", "Manuellt verifierat", notes,
                ),
            )
            conn.commit()

    def test_pdf_contains_every_company_and_all_company_table_columns(self):
        self.add_company("ÅÄÖ Säkerhet AB", "aao sikkerhet ab", "asa@example.test", "Anteckning med åäö")
        self.add_company("Beta Systems", "beta systems", "kontakt@example.test", "Rad två\nmed fler detaljer")

        response = self.client.get("/foretag/exportera-pdf")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "application/pdf")
        self.assertIn("lia-radar-foretagsregister-", response.headers["Content-Disposition"])

        reader = PdfReader(BytesIO(response.data))
        text = "\n".join(page.extract_text() or "" for page in reader.pages)
        self.assertIn("2 företag", text)
        self.assertIn("ÅÄÖ Säkerhet AB", text)
        self.assertIn("Beta Systems", text)
        self.assertIn("asa@example.test", text)
        self.assertIn("Anteckning med åäö", text)
        self.assertIn("Normaliserat namn", text)
        self.assertIn("Normaliserad webbplats", text)
        self.assertIn("Kontaktperson", text)
        self.assertIn("Latitud", text)
        self.assertIn("Koordinatkälla", text)
        self.assertIn("Senast ändrad", text)

    def test_company_register_page_offers_full_registry_pdf(self):
        response = self.client.get("/foretag")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Exportera hela registret som PDF", response.data)
        self.assertIn(b"/foretag/exportera-pdf", response.data)

    def test_empty_register_still_exports_a_valid_pdf(self):
        response = self.client.get("/foretag/exportera-pdf")
        self.assertEqual(response.status_code, 200)
        reader = PdfReader(BytesIO(response.data))
        self.assertIn("Inga företag finns i registret.", reader.pages[0].extract_text())


if __name__ == "__main__":
    unittest.main()
