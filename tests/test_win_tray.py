"""Tests for Windows-native config defaults and System Tray launcher."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config as cfg_mod

try:
    from scripts import museapi_tray as tray_mod
    HAS_TRAY_DEPS = True
except ImportError:
    tray_mod = None
    HAS_TRAY_DEPS = False


class WindowsConfigTests(unittest.TestCase):
    def test_windows_extra_path_default_is_empty(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MUSE2API_EXTRA_PATH", None)
            with patch.object(cfg_mod.os, "name", "nt"):
                c = cfg_mod.Config()
                if os.name == "nt":
                    self.assertEqual(c.extra_path, "")
        # On Windows directly, Config().extra_path must not be /snap/bin
        if os.name == "nt":
            self.assertNotEqual(cfg_mod.CFG.extra_path, "/snap/bin")

    def test_detect_chromium_includes_macos_and_win64_edge_browsers(self):
        for hit in (
            "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ):
            with patch.dict(os.environ, {"MUSE2API_CHROMIUM": ""}, clear=False):
                with patch.object(cfg_mod.os.path, "isfile", side_effect=lambda p, target=hit: p == target):
                    with patch.object(cfg_mod.shutil, "which", return_value=None):
                        self.assertEqual(cfg_mod._detect_chromium(), hit)


@unittest.skipUnless(HAS_TRAY_DEPS, "pystray/Pillow not installed in this environment")
class WinTrayTests(unittest.TestCase):
    def test_build_server_env_and_read_port(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / ".env").write_text("MUSE2API_PORT=19999\n", encoding="utf-8")
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("MUSE2API_PORT", None)
                self.assertEqual(tray_mod.read_port_from_env(home), 19999)
            env = tray_mod.build_server_env(home)
            self.assertEqual(env["MUSE2API_HOME"], str(home))
            self.assertEqual(env["MUSE2API_PROFILE_ROOT"], str(home / "profiles"))
            self.assertEqual(env["MUSE2API_AUTO_UPDATE"], "0")

    def test_build_tray_image_with_and_without_icon(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.png"
            for st in ("starting", "running", "error"):
                img = tray_mod.build_tray_image(st, icon_path=missing)
                self.assertEqual(img.size, (64, 64))
                self.assertEqual(img.mode, "RGBA")

            sample = Path(tmp) / "sample.png"
            img.save(sample, format="PNG")
            img2 = tray_mod.build_tray_image("running", icon_path=sample)
            self.assertEqual(img2.size, (64, 64))
            self.assertEqual(img2.mode, "RGBA")

    def test_server_controller_start_wait_ready_and_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            ctrl = tray_mod.MuseServerController(repo_dir=ROOT, muse_home=home, python_exe="python.exe", port=18610)
            fake_proc = MagicMock()
            fake_proc.pid = 42424
            fake_proc.poll.side_effect = [None, None, None, None, 0]

            with patch.object(tray_mod.subprocess, "Popen", return_value=fake_proc) as mock_popen:
                with patch.object(tray_mod, "_assign_proc_to_job"):
                    ctrl.start()
            self.assertTrue(mock_popen.called)
            cmd = mock_popen.call_args[0][0]
            self.assertEqual(cmd[1:4], ["-m", "uvicorn", "app:app"])
            self.assertTrue((home / "logs" / "museapi.log").exists())

            fake_resp = MagicMock(status_code=200)
            fake_sess = MagicMock()
            fake_sess.get.return_value = fake_resp
            with patch.object(tray_mod.requests, "Session", return_value=fake_sess):
                with patch.object(ctrl, "is_running", return_value=True):
                    self.assertTrue(ctrl.wait_ready(timeout=2.0))

            fake_proc.poll.side_effect = [None, None, 0]
            with patch.object(tray_mod.subprocess, "run") as mock_run:
                ctrl.stop()
            self.assertIsNone(ctrl.proc)
            if os.name == "nt":
                self.assertTrue(mock_run.called)

    def test_single_instance_already_running_opens_browser(self):
        with patch.object(tray_mod, "acquire_single_instance_mutex", return_value=None):
            with patch.object(tray_mod, "open_url") as mock_open:
                rc = tray_mod.run_tray()
        self.assertEqual(rc, 0)
        mock_open.assert_called_once()
        self.assertIn("127.0.0.1:", mock_open.call_args[0][0])

    def test_read_api_key_and_build_admin_url(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("MUSE2API_KEY", None)
                self.assertEqual(tray_mod.read_api_key_from_env(home), "")
                self.assertEqual(tray_mod.build_admin_url("127.0.0.1", 18610, ""), "http://127.0.0.1:18610/")

                (home / ".env").write_text("MUSE2API_KEY=m2a_test_123456\n", encoding="utf-8")
                self.assertEqual(tray_mod.read_api_key_from_env(home), "m2a_test_123456")
                ctrl = tray_mod.MuseServerController(repo_dir=ROOT, muse_home=home, python_exe="python.exe", port=18610)
                self.assertEqual(ctrl.admin_launch_url(), "http://127.0.0.1:18610/#key=m2a_test_123456")


if __name__ == "__main__":
    unittest.main()
