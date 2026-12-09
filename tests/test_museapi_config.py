"""Tests for museapi Config defaults and Playwright Chromium detection."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config


class MuseapiConfigTests(unittest.TestCase):
    def test_defaults_when_env_unset(self):
        clean_env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith("MUSE2API_")
        }
        with patch.dict(os.environ, clean_env, clear=True):
            cfg = config.Config()
        self.assertEqual(cfg.host, "127.0.0.1")
        self.assertTrue(cfg.tool_protocol)
        self.assertTrue(cfg.estimate_usage)
        self.assertEqual(cfg.max_thread_turns, 18)
        self.assertEqual(cfg.max_prompt_chars, 80000)

    def test_env_overrides_can_disable_features(self):
        with patch.dict(
            os.environ,
            {
                "MUSE2API_HOST": "0.0.0.0",
                "MUSE2API_TOOL_PROTOCOL": "0",
                "MUSE2API_ESTIMATE_USAGE": "0",
                "MUSE2API_MAX_THREAD_TURNS": "10",
                "MUSE2API_MAX_PROMPT_CHARS": "50000",
            },
            clear=False,
        ):
            cfg = config.Config()
        self.assertEqual(cfg.host, "0.0.0.0")
        self.assertFalse(cfg.tool_protocol)
        self.assertFalse(cfg.estimate_usage)
        self.assertEqual(cfg.max_thread_turns, 10)
        self.assertEqual(cfg.max_prompt_chars, 50000)

    def test_detect_chromium_discovers_playwright_cache(self):
        with tempfile.TemporaryDirectory() as fake_home:
            older = Path(fake_home) / ".cache/ms-playwright/chromium-1200/chrome-linux64/chrome"
            newer = Path(fake_home) / ".cache/ms-playwright/chromium-1243/chrome-linux64/chrome"
            older.parent.mkdir(parents=True, exist_ok=True)
            newer.parent.mkdir(parents=True, exist_ok=True)
            older.write_text("", encoding="utf-8")
            newer.write_text("", encoding="utf-8")

            with patch.dict(os.environ, {"HOME": fake_home, "USERPROFILE": fake_home, "MUSE2API_CHROMIUM": ""}, clear=False):
                with patch("os.path.isfile", side_effect=lambda p: os.path.normpath(str(p)) in {str(older), str(newer)}):
                    with patch("shutil.which", return_value=None):
                        found = config._detect_chromium()
        self.assertEqual(os.path.normpath(found), str(newer))

    def test_load_dotenv_handles_utf8_bom(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            env_file = Path(tmp_dir) / ".env"
            env_file.write_bytes(b"\xef\xbb\xbfMUSE2API_KEY=sk-muse-bom-test\n")
            with patch.dict(os.environ, {"MUSE2API_HOME": tmp_dir}, clear=False):
                os.environ.pop("MUSE2API_KEY", None)
                config._load_dotenv()
                self.assertEqual(os.environ.get("MUSE2API_KEY"), "sk-muse-bom-test")
                os.environ.pop("MUSE2API_KEY", None)

    def test_load_dotenv_handles_utf8_bom(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_bytes(b"\xef\xbb\xbfMUSE2API_KEY=sk-muse-bomtest123\r\nMUSE2API_PORT=18610\r\n")
            clean_env = {k: v for k, v in os.environ.items() if k != "MUSE2API_KEY"}
            clean_env["MUSE2API_HOME"] = tmp
            with patch.dict(os.environ, clean_env, clear=True):
                config._load_dotenv()
                self.assertEqual(os.environ.get("MUSE2API_KEY"), "sk-muse-bomtest123")


if __name__ == "__main__":
    unittest.main()
