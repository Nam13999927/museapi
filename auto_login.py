"""Local-only account credential store and Gmail IMAP Auto-OTP login for Muse.ai."""
from __future__ import annotations

import email
from email.header import decode_header
import html as html_lib
import imaplib
import json
import os
import re
import tempfile
import threading
import time
from typing import Any


class MuseCaptchaRequiredError(RuntimeError):
    """Raised when a CAPTCHA / anti-bot verification gate appears during login."""


class MuseAutoLoginError(RuntimeError):
    """Raised when automated login or IMAP OTP retrieval fails."""


_LOCK = threading.Lock()
_ALLOWED_MODES = {"gmail_imap", "manual_once"}
_STYLE_SCRIPT_RE = re.compile(r"<(?:style|script)[^>]*>[\s\S]*?</(?:style|script)>", re.I)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_MUSE_HINT_RE = re.compile(r"\b(?:muse|meta|hatch|verification|verify|otp|passcode|security\s*code|confirmation\s*code|login|sign[\s-]?in)\b", re.I)
_OTP6_RE = re.compile(r"(?<![#\d])(\d{6})(?!\d)")
_OTP_ANY_RE = re.compile(r"(?<![#\d])(\d{4,8})(?!\d)")


def mask_email(addr: str | None) -> str:
    s = (addr or "").strip()
    if not s or "@" not in s:
        return "***" if s else ""
    local, dom = s.split("@", 1)
    if len(local) <= 2:
        masked_local = local[0] + "***"
    else:
        masked_local = local[:2] + "***"
    return f"{masked_local}@{dom}"


def _read_json(path: str, default: Any) -> Any:
    if not os.path.isfile(path):
        return default
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _write_json_0600(path: str, obj: Any) -> None:
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d)
    try:
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


class AccountAuthStore:
    """Stores per-account local login metadata & Gmail IMAP App Passwords in data/account_auth.json (0600)."""

    def __init__(self, data_dir: str):
        self.path = os.path.join(data_dir, "account_auth.json")
        self._data: dict[str, dict] = _read_json(self.path, {})
        if not isinstance(self._data, dict):
            self._data = {}

    def get_raw(self, aid: str) -> dict | None:
        with _LOCK:
            rec = self._data.get(aid)
            return dict(rec) if isinstance(rec, dict) else None

    def public_auth(self, aid: str) -> dict:
        with _LOCK:
            rec = self._data.get(aid)
            if not isinstance(rec, dict):
                return {
                    "configured": False,
                    "mode": "manual_once",
                    "email_masked": "",
                    "imap_host": "imap.gmail.com",
                    "imap_port": 993,
                    "has_app_password": False,
                    "auto_relogin": False,
                    "last_login_at": None,
                    "last_error": "",
                }
            return {
                "configured": True,
                "mode": rec.get("mode") or "manual_once",
                "email_masked": mask_email(rec.get("email")),
                "imap_host": rec.get("imap_host") or "imap.gmail.com",
                "imap_port": int(rec.get("imap_port") or 993),
                "has_app_password": bool(rec.get("app_password")),
                "auto_relogin": bool(rec.get("auto_relogin", False)),
                "last_login_at": rec.get("last_login_at"),
                "last_error": rec.get("last_error") or "",
            }

    def set_auth(
        self,
        aid: str,
        *,
        mode: str = "gmail_imap",
        email_addr: str = "",
        app_password: str | None = None,
        imap_host: str = "imap.gmail.com",
        imap_port: int = 993,
        auto_relogin: bool = True,
    ) -> dict:
        norm_mode = (mode or "manual_once").strip().lower()
        if norm_mode not in _ALLOWED_MODES:
            raise ValueError(f"Unsupported auth mode: {mode}")
        clean_email = (email_addr or "").strip()
        clean_host = (imap_host or "imap.gmail.com").strip()
        clean_port = int(imap_port or 993)
        if clean_port < 1 or clean_port > 65535:
            raise ValueError("Invalid IMAP port")

        with _LOCK:
            existing = self._data.get(aid) if isinstance(self._data.get(aid), dict) else {}
            if not clean_email and existing.get("email"):
                clean_email = str(existing["email"])
            pw = re.sub(r"[\s\u200b\ufeff]+", "", str(app_password or ""))
            if not pw and existing.get("app_password"):
                pw = str(existing["app_password"])
            if norm_mode == "gmail_imap" and not clean_email:
                raise ValueError("Gmail address is required for gmail_imap mode")
            if norm_mode == "gmail_imap" and not pw:
                raise ValueError("Gmail App Password is required for gmail_imap mode")
            rec = {
                "mode": norm_mode,
                "email": clean_email,
                "app_password": pw if norm_mode == "gmail_imap" else "",
                "imap_host": clean_host,
                "imap_port": clean_port,
                "auto_relogin": bool(auto_relogin) if norm_mode == "gmail_imap" else False,
                "last_login_at": existing.get("last_login_at"),
                "last_error": "",
            }
            self._data[aid] = rec
            _write_json_0600(self.path, self._data)
        return self.public_auth(aid)

    def record_result(self, aid: str, ok: bool, error: str = "") -> None:
        with _LOCK:
            rec = self._data.get(aid)
            if not isinstance(rec, dict):
                return
            if ok:
                rec["last_login_at"] = int(time.time())
                rec["last_error"] = ""
            else:
                rec["last_error"] = (error or "")[:240]
            _write_json_0600(self.path, self._data)

    def delete_auth(self, aid: str) -> bool:
        with _LOCK:
            if aid in self._data:
                del self._data[aid]
                _write_json_0600(self.path, self._data)
                return True
            return False

    def find_account_id_by_email(self, email_addr: str) -> str | None:
        target = (email_addr or "").strip().lower()
        if not target:
            return None
        with _LOCK:
            for aid, rec in self._data.items():
                if isinstance(rec, dict) and str(rec.get("email") or "").strip().lower() == target:
                    return aid
        return None

    def can_auto_relogin(self, aid: str) -> bool:
        with _LOCK:
            rec = self._data.get(aid)
            return bool(
                isinstance(rec, dict)
                and rec.get("mode") == "gmail_imap"
                and rec.get("auto_relogin", False)
                and rec.get("email")
                and rec.get("app_password")
            )


