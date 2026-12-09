"""Admin console, account pool, auth/proxy config, tasks, media, and local version routes."""
import asyncio
import hashlib
import io
import json
import os
import re
import subprocess
import threading
import time
from typing import Any
import zipfile

from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
import requests

from auto_login import MuseAutoLoginError
from engine import ESSENTIAL_COOKIES, MuseAuthError, MuseGenerationError, MuseProxyError, MuseSessionUnavailable
from generation_timing import QueueSettings
from thumbnails import VIDEO_FORMATS, source_version

_LEGACY_NOTE_REPLACEMENTS = (
    ("保活认证失败: ", "Keep-alive authentication failed: "),
    ("保活未确认（保留账号状态）: ", "Keep-alive inconclusive (account status kept): "),
    ("测试未确认（保留账号状态）: ", "Test inconclusive (account status kept): "),
    ("自动登录失败: ", "Auto-login failed: "),
    ("自动登录异常: ", "Auto-login error: "),
    ("会话认证失败 (/api/session HTTP 401)，请在官网确认登录后重新导入 cookie", "Session authentication failed (/api/session HTTP 401); confirm you are logged in on the official site and re-import the cookies"),
    ("会话正常 (VM:", "Session OK (VM:"),
    ("会话有效 · 自动保活 (VM:", "Session valid · auto keep-alive (VM:"),
    ("会话有效，可正常生成", "Session valid; generation should work"),
    ("会话有效", "Session valid"),
    ("；额度读取失败", "; quota read failed"),
    ("额度面板未读到有效数据；旧缓存未覆盖", "No valid data read from the quota panel; previous cache kept"),
    ("已通过本地 Gmail IMAP 自动登录", "Logged in via local Gmail IMAP auto-login"),
    ("缺少核心 cookie：", "Missing core cookies: "),
    ("，该账号可能无法生成", "; this account may not be able to generate"),
    ("；额度缓存未更新", "; quota cache not updated"),
    ("代理已修改，请重新测试", "Proxy updated; please re-test"),
    ("代理配置已保存，账号浏览器状态待测试", "Proxy saved; account browser status pending test"),
    ("已更新 cookie", "Cookies updated"),
    ("任务异常: ", "Task error: "),
    ("代理异常: ", "Proxy error: "),
    ("生成失败: ", "Generation failed: "),
    ("助手超时: ", "Assistant timeout: "),
    ("服务重启中断了任务，请重新提交", "Task interrupted by server restart; please resubmit"),
    ("检测到人机验证 (CAPTCHA)，已停止自动登录，请使用独立浏览器窗口手动登录一次", "CAPTCHA detected; auto-login stopped. Please log in manually once using a standalone browser window."),
)

_PROXY_TEST_RECEIPTS: dict[str, dict] = {}
_PROXY_TEST_RECEIPT_TTL = 300


def _normalize_admin_note(text: Any) -> str:
    s = str(text or "")
    if not s:
        return s
    for src, dst in _LEGACY_NOTE_REPLACEMENTS:
        if src in s:
            s = s.replace(src, dst)
    return s


