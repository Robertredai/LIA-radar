"""Tests for safe local document import and review-before-save workflow."""
import io
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import requests
from unittest.mock import patch

from app import create_app, db
from app.collectors import ensure_defaults
from app.material_ingest import (
    ExtractionError, _PinnedIPAdapter, extract_company_records, extract_document,
    fetch_public_page, validate_public_link,
)


class MaterialExtractionTests(unittest.TestCase):
    def test_text_and_html_extract_without_script_content(self):
        title, text = extract_document("notes.txt", "Företag: Nord AB\nTitel: LIA SOC".encode("utf-8"))
        self.assertEqual(title, "notes.txt")
        self.assertIn("Företag: Nord AB", text)
        title, text = extract_document(
            "source.html",
            b"<html><head><title>Karriar</title><script>secret()</script></head><body><h1>LIA SOC</h1></body></html>",
        )
        self.assertEqual(title, "Karriar")
        self.assertIn("LIA SOC", text)
        self.assertNotIn("secret", text)

    def test_pinned_https_transport_connects_by_ip_but_keeps_host_and_tls_name(self):
        request = requests.Request("GET", "https://public.example/jobs?x=1").prepare()
        response = SimpleNamespace(url=request.url, request=request)
        adapter = _PinnedIPAdapter("public.example", "93.184.216.34", tls=True)
        observed = {}
        def capture_pinned_request(sent_request, **kwargs):
            observed["url"] = sent_request.url
            observed["host"] = sent_request.headers.get("Host")
            return response
        try:
            with patch("requests.adapters.HTTPAdapter.send", side_effect=capture_pinned_request):
                adapter.send(request, stream=True, timeout=(3, 5), verify=True, cert=None, proxies={})
            self.assertEqual(observed["url"], "https://93.184.216.34/jobs?x=1")
            self.assertEqual(observed["host"], "public.example")
            self.assertEqual(adapter.poolmanager.connection_pool_kw["server_hostname"], "public.example")
            self.assertEqual(adapter.poolmanager.connection_pool_kw["assert_hostname"], "public.example")
        finally:
            adapter.close()

    def test_safe_page_fetch_can_extract_bounded_internal_links(self):
        body = b'<html><head><title>Events</title></head><body><a href="/event/">Events &amp; Webinars</a><a href="https://offsite.example/">Other</a></body></html>'
        response = SimpleNamespace(
            is_redirect=False,
            is_permanent_redirect=False,
            status_code=200,
            headers={"Content-Type": "text/html"},
            url="https://company.example/",
            iter_content=lambda size: iter([body]),
            close=lambda: None,
        )
        def validated(value, *, with_target=False):
            return (value, "company.example", "93.184.216.34") if with_target else value

        with patch("app.material_ingest._validate_public_url", side_effect=validated), \
             patch("app.material_ingest._robots_permits", return_value=True), \
             patch("app.material_ingest._pinned_get", return_value=response):
            title, text, final_url, links = fetch_public_page(
                "https://company.example/", include_links=True
            )
        self.assertEqual(title, "Events")
        self.assertIn("Events & Webinars", text)
        self.assertEqual(final_url, "https://company.example/")
        self.assertEqual(links, [
            {"href": "/event/", "text": "Events & Webinars"},
            {"href": "https://offsite.example/", "text": "Other"},
        ])

    def test_docx_and_xlsx_are_read_in_memory(self):
        from docx import Document
        from openpyxl import Workbook

        word = Document()
        word.add_paragraph("Företag: NordSecure AB")
        word.add_paragraph("Titel: LIA SOC")
        word_bytes = io.BytesIO()
        word.save(word_bytes)
        _, word_text = extract_document("brief.docx", word_bytes.getvalue())
        self.assertIn("NordSecure AB", word_text)

        workbook = Workbook()
        sheet = workbook.active
        sheet.append(["Företag", "NordSecure AB"])
        sheet.append(["Titel", "Junior SOC"])
        xlsx_bytes = io.BytesIO()
        workbook.save(xlsx_bytes)
        _, sheet_text = extract_document("tracker.xlsx", xlsx_bytes.getvalue())
        self.assertIn("NordSecure AB", sheet_text)
        self.assertIn("Junior SOC", sheet_text)

    def test_xlsx_extracts_many_employers_and_contact_columns(self):
        from openpyxl import Workbook
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(["Employer", "Website", "City", "Contact person", "Email", "Phone", "Sector"])
        sheet.append(["North Secure AB", "https://north.example", "Kista", "Anna Andersson", "anna@north.example", "08-123456", "SOC services"])
        sheet.append(["Blue Shield", "blueshield.example", "Stockholm", "Bo Berg", "bo@blue.example", "0701234567", "Penetration testing"])
        data = io.BytesIO()
        workbook.save(data)
        title, extracted = extract_document("employers.xlsx", data.getvalue())
        records = extract_company_records("employers.xlsx", data.getvalue(), extracted)
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0]["company_name"], "North Secure AB")
        self.assertEqual(records[0]["contact_email"], "anna@north.example")
        self.assertIn("Sector: SOC services", records[0]["notes"])
        self.assertEqual(records[1]["company_name"], "Blue Shield")

    def test_real_pdf_table_extracts_employers_and_contacts(self):
        columns = [30, 130, 250, 350, 500, 680]
        headers = ["Employer", "Website", "City", "Contact person", "Email", "Phone"]
        data_rows = [
            ["North Secure AB", "north.example", "Kista", "Anna Andersson", "anna@north.example", "08-123456"],
            ["Blue Shield", "blue.example", "Stockholm", "Bo Berg", "bo@blue.example", "0701234567"],
        ]
        commands = [f"BT /F1 10 Tf {x} 550 Td ({value}) Tj ET" for x, value in zip(columns, headers)]
        for row_index, row in enumerate(data_rows):
            commands.extend(f"BT /F1 10 Tf {x} {520 - row_index * 24} Td ({value}) Tj ET" for x, value in zip(columns, row))
        stream = "\n".join(commands).encode("ascii")
        objects = [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 842 595] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        ]
        pdf = bytearray(b"%PDF-1.4\n")
        offsets = [0]
        for obj_id, obj in enumerate(objects, 1):
            offsets.append(len(pdf))
            pdf.extend(f"{obj_id} 0 obj\n".encode() + obj + b"\nendobj\n")
        xref = len(pdf)
        pdf.extend(f"xref\n0 {len(objects) + 1}\n".encode() + b"0000000000 65535 f \n")
        for offset in offsets[1:]:
            pdf.extend(f"{offset:010d} 00000 n \n".encode())
        pdf.extend(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
        pdf_bytes = bytes(pdf)
        _, extracted = extract_document("employers.pdf", pdf_bytes)
        records = extract_company_records("employers.pdf", pdf_bytes, extracted)
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0]["contact_email"], "anna@north.example")
        self.assertEqual(records[1]["contact_phone"], "0701234567")

    def test_pdf_labelled_company_blocks_extract_multiple_records(self):
        text = (
            "Företag: North Secure AB\nWebbplats: https://north.example\n"
            "Kontaktperson: Anna Andersson\nE-post: anna@north.example\n\n"
            "Företag: Blue Shield\nOrt: Stockholm\nTelefon: 0701234567"
        )
        records = extract_company_records("employers.pdf", b"pdf bytes", text)
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0]["contact_name"], "Anna Andersson")
        self.assertEqual(records[1]["location"], "Stockholm")
        table = "Employer | Website | Contact | Email\nNorth AB | north.example | Eva Ek | eva@north.example\nSouth AB | south.example | Per Persson | per@south.example"
        tabular = extract_company_records("table.pdf", b"pdf bytes", table)
        self.assertEqual(len(tabular), 2)
        self.assertEqual(tabular[1]["company_name"], "South AB")

    def test_eml_extracts_headers_and_plain_body_locally(self):
        raw = (
            "From: careers@example.test\r\n"
            "To: student@example.test\r\n"
            "Subject: LIA SOC event\r\n"
            "Date: Tue, 16 Dec 2026 10:00:00 +0000\r\n"
            "Content-Type: text/plain; charset=utf-8\r\n"
            "\r\nFöretag: NordSecure AB\nTitel: LIA SOC webinar"
        ).encode("utf-8")
        title, text = extract_document("invitation.eml", raw)
        self.assertEqual(title, "LIA SOC event")
        self.assertIn("Från: careers@example.test", text)
        self.assertIn("NordSecure AB", text)

    def test_unsupported_and_oversized_files_are_rejected(self):
        with self.assertRaises(ExtractionError):
            extract_document("macro.docm", b"anything")
        with self.assertRaises(ExtractionError):
            extract_document("too-big.txt", b"x" * (8 * 1024 * 1024 + 1))

    def test_private_network_urls_are_rejected(self):
        for url in ("http://127.0.0.1/", "http://localhost/", "http://10.0.0.1/"):
            with self.subTest(url=url), self.assertRaises(ExtractionError):
                validate_public_link(url)


class MaterialImportRouteTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test.db"
        self.db_patch = patch.object(db, "DB_PATH", self.db_path)
        self.db_patch.start()
        self.app = create_app()
        self.app.config.update(TESTING=True)
        self.client = self.app.test_client()

    def tearDown(self):
        self.db_patch.stop()
        self.temp_dir.cleanup()

    def test_upload_is_local_and_saved_only_after_review(self):
        content = (
            "F\u00f6retag: NordSecure AB\n"
            "Webbplats: https://nordsecure.example\n"
            "Plats: Kista\nL\u00e4n: Stockholms l\u00e4n\n"
            "Titel: LIA SOC-praktik\n"
            "Sammanfattning: Arbeta med SIEM och incidenthantering."
        ).encode("utf-8")
        response = self.client.post(
            "/material",
            data={"files": (io.BytesIO(content), "source.txt")},
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 302)
        with db.get_connection() as conn:
            row = conn.execute("SELECT * FROM material_imports").fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row["status"], "needs_review")
            self.assertIn("NordSecure AB", row["extracted_text"])
            item_id = row["id"]
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM company_discoveries").fetchone()[0], 0)

        review = self.client.get(f"/material/{item_id}")
        self.assertEqual(review.status_code, 200)
        html = review.get_data(as_text=True)
        self.assertIn("NordSecure AB", html)
        self.assertIn("GRANSKA FÖRE SPARNING", html)

        saved = self.client.post(
            f"/material/{item_id}",
            data={
                "company_name": "NordSecure AB",
                "website": "https://nordsecure.example",
                "location": "Kista",
                "county": "Stockholms l\u00e4n",
                "title": "LIA SOC-praktik",
                "opportunity_type": "LIA / Praktik",
                "status": "historical_signal",
                "categories": ["Blue Team"],
                "published_date": "",
                "deadline_date": "",
                "start_date": "",
                "end_date": "",
                "contact": "",
                "summary": "Arbeta med SIEM.",
                "notes": "",
                "company_choice": "new",
            },
        )
        self.assertEqual(saved.status_code, 302)
        with db.get_connection() as conn:
            discovery = conn.execute("SELECT * FROM company_discoveries").fetchone()
            self.assertEqual(discovery["status"], "historical_signal")
            self.assertEqual(discovery["opportunity_type"], "LIA / Praktik")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0], 1)
            saved_import = conn.execute("SELECT status, extracted_text FROM material_imports").fetchone()
            self.assertEqual(saved_import["status"], "saved")
            self.assertEqual(saved_import["extracted_text"], "")

    def test_bulk_employer_import_creates_company_profiles_after_review(self):
        from openpyxl import Workbook
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(["Employer", "Website", "City", "Contact person", "Email", "Phone"])
        sheet.append(["North Secure AB", "https://north.example", "Kista", "Anna Andersson", "anna@north.example", "08-123456"])
        sheet.append(["Blue Shield", "https://blue.example", "Stockholm", "Bo Berg", "bo@blue.example", "0701234567"])
        payload = io.BytesIO()
        workbook.save(payload)
        response = self.client.post(
            "/material", data={"files": (io.BytesIO(payload.getvalue()), "employers.xlsx")},
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 302)
        with db.get_connection() as conn:
            row = conn.execute("SELECT * FROM material_imports").fetchone()
            item_id = row["id"]
            draft = __import__("json").loads(row["draft_json"])
            self.assertEqual(len(draft["companies"]), 2)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0], 0)

        review = self.client.get(f"/material/{item_id}")
        self.assertEqual(review.status_code, 200)
        self.assertIn("2 arbetsgivare", review.get_data(as_text=True))
        data = {
            "company_name": ["North Secure AB", "Blue Shield"],
            "website": ["https://north.example", "https://blue.example"],
            "location": ["Kista", "Stockholm"],
            "county": ["", ""],
            "contact_name": ["Anna Andersson", "Bo Berg"],
            "contact_role": ["", ""],
            "contact_email": ["anna@north.example", "bo@blue.example"],
            "contact_phone": ["08-123456", "0701234567"],
            "notes": ["", ""],
            "company_choice": ["new", "new"],
        }
        saved = self.client.post(f"/material/{item_id}", data=data)
        self.assertEqual(saved.status_code, 302)
        with db.get_connection() as conn:
            companies = conn.execute("SELECT * FROM companies ORDER BY name").fetchall()
            self.assertEqual(len(companies), 2)
            north = next(row for row in companies if row["name"] == "North Secure AB")
            self.assertEqual(north["contact_email"], "anna@north.example")
            self.assertEqual(north["contact_name"], "Anna Andersson")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM company_discoveries").fetchone()[0], 0)
            material = conn.execute("SELECT status, extracted_text FROM material_imports WHERE id=?", (item_id,)).fetchone()
            self.assertEqual(material["status"], "saved")
            self.assertEqual(material["extracted_text"], "")

    def test_bulk_import_only_fills_blank_fields_on_existing_profiles(self):
        from openpyxl import Workbook
        with db.get_connection() as conn:
            conn.execute(
                "INSERT INTO companies (name, normalized_name, contact_email) VALUES (?, ?, ?)",
                ("North Secure AB", "north secure ab", "old@north.example"),
            )
            existing_id = conn.execute("SELECT id FROM companies WHERE name=?", ("North Secure AB",)).fetchone()[0]
            conn.commit()
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(["Employer", "Email", "Phone"])
        sheet.append(["North Secure AB", "new@north.example", "08-123456"])
        sheet.append(["Blue Shield", "bo@blue.example", "0701234567"])
        payload = io.BytesIO()
        workbook.save(payload)
        self.client.post("/material", data={"files": (io.BytesIO(payload.getvalue()), "list.xlsx")}, content_type="multipart/form-data")
        with db.get_connection() as conn:
            item_id = conn.execute("SELECT id FROM material_imports WHERE status='needs_review'").fetchone()[0]
        data = {
            "company_name": ["North Secure AB", "Blue Shield"], "website": ["", ""],
            "location": ["", ""], "county": ["", ""],
            "contact_name": ["", ""], "contact_role": ["", ""],
            "contact_email": ["new@north.example", "bo@blue.example"],
            "contact_phone": ["08-123456", "0701234567"], "notes": ["", ""],
            "company_choice": [f"match:{existing_id}", "new"],
        }
        response = self.client.post(f"/material/{item_id}", data=data)
        self.assertEqual(response.status_code, 302)
        with db.get_connection() as conn:
            existing = conn.execute("SELECT * FROM companies WHERE id=?", (existing_id,)).fetchone()
            self.assertEqual(existing["contact_email"], "old@north.example")
            self.assertEqual(existing["contact_phone"], "08-123456")
            self.assertIn("new@north.example", existing["notes"])
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM companies WHERE name='Blue Shield'").fetchone()[0], 1)

    def test_linkedin_is_saved_without_automatic_fetch(self):
        url = "https://www.linkedin.com/posts/example"
        with patch("app.routes.validate_public_link", return_value=url), \
             patch("app.routes.fetch_public_page") as fetch:
            response = self.client.post("/material", data={"links": url})
        self.assertEqual(response.status_code, 302)
        fetch.assert_not_called()
        with db.get_connection() as conn:
            row = conn.execute("SELECT * FROM material_imports").fetchone()
            self.assertEqual(row["source_type"], "manual_link")
            self.assertEqual(row["source_url"], url)
            self.assertIn("LinkedIn hämtas inte automatiskt", row["extraction_note"])

    def test_startup_defaults_do_not_delete_existing_feeds_or_imports(self):
        with db.get_connection() as conn:
            conn.execute("INSERT INTO feeds (name, url) VALUES (?, ?)",
                         ("Legacy custom feed", "https://legacy.example/rss"))
            conn.execute(
                "INSERT INTO opportunities (title, company, source, category, opportunity_type) "
                "VALUES (?, ?, ?, ?, ?)",
                ("Existing real role", "Real Company", "JobTech API (Arbetsförmedlingen)", "Blue Team", "Juniorjobb"),
            )
            conn.commit()
        ensure_defaults()
        with db.get_connection() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM feeds WHERE name='Legacy custom feed'").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM opportunities WHERE title='Existing real role'").fetchone()[0], 1)

    def test_settings_save_custom_keywords_for_matching(self):
        initial = self.client.get("/installningar").get_data(as_text=True)
        self.assertIn("head of", initial)
        response = self.client.post(
            "/installningar/sokord",
            data={"keywords_exclude": "senior\nmanager", "custom_blue": "digital forensics\nSIEM",
                  "custom_red": "binary testing", "custom_other": "cloud forensics",
                  "custom_lia": "work placement", "custom_junior": "trainee"},
        )
        self.assertEqual(response.status_code, 302)
        from app.collectors.keywords import get_custom_keywords
        values = get_custom_keywords()
        self.assertEqual(values["blue"], ["digital forensics", "SIEM"])
        self.assertEqual(values["lia"], ["work placement"])
        page = self.client.get("/installningar")
        rendered = page.get_data(as_text=True)
        self.assertIn("digital forensics", rendered)
        self.assertIn("digital forensics\nSIEM", rendered)
        self.assertIn("standardfraser", rendered)
        self.assertIn("Undantagsord i annonstiteln", rendered)
        self.assertIn("manager", rendered)

    def test_csrf_token_required_outside_test_mode(self):
        self.app.testing = False
        page = self.client.get("/material")
        self.assertEqual(page.status_code, 200)
        body = page.get_data(as_text=True)
        token = re.search(r'name="csrf_token" value="([^"]+)"', body).group(1)
        rejected = self.client.post("/material", data={})
        self.assertEqual(rejected.status_code, 400)
        accepted = self.client.post("/material", data={"csrf_token": token})
        self.assertEqual(accepted.status_code, 200)


if __name__ == "__main__":
    unittest.main()
