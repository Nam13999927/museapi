"""Tests for scripts/publish_release.py."""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import publish_release as pub  # noqa: E402


class PublishReleaseTests(unittest.TestCase):
    def test_bundle_filter_excludes_tests_internal_docs_and_runtime_files(self):
        self.assertTrue(pub.should_include_in_bundle("app.py"))
        self.assertTrue(pub.should_include_in_bundle("Install-Windows.bat"))
        self.assertTrue(pub.should_include_in_bundle("Install-macOS.command"))
        self.assertTrue(pub.should_include_in_bundle("admin.html"))
        self.assertTrue(pub.should_include_in_bundle("README.md"))
        self.assertTrue(pub.should_include_in_bundle("version.json"))

        self.assertFalse(pub.should_include_in_bundle("tests/test_public_safe.py"))
        self.assertFalse(pub.should_include_in_bundle("docs/superpowers/specs/2026-12-09-github-releases-design.md"))
        self.assertFalse(pub.should_include_in_bundle(".env"))
        self.assertFalse(pub.should_include_in_bundle("data/account_auth.json"))
        self.assertFalse(pub.should_include_in_bundle("data/accounts.json"))
        self.assertFalse(pub.should_include_in_bundle(".gitignore"))

    def test_build_release_zip_creates_clean_bundle_with_exec_bits(self):
        meta = pub.load_version_meta(ROOT)
        ver = meta["version"]
        with tempfile.TemporaryDirectory() as tmp:
            zpath = pub.build_release_zip(ROOT, ver, Path(tmp))
            self.assertTrue(zpath.is_file())
            self.assertEqual(zpath.name, f"museapi-v{ver}.zip")
            with zipfile.ZipFile(zpath, "r") as zf:
                names = set(zf.namelist())
                prefix = f"museapi-v{ver}"
                self.assertIn(f"{prefix}/app.py", names)
                self.assertIn(f"{prefix}/Install-Windows.bat", names)
                self.assertIn(f"{prefix}/Install-macOS.command", names)
                self.assertIn(f"{prefix}/admin.html", names)
                self.assertFalse(any("/tests/" in n for n in names))
                self.assertFalse(any("/docs/superpowers/" in n for n in names))
                self.assertFalse(any(n.endswith("/.env") or n.endswith("account_auth.json") for n in names))

                mac_info = zf.getinfo(f"{prefix}/Install-macOS.command")
                sh_info = zf.getinfo(f"{prefix}/scripts/install-linux.sh")
                self.assertEqual((mac_info.external_attr >> 16) & 0o777, 0o755)
                self.assertEqual((sh_info.external_attr >> 16) & 0o777, 0o755)

    def test_render_release_notes_contains_version_and_os_guides(self):
        meta = pub.load_version_meta(ROOT)
        notes = pub.render_release_notes(meta)
        self.assertIn(f"MuseAPI v{meta['version']}", notes)
        self.assertIn("Install-Windows.bat", notes)
        self.assertIn("Install-macOS.command", notes)
        self.assertIn("install-linux.sh", notes)


if __name__ == "__main__":
    unittest.main()
