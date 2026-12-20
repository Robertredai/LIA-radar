import tempfile
import unittest
from datetime import date
from pathlib import Path
import threading
import time
from unittest.mock import patch

from app import db
from app.collectors.jobtech import (
    API_URL,
    QUERIES,
    QUERY_WORKERS,
    collect,
    collect_with_errors,
    is_current_ad,
    queries_for_custom_terms,
    role_match_text,
    security_role_text,
)
from app.collectors.runner import import_items
from app.collectors.keywords import evaluate


class JobTechQualityTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_patch = patch.object(db, "DB_PATH", Path(self.temp_dir.name) / "jobtech-test.db")
        self.db_patch.start()
        db.init_db()

    def tearDown(self):
        self.db_patch.stop()
        self.temp_dir.cleanup()

    def test_queries_cover_more_swedish_and_english_security_paths(self):
        self.assertIn("LIA cybersäkerhet", QUERIES)
        self.assertFalse(any(word in query.casefold() for query in QUERIES for word in ("junior", "graduate", "entry-level")))
        custom = queries_for_custom_terms({"blue": ["DFIR"], "red": [], "other": [], "lia": [], "junior": []})
        self.assertIn("DFIR", custom)

    def test_explicit_employer_blurb_does_not_create_role_relevance(self):
        description = """Om arbetsgivaren
The company provides IT services to clients with high security requirements.
Din profil
Du gillar service och användarstöd.
Dina arbetsuppgifter
Som junior IT-supporttekniker hjälper du användare med datorer och skrivare.
"""
        role_text = role_match_text(description)
        self.assertNotIn("high security requirements", role_text)
        self.assertIn("användarstöd", role_text)
        self.assertEqual(evaluate("LIA IT-supporttekniker", role_text), (0, "", ""))

    def test_optional_and_client_security_mentions_do_not_turn_linux_admin_into_cyber_role(self):
        description = """Om rollen
Rollen gäller administration av Linux-system, nätverk och infrastruktur.
Rollen passar dig som är i början av din karriär.
Skallkrav
Säkerhetsprövning enligt säkerhetsskyddslagen krävs.
Meriterande
Nätverkssäkerhet och brandväggskonfiguration är meriterande.
Om dig
Du är nyfiken och vill utvecklas inom Linux.
Om kunden
Kunden är ett försvars- och säkerhetsföretag.
"""
        match_text = role_match_text(description)
        self.assertNotIn("Nätverkssäkerhet", match_text)
        self.assertNotIn("försvars- och säkerhetsföretag", match_text)
        self.assertEqual(evaluate("Junior Linux Engineer", match_text), (0, "", ""))

    def test_core_it_security_duties_require_a_lia_signal(self):
        description = """Vill du utvecklas inom IT-drift och IT-säkerhet?
Du kan vara i början av din karriär.
Arbetsuppgifter
IT-säkerhet är en viktig del av arbetet: patchning, uppdateringar, sårbarhetshantering och uppföljning av säkerhetshändelser.
"""
        self.assertEqual(evaluate("IT-drifttekniker", role_match_text(description)), (0, "", ""))

    def test_support_role_is_kept_when_it_has_a_real_security_specialism(self):
        result = evaluate(
            "LIA IT-supporttekniker",
            "Du arbetar med SIEM-larm, incidenthantering och eskalering till SOC.",
        )
        self.assertGreater(result[0], 0)
        self.assertEqual(result[1:], ("Blue Team", "LIA / Praktik"))

    def test_incidental_security_mentions_in_four_non_security_ads_are_rejected(self):
        ads = [
            (
                "Junior systemingenjör inom IP-nät",
                "Nu söker vi en junior systemingenjör med intresse för nätverk och IT-säkerhet.\n"
                "Om tjänsten\nUtforma och utveckla Försvarsmaktens IP-nät. Granska teknisk dokumentation.\n"
                "Om dig\nGrundläggande kunskaper i IT-säkerhet.",
            ),
            (
                "DevOps Engineer",
                "Looking for your next challenge as a Senior DevOps Engineer.\n"
                "About the role\nBuild CI/CD pipelines and cloud infrastructure; support secure deployments.\n"
                "Your profile\nFive years of experience.\n"
                "It's a plus if you have\nStrong understanding of cloud security.\n"
                "Experience mentoring or guiding junior engineers.",
            ),
            (
                "Junior Systemutvecklare Autonomi",
                "Junior systemutvecklare för autonoma farkoster.\n"
                "Din roll\nUtveckla algoritmer, testa och verifiera autonoma system.\n"
                "Din Profil\nMeriterande kunskaper:\nKunskap inom IT-säkerhet och nätverk.",
            ),
            (
                "Junior Hårdvarukonstruktör",
                "Rollen gäller kontroll- och skyddssystem, IT-infrastruktur samt IT-säkerhet.\n"
                "Dina ansvarsområden\nAnsvara för hårdvarudesign och skapa kretsscheman.\n"
                "Din bakgrund\nUtbildning inom elektronik.",
            ),
        ]
        for title, description in ads:
            with self.subTest(title=title):
                result = evaluate(
                    title,
                    role_match_text(description),
                    exclude_kw=[],
                    security_description=security_role_text(description),
                )
                self.assertEqual(result, (0, "", ""))

    def test_junior_mentoring_is_not_a_junior_vacancy_signal(self):
        result = evaluate(
            "Platform Engineer",
            "Experience mentoring or guiding junior engineers.",
            exclude_kw=[],
            security_description="The role supports SIEM and incident response.",
        )
        self.assertEqual(result, (0, "", ""))

    def test_junior_only_ad_is_not_found_or_imported(self):
        title = "Junior IT-säkerhetsspecialist till konfidentiell arbetsgivare i Stockholm"
        ad = {
            "id": "31811408",
            "headline": title,
            "webpage_url": "https://arbetsformedlingen.se/platsbanken/annonser/31811408",
            "description": {"text": "Granska säkerheten i system, nätverk och IT-infrastruktur. "
                                  "Vi söker dig som är nyexaminerad eller har upp till ett par års erfarenhet."},
            "workplace_address": {"city": "Stockholm"},
            "employer": {"name": "Level Recruitment AB"},
            "removed": False,
            "publication_date": "2026-12-01T09:00:00",
            "application_deadline": "2027-04-02T23:59:59",
        }

        observed_requests = []

        def fake_fetch(_url, params=None, headers=None):
            observed_requests.append((params, headers))
            return {"hits": [ad] if params.get("q") == "LIA IT-säkerhet" else []}

        with (
            patch("app.collectors.jobtech.get_custom_keywords", return_value={"blue": [], "red": [], "other": [], "lia": []}),
            patch("app.collectors.jobtech.fetch_json", side_effect=fake_fetch),
        ):
            items, errors = collect_with_errors(today=date(2026, 12, 17))

        self.assertEqual(errors, [])
        self.assertEqual(items, [])
        self.assertTrue(observed_requests)
        for params, headers in observed_requests:
            self.assertEqual(params["limit"], 100)
            self.assertEqual(headers["x-feature-enable-false-negative"], "true")
        self.assertEqual(import_items(items, "JobTech API test"), (0, 0, 0))

    def test_taxonomy_query_paginates_past_first_page(self):
        ad = {
            "id": "31811408",
            "headline": "LIA IT-säkerhetsspecialist till konfidentiell arbetsgivare i Stockholm",
            "webpage_url": "https://arbetsformedlingen.se/platsbanken/annonser/31811408",
            "description": {"text": "LIA med granskning av IT-säkerheten i system och nätverk."},
            "occupation_group": {"concept_id": "BAeH_eg8_T2d", "label": "IT-säkerhetsspecialister"},
            "workplace_address": {"city": "Stockholm"},
            "employer": {"name": "Level Recruitment AB"},
            "removed": False,
            "publication_date": "2026-12-03T14:47:48",
            "application_deadline": "2027-04-02T23:59:59",
        }
        observed = []

        def fake_fetch(_url, params=None, headers=None):
            observed.append(params)
            if params.get("occupation-group") == "BAeH_eg8_T2d":
                hits = [ad] if params.get("offset") == 100 else []
                return {"hits": hits, "total": {"value": 101}}
            return {"hits": []}

        with (
            patch("app.collectors.jobtech.get_custom_keywords", return_value={"blue": [], "red": [], "other": [], "lia": []}),
            patch("app.collectors.jobtech.fetch_json", side_effect=fake_fetch),
        ):
            items, errors = collect_with_errors(today=date(2026, 12, 17))

        self.assertEqual(errors, [])
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["url"], ad["webpage_url"])
        self.assertIn({"occupation-group": "BAeH_eg8_T2d", "limit": 100, "sort": "pubdate-desc"}, observed)
        self.assertIn({"occupation-group": "BAeH_eg8_T2d", "limit": 100, "sort": "pubdate-desc", "offset": 100}, observed)
        self.assertEqual(import_items(items, "JobTech API test"), (1, 0, 0))

    def test_jobtech_lifecycle_filter_rejects_removed_future_and_expired_ads(self):
        today = date(2026, 12, 17)
        self.assertTrue(is_current_ad({"removed": False, "publication_date": "2026-12-11", "application_deadline": "2027-01-10"}, today=today))
        self.assertFalse(is_current_ad({"removed": True}, today=today))
        self.assertFalse(is_current_ad({"removed": False, "publication_date": "2026-12-18"}, today=today))
        self.assertFalse(is_current_ad({"removed": False, "application_deadline": "2026-12-16"}, today=today))
        self.assertFalse(is_current_ad({"removed": False, "last_publication_date": "2026-12-16"}, today=today))
        # Missing/unparseable metadata fails open so it cannot hide a potentially relevant ad.
        self.assertTrue(is_current_ad({"removed": False, "application_deadline": "unknown"}, today=today))

    def test_queries_use_bounded_concurrency(self):
        state = {"active": 0, "peak": 0}
        lock = threading.Lock()

        def slow_fetch(*args, **kwargs):
            with lock:
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
            time.sleep(0.02)
            with lock:
                state["active"] -= 1
            return {"hits": []}

        with (
            patch("app.collectors.jobtech.get_custom_keywords", return_value={"blue": [], "red": [], "other": [], "lia": []}),
            patch("app.collectors.jobtech.fetch_json", side_effect=slow_fetch),
        ):
            items, errors = collect_with_errors(today=date(2026, 12, 17))
        self.assertEqual(items, [])
        self.assertEqual(errors, [])
        self.assertGreater(state["peak"], 1)
        self.assertLessEqual(state["peak"], QUERY_WORKERS)

    def test_collector_deduplicates_and_filters_lifecycle_before_import(self):
        base = {
            "headline": "LIA SOC analyst",
            "webpage_url": "https://arbetsformedlingen.se/platsbanken/annonser/1",
            "description": {"text": "LIA placement with SOC and SIEM monitoring."},
            "workplace_address": {"city": "Stockholm"},
            "employer": {"name": "Example AB"},
            "removed": False,
            "publication_date": "2026-12-11T09:00:00",
            "application_deadline": "2027-01-10T23:59:59",
        }
        hits = [
            {**base, "id": "1"},
            {**base, "id": "1"},
            {**base, "id": "2", "removed": True},
            {**base, "id": "3", "publication_date": "2026-12-18T00:00:00"},
            {**base, "id": "4", "application_deadline": "2026-12-16T23:59:59"},
        ]
        with (
            patch("app.collectors.jobtech.get_custom_keywords", return_value={"blue": [], "red": [], "other": [], "lia": []}),
            patch("app.collectors.jobtech.fetch_json", return_value={"hits": hits}) as fetch,
        ):
            items = collect(today=date(2026, 12, 17))
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["publication_date"], base["publication_date"])
        self.assertEqual(items[0]["application_deadline"], base["application_deadline"])
        self.assertNotIn("Om arbetsgivaren", items[0]["match_description"])
        self.assertEqual(fetch.call_args_list[0].args[0], API_URL)
        imported, duplicates, irrelevant = import_items(items, "JobTech API test")
        self.assertEqual((imported, duplicates), (1, 0))


if __name__ == "__main__":
    unittest.main()