def _decode_mime_header(value: str | None) -> str:
    if not value:
        return ""
    out: list[str] = []
    for part, enc in decode_header(value):
        if isinstance(part, bytes):
            out.append(part.decode(enc or "utf-8", errors="replace"))
        else:
            out.append(str(part))
    return "".join(out)


def _extract_message_text(msg: email.message.Message) -> str:
    plain_parts: list[str] = []
    html_parts: list[str] = []
    if msg.is_multipart():
        for part in msg.walk():
            ctype = (part.get_content_type() or "").lower()
            disp = str(part.get("Content-Disposition") or "").lower()
            if "attachment" in disp:
                continue
            payload = part.get_payload(decode=True)
            if payload is None:
                continue
            charset = part.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")
            if ctype == "text/plain":
                plain_parts.append(decoded)
            elif ctype == "text/html":
                html_parts.append(decoded)
    else:
        payload = msg.get_payload(decode=True)
        if payload is not None:
            charset = msg.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")
            if (msg.get_content_type() or "").lower() == "text/html":
                html_parts.append(decoded)
            else:
                plain_parts.append(decoded)

    if plain_parts:
        return "\n".join(plain_parts)
    if html_parts:
        raw_html = _STYLE_SCRIPT_RE.sub(" ", "\n".join(html_parts))
        cleaned = _HTML_TAG_RE.sub(" ", raw_html)
        return _WS_RE.sub(" ", html_lib.unescape(cleaned)).strip()
    return ""


