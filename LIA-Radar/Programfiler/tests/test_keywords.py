import unittest

from app.collectors.keywords import evaluate

EXCLUDES = ["senior", "manager", "lead", "principal"]


class TargetedKeywordTests(unittest.TestCase):
    def assert_match(self, title, description, area, opportunity_type):
        score, matched_area, matched_type = evaluate(title, description, EXCLUDES)
        self.assertGreater(score, 0)
        self.assertEqual(matched_area, area)
        self.assertEqual(matched_type, opportunity_type)

    def assert_rejected(self, title, description):
        self.assertEqual(evaluate(title, description, EXCLUDES), (0, "", ""))

    def test_blue_team_lia_and_junior_only_is_rejected(self):
        self.assert_match("LIA SOC analyst", "SIEM and incident response", "Blue Team", "LIA / Praktik")
        self.assert_rejected("Junior Threat Hunter", "Threat hunting and SOC")

    def test_red_team_lia_and_junior_only_is_rejected(self):
        self.assert_match("Praktik penetration testing", "Ethical hacking", "Red Team", "LIA / Praktik")
        self.assert_rejected("Junior Pentester", "Vulnerability assessment")

    def test_other_security_lia_and_junior_only_is_rejected(self):
        self.assert_match("LIA cloud security", "Information security", "Övrig IT-säkerhet", "LIA / Praktik")
        self.assert_rejected("Junior network security analyst", "")

    def test_swedish_compound_it_security_specialist_title_is_recognized(self):
        result = evaluate(
            "LIA IT-säkerhetsspecialist till konfidentiell arbetsgivare",
            "Granska behörigheter i system, nätverk och IT-infrastruktur.",
            EXCLUDES,
        )
        self.assertGreater(result[0], 0)
        self.assertEqual(result[1:], ("Övrig IT-säkerhet", "LIA / Praktik"))

    def test_regular_security_jobs_do_not_pass_when_lia_only_appears_in_employer_footer(self):
        from app.collectors.jobtech import security_role_text

        ads = [
            (
                "Säkerhetsstrateg inriktning informationssäkerhet Medicinsk service Lund",
                "Om arbetsgivaren\nRegion Skåne. Se även våra LIA- och praktikmöjligheter.\n"
                "Dina arbetsuppgifter\nDriva och utveckla informationssäkerhet, dataskydd och riskhantering.\n"
                "Kvalifikationer\nFlerårig erfarenhet krävs. Anställningsform: tillsvidare.",
            ),
            (
                "Ingenjör inom process- och säkerhetsanalys - Forsmarks Kraftgrupp",
                "Om arbetsgivaren\nLäs om praktik och LIA hos oss.\n"
                "Arbetsuppgifter\nGenomföra process- och säkerhetsanalyser inom kärnkraft.\n"
                "Kvalifikationer\nRelevant ingenjörsutbildning och yrkeserfarenhet.",
            ),
        ]
        for title, description in ads:
            with self.subTest(title=title):
                self.assertEqual(
                    evaluate(title, description, EXCLUDES,
                             security_description=security_role_text(description)),
                    (0, "", ""),
                )

    def test_atea_lias_generic_security_category_is_contextually_recognized(self):
        description = (
            "Studerar du it, teknik, digitalisering eller närliggande områden och söker en LIA-plats? "
            "På Atea tar vi löpande emot spontanansökningar. "
            "Vi tar emot LIA-ansökningar inom följande områden: Server/Virtualisering, Nätverk, "
            "AI, Analytics, Säkerhet, Drift/IT-support, Projektledning och Försäljning. "
            "Detta är en spontanansökan och ingen garanterad LIA-plats."
        )
        self.assert_match(
            "Spontanansökan för LIA - Region Mitt", description,
            "Övrig IT-säkerhet", "LIA / Praktik",
        )

    def test_generic_security_needs_nearby_ict_context(self):
        self.assert_rejected(
            "LIA säkerhetsvakt",
            "Praktik inom bevakning, brandskydd och säkerhet vid evenemang.",
        )
        self.assert_rejected(
            "LIA IT-support",
            "Arbetsuppgifter inom brandskydd, arbetsmiljö och fysisk säkerhet.",
        )
        distant_context = (
            "LIA inom ekonomi och administration. Företaget utvecklar nätverksutrustning. "
            + "Kontorsarbete och introduktion. " * 12
            + "Arbetsplatsen har passersystem och allmän säkerhet."
        )
        self.assert_rejected("LIA administratör", distant_context)

    def test_accepts_security_and_level_signals_found_in_description(self):
        self.assert_match(
            "Analytiker till SOC-team",
            "LIA/praktik med SIEM, incidenthantering och threat hunting.",
            "Blue Team", "LIA / Praktik",
        )
        self.assert_match(
            "Analytiker",
            "LIA/praktik inom penetration testing och sårbarhetstestning.",
            "Red Team", "LIA / Praktik",
        )

    def test_user_custom_area_and_opportunity_words_are_used(self):
        custom = {"blue": [], "red": [], "other": ["digital forensics"], "lia": ["work placement"]}
        score, area, kind = evaluate(
            "Analyst", "Work placement role in digital forensics security.", EXCLUDES, custom
        )
        self.assertGreater(score, 0)
        self.assertEqual((area, kind), ("Övrig IT-säkerhet", "LIA / Praktik"))
        self.assert_rejected("Security analyst", "Trainee-level role in information security.")

    def test_description_only_security_can_classify_area(self):
        self.assert_match(
            "Praktikant inom IT",
            "Praktik/LIA med arbetsuppgifter inom cloud security och nätverkssäkerhet.",
            "Övrig IT-säkerhet", "LIA / Praktik",
        )

    def test_rejects_company_context_and_unrelated_student_roles(self):
        self.assert_rejected("HR Student", "Employer Orange Cyberdefense offers LIA; company has SOC and SIEM")
        self.assert_rejected("LIA web developer", "WordPress, web and digital marketing")
        self.assert_rejected("Junior Sales Representative", "IT security company")

    def test_early_career_information_security_role_without_lia_is_rejected(self):
        description = (
            "Rollen passar dig som är i början av din karriär och vill arbeta med informationssäkerhet. "
            "Erfarenhet från offentlig sektor genom arbete, praktik eller examensarbete är meriterande."
        )
        self.assert_rejected("Informationssäkerhetssamordnare", description)

    def test_machinery_safety_is_not_mistaken_for_it_cybersecurity(self):
        self.assert_rejected(
            "Konsult/ingenjör inom maskinsäkerhet",
            "Junior roll inom maskinsäkerhet. Cybersäkerhet inom uppkopplade maskiner är meriterande.",
        )

    def test_practical_training_is_not_mistaken_for_an_internship(self):
        self.assert_rejected(
            "Systemtekniker IT - signal/tågledningssystem",
            "Erbjuder utbildning och praktik inom signal- och tågledningssystem. "
            "Rollen kräver erfarenhet av nätverksteknik och IT-säkerhet.",
        )

    def test_rejects_senior_and_regular_full_time_roles(self):
        self.assert_rejected("Senior Security Operations Analyst Internship", "SOC, SIEM")
        self.assert_rejected("Security Operations Analyst", "Full-time role; not an internship and not junior")
        self.assert_rejected("Senior Pentester", "Red Team and vulnerability assessment")

    def test_avoids_ambiguous_practice_and_soc2(self):
        self.assert_rejected("SOC 2 Compliance Intern", "Internal controls and audit testing")
        self.assert_rejected("Security Analyst", "In practice we use SOC 2 compliance controls")


if __name__ == "__main__":
    unittest.main()
