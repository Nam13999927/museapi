"""Regression tests for Priority 1 & Priority 2 review hardening fixes."""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import websocket

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

HOME = tempfile.TemporaryDirectory(prefix="museapi-hardening-test-")
os.environ.update(
    MUSE2API_HOME=HOME.name,
    MUSE2API_PROFILE_ROOT=HOME.name,
    MUSE2API_KEY="hardening-test-key",
    MUSE2API_AUTO_UPDATE="0",
)

import app as app_mod  # noqa: E402
import cdp as cdp_mod  # noqa: E402
from config import Config  # noqa: E402
from store import MAX_TASKS, Store  # noqa: E402


async def _asgi_req(method: str, path: str, payload: dict | None = None, headers: dict[str, str] | None = None):
    body = json.dumps(payload).encode("utf-8") if payload is not None else b""
    req_headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("ascii")),
    ]
    for k, v in (headers or {}).items():
        req_headers.append((k.lower().encode("ascii"), v.encode("utf-8")))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "root_path": "",
        "client": ("127.0.0.1", 1),
        "server": ("127.0.0.1", 18610),
        "headers": req_headers,
    }
    sent, out = [False], {"status": 0, "headers": {}, "body": b""}
    done = asyncio.Event()

    async def receive():
        if sent[0]:
            await done.wait()
            return {"type": "http.disconnect"}
        sent[0] = True
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(msg):
        if msg["type"] == "http.response.start":
            out["status"] = msg["status"]
            out["headers"] = {k.decode().lower(): v.decode() for k, v in msg["headers"]}
        elif msg["type"] == "http.response.body":
            out["body"] += msg.get("body", b"")
            if not msg.get("more_body", False):
                done.set()

    await app_mod.app(scope, receive, send)
    return out