def extract_otp_from_message(msg: email.message.Message) -> str | None:
    """Extract a Muse/Meta login OTP from an email.message.Message."""
    sender = _decode_mime_header(msg.get("From"))
    subject = _decode_mime_header(msg.get("Subject"))
    body = _extract_message_text(msg)
    haystack = f"{sender}\n{subject}\n{body}"
    if not _MUSE_HINT_RE.search(haystack):
        return None
    m6 = _OTP6_RE.search(f"{subject}\n{body}")
    if m6:
        return m6.group(1)
    m_any = _OTP_ANY_RE.search(f"{subject}\n{body}")
    return m_any.group(1) if m_any else None


_IMAP_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _imap_since_date(days_back: int = 1) -> str:
    tm = time.gmtime(time.time() - days_back * 86400)
    return f"{tm.tm_mday:02d}-{_IMAP_MONTHS[tm.tm_mon - 1]}-{tm.tm_year}"


def _imap_connect(email_addr: str, app_password: str, imap_host: str, imap_port: int, timeout: int = 15) -> tuple[imaplib.IMAP4_SSL, int]:
    clean_pw = re.sub(r"[\s\u200b\ufeff]+", "", str(app_password or ""))
    client = imaplib.IMAP4_SSL(imap_host, int(imap_port), timeout=timeout)
    client.login(email_addr.strip(), clean_pw)
    typ, select_data = client.select("INBOX", readonly=True)
    if typ != "OK":
        try:
            client.logout()
        except Exception:
            pass
        raise MuseAutoLoginError("Failed to open Gmail INBOX")
    exists = 0
    if select_data and select_data[0]:
        try:
            exists = int(select_data[0].decode("ascii", errors="ignore").strip())
        except (TypeError, ValueError, AttributeError):
            exists = 0
    return client, exists


def _imap_search_recent_uids(client: imaplib.IMAP4_SSL, since_date: str) -> list[bytes]:
    typ, data = client.uid("SEARCH", None, "SINCE", since_date)
    if typ != "OK":
        typ, data = client.uid("SEARCH", None, "ALL")
    if typ == "OK" and data and data[0]:
        return data[0].split()
    return []


def test_imap_connection(
    email_addr: str,
    app_password: str,
    imap_host: str = "imap.gmail.com",
    imap_port: int = 993,
    timeout: int = 15,
) -> dict:
    try:
        client, exists = _imap_connect(email_addr, app_password, imap_host, imap_port, timeout=timeout)
    except imaplib.IMAP4.error as exc:
        raise MuseAutoLoginError(f"IMAP authentication failed: {exc}") from exc
    except Exception as exc:
        raise MuseAutoLoginError(f"IMAP connection failed: {type(exc).__name__}: {exc}") from exc
    try:
        return {"ok": True, "mailbox_count": exists}
    finally:
        try:
            client.logout()
        except Exception:
            pass


def snapshot_inbox_uids(
    email_addr: str,
    app_password: str,
    imap_host: str = "imap.gmail.com",
    imap_port: int = 993,
    timeout: int = 15,
) -> set[bytes]:
    client, _ = _imap_connect(email_addr, app_password, imap_host, imap_port, timeout=timeout)
    try:
        return set(_imap_search_recent_uids(client, _imap_since_date(1)))
    finally:
        try:
            client.logout()
        except Exception:
            pass


def poll_muse_otp_imap(
    email_addr: str,
    app_password: str,
    known_uids: set[bytes],
    imap_host: str = "imap.gmail.com",
    imap_port: int = 993,
    timeout: int = 90,
    poll_interval: float = 3.0,
) -> str:
    """Poll Gmail INBOX over a single reused IMAP connection for a new Muse OTP message."""
    deadline = time.time() + timeout
    since_date = _imap_since_date(1)
    client: imaplib.IMAP4_SSL | None = None
    try:
        while time.time() < deadline:
            try:
                if client is None:
                    client, _ = _imap_connect(email_addr, app_password, imap_host, imap_port, timeout=15)
                else:
                    client.noop()
                uids = _imap_search_recent_uids(client, since_date)
                new_uids = [u for u in uids if u not in known_uids]
                for uid in reversed(new_uids):
                    known_uids.add(uid)
                    ftyp, fdata = client.uid("FETCH", uid, "(RFC822)")
                    if ftyp != "OK" or not fdata:
                        continue
                    raw_bytes = None
                    for item in fdata:
                        if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], (bytes, bytearray)):
                            raw_bytes = bytes(item[1])
                            break
                    if not raw_bytes:
                        continue
                    msg = email.message_from_bytes(raw_bytes)
                    code = extract_otp_from_message(msg)
                    if code:
                        return code
            except (imaplib.IMAP4.abort, OSError):
                if client is not None:
                    try:
                        client.logout()
                    except Exception:
                        pass
                    client = None
            time.sleep(poll_interval)
    finally:
        if client is not None:
            try:
                client.logout()
            except Exception:
                pass
    raise MuseAutoLoginError("Timed out waiting for Muse OTP email in Gmail INBOX")


