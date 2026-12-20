"""Map rendering and manual coordinate selection tests."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app import create_app, db


class CompanyMapTests(unittest.TestCase):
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

    def create_mapped_company(self):
        with db.get_connection() as conn:
            company_id = conn.execute(
                """INSERT INTO companies
                   (name, normalized_name, website, normalized_website, location, county,
                    latitude, longitude, coordinate_precision)
                   VALUES ('Map Example AB', 'map example ab', 'https://map.example',
                           'map.example', 'Kista', 'Stockholms län', 59.403, 17.944, 'approximate')"""
            ).lastrowid
            discovery_id = conn.execute(
                "INSERT INTO company_discoveries (company_id, title, status) "
                "VALUES (?, 'SOC practice', 'historical_signal')",
                (company_id,),
            ).lastrowid
            conn.execute(
                "INSERT INTO company_discovery_categories (discovery_id, category) VALUES (?, 'Blue Team')",
                (discovery_id,),
            )
            conn.execute(
                """INSERT INTO opportunities
                   (title, company, category, opportunity_type, company_id)
                   VALUES ('Junior pentest', 'Map Example AB', 'Red Team', 'Juniorjobb', ?)""",
                (company_id,),
            )
        return company_id

    def test_full_map_and_dashboard_use_same_saved_company_coordinates(self):
        company_id = self.create_mapped_company()
        full = self.client.get("/karta")
        self.assertEqual(full.status_code, 200)
        full_html = full.get_data(as_text=True)
        maps_js = Path(__file__).resolve().parents[1] / "static" / "maps.js"
        self.assertIn("OpenStreetMap contributors", maps_js.read_text(encoding="utf-8"))
        self.assertIn("Map Example AB", full_html)
        self.assertIn("Red Team", full_html)
        self.assertIn("/static/vendor/leaflet/leaflet.js", full_html)
        self.assertIn("/static/maps.js", full_html)
        leaflet = self.client.get("/static/vendor/leaflet/leaflet.js")
        self.assertEqual(leaflet.status_code, 200)
        self.assertIn(b"1.9.4", leaflet.data[:200])
        leaflet.close()
        leaflet_css = self.client.get("/static/vendor/leaflet/leaflet.css")
        self.assertEqual(leaflet_css.status_code, 200)
        leaflet_css.close()
        self.assertIn("Map Example AB", full_html)

        home = self.client.get("/")
        self.assertEqual(home.status_code, 200)
        home_html = home.get_data(as_text=True)
        self.assertNotIn("Öppna företagskartan", home_html)
        self.assertNotIn("Företagsöversikt", home_html)
        self.assertNotIn("overview-company-map-panel", home_html)
        self.assertNotIn("home-map-points", home_html)
        self.assertIn("/karta", home_html)

    def test_address_does_not_guess_coordinates_and_manual_coordinates_map(self):
        response = self.client.post(
            "/foretag/ny",
            data={
                "name": "Address Only AB",
                "location": "Kista",
                "street_address": "Isafjordsgatan 1",
                "action": "save",
            },
        )
        self.assertEqual(response.status_code, 302)
        with db.get_connection() as conn:
            row = conn.execute("SELECT * FROM companies WHERE name='Address Only AB'").fetchone()
            self.assertIsNone(row["latitude"])
            self.assertIsNone(row["longitude"])
            company_id = row["id"]
        profile = self.client.get(f"/foretag/{company_id}/redigera").get_data(as_text=True)
        self.assertIn("Kartan behöver koordinater", profile)

        # Supplying reviewed coordinates is what creates a map marker.
        saved = self.client.post(
            f"/foretag/{company_id}/redigera",
            data={
                "name": "Address Only AB", "location": "Kista",
                "street_address": "Isafjordsgatan 1", "latitude": "59.403",
                "longitude": "17.944", "coordinate_precision": "approximate",
                "coordinate_source": "Manuellt verifierat", "action": "save",
            },
        )
        self.assertEqual(saved.status_code, 302)
        page = self.client.get("/karta").get_data(as_text=True)
        self.assertIn("Address Only AB", page)
        self.assertIn("59.403", page)

    def test_homepage_panel_order_and_copy(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        stats = html.index('class="stat-grid"')
        opportunities = html.index("Senaste möjligheter")
        company_events = html.index("Företagsbevakning", opportunities)
        self.assertLess(stats, opportunities)
        self.assertLess(opportunities, company_events)
        self.assertNotIn("Samla företag, dokument och möjligheter", html)
        self.assertNotIn("Företagsöversikt", html)
        self.assertIn("Starta en ny sökning", html)
        self.assertIn('class="hero-mascot"', html)
        self.assertIn('alt="LIA Radar-roboten"', html)
        self.assertIn("Samla LIA-möjligheter, företag och uppföljningar på ett ställe.", html)
        self.assertNotIn("LOKAL BEVAKNING FÖR DIN LIA-SÖKNING", html)
        self.assertNotIn("Ditt LIA-mål", html)
        self.assertIn("Senaste LIA / praktik", html)
        self.assertIn("Events &amp; Webinars", html)
        self.assertIn("Inga nya event eller webbinarier hittades.", html)
        self.assertNotIn("Nyheter &amp; artiklar", html)
        self.assertIn('name="return_to" value="/"', html)
        self.assertIn('value="6" selected', html)
        radar_panel = html[html.index('class="panel company-radar-home"'):html.index('class="panel next-steps-panel"')]
        self.assertNotIn("data-busy-form", radar_panel)
        self.assertIn("Kontrollera företag", radar_panel)
        self.assertIn("Öppna Företagsbevakning", radar_panel)
        css = (Path(__file__).resolve().parents[1] / "static" / "style.css").read_text(encoding="utf-8")
        self.assertIn(".home-company-lookback-form button,", css)
        self.assertIn(".home-panel-actions > .btn { min-width:180px; }", css)
        self.assertNotIn("Juniorjobb", html)
        self.assertNotIn("Bevakade inriktningar", html)
        self.assertNotIn("Sök jobb i de tre områdena", html)
        self.assertIn("Om skaparen", html)
        self.assertIn("Robert Redai, skapare av LIA Radar", html)
        self.assertIn("https://www.linkedin.com/in/robert-redai-b30b66136/", html)
        self.assertIn("GitHub-projektlänk kommer snart", html)
        self.assertNotIn("Din LIA-marknadsbevakning", html)
        self.assertNotIn("DIN PERSONLIGA LIA-HANDLEDare", html)

    def test_companies_without_coordinates_do_not_appear_as_map_markers(self):
        with db.get_connection() as conn:
            conn.execute("INSERT INTO companies (name, normalized_name, street_address) VALUES ('No Pin AB', 'no pin ab', 'Isafjordsgatan 1')")
        response = self.client.get("/karta")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("No Pin AB", html)
        self.assertIn("Utan koordinater", html)
        self.assertIn("Isafjordsgatan 1", html)
        # The embedded coordinate array is empty; company appears only in the unmapped list.
        self.assertIn('<script type="application/json" id="company-map-points">[]</script>', html)


if __name__ == "__main__":
    unittest.main()
