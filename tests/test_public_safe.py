"""Tests for scripts/check_public_safe.py anti-leak guard."""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import check_public_safe as guard  # noqa: E402


class PublicSafeTests(unittest.TestCase):
    def test_catches_real_email_without_echoing_secret(self):
        secret_email = "my.private.name99@gmail.com"
        findings = guard.scan_text("README.md", f"Contact: {secret_email}\n")
        self.assertEqual(len(findings), 1)
        self.assertNotIn(secret_email, findings[0][1])

    def test_allows_safe_placeholder_and_noreply_emails(self):
        sample = "\n".join([
            "example@gmail.com",
            "a@gmail.com",
            "user@example.com",
            "234343381+Nam13999927@users.noreply.github.com",
        ])
        self.assertEqual(guard.scan_text("docs/guide.md", sample), [])

    def test_catches_real_api_key_without_echoing(self):
        secret_key = "m2a_" + "a1b2c3d4e5f60718" * 2
        findings = guard.scan_text("config_note.txt", f"MUSE2API_KEY={secret_key}\n")
        self.assertEqual(len(findings), 1)
        self.assertNotIn(secret_key, findings[0][1])

    def test_catches_real_cookie_and_ignores_test_dummy(self):
        real_cookie = "hatch_sess=AbCdEfGhIjKlMnOpQrStUvWxYz123456"
        findings = guard.scan_text("notes.txt", real_cookie)
        self.assertEqual(len(findings), 1)
        self.assertNotIn("AbCdEfGhIjKlMnOp", findings[0][1])

        vml_cookie = "hatch_vml=ZyXwVuTsRqPoNmLkJiHgFeDcBa654321"
        self.assertEqual(len(guard.scan_text("notes.txt", vml_cookie)), 1)

        proxy_leak = "proxy=socks5://alice:s3cr3tPass@198.51.100.1:1080"
        proxy_findings = guard.scan_text("notes.txt", proxy_leak)
        self.assertEqual(len(proxy_findings), 1)
        self.assertNotIn("s3cr3tPass", proxy_findings[0][1])

        dummy = 'cookies = {"hatch_sess": "test_dummy_cookie_value"}'
        self.assertEqual(guard.scan_text("tests/sample.py", dummy), [])

    def test_catches_personal_home_paths(self):
        self.assertEqual(len(guard.scan_text("a.ps1", r"$p = 'C:\Users\alice\file.txt'")), 1)
        self.assertEqual(len(guard.scan_text("a.sh", "cd /Users/alice/museapi")), 1)
        self.assertEqual(guard.scan_text("a.md", r"C:\Users\<username>\AppData"), [])

    def test_forbidden_paths_and_git_author_email(self):
        self.assertIsNotNone(guard.check_forbidden_path("data/account_auth.json"))
        self.assertIsNotNone(guard.check_forbidden_path("data/accounts.json"))
        self.assertIsNotNone(guard.check_forbidden_path(".env"))
        self.assertIsNone(guard.check_forbidden_path(".env.example"))
        self.assertIsNone(guard.check_forbidden_path("data/accounts.example.json"))
        self.assertIsNotNone(guard.check_git_author_email("someone@gmail.com"))
        self.assertIsNone(guard.check_git_author_email("234343381+Nam13999927@users.noreply.github.com"))

    def test_install_pre_commit_hook_in_temp_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            hook = guard.install_pre_commit_hook(root)
            self.assertTrue(hook.is_file())
            txt = hook.read_text(encoding="utf-8")
            self.assertIn("check_public_safe.py --staged", txt)


if __name__ == "__main__":
    unittest.main()
