import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import create_app, db


class SecurityHeaderTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_patch = patch.object(db, "DB_PATH", Path(self.temp_dir.name) / "security-test.db")
        self.db_patch.start()
        self.app = create_app()
        self.app.config.update(TESTING=True)
        self.client = self.app.test_client()

    def tearDown(self):
        self.db_patch.stop()
        self.temp_dir.cleanup()

    def test_untrusted_host_is_rejected(self):
        response = self.client.get("/", headers={"Host": "attacker.example"})
        self.assertIn(response.status_code, (400, 421))

    def test_csp_is_present_and_inline_executable_scripts_have_matching_nonce(self):
        for path in ("/", "/lia", "/sok", "/karta"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                policy = response.headers.get("Content-Security-Policy", "")
                self.assertIn("default-src 'self'", policy)
                self.assertIn("frame-ancestors 'none'", policy)
                self.assertIn("https://tile.openstreetmap.org", policy)
                match = re.search(r"script-src[^;]*'nonce-([^']+)'", policy)
                self.assertIsNotNone(match, policy)
                nonce = match.group(1)
                html = response.get_data(as_text=True)
                self.assertNotRegex(html, r"\son(?:click|submit|change|load|error)=")
                executable_inline_scripts = re.findall(
                    r"<script(?![^>]*\bsrc=)(?![^>]*\btype=['\"]application/json['\"])[^>]*>",
                    html,
                    flags=re.IGNORECASE,
                )
                self.assertTrue(executable_inline_scripts)
                for tag in executable_inline_scripts:
                    self.assertIn(f'nonce="{nonce}"', tag)


if __name__ == "__main__":
    unittest.main()
