"""Tests verifying pure local isolation (zero upstream GitHub updater/push calls)."""
import asyncio
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app as app_mod


async def _asgi_req(method: str, path: str, body: dict | None = None, headers: dict | None = None):
    raw_body = json.dumps(body).encode("utf-8") if body is not None else b""
    req_headers = [(b"content-type", b"application/json")]
    for k, v in (headers or {}).items():
        req_headers.append((k.lower().encode("latin-1"), v.encode("latin-1")))
    clean_path, _, qs = path.partition("?")
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "path": clean_path,
        "raw_path": clean_path.encode("latin-1"),
        "query_string": qs.encode("latin-1"),
        "headers": req_headers,
    }
    sent = False
    chunks = []
    status_code = 500

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": raw_body, "more_body": False}
        return {"type": "http.disconnect"}

    async def send(msg):
        nonlocal status_code
        if msg["type"] == "http.response.start":
            status_code = msg["status"]
        elif msg["type"] == "http.response.body":
            chunks.append(msg.get("body", b""))

    await app_mod.app(scope, receive, send)
    return status_code, b"".join(chunks).decode("utf-8", "replace")


class LocalIsolationTests(unittest.TestCase):
    def test_update_check_is_local_only_without_network(self):
        with patch.object(app_mod.CFG, "api_key", "local-test-key"):
            hdrs = {"Authorization": "Bearer local-test-key"}
            unauth_code, _ = asyncio.run(_asgi_req("GET", "/admin/update/check"))
            self.assertEqual(unauth_code, 401)
            with patch.dict(os.environ, {"MUSE2API_UPDATE_CHECK": "0"}, clear=False):
                with patch("routes.admin.requests.get") as mock_get:
                    for path in ("/admin/update/check", "/admin/repo/status"):
                        code, body = asyncio.run(_asgi_req("GET", path, headers=hdrs))
                        self.assertEqual(code, 200)
                        data = json.loads(body)
                        self.assertTrue(data["local_only"])
                        self.assertFalse(data["has_update"])
                        self.assertTrue(data["up_to_date"])
                        self.assertEqual(data["repo_url"], "")
                        self.assertEqual(data["recent_commits"], [])
                    mock_get.assert_not_called()

            banned = "czg86389" + "-hub/muse2api"
            with patch.dict(os.environ, {"MUSE2API_UPDATE_CHECK": "1", "MUSE2API_UPDATE_REPO": banned}, clear=False):
                with patch("routes.admin.requests.get") as mock_get:
                    code, body = asyncio.run(_asgi_req("GET", "/admin/update/check", headers=hdrs))
                    self.assertEqual(code, 200)
                    data = json.loads(body)
                    self.assertTrue(data["local_only"])
                    self.assertFalse(data["has_update"])
                    mock_get.assert_not_called()

    def test_readonly_github_update_check_detects_new_version_and_errors_safely(self):
        fake_resp = MagicMock()
        fake_resp.raise_for_status.return_value = None
        fake_resp.json.return_value = {
            "version": "1.8.0",
            "updated_at": "2026-12-10",
            "highlights_vi": ["Bản mới test"],
            "highlights_en": ["Test release"],
        }
        with patch.object(app_mod.CFG, "api_key", "local-test-key"):
            hdrs = {"Authorization": "Bearer local-test-key"}
            with patch.dict(os.environ, {"MUSE2API_UPDATE_CHECK": "1", "MUSE2API_UPDATE_REPO": "Nam13999927/museapi"}, clear=False):
                with patch("routes.admin.requests.get", return_value=fake_resp) as mock_get:
                    code, body = asyncio.run(_asgi_req("GET", "/admin/update/check?force=1", headers=hdrs))
                    self.assertEqual(code, 200)
                    data = json.loads(body)
                    self.assertFalse(data["local_only"])
                    self.assertTrue(data["has_update"])
                    self.assertFalse(data["up_to_date"])
                    self.assertEqual(data["remote_version"], "1.8.0")
                    self.assertEqual(data["release_url"], "https://github.com/Nam13999927/museapi/releases/latest")
                    self.assertEqual(mock_get.call_args[0][0], "https://raw.githubusercontent.com/Nam13999927/museapi/main/version.json")
                    req_hdrs = mock_get.call_args[1].get("headers", {})
                    self.assertNotIn("Authorization", req_hdrs)
                    self.assertNotIn("Cookie", req_hdrs)

                    # Subsequent non-force call uses cache
                    code2, body2 = asyncio.run(_asgi_req("GET", "/admin/update/check", headers=hdrs))
                    self.assertEqual(code2, 200)
                    self.assertEqual(mock_get.call_count, 1)

                with patch("routes.admin.requests.get", side_effect=RuntimeError("network unreachable")):
                    code3, body3 = asyncio.run(_asgi_req("GET", "/admin/update/check?force=1", headers=hdrs))
                    self.assertEqual(code3, 200)
                    data3 = json.loads(body3)
                    self.assertFalse(data3["has_update"])
                    self.assertIsNone(data3["up_to_date"])
                    self.assertIn("network unreachable", data3["check_error"])

    def test_upgrade_pull_and_push_disabled_with_410(self):
        with patch.object(app_mod.CFG, "api_key", "local-test-key"):
            hdrs = {"Authorization": "Bearer local-test-key"}
            for path in ("/admin/update/upgrade", "/admin/repo/pull", "/admin/repo/push"):
                code, _ = asyncio.run(_asgi_req("POST", path, {}, hdrs))
                self.assertEqual(code, 410)

    def test_no_upstream_repo_references_in_runtime_files(self):
        for rel in ("version.json", "app.py", "web/index.html", "admin.html"):
            txt = (ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("czg86389-hub", txt, msg=f"Found upstream slug in {rel}")
            self.assertNotIn("api.github.com", txt, msg=f"Found GitHub API in {rel}")
            self.assertNotIn("codeload.github.com", txt, msg=f"Found codeload in {rel}")

    def test_admin_ui_has_no_chinese_characters(self):
        cjk_re = re.compile(r"[\u4e00-\u9fff]")
        files = [ROOT / "admin.html", ROOT / "web/index.html"]
        files.extend(sorted((ROOT / "web/partials").glob("*.html")))
        files.extend(sorted((ROOT / "web/js").glob("*.js")))
        for path in files:
            txt = path.read_text(encoding="utf-8")
            m = cjk_re.search(txt)
            self.assertIsNone(m, msg=f"Found Chinese character in {path.relative_to(ROOT)}: {m.group(0) if m else ''}")
        admin_html = (ROOT / "admin.html").read_text(encoding="utf-8")
        self.assertNotIn('value="zh"', admin_html)

    def test_admin_html_script_has_valid_js_syntax(self):
        admin_html = (ROOT / "admin.html").read_text(encoding="utf-8")
        scripts = re.findall(r"<script>([\s\S]*?)</script>", admin_html)
        self.assertGreaterEqual(len(scripts), 1)
        combined = "\n\n".join(scripts)
        self.assertIn("function proxyStatus(", combined)
        node_bin = shutil.which("node") or "/mnt/c/Program Files/nodejs/node.exe"
        if not Path(node_bin).exists() and not shutil.which("node"):
            self.skipTest("node binary not available")
        with tempfile.TemporaryDirectory():
            proc = subprocess.run(
                [node_bin, "-e", "const fs=require('fs'),vm=require('vm'); new vm.Script(fs.readFileSync(0,'utf8'));"],
                input=combined,
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(proc.returncode, 0, msg=f"JS syntax error: {proc.stderr}")

    def test_admin_accounts_normalizes_legacy_chinese_note(self):
        legacy = "保活认证失败: 会话认证失败 (/api/session HTTP 401)，请在官网确认登录后重新导入 cookie"
        normalized = app_mod._normalize_admin_note(legacy)
        self.assertNotRegex(normalized, r"[\u4e00-\u9fff]")
        self.assertIn("Keep-alive authentication failed", normalized)
        self.assertIn("HTTP 401", normalized)


if __name__ == "__main__":
    unittest.main()