def _proxy_test_identity(proxy: dict, cookies: dict | None) -> str:
    value = json.dumps({"proxy": proxy, "cookies": cookies or {}}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(value.encode()).hexdigest()


def create_router(rt) -> tuple[APIRouter, dict]:
    router = APIRouter()

    @router.get("/admin/generation-queue")
    def get_generation_queue(_=Depends(rt.auth)):
        return rt.QUEUE_POLICY.settings()

    @router.put("/admin/generation-queue")
    def save_generation_queue(req: QueueSettings, _=Depends(rt.auth)):
        rt.QUEUE_POLICY.save(req)
        return rt.QUEUE_POLICY.settings()

    @router.get("/admin/status")
    def admin_status(_=Depends(rt.auth)):
        base = rt._public_base()
        return {
            "accounts": rt.store.list_accounts(),
            "stats": rt.store.stats(),
            "generation_queue": rt.QUEUE_POLICY.settings(),
            "tasks": rt.store.list_tasks(20),
            "media_count": len(os.listdir(rt.CFG.media_dir)) if os.path.isdir(rt.CFG.media_dir) else 0,
            "browser_running": bool(rt.engine.proc and rt.engine.proc.poll() is None),
            "essential_cookies": list(ESSENTIAL_COOKIES),
            "base_url": f"{base}/v1" if base else "",
            "config": {
                "site": rt.CFG.site_url,
                "cdp_port": rt.CFG.cdp_port,
                "image_timeout": rt.CFG.image_timeout,
                "video_timeout": rt.CFG.video_timeout,
                "host": rt.CFG.host,
                "port": rt.CFG.port,
                "public_base": base,
            },
        }

    @router.get("/admin/accounts")
    def list_accounts(_=Depends(rt.auth)):
        items = []
        for a in rt.store.list_accounts():
            item = dict(a)
            item["note"] = _normalize_admin_note(item.get("note", ""))
            item["auth"] = rt.AUTH_STORE.public_auth(item["id"])
            items.append(item)
        return {"accounts": items, "stats": rt.store.stats()}

    @router.get("/admin/accounts/{aid}/auth")
    def get_account_auth(aid: str, _=Depends(rt.auth)):
        if not rt.store.get_account(aid):
            raise HTTPException(404, "Account not found")
        return rt.AUTH_STORE.public_auth(aid)

    @router.put("/admin/accounts/{aid}/auth")
    def put_account_auth(aid: str, req: rt.AccountAuthUpdateRequest, _=Depends(rt.auth)):
        if not rt.store.get_account(aid):
            raise HTTPException(404, "Account not found")
        try:
            saved = rt.AUTH_STORE.set_auth(
                aid,
                mode=req.mode,
                email_addr=req.email,
                app_password=req.app_password,
                imap_host=req.imap_host,
                imap_port=req.imap_port,
                auto_relogin=req.auto_relogin,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        return {"ok": True, "id": aid, "auth": saved}

    @router.delete("/admin/accounts/{aid}/auth")
    def delete_account_auth(aid: str, _=Depends(rt.auth)):
        if not rt.store.get_account(aid):
            raise HTTPException(404, "Account not found")
        rt.AUTH_STORE.delete_auth(aid)
        return {"ok": True, "id": aid, "auth": rt.AUTH_STORE.public_auth(aid)}

    @router.post("/admin/auth/test-imap")
    async def test_imap_direct(req: rt.ImapTestRequest, _=Depends(rt.auth)):
        email_addr = req.email.strip()
        pw = re.sub(r"[\s\u200b\ufeff]+", "", req.app_password)
        host = (req.imap_host or "imap.gmail.com").strip()
        port = req.imap_port
        if not email_addr or not pw:
            raise HTTPException(400, "Missing Gmail address or App Password")
        try:
            return await asyncio.to_thread(rt.test_imap_connection, email_addr, pw, host, port)
        except MuseAutoLoginError as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=200)

    @router.post("/admin/accounts/{aid}/auth/test-imap")
    async def test_account_imap(aid: str, req: rt.ImapTestRequest = Body(default_factory=rt.ImapTestRequest), _=Depends(rt.auth)):
        if not rt.store.get_account(aid):
            raise HTTPException(404, "Account not found")
        raw = rt.AUTH_STORE.get_raw(aid) or {}
        email_addr = (req.email or str(raw.get("email") or "")).strip()
        pw = re.sub(r"[\s\u200b\ufeff]+", "", req.app_password or str(raw.get("app_password") or ""))
        host = (
            req.imap_host
            if "imap_host" in req.model_fields_set and req.imap_host
            else str(raw.get("imap_host") or "imap.gmail.com")
        ).strip()
        port = req.imap_port if "imap_port" in req.model_fields_set else int(raw.get("imap_port") or 993)
        if not email_addr or not pw:
            raise HTTPException(400, "Missing Gmail address or App Password")
        try:
            return await asyncio.to_thread(rt.test_imap_connection, email_addr, pw, host, port)
        except MuseAutoLoginError as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=200)

    @router.post("/admin/accounts/{aid}/auto-login")
    async def trigger_account_auto_login(aid: str, _=Depends(rt.auth)):
        if not rt.store.get_account(aid):
            raise HTTPException(404, "Account not found")
        return await asyncio.to_thread(rt._run_auto_login_sync, aid, respect_cooldown=False)

    @router.post("/admin/accounts/add-gmail")
    async def add_gmail_account(req: rt.AddGmailAccountRequest, _=Depends(rt.auth)):
        label = req.label.strip()
        email_addr = req.email.strip()
        pw = req.app_password.strip()
        host = (req.imap_host or "imap.gmail.com").strip()
        port = req.imap_port
        auto_relogin = req.auto_relogin
        login_now = req.login_now
        if not email_addr or not pw:
            raise HTTPException(400, "Gmail address and App Password are required")

        existing_aid = rt.AUTH_STORE.find_account_id_by_email(email_addr)
        existing_acc = rt.store.get_account(existing_aid) if existing_aid else None
        created_new = False
        if existing_acc:
            aid = existing_acc["id"]
            if label and label != existing_acc.get("label"):
                rt.store.update_account(aid, label=label)
            acc = rt.store.get_account(aid) or existing_acc
        else:
            acc = rt.store.add_account({}, label=label or email_addr.split("@", 1)[0])
            aid = acc["id"]
            created_new = True
        try:
            rt.AUTH_STORE.set_auth(
                aid,
                mode="gmail_imap",
                email_addr=email_addr,
                app_password=pw,
                imap_host=host,
                imap_port=port,
                auto_relogin=auto_relogin,
            )
        except ValueError as exc:
            if created_new:
                rt.store.delete_account(aid)
            raise HTTPException(400, str(exc))

        out: dict[str, Any] = {"ok": True, "id": aid, "label": acc["label"], "auth": rt.AUTH_STORE.public_auth(aid)}
        if login_now:
            login_res = await asyncio.to_thread(rt._run_auto_login_sync, aid, respect_cooldown=False)
            out["login"] = login_res
            out["ok"] = bool(login_res.get("ok"))
            if not out["ok"]:
                out["error"] = login_res.get("error", "")
                out["captcha_required"] = bool(login_res.get("captcha_required"))
        return out

    @router.post("/admin/accounts")
    def add_account(req: rt.AccountRequest, _=Depends(rt.auth)):
        proxy = req.proxy.configuration() if req.proxy else None
        added: list[dict] = []
        seen: list[dict] = []

        if req.batch:
            for label, cookies in rt.parse_batch(req.batch):
                acc = rt.store.add_account(cookies, label)
                seen.append(cookies)
                added.append({
                    "id": acc["id"],
                    "label": acc["label"],
                    "cookie_count": len(cookies),
                    "expires_at": acc.get("expires_at"),
                })

        cookies = dict(req.cookies)
        if req.cookie_header:
            cookies.update(rt.parse_cookie_text(req.cookie_header))
        if cookies:
            acc = rt.store.add_account(cookies, req.label, cookies_exp=req.expires)
            seen.append(cookies)
            added.append({
                "id": acc["id"],
                "label": acc["label"],
                "cookie_count": len(cookies),
                "expires_at": acc.get("expires_at"),
            })

        if not added:
            raise HTTPException(400, "No cookies could be parsed; please check the format")

        if proxy:
            for account in added:
                rt.store.update_account(account["id"], proxy=proxy)

        missing = [n for n in ESSENTIAL_COOKIES if not any(n in c for c in seen)]
        return {
            "added": added,
            "count": len(added),
            "essential_missing": missing,
            "warning": (f"Missing core cookies: {', '.join(missing)}; this account may not be able to generate" if missing else ""),
        }

    @router.patch("/admin/accounts/{aid}")
    def patch_account(aid: str, req: rt.AccountPatch, _=Depends(rt.auth)):
        with rt.ACCOUNT_POOL.cond:
            existing = rt.store.get_account(aid)
            if not existing:
                raise HTTPException(404, "Account not found")
            changes = {"label": req.label, "enabled": req.enabled}
            if "proxy" in req.model_fields_set:
                if aid in rt.ACCOUNT_POOL.busy_accounts:
                    raise HTTPException(409, "Account is busy running a task or check; wait before changing its proxy")
                proxy = req.proxy.configuration(existing.get("proxy")) if req.proxy else {}
                if proxy != (existing.get("proxy") or {}):
                    changes.update(
                        proxy=proxy,
                        synced_at=0,
                        last_keepalive=0,
                        checked_at=0,
                        proxy_status={},
                        ok=None,
                        note="Proxy updated; please re-test",
                    )
                    receipt = _PROXY_TEST_RECEIPTS.get(aid)
                    if (
                        proxy
                        and receipt
                        and 0 <= time.monotonic() - receipt["at"] <= _PROXY_TEST_RECEIPT_TTL
                        and receipt["identity"] == _proxy_test_identity(proxy, existing.get("cookies"))
                    ):
                        changes["proxy_status"] = dict(receipt["result"])
                        changes["note"] = "Proxy saved; account browser status pending test"
                    rt.engine._last_http_renew.pop(aid, None)
                _PROXY_TEST_RECEIPTS.pop(aid, None)
            acc = rt.store.update_account(aid, **changes)
            return rt.store.public_account(acc)

    @router.post("/admin/accounts/{aid}/proxy/test")
    def test_account_proxy(aid: str, req: rt.ProxyTestRequest | None = None, _=Depends(rt.auth)):
        import ipaddress
        import requests

        with rt._account_operation(aid) as acc:
            proxy = req.proxy.configuration(acc.get("proxy")) if req is not None else rt._account_proxy(acc)
            if not proxy:
                raise HTTPException(400, "Enter a proxy URL or save a proxy for this account first")
            identity = _proxy_test_identity(proxy, acc.get("cookies"))
            result = {
                "ok": False,
                "proxy_configured": True,
                "proxy_reachable": False,
                "exit_ip": None,
                "session_ok": None,
                "workspace_status": None,
            }
            try:
                with rt.request_proxy_context(proxy) as proxy_options, requests.Session() as session:
                    session.trust_env = False
                    response = session.get(
                        "https://api.ipify.org?format=json",
                        timeout=(5, 10),
                        allow_redirects=False,
                        **proxy_options,
                    )
                if response.status_code != 200:
                    raise MuseProxyError("Proxy egress check failed; check the proxy connection or credentials")
                result["exit_ip"] = str(ipaddress.ip_address(response.json()["ip"]))
                result["proxy_reachable"] = True
                checked = rt.engine.renew_session_http(
                    acc.get("cookies") or {}, acc.get("cookies_exp"), wake_vm=False, proxy=proxy
                )
                result.update(
                    ok=True,
                    session_ok=True,
                    workspace_status=checked.get("status"),
                    message="Proxy egress and Muse session check passed; verify generation with an account test or real task",
                )
            except MuseAuthError:
                result.update(session_ok=False, message="Proxy is reachable, but Muse session authentication failed; please re-import cookies")
            except MuseProxyError as exc:
                result["message"] = str(exc)
            except MuseSessionUnavailable as exc:
                rt._persist_session_cookies(aid, exc.cookies, exc.cookies_exp)
                result.update(session_ok=False, message=str(exc))
            except MuseGenerationError as exc:
                result.update(session_ok=False, message=str(exc))
            except (requests.RequestException, ValueError, KeyError, TypeError):
                result["message"] = "Proxy egress check failed; check the proxy address, credentials, and network"
            recorded = {**result, "checked_at": int(time.time())}
            tested_saved = False
            with rt.ACCOUNT_POOL.cond:
                current = rt.store.get_account(aid)
                if current and identity == _proxy_test_identity(proxy, current.get("cookies")):
                    _PROXY_TEST_RECEIPTS[aid] = {
                        "identity": identity,
                        "at": time.monotonic(),
                        "result": dict(recorded),
                    }
                    tested_saved = proxy == rt._account_proxy(current)
                    if tested_saved:
                        rt.store.update_account(aid, proxy_status=dict(recorded))
            result["tested_saved_proxy"] = tested_saved
            return result

    @router.delete("/admin/accounts/{aid}")
    def del_account(aid: str, _=Depends(rt.auth)):
        ok = rt.store.delete_account(aid)
        if not ok:
            raise HTTPException(404, "Account not found")
        rt.AUTH_STORE.delete_auth(aid)
        with rt.ACCOUNT_POOL.cond:
            _PROXY_TEST_RECEIPTS.pop(aid, None)
        return {"deleted": True, "id": aid}

    @router.post("/admin/accounts/{aid}/test")
    async def test_account(aid: str, _=Depends(rt.auth)):
        """真实打开 muse.ai 验证该账号 cookie 是否仍可登录。"""
        acc = rt.store.get_account(aid)
        if not acc:
            raise HTTPException(404, "Account not found")
        if not acc.get("cookies"):
            raise HTTPException(400, "This account has no cookies")

        def _probe():
            with rt.GEN_LOCK, rt._account_operation(aid) as acc:
                try:
                    rt.engine.start()
                    rt.engine.refresh(acc["cookies"], acc.get("cookies_exp"), account_id=aid)
                    synced = rt._sync_cookies(aid)
                    quota = None
                    quota_error = None
                    try:
                        quota = rt.engine.quota(acc["cookies"], acc.get("cookies_exp"), account_id=aid)
                        if quota.get("found"):
                            quota["checked_at"] = int(time.time())
                            rt.store.update_account(aid, quota=quota)
                        else:
                            quota_error = "No valid data read from the quota panel; previous cache kept"
                            quota = None
                    except Exception as exc:  # noqa: BLE001
                        quota_error = f"{type(exc).__name__}; quota cache not updated"
                    rt.store.mark(aid, True, "Session valid" + ("; quota read failed" if quota_error else ""))
                    return {
                        "ok": True,
                        "message": "Session valid; generation should work",
                        "synced": synced,
                        "quota": quota,
                        "quota_error": quota_error,
                    }
                except MuseAuthError as exc:
                    rt.store.mark(aid, False, str(exc)[:200])
                    return {"ok": False, "message": str(exc)[:200]}
                except Exception as exc:  # noqa: BLE001
                    rt.store.touch_keepalive(aid, None, f"Test inconclusive (account status kept): {str(exc)[:200]}")
                    return {"ok": False, "message": str(exc)[:200]}

        res = await asyncio.to_thread(_probe)
        if not res["ok"]:
            return JSONResponse(res, status_code=200)
        return res

    @router.post("/admin/accounts/{aid}/relogin")
    async def relogin_account(aid: str, _=Depends(rt.auth)):
        return await test_account(aid, _)

    @router.post("/admin/accounts/{aid}/cookies")
    def update_cookies(aid: str, req: rt.UpdateCookiesRequest, _=Depends(rt.auth)):
        """更新某个账号的 cookie（用于会话过期后补新 cookie）。"""
        cookies = dict(req.cookies or {})
        if req.cookie_header:
            cookies.update(rt.parse_cookie_text(req.cookie_header))
        if not cookies:
            raise HTTPException(400, "No cookies could be parsed")
        exp = {k: int(v) for k, v in (req.expires or {}).items() if rt._pos(v)}
        acc = rt.store.update_account(
            aid,
            cookies=cookies,
            ok=None,
            note="Cookies updated",
            expiry_anchor=int(time.time()),
            cookies_exp=exp or None,
        )
        if not acc:
            raise HTTPException(404, "Account not found")
        return {"ok": True, "id": aid, "cookie_count": len(cookies), "expires_at": acc.get("expires_at")}

    @router.post("/admin/relogin")
    def relogin(_=Depends(rt.auth)):
        acc = rt.store.pick_account(rotate=True)
        if not acc:
            raise HTTPException(400, "No available account")
        try:
            with rt.GEN_LOCK, rt._account_operation(acc["id"]) as selected:
                rt.engine.start()
                rt.engine.refresh(selected["cookies"], selected.get("cookies_exp"), account_id=selected["id"])
                return {"ok": True, "account": selected["id"]}
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=502)

    @router.post("/admin/accounts/{aid}/quota")
    async def query_quota(aid: str, _=Depends(rt.auth)):
        acc = rt.store.get_account(aid)
        if not acc:
            raise HTTPException(404, "Account not found")
        if not acc.get("cookies"):
            raise HTTPException(400, "This account has no cookies")

        def _probe():
            with rt.GEN_LOCK, rt._account_operation(aid) as acc:
                rt.engine.start()
                q = rt.engine.quota(acc["cookies"], acc.get("cookies_exp"), account_id=aid)
                if not q.get("found"):
                    raise MuseGenerationError("No valid data read from the quota panel; previous cache kept")
                q["checked_at"] = int(time.time())
                rt.store.update_account(aid, quota=q)
                return q

        try:
            return await asyncio.to_thread(_probe)
        except HTTPException:
            raise
        except MuseAuthError as exc:
            rt.store.mark(aid, False, str(exc)[:200])
            raise HTTPException(401, str(exc)) from exc
        except MuseGenerationError as exc:
            raise HTTPException(502, str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(502, f"Quota check failed: {exc}") from exc

    @router.post("/admin/quota")
    async def query_any_quota(_=Depends(rt.auth)):
        acc = rt.store.pick_account(rotate=True)
        if not acc:
            raise HTTPException(400, "No available account")
        return await query_quota(acc["id"], _)

    @router.get("/admin/apikey")
    def get_apikey(_=Depends(rt.auth)):
        base = rt._public_base()
        base_url = f"{base}/v1" if base else ""
        return {
            "api_key": rt.CFG.api_key,
            "base_url": base_url,
            "models_url": f"{base}/v1/models" if base else "",
            "media_url": f"{base}/v1/media/{{name}}" if base else "/v1/media/{name}",
        }

    @router.post("/admin/apikey/rotate")
    def rotate_apikey(_=Depends(rt.auth)):
        """生成新的 API Key，写入 .env 并立即生效（不用重启）。"""
        import secrets

        new_key = "m2a_" + secrets.token_hex(24)
        rt.CFG.api_key = new_key
        rt._persist_env("MUSE2API_KEY", new_key)
        return {
            "ok": True,
            "api_key": new_key,
            "message": "New API Key generated and active immediately; the old key is invalidated, please update downstream clients",
        }

    @router.get("/admin/cookie-helper")
    def cookie_helper(download: int = 0):
        p = os.path.join(rt.BASE_DIR, "tools", "get_muse_cookie.py")
        if not os.path.isfile(p):
            raise HTTPException(404, "Cookie helper script is missing")
        headers = {}
        if download:
            headers["Content-Disposition"] = 'attachment; filename="get_muse_cookie.py"'
        return FileResponse(p, media_type="text/x-python", headers=headers)

    _EXT_ZIP_CACHE: dict[str, Any] = {"mtime": -1.0, "data": None}
    _EXT_ZIP_LOCK = threading.Lock()

    @router.get("/admin/extension")
    def extension_zip():
        src = os.path.join(rt.BASE_DIR, "extension")
        if not os.path.isdir(src):
            raise HTTPException(404, "Extension directory is missing")
        max_mtime = 0.0
        file_list: list[tuple[str, str]] = []
        for root, dirs, names in os.walk(src):
            dirs.sort()
            for name in sorted(names):
                p = os.path.join(root, name)
                try:
                    max_mtime = max(max_mtime, os.path.getmtime(p))
                except OSError:
                    pass
                file_list.append((p, os.path.relpath(p, src).replace(os.sep, "/")))
        with _EXT_ZIP_LOCK:
            if _EXT_ZIP_CACHE["data"] is not None and _EXT_ZIP_CACHE["mtime"] == max_mtime:
                content = _EXT_ZIP_CACHE["data"]
            else:
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                    for p, rel_path in file_list:
                        z.write(p, f"muse2api-extension/{rel_path}")
                content = buf.getvalue()
                _EXT_ZIP_CACHE["mtime"] = max_mtime
                _EXT_ZIP_CACHE["data"] = content
        return Response(
            content=content,
            media_type="application/zip",
            headers={
                "Content-Disposition": 'attachment; filename="muse2api-extension.zip"',
                "Cache-Control": "no-store",
            },
        )

    @router.get("/admin/extension/files")
    def extension_files():
        src = os.path.join(rt.BASE_DIR, "extension")
        if not os.path.isdir(src):
            raise HTTPException(404, "Extension directory is missing")
        files = []
        for root, dirs, names in os.walk(src):
            dirs.sort()
            for name in sorted(names):
                p = os.path.join(root, name)
                files.append(os.path.relpath(p, src).replace(os.sep, "/"))
        return {"files": sorted(files)}

    @router.get("/admin/tasks")
    def admin_tasks(limit: int = 50, _=Depends(rt.auth)):
        tasks = []
        for item in rt.store.list_tasks(limit):
            t_copy = dict(item)
            if t_copy.get("error"):
                t_copy["error"] = _normalize_admin_note(t_copy["error"])
            tasks.append(t_copy)
        return {"tasks": tasks}

    @router.delete("/admin/tasks/{tid}")
    def del_task(tid: str, _=Depends(rt.auth)):
        if not rt.store.delete_task(tid):
            raise HTTPException(404, "Task not found")
        return {"deleted": True}

    @router.post("/admin/tasks/clear")
    def clear_tasks(req: rt.ClearTasksRequest = Body(default_factory=rt.ClearTasksRequest), _=Depends(rt.auth)):
        return {"removed": rt.store.clear_tasks(req.keep)}

    @router.get("/admin/media")
    def admin_media(_=Depends(rt.auth)):
        d = rt.CFG.media_dir
        items = []
        if os.path.isdir(d):
            for name in os.listdir(d):
                p = os.path.join(d, name)
                if os.path.islink(p) or not os.path.isfile(p):
                    continue
                ext = os.path.splitext(name)[1].lower()
                stat = os.stat(p)
                is_video = ext in VIDEO_FORMATS
                item = {
                    "name": name,
                    "url": rt.media_url(name),
                    "bytes": stat.st_size,
                    "mtime": int(stat.st_mtime),
                    "kind": "video" if is_video else "image",
                }
                if is_video:
                    from urllib.parse import quote
                    item["thumbnail_url"] = f"/v1/media/{quote(name, safe='')}/thumbnail?v={source_version(stat)}"
                items.append(item)
        items.sort(key=lambda x: x["mtime"], reverse=True)
        return {"media": items, "count": len(items)}

    @router.post("/admin/media/delete")
    def delete_media(req: rt.DeleteMediaRequest = Body(default_factory=rt.DeleteMediaRequest), _=Depends(rt.auth)):
        names = [req.names] if isinstance(req.names, str) else list(req.names)
        d = rt.CFG.media_dir
        removed = 0
        errors = []
        for name in names:
            if not isinstance(name, str) or "/" in name or "\\" in name or ".." in name:
                errors.append(f"Invalid filename: {name}")
                continue
            p = os.path.join(d, name)
            if os.path.islink(p):
                errors.append(f"Invalid filename: {name}")
                continue
            if os.path.isfile(p):
                try:
                    os.remove(p)
                    rt._clear_media_thumbnail(name)
                    removed += 1
                except OSError as e:
                    errors.append(f"{name}: {str(e)}")
        return {"removed": removed, "errors": errors}

    @router.delete("/admin/media/{name}")
    def delete_single_media(name: str, _=Depends(rt.auth)):
        if "/" in name or "\\" in name or ".." in name:
            raise HTTPException(400, "Invalid filename")
        p = os.path.join(rt.CFG.media_dir, name)
        if os.path.islink(p) or not os.path.isfile(p):
            raise HTTPException(404, "File not found")
        try:
            os.remove(p)
            rt._clear_media_thumbnail(name)
            return {"status": "ok", "deleted": name}
        except OSError as e:
            raise HTTPException(500, f"Delete failed: {e}")

    def _admin_html() -> str:
        p = os.path.join(rt.BASE_DIR, "admin.html")
        try:
            with open(p, encoding="utf-8") as f:
                return f.read()
        except OSError:
            return (
                "<!doctype html><meta charset=utf-8><body style='background:#0b0f19;"
                "color:#e6e8ee;font-family:system-ui;padding:40px'>"
                "<h2>museapi</h2><p>Admin UI file admin.html is missing.</p>"
                "<p>Available endpoints: <code>/v1/images/generations</code>, "
                "<code>/v1/videos</code></p></body>"
            )

    @router.get("/", response_class=HTMLResponse)
    def index():
        return HTMLResponse(
            _admin_html(),
            headers={"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache"},
        )

    @router.get("/admin", response_class=HTMLResponse)
    def admin_page():
        return HTMLResponse(
            _admin_html(),
            headers={"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache"},
        )

    @router.post("/admin/accounts/keepalive")
    async def trigger_keepalive_all(force: bool = True, _=Depends(rt.auth)):
        if rt.KEEPALIVE_STATE["running"]:
            return {"status": "busy", "message": "A keep-alive job is already running; please wait"}
        return await rt.run_keepalive_all(force=force)

    @router.post("/admin/accounts/{aid}/keepalive")
    async def trigger_keepalive_single(aid: str, _=Depends(rt.auth)):
        return await asyncio.to_thread(rt._probe_account_sync, aid, False)

    @router.get("/admin/keepalive/status")
    def get_keepalive_status(_=Depends(rt.auth)):
        return rt.KEEPALIVE_STATE

    _UPDATE_CACHE: dict[str, Any] = {"ts": 0.0, "key": "", "data": None}
    _UPDATE_CACHE_LOCK = threading.Lock()
    _UPDATE_CACHE_TTL = 1800
    _BANNED_OWNER = "czg86389" + "-hub"
    _REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")

    def _parse_semver(ver: str) -> tuple[tuple[int, ...], bool]:
        cleaned = (ver or "").strip().lstrip("vV")
        no_build = cleaned.split("+", 1)[0]
        is_pre = "-" in no_build
        core = no_build.split("-", 1)[0]
        parts = []
        for seg in core.split("."):
            m = re.match(r"^(\d+)", seg.strip())
            if not m:
                break
            parts.append(int(m.group(1)))
        return (tuple(parts) or (0,)), is_pre

    def _is_newer_version(remote_ver: str, local_ver: str) -> bool:
        if not remote_ver:
            return False
        rp, r_pre = _parse_semver(remote_ver)
        lp, l_pre = _parse_semver(local_ver)
        if r_pre and not l_pre:
            return False
        n = max(len(rp), len(lp))
        rp = rp + (0,) * (n - len(rp))
        lp = lp + (0,) * (n - len(lp))
        if rp != lp:
            return rp > lp
        return l_pre and not r_pre

    def _normalize_github_repo(raw: str) -> str:
        s = (raw or "").strip()
        if not s or s.lower() == "local":
            return ""
        if s.startswith("git@github.com:"):
            s = s[len("git@github.com:"):]
        else:
            m = re.match(r"^https?://(?:www\.)?github\.com/(.+)$", s, re.I)
            if m:
                s = m.group(1)
        s = s.strip().strip("/")
        if s.endswith(".git"):
            s = s[:-4]
        if not _REPO_SLUG_RE.match(s):
            return ""
        owner = s.split("/", 1)[0].lower()
        if owner == _BANNED_OWNER:
            return ""
        return s

    def _resolve_update_repo(local: dict) -> tuple[str, str]:
        if os.environ.get("MUSE2API_UPDATE_CHECK", "1").strip() == "0":
            return "", "main"
        branch = (os.environ.get("MUSE2API_UPDATE_BRANCH") or str(local.get("branch") or "main")).strip() or "main"
        env_repo = os.environ.get("MUSE2API_UPDATE_REPO")
        if env_repo is not None:
            return _normalize_github_repo(env_repo), branch
        cfg_repo = str(local.get("repo") or "").strip()
        if cfg_repo.lower() == "local":
            return "", branch
        norm = _normalize_github_repo(cfg_repo)
        if norm:
            return norm, branch
        try:
            res = subprocess.run(
                ["git", "remote", "get-url", "origin"],
                cwd=rt.BASE_DIR,
                capture_output=True,
                text=True,
                timeout=2,
            )
            if res.returncode == 0:
                return _normalize_github_repo(res.stdout.strip()), branch
        except Exception:
            pass
        return "", branch

    def _read_local_version() -> dict:
        p = os.path.join(rt.BASE_DIR, "version.json")
        try:
            with open(p, encoding="utf-8") as f:
                obj = json.load(f)
                if isinstance(obj, dict):
                    return obj
        except Exception:
            pass
        return {"version": "1.7.0", "highlights_vi": [], "highlights_en": []}

    def _fetch_remote_version_json(repo: str, branch: str, timeout: float = 5.0) -> dict:
        url = f"https://raw.githubusercontent.com/{repo}/{branch}/version.json"
        resp = requests.get(
            url,
            headers={"User-Agent": "museapi-version-check", "Accept": "application/json"},
            timeout=timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict) or not str(data.get("version") or "").strip():
            raise ValueError("Invalid remote version.json payload")
        return data

    def _local_update_status(force: bool = False) -> dict:
        local = _read_local_version()
        local_version = str(local.get("version") or "1.7.0")
        local_hi_vi = list(local.get("highlights_vi") or local.get("highlights") or [])
        local_hi_en = list(local.get("highlights_en") or [])
        repo, branch = _resolve_update_repo(local)

        if not repo:
            return {
                "local_only": True,
                "repo": "",
                "repo_url": "",
                "release_url": "",
                "repo_ref": "local",
                "branch": branch,
                "has_git": False,
                "local_version": local_version,
                "local_sha": "",
                "remote_version": "",
                "remote_sha": "",
                "remote_commit": "",
                "remote_msg": "",
                "remote_time": "",
                "has_update": False,
                "up_to_date": True,
                "local_dirty": False,
                "check_error": "",
                "managed_deployment": False,
                "highlights": local_hi_vi,
                "highlights_vi": local_hi_vi,
                "highlights_en": local_hi_en,
                "remote_highlights_vi": [],
                "remote_highlights_en": [],
                "recent_commits": [],
                "checked_at": int(time.time()),
            }

        cache_key = f"{repo}@{branch}#{local_version}"
        now_mono = time.monotonic()
        if not force:
            with _UPDATE_CACHE_LOCK:
                if (
                    _UPDATE_CACHE["data"] is not None
                    and _UPDATE_CACHE["key"] == cache_key
                    and (now_mono - _UPDATE_CACHE["ts"]) < _UPDATE_CACHE_TTL
                ):
                    return dict(_UPDATE_CACHE["data"])

        remote_version = ""
        remote_hi_vi: list[str] = []
        remote_hi_en: list[str] = []
        remote_time = ""
        check_error = ""
        has_update = False

        try:
            remote = _fetch_remote_version_json(repo, branch)
            remote_version = str(remote.get("version") or "").strip()
            remote_hi_vi = list(remote.get("highlights_vi") or remote.get("highlights") or [])
            remote_hi_en = list(remote.get("highlights_en") or [])
            remote_time = str(remote.get("updated_at") or "")
            has_update = _is_newer_version(remote_version, local_version)
        except Exception as exc:
            check_error = str(exc)[:200]

        result = {
            "local_only": False,
            "repo": repo,
            "repo_url": f"https://github.com/{repo}",
            "release_url": f"https://github.com/{repo}/releases/latest",
            "repo_ref": branch,
            "branch": branch,
            "has_git": os.path.isdir(os.path.join(rt.BASE_DIR, ".git")),
            "local_version": local_version,
            "local_sha": "",
            "remote_version": remote_version,
            "remote_sha": "",
            "remote_commit": "",
            "remote_msg": "",
            "remote_time": remote_time,
            "has_update": has_update,
            "up_to_date": (not has_update) if not check_error else None,
            "local_dirty": False,
            "check_error": check_error,
            "managed_deployment": False,
            "highlights": remote_hi_vi or local_hi_vi,
            "highlights_vi": local_hi_vi,
            "highlights_en": local_hi_en,
            "remote_highlights_vi": remote_hi_vi,
            "remote_highlights_en": remote_hi_en,
            "recent_commits": [],
            "checked_at": int(time.time()),
        }
        if not check_error:
            with _UPDATE_CACHE_LOCK:
                _UPDATE_CACHE["ts"] = now_mono
                _UPDATE_CACHE["key"] = cache_key
                _UPDATE_CACHE["data"] = dict(result)
        return result

    @router.get("/admin/update/check")
    @router.get("/admin/repo/status")
    async def admin_check_update(force: bool = False, _=Depends(rt.auth)):
        return await asyncio.to_thread(_local_update_status, force)

    @router.post("/admin/update/upgrade")
    @router.post("/admin/repo/pull")
    async def admin_upgrade_now(payload: dict = Body(default={}), _=Depends(rt.auth)):
        raise HTTPException(410, "Running in pure local mode; online GitHub updates and pushes are disabled")

    @router.post("/admin/repo/push")
    async def admin_repo_push(payload: dict = Body(default={}), _=Depends(rt.auth)):
        raise HTTPException(410, "Running in pure local mode; online GitHub updates and pushes are disabled")

    exports = {
        "_LEGACY_NOTE_REPLACEMENTS": _LEGACY_NOTE_REPLACEMENTS,
        "_PROXY_TEST_RECEIPTS": _PROXY_TEST_RECEIPTS,
        "_PROXY_TEST_RECEIPT_TTL": _PROXY_TEST_RECEIPT_TTL,
        "_normalize_admin_note": _normalize_admin_note,
        "_proxy_test_identity": _proxy_test_identity,
        "get_generation_queue": get_generation_queue,
        "save_generation_queue": save_generation_queue,
        "admin_status": admin_status,
        "list_accounts": list_accounts,
        "get_account_auth": get_account_auth,
        "put_account_auth": put_account_auth,
        "delete_account_auth": delete_account_auth,
        "test_imap_direct": test_imap_direct,
        "test_account_imap": test_account_imap,
        "trigger_account_auto_login": trigger_account_auto_login,
        "add_gmail_account": add_gmail_account,
        "add_account": add_account,
        "patch_account": patch_account,
        "test_account_proxy": test_account_proxy,
        "del_account": del_account,
        "test_account": test_account,
        "relogin_account": relogin_account,
        "update_cookies": update_cookies,
        "relogin": relogin,
        "query_quota": query_quota,
        "query_any_quota": query_any_quota,
        "get_apikey": get_apikey,
        "rotate_apikey": rotate_apikey,
        "cookie_helper": cookie_helper,
        "extension_zip": extension_zip,
        "extension_files": extension_files,
        "admin_tasks": admin_tasks,
        "del_task": del_task,
        "clear_tasks": clear_tasks,
        "admin_media": admin_media,
        "delete_media": delete_media,
        "delete_single_media": delete_single_media,
        "_admin_html": _admin_html,
        "index": index,
        "admin_page": admin_page,
        "trigger_keepalive_all": trigger_keepalive_all,
        "trigger_keepalive_single": trigger_keepalive_single,
        "get_keepalive_status": get_keepalive_status,
        "_read_local_version": _read_local_version,
        "_local_update_status": _local_update_status,
        "admin_check_update": admin_check_update,
        "admin_upgrade_now": admin_upgrade_now,
        "admin_repo_push": admin_repo_push,
    }
    return router, exports
