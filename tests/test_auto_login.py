"""Tests for local AccountAuthStore, Gmail IMAP OTP parsing/polling, and CDP auto-login."""
import asyncio
from email.message import EmailMessage
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app as app_mod
import auto_login as al
from tests.test_local_isolation import _asgi_req


class _FakeIMAP:
    def __init__(self, uid_map: dict[bytes, bytes]):
        self.uid_map = dict(uid_map)
        self.noop_calls = 0
        self.search_args = []

    def login(self, user, pw):
        return "OK", [b"Logged in"]

    def select(self, box, readonly=True):
        return "OK", [str(len(self.uid_map)).encode("ascii")]

    def noop(self):
        self.noop_calls += 1
        return "OK", [b"Nothing"]

    def uid(self, cmd, *args):
        if cmd == "SEARCH":
            self.search_args.append(args)
            return "OK", [b" ".join(sorted(self.uid_map.keys()))]
        if cmd == "FETCH":
            uid = args[0]
            raw = self.uid_map.get(uid)
            if raw is None:
                return "NO", []
            return "OK", [(b"1 (RFC822 {10})", raw)]
        return "NO", []

    def logout(self):
        return "BYE", []


class _FakeLoginPage:
    def __init__(self, js_seq, cookie_seq):
        self.js_seq = list(js_seq)
        self.cookie_seq = list(cookie_seq)
        self.sent = []
        self.closed = False

    def js(self, expr: str):
        if self.js_seq:
            return self.js_seq.pop(0)
        return None

    def send(self, method: str, params: dict | None = None):
        self.sent.append((method, params or {}))
        if method == "Network.getCookies":
            cookies = self.cookie_seq.pop(0) if self.cookie_seq else []
            return {"result": {"cookies": cookies}}
        return {}

    def close(self):
        self.closed = True