_CAPTCHA_JS = r"""(() => {
  const frames = [...document.querySelectorAll('iframe')].map(f => (f.src || f.title || '').toLowerCase());
  if (frames.some(s => /recaptcha|hcaptcha|turnstile|arkose|captcha/.test(s))) return true;
  const txt = (document.body && document.body.innerText || '').toLowerCase();
  if (/verify you are human|complete the security check|i'm not a robot|cloudflare turnstile/.test(txt)) return true;
  return !!document.querySelector('[class*="captcha" i], [id*="captcha" i], .cf-turnstile, .g-recaptcha, .h-captcha');
})()"""

_FILL_EMAIL_JS = r"""((emailVal) => {
  if (document.readyState !== 'complete') return 'not-ready';
  const sels = [
    'input[autocomplete*="username"]',
    'input[type="email"]',
    'input[placeholder*="email" i]',
    'input[aria-label*="email" i]',
    'input[type="text"]'
  ];
  let inp = null;
  for (const s of sels) {
    const el = document.querySelector(s);
    if (el && el.offsetParent !== null) { inp = el; break; }
  }
  if (!inp) return 'no-input';
  const hydrated = Object.keys(inp).some(k => k.startsWith('__react'));
  if (!hydrated && performance.now() < 6000) return 'not-ready';
  inp.focus();
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
  setter.call(inp, emailVal);
  inp.dispatchEvent(new InputEvent('input', {bubbles: true, data: emailVal, inputType: 'insertText'}));
  inp.dispatchEvent(new Event('change', {bubbles: true}));
  const form = inp.closest('form');
  const scope = form || document;
  const submitBtns = [...scope.querySelectorAll('button[type="submit"]')].filter(b => b.offsetParent !== null && !b.disabled);
  let btn = submitBtns[0] || null;
  if (!btn && form) {
    btn = [...form.querySelectorAll('button')].find(b => {
      if (b.offsetParent === null || b.disabled) return false;
      const t = (b.innerText || b.getAttribute('aria-label') || '').trim();
      return /^(continue|next|confirm|submit)$/i.test(t);
    }) || null;
  }
  if (btn) { btn.click(); return 'submitted'; }
  return 'filled';
})(%s)"""

_CLICK_SUBMIT_JS = r"""(() => {
  const active = document.activeElement;
  const form = (active && active.closest && active.closest('form')) || document.querySelector('form');
  const scope = form || document;
  const btn = [...scope.querySelectorAll('button[type="submit"]')].find(b => b.offsetParent !== null && !b.disabled)
    || [...scope.querySelectorAll('button')].find(b => {
      if (b.offsetParent === null || b.disabled) return false;
      const t = (b.innerText || b.getAttribute('aria-label') || '').trim();
      return /^(continue|confirm|verify|submit|next)$/i.test(t);
    });
  if (btn) { btn.click(); return 'submitted'; }
  return 'waiting';
})()"""

_DETECT_STAGE_JS = r"""(() => {
  if (document.querySelector('textarea')) return 'ready';
  const otpSingle = document.querySelector(
    'input[autocomplete="one-time-code"], input[inputmode="numeric"], input[name*="code" i], input[placeholder*="code" i], input[aria-label*="code" i]'
  );
  const otpBoxes = [...document.querySelectorAll('input[maxlength="1"]')].filter(e => e.offsetParent !== null);
  if ((otpSingle && otpSingle.offsetParent !== null) || otpBoxes.length >= 4) return 'otp';
  return 'waiting';
})()"""

