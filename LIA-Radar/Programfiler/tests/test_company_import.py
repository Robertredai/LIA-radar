"""Tests for conservative local extraction helpers used by document review."""
import unittest

from app.company_import import analyze_pasted_text, normalize_company_name, normalize_website


class LocalAnalysisTests(unittest.TestCase):
    def test_extracts_only_labelled_fields_and_never_assumes_open_status(self):
        text = """Företag: NorrSecure AB
Webbplats: https://www.norrsecure.example/careers
Plats: Kista
Län: Stockholms län
Titel: LIA SOC-praktik
Sista ansökningsdag: 2026-02-07
Kontakt: studentkontakt@example.test
Sammanfattning: Arbeta med SIEM och incidenthantering.
RAW BODY MUST NOT PERSIST
Penetration testing is also part of the security team."""
        result = analyze_pasted_text(text)
        self.assertEqual(result["company_name"], "NorrSecure AB")
        self.assertEqual(result["website"], "https://www.norrsecure.example/careers")
        self.assertEqual(result["location"], "Kista")
        self.assertEqual(result["county"], "Stockholms län")
        self.assertEqual(result["deadline_date"], "2026-02-07")
        self.assertEqual(result["contact"], "studentkontakt@example.test")
        self.assertEqual(result["opportunity_type"], "LIA / Praktik")
        self.assertEqual(result["status"], "historical_signal")
        self.assertEqual(result["categories"], ["Blue Team", "Red Team"])
        self.assertNotIn("RAW BODY MUST NOT PERSIST", str(result))
        self.assertEqual(normalize_company_name("  NORTH   SECURE ab. "), "north secure ab")
        self.assertEqual(
            normalize_website("https://WWW.Example.org/path/"),
            "example.org/path",
        )

    def test_date_parser_supports_explicit_swedish_month(self):
        result = analyze_pasted_text("Publicerad: 7 februari 2026")
        self.assertEqual(result["published_date"], "2026-02-07")


if __name__ == "__main__":
    unittest.main()