class AutoLoginTests(unittest.TestCase):
    def test_auth_store_masks_secrets_preserves_email_and_password_and_deletes(self):
        with tempfile.TemporaryDirectory() as tmp:
            st = al.AccountAuthStore(tmp)
            pub = st.set_auth("acc1", mode="gmail_imap", email_addr="example@gmail.com", app_password="abcd efgh ijkl mnop")
            self.assertTrue(pub["configured"])
            self.assertEqual(pub["email_masked"], "ex***@gmail.com")
            self.assertTrue(pub["has_app_password"])
            self.assertNotIn("app_password", pub)
            self.assertNotIn("email", pub)
            self.assertTrue(st.can_auto_relogin("acc1"))

            # Updating without email or app_password preserves both saved email and password
            pub2 = st.set_auth("acc1", mode="gmail_imap", email_addr="", app_password=None, auto_relogin=False)
            self.assertEqual(pub2["email_masked"], "ex***@gmail.com")
            self.assertTrue(pub2["has_app_password"])
            self.assertEqual(st.get_raw("acc1")["email"], "example@gmail.com")
            self.assertEqual(st.get_raw("acc1")["app_password"], "abcdefghijklmnop")
            self.assertFalse(st.can_auto_relogin("acc1"))

            if os.name == "posix":
                mode = stat.S_IMODE(os.stat(st.path).st_mode)
                self.assertEqual(mode, 0o600)

            self.assertTrue(st.delete_auth("acc1"))
            self.assertFalse(st.public_auth("acc1")["configured"])

    def test_imap_connection_uses_select_exists_and_poll_reuses_single_connection(self):
        msg_old = EmailMessage()
        msg_old["From"] = "Muse <no-reply@muse.ai>"
        msg_old["Subject"] = "Your Muse verification code"
        msg_old.set_content("Your login code is 111222.")

        msg_html = EmailMessage()
        msg_html["From"] = "noreply@mail.muse.ai"
        msg_html["Subject"] = "Sign in to Muse"
        msg_html.add_alternative("<style>.x{color:#123456;background:#654321;}</style><p>Use code <b>739402</b> to verify your login.</p>", subtype="html")

        self.assertEqual(al.extract_otp_from_message(msg_old), "111222")
        self.assertEqual(al.extract_otp_from_message(msg_html), "739402")

        # 1) test_imap_connection reads EXISTS count directly without SEARCH
        fake_conn_test = _FakeIMAP({b"10": msg_old.as_bytes(), b"11": msg_html.as_bytes()})
        with patch("auto_login.imaplib.IMAP4_SSL", return_value=fake_conn_test):
            res = al.test_imap_connection("a@gmail.com", "pw")
        self.assertTrue(res["ok"])
        self.assertEqual(res["mailbox_count"], 2)
        self.assertEqual(fake_conn_test.search_args, [])

        # 2) poll_muse_otp_imap reuses ONE connection across polls and uses SINCE
        fake_poll = _FakeIMAP({b"10": msg_old.as_bytes()})
        poll_calls = 0

        def fake_sleep(_sec):
            nonlocal poll_calls
            poll_calls += 1
            if poll_calls == 1:
                fake_poll.uid_map[b"11"] = msg_html.as_bytes()

        with patch("auto_login.imaplib.IMAP4_SSL", return_value=fake_poll) as mock_cls:
            with patch("auto_login.time.sleep", side_effect=fake_sleep):
                code = al.poll_muse_otp_imap("a@gmail.com", "pw", known_uids={b"10"}, timeout=10, poll_interval=0.01)
        self.assertEqual(code, "739402")
        self.assertEqual(mock_cls.call_count, 1)
        self.assertGreaterEqual(fake_poll.noop_calls, 1)
        self.assertEqual(fake_poll.search_args[0][1], "SINCE")

    def test_auto_login_muse_otp_flow_captcha_abort_and_25s_email_timeout(self):
        cfg = {"email": "a@gmail.com", "app_password": "secret", "imap_host": "imap.gmail.com", "imap_port": 993}

        # 1) Happy OTP flow
        page = _FakeLoginPage(
            js_seq=[False, "submitted", False, "otp", False],
            cookie_seq=[[], [{"name": "hatch_sess", "value": "sess_ok", "expires": 1900000000}]],
        )
        eng = MagicMock()
        eng.page = None
        eng._open_page.return_value = page
        with patch("auto_login.snapshot_inbox_uids", return_value={b"1"}):
            with patch("auto_login.poll_muse_otp_imap", return_value="654321"):
                with patch("auto_login.time.sleep"):
                    res = al.auto_login_muse(eng, cfg, timeout=15)
        self.assertTrue(res["ok"])
        self.assertEqual(res["cookies"]["hatch_sess"], "sess_ok")
        eng._close_page.assert_called_once()

        # 2) CAPTCHA immediate abort
        page_cap = _FakeLoginPage(js_seq=[True], cookie_seq=[])
        eng2 = MagicMock()
        eng2.page = None
        eng2._open_page.return_value = page_cap
        with patch("auto_login.snapshot_inbox_uids", return_value=set()):
            with self.assertRaises(al.MuseCaptchaRequiredError):
                al.auto_login_muse(eng2, cfg, timeout=15)
        eng2._close_page.assert_called_once()

        # 3) 25s email input timeout stops at 25s (not 120s)
        page_no_inp = _FakeLoginPage(js_seq=[False, "no-input"] * 10, cookie_seq=[])
        eng3 = MagicMock()
        eng3.page = None
        eng3._open_page.return_value = page_no_inp
        t_val = [1000.0]

        def fake_time():
            t_val[0] += 10.0
            return t_val[0]

        with patch("auto_login.snapshot_inbox_uids", return_value=set()):
            with patch("auto_login.time.time", side_effect=fake_time):
                with patch("auto_login.time.sleep"):
                    with self.assertRaises(al.MuseAutoLoginError) as ctx:
                        al.auto_login_muse(eng3, cfg, timeout=120)
        self.assertIn("email input", str(ctx.exception))
        self.assertLess(t_val[0], 1060.0)

    def test_pre_save_imap_endpoint_and_probe_401_relogin(self):
        with patch.object(app_mod.CFG, "api_key", "local-test-key"):
            with patch("app.test_imap_connection", return_value={"ok": True, "mailbox_count": 42}):
                code, body = asyncio.run(
                    _asgi_req(
                        "POST",
                        "/admin/auth/test-imap",
                        {"email": "a@gmail.com", "app_password": "pw"},
                        {"Authorization": "Bearer local-test-key"},
                    )
                )
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)["mailbox_count"], 42)

        with tempfile.TemporaryDirectory() as tmp:
            auth_store = al.AccountAuthStore(tmp)
            auth_store.set_auth("acc_r", mode="gmail_imap", email_addr="a@gmail.com", app_password="pw", auto_relogin=True)
            with patch.object(app_mod, "AUTH_STORE", auth_store):
                with patch.dict(app_mod._AUTO_LOGIN_LAST_TRY, {}, clear=True):
                    with patch.object(app_mod.store, "get_account", return_value={"id": "acc_r", "label": "acc_r", "cookies": {"hatch_sess": "old"}}):
                        with patch.object(app_mod.engine, "renew_session_http", side_effect=app_mod.MuseAuthError("401")):
                            with patch.object(app_mod, "_run_auto_login_sync", return_value={"ok": True, "id": "acc_r", "label": "acc_r", "expires_at": 1900000000}) as mock_relogin:
                                res = app_mod._probe_account_sync("acc_r")
            self.assertTrue(res["ok"])
            self.assertTrue(res["auto_relogin"])
            mock_relogin.assert_called_once_with("acc_r", respect_cooldown=True)

    def test_add_gmail_deduplicates_existing_email(self):
        with tempfile.TemporaryDirectory() as tmp:
            from config import Config
            from store import Store
            acc_store = Store(Config(base_dir=tmp))
            auth_store = al.AccountAuthStore(tmp)
            with patch.object(app_mod.CFG, "api_key", "local-test-key"):
                with patch.object(app_mod, "store", acc_store):
                    with patch.object(app_mod, "AUTH_STORE", auth_store):
                        hdrs = {"Authorization": "Bearer local-test-key"}
                        payload = {"label": "dup-acc", "email": "Test@gmail.com", "app_password": "abcd efgh ijkl mnop", "login_now": False}
                        c1, b1 = asyncio.run(_asgi_req("POST", "/admin/accounts/add-gmail", payload, hdrs))
                        c2, b2 = asyncio.run(_asgi_req("POST", "/admin/accounts/add-gmail", payload, hdrs))
            self.assertEqual(c1, 200)
            self.assertEqual(c2, 200)
            self.assertEqual(json.loads(b1)["id"], json.loads(b2)["id"])
            self.assertEqual(len(acc_store.list_accounts()), 1)


if __name__ == "__main__":
    unittest.main()