_FILL_OTP_JS = r"""((code) => {
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
  const boxes = [...document.querySelectorAll('input[maxlength="1"]')].filter(e => e.offsetParent !== null);
  let targetInp = null;
  if (boxes.length >= code.length) {
    boxes.slice(0, code.length).forEach((box, idx) => {
      box.focus();
      setter.call(box, code[idx]);
      box.dispatchEvent(new InputEvent('input', {bubbles: true, data: code[idx], inputType: 'insertText'}));
      box.dispatchEvent(new Event('change', {bubbles: true}));
    });
    targetInp = boxes[0];
  } else {
    const inp = document.querySelector(
      'input[autocomplete="one-time-code"], input[inputmode="numeric"], input[name*="code" i], input[placeholder*="code" i], input[aria-label*="code" i], input[type="text"], input[type="tel"]'
    );
    if (!inp || inp.offsetParent === null) return 'no-otp-input';
    inp.focus();
    setter.call(inp, code);
    inp.dispatchEvent(new InputEvent('input', {bubbles: true, data: code, inputType: 'insertText'}));
    inp.dispatchEvent(new Event('change', {bubbles: true}));
    targetInp = inp;
  }
  const form = targetInp && targetInp.closest ? targetInp.closest('form') : null;
  const scope = form || document;
  const btn = [...scope.querySelectorAll('button[type="submit"]')].find(b => b.offsetParent !== null && !b.disabled)
    || [...scope.querySelectorAll('button')].find(b => {
      if (b.offsetParent === null || b.disabled) return false;
      const t = (b.innerText || b.getAttribute('aria-label') || '').trim();
      return /^(continue|verify|submit|confirm)$/i.test(t);
    });
  if (btn) { btn.click(); return 'submitted'; }
  return 'filled';
})(%s)"""


_DIAG_JS = r"""(() => {
  const headings = [...document.querySelectorAll('h1,h2,h3,[role="heading"]')]
    .map(e => (e.innerText || '').trim()).filter(Boolean).slice(0, 3);
  const alerts = [...document.querySelectorAll('[role="alert"], [class*="error" i]')]
    .map(e => (e.innerText || '').trim()).filter(Boolean).slice(0, 3);
  const btns = [...document.querySelectorAll('button')]
    .filter(e => e.offsetParent !== null)
    .map(e => ((e.innerText || '').trim() + (e.disabled ? '(disabled)' : '')))
    .filter(Boolean).slice(0, 6);
  return { url: location.href, headings, alerts, btns };
})()"""


def _read_page_cookies(page) -> tuple[dict[str, str], dict[str, int]]:
    msg = page.send("Network.getCookies", {"urls": ["https://muse.ai", "https://www.muse.ai"]})
    cookies: dict[str, str] = {}
    expires: dict[str, int] = {}
    for c in (msg.get("result", {}).get("cookies") or []):
        name = c.get("name")
        val = c.get("value")
        if name and val:
            cookies[name] = val
            exp = c.get("expires")
            if isinstance(exp, (int, float)) and exp > 0:
                expires[name] = int(exp)
    return cookies, expires