class HardeningTests(unittest.TestCase):
    def test_cdp_send_fails_fast_on_closed_websocket(self):
        fake_ws = MagicMock()
        fake_ws.recv.side_effect = websocket.WebSocketConnectionClosedException("closed")
        with patch.object(cdp_mod.websocket, "create_connection", return_value=fake_ws):
            client = cdp_mod.CDP("ws://127.0.0.1:19210/devtools/page/1", timeout=30.0)
        with self.assertRaises(cdp_mod.CDPError):
            client.send("Runtime.evaluate", {"expression": "1+1"}, timeout=30.0)
        self.assertEqual(fake_ws.recv.call_count, 1)

    def test_account_pool_acquire_exclude_id_rotates_and_single_account_works(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(base_dir=tmp, profile_root=tmp)
            st = Store(cfg)
            acc1 = st.add_account({"hatch_sess": "c1"}, "acc-1")
            pool = app_mod.AccountPoolManager(st)
            # Single account: exclude_id=acc1["id"] should still return acc1 without deadlock
            got_only = pool.acquire(rotate=True, force_rotate=True, exclude_id=acc1["id"], timeout=1.0)
            self.assertEqual(got_only["id"], acc1["id"])
            pool.release(acc1["id"])

            # Two accounts both with last_used=None: exclude_id=acc1["id"] MUST pick acc2
            acc2 = st.add_account({"hatch_sess": "c2"}, "acc-2")
            got_other = pool.acquire(rotate=True, force_rotate=True, exclude_id=acc1["id"], timeout=1.0)
            self.assertEqual(got_other["id"], acc2["id"])
            pool.release(acc2["id"])

    def test_rotate_apikey_omits_previous_key(self):
        with (
            patch.object(app_mod.CFG, "api_key", "hardening-test-key"),
            patch.object(app_mod, "_persist_env"),
        ):
            res = asyncio.run(
                _asgi_req(
                    "POST",
                    "/admin/apikey/rotate",
                    {},
                    {"Authorization": "Bearer hardening-test-key"},
                )
            )
        self.assertEqual(res["status"], 200)
        data = json.loads(res["body"])
        self.assertTrue(data["ok"])
        self.assertNotIn("previous", data)

    def test_admin_endpoints_validate_bad_types_with_422(self):
        with patch.object(app_mod.CFG, "api_key", "hardening-test-key"):
            hdrs = {"Authorization": "Bearer hardening-test-key"}
            res_imap = asyncio.run(
                _asgi_req(
                    "POST",
                    "/admin/auth/test-imap",
                    {"email": "a@gmail.com", "app_password": "pw", "imap_port": "abc"},
                    hdrs,
                )
            )
            self.assertEqual(res_imap["status"], 422)

            res_tasks = asyncio.run(
                _asgi_req("POST", "/admin/tasks/clear", {"keep": "abc"}, hdrs)
            )
            self.assertEqual(res_tasks["status"], 422)

    def test_store_create_task_prunes_oldest_finished_beyond_max(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(base_dir=tmp, profile_root=tmp)
            st = Store(cfg)
            st.tasks = {
                f"task_{i:04d}": {
                    "id": f"task_{i:04d}",
                    "kind": "image",
                    "prompt": f"p{i}",
                    "status": "completed",
                    "created_at": i,
                    "updated_at": i,
                }
                for i in range(MAX_TASKS)
            }
            created = st.create_task("image", "newest")
            self.assertEqual(len(st.tasks), MAX_TASKS)
            self.assertIn(created["id"], st.tasks)
            self.assertNotIn("task_0000", st.tasks)

    def test_admin_html_has_email_style_15m_label_and_no_inline_xss_handlers(self):
        html = (ROOT / "admin.html").read_text(encoding="utf-8")
        self.assertIn("input[type=email]", html)
        self.assertIn("Auto keep-alive rotation on (15m)", html)
        self.assertIn("POST /v1/images/tasks", html)
        for forbidden in ("renameAcc('", "delAcc('", "delSingleMedia('", "toggleMediaSelect('", "delTask('"):
            self.assertNotIn(forbidden, html)

    def test_modular_routes_registered_and_single_estimate_tokens(self):
        import protocol_adapters as pa

        self.assertIs(pa.estimate_tokens, app_mod.estimate_tokens)
        paths = set(app_mod.app.openapi()["paths"].keys())
        for expected in (
            "/healthz",
            "/v1/models",
            "/v1/chat/completions",
            "/v1/responses",
            "/v1/messages",
            "/v1/messages/count_tokens",
            "/v1/images/tasks",
            "/v1/videos",
            "/admin/status",
            "/admin/accounts",
        ):
            self.assertIn(expected, paths)

    def test_account_imap_empty_body_preserves_saved_custom_host_and_port(self):
        with (
            patch.object(app_mod.CFG, "api_key", "hardening-test-key"),
            patch.object(app_mod.store, "get_account", return_value={"id": "acc1"}),
            patch.object(
                app_mod.AUTH_STORE,
                "get_raw",
                return_value={
                    "email": "user@example.com",
                    "app_password": "secret-pw",
                    "imap_host": "imap.custom-mail.test",
                    "imap_port": 1993,
                },
            ),
            patch.object(app_mod, "test_imap_connection", return_value={"ok": True}) as mock_imap,
        ):
            res = asyncio.run(
                _asgi_req(
                    "POST",
                    "/admin/accounts/acc1/auth/test-imap",
                    {},
                    {"Authorization": "Bearer hardening-test-key"},
                )
            )
        self.assertEqual(res["status"], 200)
        mock_imap.assert_called_once_with("user@example.com", "secret-pw", "imap.custom-mail.test", 1993)

    def test_delete_media_rejects_invalid_names_type_with_422(self):
        with patch.object(app_mod.CFG, "api_key", "hardening-test-key"):
            res = asyncio.run(
                _asgi_req(
                    "POST",
                    "/admin/media/delete",
                    {"names": 123},
                    {"Authorization": "Bearer hardening-test-key"},
                )
            )
        self.assertEqual(res["status"], 422)

    def test_app_has_no_duplicate_top_level_definitions(self):
        import ast

        tree = ast.parse((ROOT / "app.py").read_text(encoding="utf-8"), filename="app.py")
        seen = {}
        dups = []
        for node in tree.body:
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name in seen:
                    dups.append((node.name, seen[node.name], node.lineno))
                seen[node.name] = node.lineno
        self.assertEqual(dups, [])

    def test_legacy_responses_stream_failed_includes_error_detail(self):
        def _boom(*args, **kwargs):
            raise app_mod.MuseGenerationError("upstream boom")
            yield  # pragma: no cover

        with (
            patch.object(app_mod.CFG, "api_key", "hardening-test-key"),
            patch.object(app_mod.CFG, "tool_protocol", False),
            patch.object(
                app_mod.store,
                "pick_account",
                return_value={"id": "acc1", "cookies": {"hatch_sess": "c1"}, "cookies_exp": {}},
            ),
            patch.object(app_mod, "safe_chat_stream", side_effect=_boom),
        ):
            res = asyncio.run(
                _asgi_req(
                    "POST",
                    "/v1/responses",
                    {"model": "muse-spark", "input": "hello", "stream": True},
                    {"Authorization": "Bearer hardening-test-key"},
                )
            )
        self.assertEqual(res["status"], 200)
        body = res["body"].decode("utf-8")
        self.assertIn("event: response.failed", body)
        self.assertIn('"message": "upstream boom"', body)
        self.assertIn('"code": "server_error"', body)

    def test_admin_test_account_returns_no_cjk_and_normalizes_note(self):
        acc = {"id": "acc1", "label": "main", "cookies": {"hatch_sess": "s"}, "cookies_exp": {}}
        with (
            patch.object(app_mod.CFG, "api_key", "hardening-test-key"),
            patch.object(app_mod.store, "get_account", return_value=acc),
            patch.object(app_mod.store, "mark") as mock_mark,
            patch.object(app_mod.store, "update_account"),
            patch.object(app_mod.engine, "start"),
            patch.object(app_mod.engine, "refresh"),
            patch.object(app_mod.engine, "close_current_page"),
            patch.object(app_mod, "_sync_cookies", return_value={"synced": 0}),
            patch.object(app_mod.engine, "quota", return_value={"found": True, "plan": "Free", "weekly_used_pct": 20}),
        ):
            res = asyncio.run(
                _asgi_req(
                    "POST",
                    "/admin/accounts/acc1/test",
                    {},
                    {"Authorization": "Bearer hardening-test-key"},
                )
            )
        self.assertEqual(res["status"], 200)
        data = json.loads(res["body"])
        self.assertTrue(data["ok"])
        self.assertNotRegex(data["message"], r"[\u4e00-\u9fff]")
        mock_mark.assert_called_once_with("acc1", True, "Session valid")

    def test_user_facing_route_modules_have_no_cjk_strings(self):
        import ast
        import re

        cjk = re.compile(r"[\u4e00-\u9fff]")
        for rel in ("routes/admin.py", "routes/media.py", "services/chat_gateway.py", "cdp.py"):
            src = (ROOT / rel).read_text(encoding="utf-8")
            tree = ast.parse(src, filename=rel)
            skip_ids = set()
            for node in ast.walk(tree):
                if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                    if node.body and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant) and isinstance(node.body[0].value.value, str):
                        skip_ids.add(id(node.body[0].value))
                if isinstance(node, ast.Assign):
                    for tgt in node.targets:
                        if isinstance(tgt, ast.Name) and tgt.id == "_LEGACY_NOTE_REPLACEMENTS":
                            for sub in ast.walk(node.value):
                                if isinstance(sub, ast.Constant):
                                    skip_ids.add(id(sub))
            bad = [
                (node.lineno, node.value)
                for node in ast.walk(tree)
                if isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in skip_ids
                and cjk.search(node.value)
            ]
            self.assertEqual(bad, [], msg=f"Unexpected CJK strings in {rel}: {bad}")

    def test_i18n_translates_test_account_toast_to_vietnamese(self):
        import shutil
        import subprocess

        node_bin = shutil.which("node") or r"C:\Program Files\nodejs\node.exe"
        if not Path(node_bin).exists() and not shutil.which("node"):
            self.skipTest("node binary not available")
        i18n_src = (ROOT / "web" / "js" / "i18n.js").read_text(encoding="utf-8")
        # Extract the dictionaries and t() without DOM globals
        script = (
            "const LANG = 'vi';\nconst I18N_VI ="
            + i18n_src.split("const _langSelEl", 1)[0].split("const I18N_VI =", 1)[1]
            + "\nconst out1 = t('✓ Session valid; generation should work; quota refreshed: 20%');"
            + "\nconst out2 = t('✗ Session valid; generation should work; quota read failed: No valid data read from the quota panel; previous cache kept');"
            + "\nconsole.log(JSON.stringify({out1, out2}));"
        )
        proc = subprocess.run([node_bin, "-"], input=script, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        res = json.loads(proc.stdout)
        self.assertNotRegex(res["out1"], r"[\u4e00-\u9fff]")
        self.assertIn("Phiên hợp lệ", res["out1"])
        self.assertIn("đã làm mới hạn mức: 20%", res["out1"])
        self.assertIn("đọc hạn mức thất bại:", res["out2"])


if __name__ == "__main__":
    unittest.main()