def auto_login_muse(
    engine,
    auth_cfg: dict,
    *,
    proxy: dict | None = None,
    timeout: int = 120,
) -> dict:
    """Log into muse.ai in a fresh isolated BrowserContext using Gmail IMAP Auto-OTP."""
    email_addr = (auth_cfg.get("email") or "").strip()
    app_password = (auth_cfg.get("app_password") or "").strip()
    imap_host = (auth_cfg.get("imap_host") or "imap.gmail.com").strip()
    imap_port = int(auth_cfg.get("imap_port") or 993)
    if not email_addr or not app_password:
        raise MuseAutoLoginError("Missing local Gmail address or App Password")

    known_uids = snapshot_inbox_uids(email_addr, app_password, imap_host, imap_port, timeout=15)

    engine.start()
    if getattr(engine, "page", None) is not None:
        engine._close_page()
    page = engine._open_page(proxy=proxy)
    engine.page = page
    try:
        page.send("Network.clearBrowserCookies")
        page.send("Page.navigate", {"url": "https://muse.ai/"})

        deadline = time.time() + timeout
        email_deadline = min(deadline, time.time() + 25)
        email_submitted = False
        while time.time() < email_deadline:
            if page.js(_CAPTCHA_JS):
                raise MuseCaptchaRequiredError("CAPTCHA detected; auto-login stopped. Please log in manually once using a standalone browser window.")
            res = page.js(_FILL_EMAIL_JS % json.dumps(email_addr))
            if res in ("submitted", "filled"):
                email_submitted = True
                if res == "filled":
                    clicked = False
                    for _ in range(10):
                        time.sleep(0.25)
                        if page.js(_CLICK_SUBMIT_JS) == "submitted":
                            clicked = True
                            break
                    if not clicked:
                        page.send("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13})
                        page.send("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13})
                break
            time.sleep(0.4)

        if not email_submitted:
            raise MuseAutoLoginError("Muse.ai login email input did not appear")

        stage = "waiting"
        stage_start = time.time()
        stage_deadline = min(deadline, stage_start + 25)
        email_retried = False
        while time.time() < stage_deadline:
            if page.js(_CAPTCHA_JS):
                raise MuseCaptchaRequiredError("CAPTCHA detected; auto-login stopped. Please log in manually once using a standalone browser window.")
            cookies, expires = _read_page_cookies(page)
            if cookies.get("hatch_sess"):
                return {"ok": True, "cookies": cookies, "cookies_exp": expires}
            stage = page.js(_DETECT_STAGE_JS) or "waiting"
            if stage in ("otp", "ready"):
                break
            if not email_retried and (time.time() - stage_start) > 6.0:
                email_retried = True
                page.js(_FILL_EMAIL_JS % json.dumps(email_addr))
            time.sleep(0.5)

        otp_entered = False
        if stage == "otp":
            otp_code = poll_muse_otp_imap(
                email_addr,
                app_password,
                known_uids,
                imap_host=imap_host,
                imap_port=imap_port,
                timeout=max(20, int(deadline - time.time())),
            )
            fill_res = page.js(_FILL_OTP_JS % json.dumps(otp_code))
            if fill_res == "no-otp-input":
                raise MuseAutoLoginError("OTP input disappeared before code could be entered")
            otp_entered = True
            if fill_res == "filled":
                clicked = False
                for _ in range(15):
                    time.sleep(0.2)
                    if page.js(_CLICK_SUBMIT_JS) == "submitted":
                        clicked = True
                        break
                if not clicked:
                    page.send("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13})
                    page.send("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13})

        wait_sess_deadline = min(deadline, time.time() + 35)
        while time.time() < wait_sess_deadline:
            if page.js(_CAPTCHA_JS):
                raise MuseCaptchaRequiredError("CAPTCHA detected; auto-login stopped. Please log in manually once using a standalone browser window.")
            cookies, expires = _read_page_cookies(page)
            if cookies.get("hatch_sess"):
                return {"ok": True, "cookies": cookies, "cookies_exp": expires}
            time.sleep(0.5)

        diag = {}
        try:
            d = page.js(_DIAG_JS)
            if isinstance(d, dict):
                diag = d
        except Exception:
            pass
        detail_parts = [f"stage={stage}", f"otp_entered={otp_entered}"]
        if diag.get("url"):
            detail_parts.append(f"url={diag['url']}")
        if diag.get("headings"):
            detail_parts.append(f"headings={diag['headings']}")
        if diag.get("alerts"):
            detail_parts.append(f"alerts={diag['alerts']}")
        if diag.get("btns"):
            detail_parts.append(f"btns={diag['btns']}")
        raise MuseAutoLoginError(
            "Login did not yield hatch_sess cookie before timeout (" + "; ".join(detail_parts) + ")"
        )
    finally:
        engine._close_page()
