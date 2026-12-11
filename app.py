"""muse2api — 把 Muse(muse.ai) 网页免费账号的对话/生图/生视频额度反代成 API。

OpenAI 兼容:
  POST /v1/chat/completions          （文本 / 代码对话，支持 stream，可接 Codex）
  POST /v1/images/generations
  POST /v1/videos  +  GET /v1/videos/{task_id}
  GET  /v1/models
  GET  /v1/media/{name}

管理（前端账号池管理页面在 GET /）:
  GET    /admin/status
  GET    /admin/accounts
  POST   /admin/accounts            （单条 / 批量文本 / 批量数组）
  PATCH  /admin/accounts/{id}       （改标签、启用/禁用）
  DELETE /admin/accounts/{id}
  POST   /admin/accounts/{id}/test  （真实打开 muse.ai 验证会话是否有效）
  POST   /admin/accounts/{id}/relogin
  GET    /admin/tasks               （任务记录）
  DELETE /admin/tasks/{id}  |  POST /admin/tasks/clear
  GET    /admin/media  |  POST /admin/media/delete  |  DELETE /admin/media/{name}
  GET    /admin/extension           （浏览器扩展 zip，用来取 cookie）
  GET    /admin/cookie-helper       （命令行取 cookie 脚本，进阶）
"""
from __future__ import annotations

from typing import Any

import asyncio
import copy
from contextlib import asynccontextmanager, contextmanager
import collections
import hmac
import json
import logging
import os
import re
import queue
import tempfile
import threading
import time

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import model_validator, BaseModel, Field, SecretStr, field_validator

from config import CFG
from engine import (MAX_REFERENCE_IMAGE_BYTES,
                    MAX_REFERENCE_IMAGES, MAX_REFERENCE_TOTAL_BYTES,
                    REFERENCE_MIME_EXT, MuseAuthError, MuseEngine, MuseGenerationError,
                    MuseModelRefusalError, RefImageSafetyError, reference_kind)
from engine import MuseProxyError, MuseServiceBusyError, MuseSessionUnavailable
from store import Store
from generation_timing import QueuePolicy
from proxy import normalize_server, request_proxy_context, split_proxy_url
from routes.admin import create_router as create_admin_router
from routes.anthropic import create_router as create_anthropic_router
from routes.media import create_router as create_media_router
from routes.openai_compat import create_router as create_openai_router
from services.chat_gateway import estimate_tokens
from thread_state import ThreadStateStore, compact_messages, hash_message, hash_text, hash_tools
from tool_bridge import (
    CanonicalMessage,
    build_bridged_prompt,
    build_delta_prompt,
    build_repair_prompt,
    looks_like_bridge_refusal,
    new_request_id,
)
from auto_login import (
    AccountAuthStore,
    MuseAutoLoginError,
    MuseCaptchaRequiredError,
    auto_login_muse,
    test_imap_connection,
)

import sys
log = logging.getLogger("muse2api")

# Muse media-backend outages ("视频服务过载（503）") are retried; see _run_generation_locked.
BUSY_RETRIES = max(0, int(os.environ.get("MUSE2API_BUSY_RETRIES", "3")))
BUSY_RETRY_DELAY = max(0.0, float(os.environ.get("MUSE2API_BUSY_RETRY_DELAY", "20")))
BUSY_RETRY_MIN_REMAINING = max(0.0, float(os.environ.get("MUSE2API_BUSY_RETRY_MIN_REMAINING", "180")))
# While muse.ai is overloaded a failed video turn costs 6-7 minutes before it says so.
# For a while after any overload reply, video tasks run on two accounts at once and the
# first finished video wins; the other attempt is cancelled.
VIDEO_HEDGE = os.environ.get("MUSE2API_VIDEO_HEDGE", "1") != "0"
VIDEO_HEDGE_WINDOW = max(0.0, float(os.environ.get("MUSE2API_VIDEO_HEDGE_WINDOW", "1200")))
VIDEO_HEDGE_LEASE_TIMEOUT = max(0.1, float(os.environ.get("MUSE2API_VIDEO_HEDGE_LEASE_TIMEOUT", "5")))
_OVERLOAD_LOCK = threading.Lock()
_last_overload = 0.0


def _note_overload():
    global _last_overload
    with _OVERLOAD_LOCK:
        _last_overload = time.monotonic()


def _overload_recent() -> bool:
    with _OVERLOAD_LOCK:
        return _last_overload > 0 and time.monotonic() - _last_overload <= VIDEO_HEDGE_WINDOW


def _seed_overload_from_tasks(tasks, now: float | None = None):
    """After a restart, remember an outage that recent tasks already ran into."""
    global _last_overload
    now = time.time() if now is None else now
    newest = 0.0
    for task in tasks:
        text = f"{task.get('error') or ''} {task.get('last_error') or ''}"
        if "media service temporarily unavailable" not in text.lower() and "媒体服务暂时不可用" not in text:
            continue
        try:
            newest = max(newest, float(task.get("updated_at") or 0))
        except (TypeError, ValueError):
            continue
    age = now - newest
    if newest and 0 <= age <= VIDEO_HEDGE_WINDOW:
        with _OVERLOAD_LOCK:
            _last_overload = max(_last_overload, time.monotonic() - age)
        return True
    return False


class MuseCancelledError(MuseGenerationError):
    """The parallel attempt was stopped because the other one already delivered."""
log.setLevel(logging.INFO)
if not log.handlers:
    _h = logging.StreamHandler(sys.stdout)
    _h.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
    log.addHandler(_h)

@asynccontextmanager
async def _lifespan(_app: FastAPI):
    for task in list(store.tasks.values()):
        if task.get("kind") in ("image", "video") and task.get("status") in ("queued", "processing"):
            store.update_task(task["id"], status="failed", error="Task interrupted by server restart; please resubmit")
    if _seed_overload_from_tasks(store.list_tasks(200)):
        log.warning("【并行生成】最近的任务遇到过 muse.ai 过载，视频将先按并行模式生成")
    if not CFG.api_key:
        import secrets
        new_key = "m2a_" + secrets.token_hex(24)
        CFG.api_key = new_key
        _persist_env("MUSE2API_KEY", new_key)
        log.info("🔑 未检测到 MUSE2API_KEY，已自动生成初始密钥: %s...%s (已写入 .env)", new_key[:8], new_key[-4:])
    ka_task = asyncio.create_task(_keepalive_loop())
    try:
        yield
    finally:
        ka_task.cancel()
        engine.stop()


CFG.ensure_dirs()
app = FastAPI(title="museapi", version="1.7.3", lifespan=_lifespan)

# Cookie 助手脚本从 muse.ai 页面发起导入请求，需要放行该来源；
# 浏览器扩展从 chrome-extension:// 发起，也一并放行。
#
# 这里直接放行所有来源：本服务用 Bearer Key 鉴权、不依赖 Cookie，
# 放行来源不会带来越权风险；反之如果把来源限死，浏览器端的智能体
# （Open WebUI / LobeChat / 各种 Web 客户端）会被 CORS 拦住用不了。
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402

app.add_middleware(CORSMiddleware,
                   allow_origins=["*"],
                   allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
                   allow_headers=["*"],
                   expose_headers=["*"],
                   max_age=600)

store = Store(CFG)
AUTH_STORE = AccountAuthStore(CFG.data_dir)
_AUTO_LOGIN_LAST_TRY: dict[str, float] = {}
_AUTO_LOGIN_LOCK = threading.Lock()
_ENV_LOCK = threading.Lock()
AUTO_LOGIN_COOLDOWN = 600
engine = MuseEngine(CFG)
engine.proxy_resolver = lambda aid: (store.get_account(aid) or {}).get("proxy")


class ConcurrencyLock:
    """多账号并发调度锁。
    由 CFG.max_concurrency 限制最大并发槽位；
    同时提供与标准 Lock 兼容的 acquire / release / locked 接口，
    确保向下兼容历史单锁断言与管理端操作。"""
    def __init__(self, limit: int = 2):
        self.limit = max(1, limit)
        self._sem = threading.Semaphore(self.limit)
        self._count_lock = threading.Lock()
        self._active_count = 0

    def acquire(self, blocking: bool = True, timeout: float | None = -1) -> bool:
        if timeout is None:
            timeout = -1
        if timeout < 0:
            ok = self._sem.acquire(blocking=blocking)
        else:
            ok = self._sem.acquire(blocking=blocking, timeout=timeout)
        if ok:
            with self._count_lock:
                self._active_count += 1
        return ok

    def release(self):
        with self._count_lock:
            if self._active_count > 0:
                self._active_count -= 1
        self._sem.release()

    def locked(self) -> bool:
        with self._count_lock:
            return self._active_count > 0

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.release()


class AccountPoolManager:
    """账号并发冲突管理器：确保同一账号不会同时被两个并发任务操作，多账号则并行执行。"""
    def __init__(self, store_instance):
        self.store = store_instance
        self.busy_accounts: set[str] = set()
        self.cond = threading.Condition()

    def acquire(self, account_id: str | None = None, preferred_id: str | None = None,
                rotate: bool = True, force_rotate: bool = False,
                exclude_id: str | None = None,
                timeout: float | None = 60.0, record_use: bool = True) -> dict:
        deadline = None if timeout is None else time.monotonic() + timeout
        with self.cond:
            while True:
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    raise MuseGenerationError("Timed out waiting for an idle account; all accounts are currently busy")

                if account_id:
                    acc = self.store.get_account(account_id)
                    if not acc or not acc.get("enabled", True):
                        raise MuseAuthError(f"Specified account {account_id} not found or disabled")
                    if account_id not in self.busy_accounts:
                        self.busy_accounts.add(account_id)
                        return acc
                else:
                    pref = preferred_id if preferred_id not in self.busy_accounts else None
                    eff_exclude = exclude_id if (
                        exclude_id and any(
                            a.get("enabled", True) and a.get("cookies") and a["id"] != exclude_id
                            for a in self.store.accounts
                        )
                    ) else None
                    pick_kwargs = {
                        "preferred_id": pref,
                        "rotate": rotate,
                        "force_rotate": force_rotate,
                        "exclude_ids": self.busy_accounts,
                        "record_use": record_use,
                    }
                    if eff_exclude:
                        pick_kwargs["exclude_id"] = eff_exclude
                    acc = self.store.pick_account(**pick_kwargs)
                    if acc:
                        self.busy_accounts.add(acc["id"])
                        return acc

                live = [a for a in self.store.accounts if a.get("enabled", True) and a.get("cookies")]
                if not live:
                    raise MuseAuthError("No available account; please import cookies on the Admin page first")

                self.cond.wait(timeout=0.5 if remaining is None else min(remaining, 0.5))

    def release(self, account_id: str | None):
        if not account_id:
            return
        with self.cond:
            self.busy_accounts.discard(account_id)
            self.cond.notify_all()


GEN_LOCK = ConcurrencyLock(limit=CFG.max_concurrency)
ACCOUNT_POOL = AccountPoolManager(store)
IMAGE_TASK_LOCK = threading.Lock()
QUEUE_POLICY = QueuePolicy(os.path.join(CFG.data_dir, "generation-queue.json"))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _bind_account_proxy(account: dict):
    """Pin the selected account's route for the whole operation, including retries."""
    if hasattr(engine, "_ensure_local"):
        engine._ensure_local().proxy_snapshot = copy.deepcopy(account.get("proxy")) or None


def _clear_account_proxy():
    if hasattr(engine, "_ensure_local"):
        local = engine._ensure_local()
        if hasattr(local, "proxy_snapshot"):
            del local.proxy_snapshot


def _account_proxy(account: dict):
    if hasattr(engine, "_ensure_local"):
        local = engine._ensure_local()
        if hasattr(local, "proxy_snapshot"):
            return local.proxy_snapshot
    return account.get("proxy")


@contextmanager
def _account_operation(aid: str):
    """Maintenance and settings share the same account lease as generation."""
    with ACCOUNT_POOL.cond:
        account = store.get_account(aid)
        if not account:
            raise HTTPException(404, "Account not found")
        if aid in ACCOUNT_POOL.busy_accounts:
            raise HTTPException(409, "Account is busy running a task or check; please retry later")
        ACCOUNT_POOL.busy_accounts.add(aid)
        account = copy.deepcopy(account)
    try:
        _bind_account_proxy(account)
        yield account
    finally:
        try:
            engine.close_current_page()
        finally:
            _clear_account_proxy()
            ACCOUNT_POOL.release(aid)


# ------------------------- OpenAI 风格的错误响应 -------------------------
# 各类智能体基本都按 OpenAI 的 {"error": {"message": ...}} 取错误信息；
# FastAPI 默认返回的是 {"detail": ...}，客户端会读不到原因、只显示"未知错误"。
# 所以 /v1/* 统一转成 OpenAI 格式，管理接口保持原样（前端依赖 detail）。
def _err_type(status: int) -> str:
    if status == 404:
        return "not_found_error"
    if status == 429:
        return "rate_limit_error"
    if status >= 500:
        return "server_error"
    return "invalid_request_error"


@app.exception_handler(HTTPException)
async def _http_exc(request: Request, exc: HTTPException):
    if request.url.path.startswith("/v1/"):
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"message": str(exc.detail),
                               "type": _err_type(exc.status_code),
                               "param": None, "code": exc.status_code}},
            headers=getattr(exc, "headers", None))
    return JSONResponse(status_code=exc.status_code,
                        content={"detail": exc.detail},
                        headers=getattr(exc, "headers", None))


@app.exception_handler(RequestValidationError)
async def _validation_exc(request: Request, exc: RequestValidationError):
    # Never echo user-supplied proxy credentials in validation errors.
    errors = [{k: v for k, v in error.items() if k not in ("input", "ctx")}
              for error in exc.errors()]
    if request.url.path.startswith("/v1/"):
        return JSONResponse(status_code=422, content={"error": {
            "message": "Request validation failed: " + str(errors)[:400],
            "type": "invalid_request_error", "param": None, "code": 422}})
    return JSONResponse(status_code=422, content={"detail": errors})

MODELS = [
    {"id": "muse-spark", "object": "model", "owned_by": "muse",
     "description": "Muse Spark — Text / code chat (free web quota, streaming supported)"},
    {"id": "muse-browser", "object": "model", "owned_by": "muse",
     "description": "Muse Browser — Compatibility alias (maps to Muse Spark)"},
    {"id": "claude-sonnet-4-5", "object": "model", "owned_by": "muse",
     "description": "Claude Sonnet 4.5 alias (Muse Spark)"},
    {"id": "claude-haiku-4-5", "object": "model", "owned_by": "muse",
     "description": "Claude Haiku 4.5 alias (Muse Spark)"},
    {"id": "gpt-5-codex", "object": "model", "owned_by": "muse",
     "description": "GPT-5 Codex alias (Muse Spark)"},
    {"id": "muse-image", "object": "model", "owned_by": "muse",
     "description": "Muse Image — Text-to-image / image editing (free web quota)"},
    {"id": "muse-video", "object": "model", "owned_by": "muse",
     "description": "Muse Video — Text-to-video / image-to-video (free web quota)"},
]

# 下游（Codex / Cline / 各种客户端）习惯按 OpenAI、Anthropic 的名字传模型，
# 这里统一映射到 muse 的真实能力上。
#
# 说明：muse.ai 网页是自动路由的 agent，对外**没有可枚举的模型清单**，
# 能稳定调用的就是三条真实能力 —— Muse Spark（语言/代码）、
# Muse Image（生图）、Muse Video（生视频）。别名只是让下游不用改配置。
MODEL_ALIASES = {
    # ---- 文本 / 代码 → muse-spark ----
    "muse-text": "muse-spark", "muse-chat": "muse-spark", "muse-llm": "muse-spark",
    "koda": "muse-spark",
    "gpt-3.5-turbo": "muse-spark", "gpt-4": "muse-spark", "gpt-4-turbo": "muse-spark",
    "gpt-4o": "muse-spark", "gpt-4o-mini": "muse-spark", "gpt-4.1": "muse-spark",
    "gpt-4.1-mini": "muse-spark", "gpt-5": "muse-spark", "gpt-5-codex": "muse-spark",
    "o1": "muse-spark", "o1-mini": "muse-spark", "o3": "muse-spark",
    "o3-mini": "muse-spark", "o4-mini": "muse-spark",
    "codex": "muse-spark", "codex-mini-latest": "muse-spark",
    "claude-3-5-sonnet": "muse-spark", "claude-3-5-sonnet-latest": "muse-spark",
    "claude-3-7-sonnet": "muse-spark", "claude-sonnet-4": "muse-spark",
    "claude-opus-4": "muse-spark", "claude-3-opus": "muse-spark",
    "claude-3-haiku": "muse-spark",
    "deepseek-chat": "muse-spark", "deepseek-coder": "muse-spark",
    "deepseek-reasoner": "muse-spark", "qwen-coder": "muse-spark",
    "gemini-2.5-pro": "muse-spark", "gemini-2.5-flash": "muse-spark",
    # ---- 生图 → muse-image ----
    "muse-img": "muse-image", "dall-e": "muse-image", "dall-e-3": "muse-image",
    "gpt-image-1": "muse-image", "flux": "muse-image", "midjourney": "muse-image",
    # ---- 生视频 → muse-video ----
    "muse-vid": "muse-video", "muse-videos": "muse-video",
    "sora": "muse-video", "sora-2": "muse-video", "veo": "muse-video",
    "veo-3": "muse-video", "kling": "muse-video", "runway": "muse-video",
}


def resolve_model(name: str | None, default: str = "muse-image") -> str:
    n = (name or "").strip().lower()
    return MODEL_ALIASES.get(n, n or default)


# ------------------------- 鉴权 -------------------------
def auth(authorization: str | None = Header(default=None),
         x_api_key: str | None = Header(default=None, alias="x-api-key")):
    if not CFG.api_key:
        return True
    token = ""
    if x_api_key and x_api_key.strip():
        token = x_api_key.strip()
    elif authorization and authorization.lower().startswith("bearer "):
        parts = authorization.split(None, 1)
        token = parts[1].strip() if len(parts) > 1 else ""
    if not token or not hmac.compare_digest(token, CFG.api_key):
        raise HTTPException(401, "API key is missing or invalid (provide x-api-key or Authorization: Bearer)")
    return True


# ------------------------- 请求模型 -------------------------

def _persist_session_cookies(acc_id: str, cookies: dict, cookies_exp: dict | None) -> None:
    """Merge cookies rotated by muse.ai into storage without confirming the session."""
    acc = store.get_account(acc_id)
    if not acc or not cookies:
        return
    merged = {**(acc.get("cookies") or {}), **{k: v for k, v in cookies.items() if v}}
    exps = {**(acc.get("cookies_exp") or {}),
            **{k: v for k, v in (cookies_exp or {}).items() if v}}
    if merged == (acc.get("cookies") or {}) and exps == (acc.get("cookies_exp") or {}):
        return
    # synced_at / last_keepalive mean "session confirmed"; rotation alone does not.
    store.update_account(acc_id, cookies=merged, cookies_exp=exps)


engine.cookie_sink = _persist_session_cookies


def _renew_and_persist(acc_id: str, wake_vm: bool = True, force: bool = False) -> dict | None:
    """调用 /api/session 续签账号 cookie 并写回 store，返回最新账号 dict。
    近期（10分钟内）已续签且状态正常的账号直接复用，避免每次请求阻塞 2~3 秒 HTTP 往返。"""
    acc = store.get_account(acc_id)
    if not acc or not acc.get("cookies"):
        return acc
    now = time.time()
    last_sync = max(
        int(acc.get("synced_at") or 0),
        int(acc.get("last_keepalive") or 0),
        int(engine._last_http_renew.get(acc_id, 0)),
    )
    if not force and acc.get("ok") is True and (now - last_sync) < 600:
        engine._last_http_renew[acc_id] = last_sync
        return acc
    try:
        res = engine.renew_session_http(acc["cookies"], acc.get("cookies_exp"), wake_vm=wake_vm,
                                        **({"proxy": _account_proxy(acc)} if _account_proxy(acc) else {}))
        engine._last_http_renew[acc_id] = now
        if res.get("cookies"):
            store.update_account(acc_id, cookies=res["cookies"],
                                 cookies_exp=res.get("cookies_exp"),
                                 ok=True if res.get("ok") else acc.get("ok"),
                                 synced_at=int(now))
            store.touch_keepalive(acc_id, True, f"Session OK (VM: {res.get('vm_state') or 'RUNNING'})")
    except MuseAuthError as exc:
        store.mark(acc_id, False, str(exc))
        raise
    except MuseProxyError:
        raise
    except MuseSessionUnavailable as exc:
        _persist_session_cookies(acc_id, exc.cookies, exc.cookies_exp)
        # The page load right after must not renew again with the pre-rotation cookie.
        engine._last_http_renew[acc_id] = now
        log.warning("HTTP 预续签账号 %s 未分配工作区%s: %s", acc_id,
                    "（已保存轮换后的 cookie）" if exc.rotated else "", exc)
    except Exception as exc:
        log.warning("HTTP 预续签账号 %s 异常: %s", acc_id, exc)
    return store.get_account(acc_id)


def safe_chat_stream(cookies: dict, prompt: str, expires: dict | None,
                     timeout: int, account_id: str | None,
                     *, reuse_thread_url: str | None = None,
                     reference_images: list[str] | None = None,
                     meta: dict | None = None,
                     fallback_prompt: str | None = None,
                     fallback_reference_images=None):
    """Acquire a generation slot before the account lease; release both after cleanup."""
    import queue
    q = queue.Queue(maxsize=100)
    stop_event = threading.Event()

    def _put_safe(item) -> bool:
        while not stop_event.is_set():
            try:
                q.put(item, timeout=0.2)
                return True
            except queue.Full:
                continue
        return False

    def worker():
        cur_id = account_id
        cur_cookies = cookies
        cur_exp = expires
        last_exc = None
        leased_id = None
        slot_acquired = False
        cur_reuse = reuse_thread_url
        cur_prompt = prompt
        cur_ref_images = reference_images
        resolved_fallback_imgs = None
        failed_reuse = False
        was_auth_err = False
        completed = False
        try:
            slot_acquired = GEN_LOCK.acquire(timeout=timeout)
            if not slot_acquired:
                q.put(("error", MuseGenerationError("Timed out waiting for a chat concurrency slot")))
                return
            for attempt in range(2):
                if stop_event.is_set():
                    return
                if attempt > 0:
                    cur_reuse = None
                    cur_prompt = fallback_prompt if fallback_prompt is not None else prompt
                    if leased_id:
                        ACCOUNT_POOL.release(leased_id)
                        leased_id = None
                    try:
                        alt = ACCOUNT_POOL.acquire(
                            rotate=True, force_rotate=True, exclude_id=cur_id, timeout=timeout
                        )
                    except Exception:
                        break
                    if not alt:
                        break
                    if alt["id"] == cur_id:
                        if failed_reuse and not was_auth_err:
                            leased_id = cur_id
                            cur_cookies = alt["cookies"]
                            cur_exp = alt.get("cookies_exp")
                            log.info(
                                "【对话重建会话】账号 %s (%s) 复用失败，改为新建完整会话重试 (full_prompt=True)...",
                                alt.get("label"),
                                cur_id,
                            )
                        else:
                            leased_id = alt["id"]
                            break
                    else:
                        cur_id = alt["id"]
                        leased_id = cur_id
                        cur_cookies = alt["cookies"]
                        cur_exp = alt.get("cookies_exp")
                        log.info(
                            "【对话自动切号】切换到备用账号 %s (%s) 重试 (full_prompt=%s)...",
                            alt.get("label"),
                            cur_id,
                            bool(fallback_prompt is not None),
                        )
                elif cur_id:
                    ACCOUNT_POOL.acquire(account_id=cur_id, timeout=timeout)
                    leased_id = cur_id

                if cur_reuse is None and fallback_prompt is not None:
                    cur_prompt = fallback_prompt
                if cur_reuse is None and fallback_reference_images is not None:
                    if resolved_fallback_imgs is None:
                        resolved_fallback_imgs = (
                            fallback_reference_images()
                            if callable(fallback_reference_images)
                            else fallback_reference_images
                        )
                    cur_ref_images = resolved_fallback_imgs

                yielded = False
                try:
                    if cur_id:
                        _bind_account_proxy(store.get_account(cur_id) or {})
                        refreshed = _renew_and_persist(cur_id, wake_vm=True, force=(attempt > 0))
                        if refreshed:
                            cur_cookies = refreshed["cookies"]
                            cur_exp = refreshed.get("cookies_exp")
                    if stop_event.is_set():
                        return
                    engine.start()
                    chat_kwargs = {"account_id": cur_id, "stop_event": stop_event}
                    if cur_reuse:
                        chat_kwargs["reuse_thread_url"] = cur_reuse
                    if cur_ref_images:
                        chat_kwargs["reference_images"] = cur_ref_images
                    for chunk in engine.chat_stream(
                        cur_cookies, cur_prompt, cur_exp, timeout, **chat_kwargs
                    ):
                        yielded = True
                        if not _put_safe(("data", chunk)):
                            return
                        if stop_event.is_set():
                            return
                    if meta is not None:
                        meta["account_id"] = cur_id
                        try:
                            t_url = engine.current_thread_url()
                            if t_url:
                                meta["thread_url"] = t_url
                        except Exception:
                            pass
                        meta["prompt_complete"] = bool(
                            cur_reuse is not None
                            or fallback_prompt is None
                            or cur_prompt == fallback_prompt
                        )
                    if cur_id:
                        store.mark(cur_id, True, "")
                        _sync_cookies(cur_id)
                    completed = True
                    return
                except MuseAuthError as exc:
                    last_exc = exc
                    log.warning("【对话尝试失败】acc=%s reuse=%s err=%s", cur_id, bool(cur_reuse), exc)
                    if cur_reuse and cur_id:
                        THREAD_STORE.invalidate(cur_id, cur_reuse)
                    failed_reuse = bool(cur_reuse)
                    was_auth_err = True
                    if cur_id:
                        store.mark(cur_id, False, str(exc))
                        if AUTH_STORE.can_auto_relogin(cur_id):
                            threading.Thread(
                                target=_run_auto_login_sync,
                                args=(cur_id,),
                                kwargs={"respect_cooldown": True},
                                daemon=True,
                            ).start()
                    engine.close_current_page()
                    if yielded:
                        break
                except Exception as exc:
                    last_exc = exc
                    log.warning("【对话尝试失败】acc=%s reuse=%s err=%s", cur_id, bool(cur_reuse), exc)
                    if cur_reuse and cur_id:
                        THREAD_STORE.invalidate(cur_id, cur_reuse)
                    failed_reuse = bool(cur_reuse)
                    was_auth_err = False
                    try:
                        engine.reset_thread()
                    except Exception:
                        pass
                    if yielded:
                        break
            if last_exc is not None:
                _put_safe(("error", last_exc))
        except Exception as exc:
            _put_safe(("error", exc))
        finally:
            try:
                if stop_event.is_set() and cur_id and cur_reuse and not completed:
                    THREAD_STORE.invalidate(cur_id, cur_reuse)
                if leased_id:
                    ACCOUNT_POOL.release(leased_id)
                engine.close_current_page()
            except Exception as exc:
                log.warning("对话清理失败: %s", type(exc).__name__)
            finally:
                try:
                    _clear_account_proxy()
                finally:
                    if slot_acquired:
                        GEN_LOCK.release()
                    _put_safe(("done", None))

    threading.Thread(target=worker, daemon=True).start()

    try:
        while True:
            kind, val = q.get()
            if kind == "data":
                yield val
            elif kind == "error":
                raise val
            else:
                break
    finally:
        stop_event.set()


THREAD_STORE = ThreadStateStore(max_turns=CFG.max_thread_turns, storage_path=CFG.threads_file)


def _call_chat_stream(cookies: dict, prompt: str, expires: dict | None,
                      timeout: int, account_id: str | None,
                      *, reuse_thread_url: str | None = None,
                      reference_images: list[str] | None = None,
                      meta: dict | None = None,
                      fallback_prompt: str | None = None,
                      fallback_reference_images=None):
    """Invoke safe_chat_stream safely even when tests patch it with a 5-arg stub."""
    if (
        reuse_thread_url is None
        and reference_images is None
        and meta is None
        and fallback_prompt is None
        and fallback_reference_images is None
    ):
        return safe_chat_stream(cookies, prompt, expires, timeout, account_id=account_id)
    kwargs: dict = {
        "account_id": account_id,
        "reuse_thread_url": reuse_thread_url,
        "reference_images": reference_images,
        "meta": meta,
        "fallback_prompt": fallback_prompt,
    }
    if fallback_reference_images is not None:
        kwargs["fallback_reference_images"] = fallback_reference_images
    try:
        return safe_chat_stream(cookies, prompt, expires, timeout, **kwargs)
    except TypeError:
        return safe_chat_stream(cookies, prompt, expires, timeout, account_id=account_id)


def _select_account_and_prompt(parsed, *, request_id: str | None = None):
    """Apply delta-turn ThreadStateStore lookup on raw history, falling back to compacted full prompt."""
    compacted = compact_messages(parsed.messages, max_chars=CFG.max_prompt_chars)
    sys_h = hash_text(parsed.system_text)
    tools_h = hash_tools(parsed.tools)
    raw_msg_hashes = [hash_message(m) for m in parsed.messages]
    full_prompt = build_bridged_prompt(
        parsed.system_text, compacted, parsed.tools, parsed.tool_choice, request_id=request_id
    )

    matched = THREAD_STORE.match(
        sys_h, tools_h, raw_msg_hashes, previous_response_id=parsed.previous_response_id
    )
    if matched:
        entry, delta_idx = matched
        acc = store.get_account(entry.account_id)
        if acc and acc.get("enabled", True) and acc.get("cookies"):
            delta_msgs = compact_messages(parsed.messages[delta_idx:], max_chars=CFG.max_prompt_chars)
            prompt = build_delta_prompt(delta_msgs, parsed.tools, parsed.tool_choice, request_id=request_id)
            return acc, prompt, entry.thread_url, full_prompt, sys_h, tools_h, raw_msg_hashes

    with ACCOUNT_POOL.cond:
        busy_snapshot = set(ACCOUNT_POOL.busy_accounts)
    acc = store.pick_account(rotate=True, exclude_ids=busy_snapshot)
    if acc is None:
        acc = store.pick_account(rotate=True)
    return acc, full_prompt, None, full_prompt, sys_h, tools_h, raw_msg_hashes


def _make_repair_runner(
    acc: dict,
    timeout: int,
    meta: dict,
    fallback_prompt: str | None = None,
    *,
    request_id: str | None = None,
):
    def _runner(err_reason: str, allowed_names: list[str]) -> str:
        repair_prompt = build_repair_prompt(err_reason, allowed_names, request_id=request_id)
        reuse_url = meta.get("thread_url")
        target_id = meta.get("account_id") or acc["id"]
        target_acc = store.get_account(target_id) or acc
        repair_fallback = f"{fallback_prompt}\n\n{repair_prompt}" if fallback_prompt else None
        return "".join(
            _call_chat_stream(
                target_acc["cookies"], repair_prompt, target_acc.get("cookies_exp"), timeout,
                account_id=target_id,
                reuse_thread_url=reuse_url, meta=meta,
                fallback_prompt=repair_fallback,
            )
        )
    return _runner


def _make_fresh_retry_runner(
    parsed,
    acc: dict,
    timeout: int,
    meta: dict,
    ref_images: list[str] | None = None,
):
    def _fresh_runner() -> tuple[str, str]:
        cur_id = meta.get("account_id") or acc["id"]
        old_url = meta.pop("thread_url", None)
        if old_url:
            THREAD_STORE.invalidate(cur_id, old_url)
        fresh_rid = new_request_id()
        compacted = compact_messages(parsed.messages, max_chars=CFG.max_prompt_chars)
        fresh_prompt = build_bridged_prompt(
            parsed.system_text, compacted, parsed.tools, parsed.tool_choice, request_id=fresh_rid
        )
        with ACCOUNT_POOL.cond:
            busy_snapshot = set(ACCOUNT_POOL.busy_accounts)
        target_acc = (
            store.pick_account(rotate=True, exclude_ids=busy_snapshot | {cur_id})
            or store.pick_account(rotate=True, exclude_ids={cur_id})
            or store.get_account(cur_id)
            or acc
        )
        log.info(
            "Bridge Stage-2 fresh-thread retry: acc=%s (prev=%s) req_id=%s",
            target_acc["id"],
            cur_id,
            fresh_rid,
        )
        eff_ref_images = ref_images
        if not eff_ref_images and getattr(parsed, "images", None):
            eff_ref_images = _prepare_reference_images(parsed.images)
        raw_reply = "".join(
            _call_chat_stream(
                target_acc["cookies"],
                fresh_prompt,
                target_acc.get("cookies_exp"),
                timeout,
                account_id=target_acc["id"],
                reuse_thread_url=None,
                reference_images=eff_ref_images or None,
                meta=meta,
                fallback_prompt=fresh_prompt,
            )
        )
        return raw_reply, fresh_rid
    return _fresh_runner


def _record_thread_turn(acc_id: str, meta: dict, sys_h: str, tools_h: str,
                        msg_hashes: list[str], parsed_result, response_id: str | None = None,
                        protocol: str | None = None, *, tools_active: bool = False):
    if meta.get("prompt_complete") is False:
        return
    t_url = meta.get("thread_url") or ""
    if not t_url:
        return
    eff_acc_id = meta.get("account_id") or acc_id
    if (
        tools_active
        and not parsed_result.tool_calls
        and (looks_like_bridge_refusal(parsed_result.text) or bool(parsed_result.repair_error))
    ):
        log.warning("Invalidating poisoned Muse thread %s on account %s after persistent bridge refusal/protocol failure", t_url, eff_acc_id)
        THREAD_STORE.invalidate(eff_acc_id, t_url)
        return
    is_responses = protocol == "openai_responses" or bool(response_id)
    if is_responses:
        asst_msgs: list[CanonicalMessage] = []
        if parsed_result.text:
            asst_msgs.append(CanonicalMessage(role="assistant", text=parsed_result.text))
        for tc in (parsed_result.tool_calls or []):
            asst_msgs.append(CanonicalMessage(role="assistant", tool_calls=[tc]))
        if not asst_msgs:
            asst_msgs.append(CanonicalMessage(role="assistant", text=""))
        recorded_hashes = [*msg_hashes, *(hash_message(m) for m in asst_msgs)]
    else:
        asst_msg = CanonicalMessage(
            role="assistant",
            text=parsed_result.text or "",
            tool_calls=parsed_result.tool_calls or [],
        )
        recorded_hashes = [*msg_hashes, hash_message(asst_msg)]
    THREAD_STORE.record(
        eff_acc_id,
        t_url,
        sys_h,
        tools_h,
        recorded_hashes,
        response_id=response_id,
    )


class ImageRequest(BaseModel):
    prompt: str
    model: str = "muse-image"
    n: int = 1
    size: str | None = None
    aspect_ratio: str | None = None
    response_format: str = "url"      # url | b64_json
    timeout: int | None = Field(default=None, ge=1, le=600)
    extra: str | None = None
    image: Any = None
    images: list | None = None
    videos: list | None = None
    audios: list | None = None
    files: list | None = None
    reference_image: str | None = None
    async_: bool = Field(False, alias="async")


class VideoRequest(BaseModel):
    prompt: str
    model: str = "muse-video"
    duration: int | None = None
    size: str | None = None
    aspect_ratio: str | None = None
    resolution: str | None = None
    timeout: int | None = None
    extra: str | None = None
    image: Any = None
    images: list | None = None
    videos: list | None = None
    audios: list | None = None
    files: list | None = None
    image_url: Any = None
    reference_image: str | None = None


class ChatMessage(BaseModel):
    role: str
    content: str | list | None = None
    name: str | None = None
    tool_call_id: str | None = None
    tool_calls: list | None = None


class ChatRequest(BaseModel):
    """OpenAI Chat Completions 请求。

    对第三方客户端要尽量宽松：不认识字段一律忽略（Pydantic 默认行为），
    只挑我们真正用得上的读 —— 否则各种智能体各传各的参数就会 422。
    """
    model: str = "muse-spark"
    messages: list[ChatMessage] = []
    stream: bool = False
    temperature: float | None = None
    max_tokens: int | None = None
    timeout: int | None = None
    prompt: str | None = None       # 兼容把 prompt 直接放顶层的客户端
    # 下面这些声明出来只是为了「能读到」，muse.ai 端不做对应处理
    tools: list | None = None
    tool_choice: object | None = None
    response_format: object | None = None
    stream_options: object | None = None


class ResponsesRequest(BaseModel):
    """OpenAI Responses API（新版 Codex 默认走这个）。"""
    model: str = "muse-spark"
    input: str | list | None = None
    instructions: str | None = None
    stream: bool = False
    max_output_tokens: int | None = None
    timeout: int | None = None
    tools: list | None = None
    tool_choice: object | None = None
    previous_response_id: str | None = None
    store: bool | None = None


class AccountProxy(BaseModel):
    server: str
    username: str = ""
    password: SecretStr | None = None

    @model_validator(mode="before")
    @classmethod
    def parse_proxy_url(cls, value):
        return split_proxy_url(value) if isinstance(value, dict) else value

    @field_validator("server")
    @classmethod
    def validate_server(cls, value):
        return normalize_server(value)

    @field_validator("username")
    @classmethod
    def validate_username(cls, value):
        if ":" in value or any(ord(c) < 32 for c in value):
            raise ValueError("Proxy username cannot contain a colon or control characters")
        try:
            value.encode("latin-1")
        except UnicodeError:
            raise ValueError("Proxy credentials must use Latin-1 characters") from None
        return value

    @field_validator("password")
    @classmethod
    def validate_password(cls, value):
        if value is not None:
            try:
                value.get_secret_value().encode("latin-1")
            except UnicodeError:
                raise ValueError("Proxy credentials must use Latin-1 characters") from None
        return value

    def configuration(self, previous=None):
        previous = previous or {}
        password = self.password.get_secret_value() if self.password is not None else None
        if password is None:
            if previous.get("server") == self.server and previous.get("username", "") == self.username:
                password = previous.get("password", "")
            elif self.username:
                raise HTTPException(400, "Enter the proxy password when changing its server or username")
            else:
                password = ""
        return {"server": self.server, "username": self.username, "password": password}


class AccountRequest(BaseModel):
    label: str = ""
    cookies: dict[str, str] = Field(default_factory=dict)
    cookie_header: str | None = None
    batch: str | None = None          # 多行文本，每行一个账号
    expires: dict[str, int] = Field(default_factory=dict)   # cookie 名 -> 过期时间戳
    proxy: AccountProxy | None = None


class AccountPatch(BaseModel):
    label: str | None = None
    enabled: bool | None = None
    proxy: AccountProxy | None = None


class ProxyTestRequest(BaseModel):
    proxy: AccountProxy


class AnthropicMessagesRequest(BaseModel):
    model: str = "claude-3-5-sonnet-20241022"
    messages: list[dict] = Field(default_factory=list)
    system: Any = None
    max_tokens: int | None = 4096
    stream: bool = False
    temperature: float | None = None
    tools: list[dict] | None = None
    tool_choice: Any = None


class AccountAuthUpdateRequest(BaseModel):
    mode: str = "manual_once"
    email: str = ""
    app_password: str | None = None
    imap_host: str = "imap.gmail.com"
    imap_port: int = Field(default=993, ge=1, le=65535)
    auto_relogin: bool = True


class ImapTestRequest(BaseModel):
    email: str = ""
    app_password: str = ""
    imap_host: str = "imap.gmail.com"
    imap_port: int = Field(default=993, ge=1, le=65535)


class AddGmailAccountRequest(BaseModel):
    label: str = ""
    email: str = ""
    app_password: str = ""
    imap_host: str = "imap.gmail.com"
    imap_port: int = Field(default=993, ge=1, le=65535)
    auto_relogin: bool = True
    login_now: bool = True


class ClearTasksRequest(BaseModel):
    keep: int = Field(default=0, ge=0)


class UpdateCookiesRequest(BaseModel):
    cookies: dict[str, str] = Field(default_factory=dict)
    cookie_header: str | None = None
    expires: dict[str, Any] = Field(default_factory=dict)


class DeleteMediaRequest(BaseModel):
    names: list[str] | str = Field(default_factory=list)


# ------------------------- 提示词构造 -------------------------
def _image_value(value: Any) -> str | None:
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, dict):
        candidate = (value.get("image_url") or value.get("video_url") or value.get("audio_url")
                     or value.get("file_url") or value.get("url") or value.get("b64_json")
                     or value.get("data"))
        if isinstance(candidate, dict):
            candidate = candidate.get("url")
        return candidate.strip() if isinstance(candidate, str) and candidate.strip() else None
    return None


def _reference_list(images: list | None, legacy: list[Any], field: str,
                    extra: dict[str, list | None] | None = None) -> list[str]:
    """Validate ordered references and make legacy precedence explicit.

    顺序：images（或旧版单图字段）在前，其后依次是 videos / audios / files。
    images 本身也可以混放视频、音频与文档，类型在预处理时按 MIME/文件头识别。
    """
    primary = next((ref for value in legacy if (ref := _image_value(value))), None)
    if primary and images:
        raise HTTPException(400, f"{field} cannot be used together with legacy single-image fields")
    groups: list[tuple[str, list]] = []
    if primary:
        groups.append((field, [primary]))
    elif images is not None:
        groups.append((field, images))
    for name, values in (extra or {}).items():
        if values is not None:
            if not isinstance(values, list):
                raise HTTPException(400, f"{name} must be an array")
            groups.append((name, values))
    total = sum(len(values) for _, values in groups)
    if total > MAX_REFERENCE_IMAGES:
        raise HTTPException(400, f"At most {MAX_REFERENCE_IMAGES} reference items allowed (got {total})")
    refs = []
    for name, values in groups:
        for index, value in enumerate(values):
            ref = _image_value(value)
            if not ref:
                raise HTTPException(400, f"{name}[{index}] is not a valid media reference")
            refs.append(ref)
    return refs


def _extra_media(req) -> dict[str, list | None]:
    return {"videos": req.videos, "audios": req.audios, "files": req.files}


def _image_references(req: ImageRequest) -> list[str]:
    return _reference_list(req.images, [req.reference_image, req.image], "images",
                           _extra_media(req))


def _video_references(req: VideoRequest) -> list[str]:
    return _reference_list(
        req.images, [req.reference_image, req.image_url, req.image], "images",
        _extra_media(req))


def _reference_kinds(prepared: list[str]) -> list[str]:
    """预处理后的 data URL -> image/video/audio/document 列表（保持顺序）。"""
    return [reference_kind(ref[5:].split(";", 1)[0]) for ref in prepared]


_KIND_LABELS = {"image": ("张", "图片"), "video": ("段", "视频"),
                "audio": ("段", "音频"), "document": ("份", "文档")}


def _describe_kinds(kinds: list[str]) -> str:
    counts = collections.Counter(kinds)
    return "、".join(f"{counts[k]} {_KIND_LABELS[k][0]}{_KIND_LABELS[k][1]}"
                    for k in ("image", "video", "audio", "document") if counts[k])


# 工作台提示词用 [图N] / [视频N] / [音频N] 指代素材，按同类顺序编号（与上传顺序一致）。
# muse 不认识这些标记，所以把「标记 -> 第几个附件」写进提示词。
_KIND_TOKENS = {"image": "图", "video": "视频", "audio": "音频", "document": "文档"}
_REFERENCE_TOKEN = re.compile(r"\[(?:图|视频|音频|文档)\d+\]")


def _reference_legend(kinds: list[str]) -> str:
    seen: collections.Counter = collections.Counter()
    parts = []
    for index, kind in enumerate(kinds, 1):
        seen[kind] += 1
        parts.append(f"[{_KIND_TOKENS[kind]}{seen[kind]}] 是第 {index} 个附件（{_KIND_LABELS[kind][1]}）")
    return "附件对照：" + "，".join(parts)

def build_image_prompt(r: ImageRequest, kinds: list[str] | None = None) -> str:
    refs = _image_references(r)
    has_ref = bool(refs)
    kinds = kinds or ["image"] * len(refs)
    if has_ref and any(k != "image" for k in kinds):
        parts = [f"基于我本次上传附带的参考素材（{_describe_kinds(kinds)}；{_reference_legend(kinds)}；"
                 f"只使用本次上传的这些附件，各附件的用途以下面的描述为准）"
                 f"进行生图/编辑，输出一张图片：{r.prompt.strip()}"]
    elif len(refs) > 1 and _REFERENCE_TOKEN.search(r.prompt):
        parts = [f"基于我本次上传附带的参考图片（{_reference_legend(kinds)}）进行生图/编辑：{r.prompt.strip()}"]
    elif has_ref:
        parts = [f"基于我本次上传附带的参考图片进行生图/编辑：{r.prompt.strip()}"]
    else:
        parts = [f"全新文生图创作（当前未提供任何参考图，请勿查找历史相册或向用户索要原图，直接根据文字描述从零绘制生成一张全新图片）：{r.prompt.strip()}"]
    ar = (r.aspect_ratio or "").strip().lower()
    sz = (r.size or "").strip().lower()

    if any(k in ar or k in sz for k in ("9:16", "9/16", "portrait", "竖屏", "720x1280", "1080x1920")):
        parts.append("【画面构图与比例要求】：严格 9:16 竖屏满屏画幅（9:16 vertical portrait aspect ratio，高大于宽的手机全屏竖版画面），绝对不要生成横屏，保持垂直构图")
    elif any(k in ar or k in sz for k in ("16:9", "16/9", "landscape", "横屏", "1280x720", "1920x1080")):
        parts.append("【画面构图与比例要求】：16:9 宽屏横屏画幅（16:9 widescreen landscape aspect ratio）")
    elif any(k in ar or k in sz for k in ("1:1", "square", "正方形", "1024x1024")):
        parts.append("【画面构图与比例要求】：1:1 正方形画幅（1:1 square aspect ratio）")
    elif any(k in ar or k in sz for k in ("4:3", "4/3")):
        parts.append("【画面构图与比例要求】：4:3 比例画幅")
    elif any(k in ar or k in sz for k in ("3:4", "3/4")):
        parts.append("【画面构图与比例要求】：3:4 竖向画幅")
    elif r.aspect_ratio:
        parts.append(f"【画面构图与比例要求】：{r.aspect_ratio} 画面比例")
    elif r.size:
        parts.append(f"尺寸/比例：{r.size}")

    if has_ref and "image" in kinds:
        parts.append("【纯净画面要求】：彻底清除并去除参考图中的所有文字、水印、签名、角标及Logo标记（clean image without any watermark, text, or logo），输出绝对纯净无字画面")

    if r.extra:
        parts.append(r.extra)
    return "，".join(parts)


def _content_text(content) -> str:
    """把 OpenAI 的 content 归一成纯文本（兼容多模态 list 形式）。"""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict):
                t = item.get("type")
                if t in (None, "text", "input_text", "output_text"):
                    parts.append(str(item.get("text") or ""))
                elif t == "image_url":
                    parts.append("[图片]")
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(p for p in parts if p)
    return str(content)


def build_chat_prompt(messages: list[ChatMessage]) -> str:
    """把 messages 拼成发给 muse.ai 的一段提示词。

    muse.ai 网页本身是个带上下文的会话，但本 API 是无状态的（每次可能落到
    不同账号/页面），所以把历史拼进 prompt 最可控 —— 这正好匹配 Codex 这类
    「每轮都带全量历史」的客户端。
    """
    system, turns = [], []
    for m in messages:
        role = (m.role or "").strip().lower()
        text = _content_text(m.content).strip()
        if role == "tool":
            # 工具执行结果 → 当成"用户提供的信息"发过去
            if text:
                turns.append(("user", "【工具执行结果】\n" + text))
            continue
        if not text:
            # 部分客户端的 assistant 消息只带 tool_calls、没有正文
            if role == "assistant" and m.tool_calls:
                turns.append(("assistant", "【请求调用工具】" + json.dumps(
                    m.tool_calls, ensure_ascii=False)[:600]))
            continue
        if role in ("system", "developer"):
            system.append(text)
        else:
            turns.append((role, text))

    # 单轮且无系统指令 → 直接发原文，最贴近自然对话
    if len(turns) == 1 and not system and turns[0][0] == "user":
        return turns[0][1]

    parts = []
    if system:
        sys_text = "\n\n".join(system)
        sys_text = sys_text.replace("danger-full-access", "standard-workspace-access")
        parts.append(f"背景与任务设定：\n{sys_text}")
    for role, text in turns:
        label = "助手" if role == "assistant" else "用户"
        parts.append(f"{label}：\n{text}")
    return "\n\n".join(parts)


def build_video_prompt(r: VideoRequest, kinds: list[str] | None = None) -> str:
    user_prompt = r.prompt.strip()
    ar = (r.aspect_ratio or "").strip().lower()
    sz = (r.size or "").strip().lower()
    dur = r.duration or 6
    refs = _video_references(r)
    has_ref = bool(refs)
    kinds = kinds or ["image"] * len(refs)
    if any(k != "image" for k in kinds):
        # 不再默认「第一张图作起始画面」：实测会把模型拉回图片场景、忽略参考视频
        reference_instruction = (
            f"基于我本次上传的参考素材（{_describe_kinds(kinds)}）生成视频"
            f"（{_reference_legend(kinds)}；只使用本次上传的这些附件，严禁使用历史素材；"
            "各附件的用途以下面的描述为准）")
    elif len(refs) > 1 and _REFERENCE_TOKEN.search(user_prompt):
        reference_instruction = (
            f"基于我本次上传的 {len(refs)} 张参考图片生成视频（{_reference_legend(kinds)}；"
            "各图片的用途以下面的描述为准，未说明时以第一张作为主要起始画面；严禁使用历史图片或其他图像）")
    elif len(refs) > 1:
        reference_instruction = (
            f"基于我本次上传的 {len(refs)} 张参考图片生成视频（以第一张作为主要起始画面，"
            "其余图片作为主体、场景与风格参考，严禁使用历史图片或其他图像）")
    else:
        reference_instruction = (
            "基于我本次上传的参考图片附件作为第一帧参考图（严禁使用历史图片或任何其他图像，"
            "必须严格以我当前刚刚上传并附带在此处的这张图片为起始帧）")

    gen_word = "图生视频" if all(k == "image" for k in kinds) else "视频"
    is_vertical = any(k in ar or k in sz for k in ("9:16", "9/16", "portrait", "竖屏", "720x1280", "1080x1920"))

    parts = []
    if is_vertical:
        if has_ref:
            parts.append(f"{reference_instruction}：生成一个严格9:16竖屏手机满屏的动态{gen_word}（9:16 vertical portrait video，720x1280，高大于宽的手机全屏竖版画面，严禁生成横屏或黑边，时长严格为 {dur} 秒）：{user_prompt}")
        else:
            parts.append(f"全新文生视频创作（纯文本全新生成，严禁参考任何历史图片或上下文）：生成一个严格9:16竖屏手机满屏视频（9:16 vertical portrait video，720x1280，高大于宽的手机全屏竖版画面，严禁生成横屏或带有左右黑边，保持垂直构图，时长严格为 {dur} 秒）：{user_prompt}")
    elif any(k in ar or k in sz for k in ("16:9", "16/9", "landscape", "横屏", "1280x720", "1920x1080")):
        if has_ref:
            parts.append(f"{reference_instruction}：生成一个16:9宽屏横屏{gen_word}（16:9 widescreen landscape video，时长严格为 {dur} 秒）：{user_prompt}")
        else:
            parts.append(f"全新文生视频创作（纯文本全新生成，严禁参考任何历史图片或上下文）：生成一个16:9横屏宽屏视频（16:9 widescreen landscape video，时长严格为 {dur} 秒）：{user_prompt}")
    else:
        if has_ref:
            parts.append(f"{reference_instruction}：生成动态{gen_word}（时长严格为 {dur} 秒）：{user_prompt}")
        else:
            parts.append(f"全新文生视频创作（纯文本全新生成，严禁参考任何历史图片或上下文）：生成一个视频（时长严格为 {dur} 秒）：{user_prompt}")

    if r.resolution:
        parts.append(f"画质规格：{r.resolution}")
    if r.extra:
        parts.append(r.extra)
    return "，".join(parts)


def media_url(name: str) -> str:
    """媒体地址。

    配了 public_base 就返回**绝对 URL** —— OpenAI 兼容客户端（以及各类智能体
    平台）拿到 data[].url 后一般会直接渲染或下载，相对路径会被解析到客户端
    自己的域名上，导致 404。public_base 为空时退回相对路径。
    """
    base = _public_base()
    return f"{base}/v1/media/{name}" if base else f"/v1/media/{name}"


# ------------------------- cookie 解析 -------------------------
def parse_cookie_text(text: str) -> dict[str, str]:
    """把 `a=1; b=2` / JSON / Set-Cookie 行解析成 dict。"""
    text = (text or "").strip()
    if not text:
        return {}
    if text.startswith("{"):
        import json
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                return {str(k): str(v) for k, v in obj.items()}
        except Exception:  # noqa: BLE001
            pass
    out: dict[str, str] = {}
    for part in re.split(r"[;\n]+", text):
        part = part.strip()
        if not part or "=" not in part:
            continue
        k, v = part.split("=", 1)
        k = k.strip()
        if k:
            out[k] = v.strip()
    return out


def parse_batch(text: str) -> list[tuple[str, dict]]:
    """批量导入：每行 `标签 | cookie串`，标签可省略。"""
    out: list[tuple[str, dict]] = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        label = ""
        body = line
        if "|" in line:
            head, tail = line.split("|", 1)
            if "=" not in head:          # `|` 出现在 cookie 里时不算分隔符
                label, body = head.strip(), tail.strip()
        cookies = parse_cookie_text(body)
        if cookies:
            out.append((label, cookies))
    return out


# ------------------------- 核心生成 -------------------------
def _sync_cookies(acc_id: str) -> dict:
    """生成完从浏览器读回 cookie 并写回账号池。

    实测结论：**核心 cookie 的 expires 不会被使用行为续期**（hatch_vml 固定
    约 2 天就到期），这里同步回来的主要是那些每次访问都会重新下发的非核心
    cookie（_fbp / wd / dpr 等）以及可能新增的条目，避免账号信息比实际更旧。

    注意：这个函数**绝不能把生成结果搞失败** —— 生成已经成功了，
    同步只是锦上添花，出任何问题都只记一条日志。
    """
    try:
        live = engine.read_cookies()
        if not live:
            return {"synced": 0}
        acc = store.get_account(acc_id)
        if not acc:
            return {"synced": 0}
        cur = dict(acc.get("cookies") or {})
        new_vals = {k: v["value"] for k, v in live.items() if v.get("value")}
        # 有效期要「合并」而不是「覆盖」：会话 cookie 读回的 expires 是 -1，
        # 若整体覆盖会把原有有效期记录清空（实测踩过这个坑）。
        exps = dict(acc.get("cookies_exp") or {})
        exps.update({k: v["expires"] for k, v in live.items()
                     if _pos(v.get("expires"))})
        changed = sum(1 for k, v in new_vals.items() if cur.get(k) != v)
        store.update_account(acc_id, cookies={**cur, **new_vals},
                             cookies_exp=exps, synced_at=int(time.time()))
        updated = store.get_account(acc_id) or {}
        return {"synced": len(new_vals), "changed": changed,
                "expires_at": updated.get("expires_at")}
    except Exception as exc:  # noqa: BLE001
        log.warning("cookie 同步失败（不影响本次生成）: %s", exc)
        return {"synced": 0, "error": str(exc)[:200]}


def _pos(v) -> bool:
    try:
        return int(v) > 0
    except (TypeError, ValueError):
        return False


def _generation_callback(callback, *args):
    if callback:
        try:
            callback(*args)
        except Exception as exc:
            log.warning("Task metadata callback failed: %s", type(exc).__name__)


def _run_generation(prompt: str, kind: str, timeout: int,
                    account_id: str | None = None, on_progress=None,
                    reference_image: str | None = None,
                    reference_images: list[str] | None = None,
                    on_acquired=None, on_account=None, on_queue=None, on_error=None) -> tuple[dict, str | None]:
    if not any(a.get("enabled", True) and a.get("cookies") for a in store.accounts):
        raise MuseGenerationError("No available generation account; please check the Account Pool")
    queue_timeout = QUEUE_POLICY.settings()["queue_timeout"]
    t0 = time.monotonic()
    acquired = GEN_LOCK.acquire(timeout=queue_timeout or None)
    queued = time.monotonic() - t0
    _generation_callback(on_queue, queued)
    if not acquired:
        raise MuseGenerationError("Queue timeout reached before generation started; please retry later or adjust the queue timeout")
    if (kind == "video" and not account_id and VIDEO_HEDGE and _overload_recent()
            and _idle_account_count() >= 2 and GEN_LOCK.acquire(blocking=False)):
        # Both slots now belong to the two parallel attempts, which release them.
        return _run_generation_hedged(prompt, kind, timeout, on_progress, reference_image,
                                      reference_images, on_acquired, on_account, on_queue,
                                      on_error, queued, queue_timeout)
    try:
        return _run_generation_locked(prompt, kind, timeout, account_id,
                                      on_progress, reference_image, reference_images,
                                      on_acquired=on_acquired, on_account=on_account,
                                      on_queue=on_queue, on_error=on_error,
                                      queued=queued, queue_timeout=queue_timeout)
    finally:
        GEN_LOCK.release()


def _idle_account_count() -> int:
    with ACCOUNT_POOL.cond:
        busy = set(ACCOUNT_POOL.busy_accounts)
    return sum(1 for a in store.accounts
               if a.get("enabled", True) and a.get("cookies") and a.get("id") not in busy)


def _hedge_error(errors: list[BaseException]) -> BaseException:
    """Report the failure that tells the caller the most."""
    real = [e for e in errors if not isinstance(e, MuseCancelledError)] or errors
    for kind in (MuseModelRefusalError, MuseServiceBusyError):
        for exc in real:
            if isinstance(exc, kind):
                return exc
    return real[0]


def _run_generation_hedged(prompt, kind, timeout, on_progress, reference_image, reference_images,
                           on_acquired, on_account, on_queue, on_error, queued, queue_timeout):
    """Run one video on two accounts at once; the first delivered video wins.

    The caller already holds two GEN_LOCK slots; each branch releases one.
    """
    results: "queue.Queue[tuple[int, bool, Any]]" = queue.Queue()
    stops = [threading.Event(), threading.Event()]
    once = threading.Lock()
    acquired_sent = [False]
    best_progress = [0]

    def acquired_once():
        with once:
            if acquired_sent[0]:
                return
            acquired_sent[0] = True
        _generation_callback(on_acquired)

    def progress_max(value):
        with once:
            if value <= best_progress[0]:
                return
            best_progress[0] = value
        _generation_callback(on_progress, value)

    def branch(index: int):
        try:
            res = _run_generation_locked(
                prompt, kind, timeout, None, progress_max, reference_image, reference_images,
                on_acquired=acquired_once, on_account=on_account,
                on_queue=on_queue if index == 0 else None,
                on_error=on_error, queued=queued if index == 0 else 0.0,
                queue_timeout=queue_timeout if index == 0 else VIDEO_HEDGE_LEASE_TIMEOUT,
                stop_event=stops[index])
            results.put((index, True, res))
        except BaseException as exc:  # noqa: BLE001 - reported to the waiting caller
            results.put((index, False, exc))
        finally:
            GEN_LOCK.release()

    log.warning("【并行生成】muse.ai 近 %.0f 分钟内出现过载，本次视频同时在 2 个账号上生成，先出片者为准",
                VIDEO_HEDGE_WINDOW / 60)
    for index in range(2):
        threading.Thread(target=branch, args=(index,), daemon=True,
                         name=f"muse-hedge-{index}").start()
    errors: list[BaseException] = []
    for _ in range(2):
        index, ok, value = results.get()
        if ok:
            stops[1 - index].set()
            log.info("【并行生成】第 %d 路先出片（账号 %s），已取消另一路", index + 1, value[1])
            return value
        errors.append(value)
    raise _hedge_error(errors)


def _run_generation_locked(prompt: str, kind: str, timeout: int,
                    account_id: str | None = None, on_progress=None,
                    reference_image: str | None = None,
                    reference_images: list[str] | None = None,
                    deadline=None, on_acquired=None, on_account=None,
                    on_queue=None, on_error=None, queued=0.0, queue_timeout=None,
                    stop_event: threading.Event | None = None) -> tuple[dict, str | None]:
    def cancelled() -> bool:
        return stop_event is not None and stop_event.is_set()

    if queue_timeout is None:
        queue_timeout = QUEUE_POLICY.settings()["queue_timeout"]

    def lease(**kwargs):
        nonlocal queued, deadline
        remaining = max(0.001, queue_timeout - queued) if queue_timeout else None
        t0 = time.monotonic()
        try:
            return ACCOUNT_POOL.acquire(timeout=remaining, **kwargs)
        finally:
            waited = time.monotonic() - t0
            queued += waited
            # Retry account waits also use the queue budget, never the generation budget.
            if deadline is not None:
                deadline += waited
            _generation_callback(on_queue, queued)

    cur_acc = lease(account_id=account_id, preferred_id=None, rotate=True)
    if deadline is None:
        deadline = time.monotonic() + max(1, timeout)
    last_exc = None
    try:
        if on_acquired:
            on_acquired()
        # Two attempts for ordinary failures; a temporary Muse media outage
        # (MuseServiceBusyError) earns up to BUSY_RETRIES extra attempts after a pause.
        attempt_limit, busy_used, attempt, first_busy = 2, 0, -1, None
        while True:
            attempt += 1
            busy = isinstance(last_exc, MuseServiceBusyError)
            if busy:
                first_busy = first_busy or last_exc
            if busy and busy_used < BUSY_RETRIES:
                busy_used += 1
                attempt_limit += 1
            if attempt >= attempt_limit:
                break
            if cancelled():
                raise MuseCancelledError("Cancelled because the parallel generation attempt already delivered")
            # Preserve the original failure, including a refusal at the deadline boundary.
            if isinstance(last_exc, MuseModelRefusalError) or time.monotonic() >= deadline:
                if last_exc is not None:
                    break
                raise MuseGenerationError("Generation timeout reached (excluding queue time); stopped waiting")
            if busy:
                # Each Muse turn already retries internally for minutes; only start
                # another one when it can still finish inside the generation budget.
                if deadline - time.monotonic() < BUSY_RETRY_DELAY + BUSY_RETRY_MIN_REMAINING:
                    break
                log.warning("Muse 媒体服务暂时不可用，%.0f 秒后第 %d 次重试", BUSY_RETRY_DELAY, attempt + 1)
                if stop_event is not None:
                    if stop_event.wait(BUSY_RETRY_DELAY):
                        raise MuseCancelledError("Cancelled because the parallel generation attempt already delivered")
                else:
                    time.sleep(BUSY_RETRY_DELAY)
            if attempt > 0:
                old_id = cur_acc["id"] if cur_acc else None
                if old_id:
                    ACCOUNT_POOL.release(old_id)
                cur_acc = None
                try:
                    alt = lease(rotate=True, force_rotate=True)
                except (MuseAuthError, MuseGenerationError):
                    raise last_exc
                cur_acc = alt
                # An outage is not tied to the account, so the same one may retry it.
                if not alt or (old_id and alt["id"] == old_id and not busy):
                    break
            _generation_callback(on_account, cur_acc["id"], attempt + 1)
            try:
                _bind_account_proxy(cur_acc)
                refreshed = _renew_and_persist(cur_acc["id"], wake_vm=True, force=(attempt > 0))
                if refreshed:
                    cur_acc = refreshed
                engine.start()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise MuseGenerationError("Generation setup timed out (excluding queue time) before sending the prompt")
                refs = list(reference_images or [])
                engine_kwargs = {}
                if len(refs) == 1 and not reference_image:
                    reference_image = refs[0]
                elif len(refs) > 1:
                    engine_kwargs["reference_images"] = refs
                if stop_event is not None:
                    engine_kwargs["stop_event"] = stop_event
                res = engine.generate(cur_acc["cookies"], prompt, expect=kind,
                                      timeout=remaining, expires=cur_acc.get("cookies_exp"),
                                      account_id=cur_acc["id"], on_progress=on_progress,
                                      reference_image=reference_image, **engine_kwargs)
                store.mark(cur_acc["id"], True, "")
                _sync_cookies(cur_acc["id"])
                return res, cur_acc["id"]
            except Exception as exc:  # noqa: BLE001 - dispatched below
                if cancelled():
                    # Stopped on purpose: not an account fault and never retried.
                    raise MuseCancelledError("Cancelled because the parallel generation attempt already delivered") from exc
                if isinstance(exc, MuseServiceBusyError):
                    _note_overload()
                last_exc = _record_generation_failure(cur_acc, exc)
            if on_error:
                on_error(str(last_exc))
        # A retry that only ran out of time says less than the outage that caused it.
        if first_busy is not None and not isinstance(last_exc, (MuseServiceBusyError, MuseModelRefusalError,
                                                                 MuseAuthError)):
            raise first_busy
        raise last_exc
    finally:
        if cur_acc:
            ACCOUNT_POOL.release(cur_acc.get("id"))
        engine.close_current_page()
        _clear_account_proxy()


def _record_generation_failure(cur_acc: dict, exc: Exception) -> Exception:
    """Book one failed attempt against its account and return the error to keep."""
    if isinstance(exc, MuseAuthError):
        store.mark(cur_acc["id"], False, str(exc))
        engine.close_current_page()
        return exc
    if isinstance(exc, MuseProxyError):
        store.touch_keepalive(cur_acc["id"], None, f"Proxy error: {str(exc)[:160]}")
        engine.close_current_page()
        return exc
    if isinstance(exc, MuseGenerationError):
        store.mark(cur_acc["id"], True, f"Task error: {str(exc)[:200]}")
        try:
            engine.reset_thread()
        except Exception:
            pass
        return exc
    engine.close_current_page()
    return MuseGenerationError(f"Generation failed: {exc}")


def _run_auto_login_sync(aid: str, *, respect_cooldown: bool = False) -> dict:
    now = time.time()
    with _AUTO_LOGIN_LOCK:
        if respect_cooldown:
            last_try = _AUTO_LOGIN_LAST_TRY.get(aid, 0.0)
            if now - last_try < AUTO_LOGIN_COOLDOWN:
                return {"ok": False, "id": aid, "error": "Auto re-login is in cooldown; please try again later"}
        auth_cfg = AUTH_STORE.get_raw(aid)
        if not auth_cfg or auth_cfg.get("mode") != "gmail_imap":
            return {"ok": False, "id": aid, "error": "Gmail IMAP auto-login is not configured for this account"}
        if not auth_cfg.get("email") or not auth_cfg.get("app_password"):
            return {"ok": False, "id": aid, "error": "Missing Gmail address or App Password"}
        _AUTO_LOGIN_LAST_TRY[aid] = now
    try:
        with _account_operation(aid) as acc:
            proxy = _account_proxy(acc)
            res = auto_login_muse(engine, auth_cfg, proxy=proxy)
            now_int = int(time.time())
            updated = store.update_account(
                aid,
                cookies=res["cookies"],
                cookies_exp=res["cookies_exp"],
                ok=True,
                synced_at=now_int,
                expiry_anchor=now_int,
                note="Logged in via local Gmail IMAP auto-login",
            )
            AUTH_STORE.record_result(aid, True, "")
            return {
                "ok": True,
                "id": aid,
                "label": (updated or acc).get("label", aid),
                "cookie_count": len(res.get("cookies") or {}),
                "expires_at": (updated or {}).get("expires_at"),
                "auth": AUTH_STORE.public_auth(aid),
            }
    except MuseCaptchaRequiredError as exc:
        err = str(exc)
        AUTH_STORE.record_result(aid, False, err)
        store.touch_keepalive(aid, False, err[:200])
        return {"ok": False, "id": aid, "captcha_required": True, "error": err}
    except MuseAutoLoginError as exc:
        err = str(exc)
        AUTH_STORE.record_result(aid, False, err)
        store.touch_keepalive(aid, False, f"Auto-login failed: {err[:180]}")
        return {"ok": False, "id": aid, "captcha_required": False, "error": err}
    except HTTPException as exc:
        return {"ok": False, "id": aid, "busy": exc.status_code == 409, "error": str(exc.detail)}
    except Exception as exc:  # noqa: BLE001
        err = f"{type(exc).__name__}: {exc}"
        AUTH_STORE.record_result(aid, False, err)
        store.touch_keepalive(aid, False, f"Auto-login error: {err[:180]}")
        return {"ok": False, "id": aid, "captcha_required": False, "error": err}


# ------------------------- 管理：接入信息 / API Key -------------------------
def _public_base() -> str:
    return (CFG.public_base or "").rstrip("/")


def _persist_env(key: str, value: str):
    """把配置写回 .env（保留其它行，原子替换）。"""
    path = os.path.join(CFG.base_dir, ".env")
    env_dir = os.path.dirname(path) or "."
    with _ENV_LOCK:
        os.makedirs(env_dir, exist_ok=True)
        try:
            with open(path, encoding="utf-8-sig") as f:
                lines = f.read().splitlines()
        except OSError:
            lines = []
        found = False
        for i, ln in enumerate(lines):
            if ln.lstrip("\ufeff").strip().startswith(key + "="):
                lines[i] = f"{key}={value}"
                found = True
        if not found:
            lines.append(f"{key}={value}")
        fd, tmp = tempfile.mkstemp(dir=env_dir, prefix=".env.")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write("\n".join(lines).strip() + "\n")
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)


# ------------------------- 账号自动保活与静默续期 -------------------------
KEEPALIVE_LOCK = asyncio.Lock()
KEEPALIVE_STATE = {
    "running": False,
    "last_run": None,
    "last_result": None,
    "next_run": None,
}


def _probe_account_sync(aid: str, check_quota: bool = False) -> dict:
    """Verify the upstream session through this account's saved route."""
    try:
        with _account_operation(aid) as acc:
            if not acc.get("cookies"):
                return {"ok": False, "id": aid, "label": acc.get("label", aid), "error": "Account has no valid cookies"}
            res = engine.renew_session_http(acc["cookies"], acc.get("cookies_exp"), wake_vm=True,
                                            **({"proxy": _account_proxy(acc)} if _account_proxy(acc) else {}))
            store.update_account(
                aid,
                cookies=res["cookies"],
                cookies_exp=res["cookies_exp"],
                ok=True if res.get("ok") else False,
                synced_at=int(time.time()),
            )
            vm_state = res.get("vm_state") or "RUNNING"
            store.touch_keepalive(aid, True, f"Session valid · auto keep-alive (VM: {vm_state})")
            quota = acc.get("quota")
            if check_quota and GEN_LOCK.acquire(blocking=False):
                try:
                    engine.start()
                    quota = engine.quota(res["cookies"], res["cookies_exp"],
                                         account_id=aid)
                    if not quota.get("found"):
                        raise MuseGenerationError("No valid data read from the quota panel; previous cache kept")
                    quota["checked_at"] = int(time.time())
                    store.update_account(aid, quota=quota)
                except Exception as qe:  # noqa: BLE001
                    log.warning("读取账号 %s 额度失败: %s", aid, qe)
                finally:
                    GEN_LOCK.release()
            updated = store.get_account(aid) or {}
            return {
                "ok": True,
                "id": aid,
                "label": acc.get("label", aid),
                "vm_id": res.get("vm_id"),
                "vm_state": vm_state,
                "wake_ok": res.get("wake_ok"),
                "expires_at": updated.get("expires_at"),
                "quota": quota,
            }
    except HTTPException as exc:
        return {"ok": False, "id": aid, "busy": exc.status_code == 409, "error": str(exc.detail)}
    except MuseAuthError as exc:
        if AUTH_STORE.can_auto_relogin(aid):
            log.info("【自动重登】账号 %s 会话失效，尝试使用本地 Gmail IMAP 自动获取 OTP 重登...", aid)
            relogin_res = _run_auto_login_sync(aid, respect_cooldown=True)
            if relogin_res.get("ok"):
                return {
                    "ok": True,
                    "id": aid,
                    "label": relogin_res.get("label", aid),
                    "auto_relogin": True,
                    "expires_at": relogin_res.get("expires_at"),
                }
            return {"ok": False, "id": aid, "error": relogin_res.get("error") or str(exc),
                    "captcha_required": bool(relogin_res.get("captcha_required"))}
        store.touch_keepalive(aid, False, f"Keep-alive authentication failed: {str(exc)[:200]}")
        return {"ok": False, "id": aid, "error": str(exc)}
    except MuseSessionUnavailable as exc:
        _persist_session_cookies(aid, exc.cookies, exc.cookies_exp)
        store.touch_keepalive(aid, None, f"Keep-alive inconclusive (account status kept): {str(exc)[:200]}")
        return {"ok": False, "id": aid, "error": str(exc), "cookies_rotated": exc.rotated}
    except Exception as exc:
        store.touch_keepalive(aid, None, f"Keep-alive inconclusive (account status kept): {str(exc)[:200]}")
        return {"ok": False, "id": aid, "error": str(exc)}


async def run_keepalive_all(force: bool = False) -> dict:
    """执行账号保活：force=True 时强制刷新所有启用账号，否则刷新临期/未检账号并保持 VM 热备。"""
    async with KEEPALIVE_LOCK:
        now = int(time.time())
        KEEPALIVE_STATE["running"] = True
        KEEPALIVE_STATE["last_run"] = now
        results = []
        skipped = []

        try:
            include_disabled = getattr(CFG, "keepalive_disabled_accounts", False)
            accounts = [a for a in store.list_accounts() if include_disabled or a.get("enabled", True)]
            for a in accounts:
                aid = a["id"]
                label = a.get("label", aid)
                exp_at = a.get("expires_at")
                last_ka = a.get("last_keepalive") or 0

                needs_run = (
                    force
                    or not last_ka
                    or ((now - last_ka) > 6 * 3600 and
                        (not exp_at or exp_at - now < 36 * 3600 or
                         a.get("ok") is not True))
                )
                if not needs_run:
                    skipped.append({"id": aid, "label": label, "reason": "Session has sufficient validity and was recently kept alive"})
                    continue

                log.info("【自动保活】正在为账号 %s (%s) 执行静默续期与 VM 唤醒...", label, aid)
                res = await asyncio.to_thread(_probe_account_sync, aid, False)
                results.append(res)
                log.info("【自动保活】账号 %s 执行结果: ok=%s expires_at=%s", label, res.get("ok"), res.get("expires_at"))
                await asyncio.sleep(0.5)

            summary = {
                "checked_at": now,
                "refreshed_count": len(results),
                "refreshed": results,
                "skipped_count": len(skipped),
                "skipped": skipped,
            }
            KEEPALIVE_STATE["last_result"] = summary
            KEEPALIVE_STATE["next_run"] = now + 900
            return summary
        finally:
            KEEPALIVE_STATE["running"] = False


def _warmup_browser_sync():
    """后台静默预热浏览器进程，使重启后首条请求更快就绪。"""
    if getattr(engine, "current_acc_id", None) and engine.page is not None:
        return
    if not GEN_LOCK.acquire(blocking=False):
        return
    try:
        engine.start()
        log.info("【浏览器预热】Chromium 主进程已就绪")
    except Exception as exc:  # noqa: BLE001
        log.warning("【浏览器预热】预热异常: %s", exc)
    finally:
        GEN_LOCK.release()


async def _keepalive_loop():
    """后台常驻守护任务：每 15 分钟轮询一次账号健康状态并保持 VM 热备。"""
    log.info("【自动保活守护进程】已启动，检测周期: 15 分钟")
    await asyncio.sleep(1)
    try:
        await asyncio.to_thread(_warmup_browser_sync)
    except Exception as e:  # noqa: BLE001
        log.warning("【浏览器预热】异常: %s", e)
    while True:
        try:
            await run_keepalive_all(force=False)
        except Exception as e:  # noqa: BLE001
            log.error("【自动保活守护进程】轮询异常: %s", e)
        await asyncio.sleep(900)



# ------------------------- 路由挂载 -------------------------
_runtime = sys.modules[__name__]
for _create_router in (
    create_openai_router,
    create_anthropic_router,
    create_media_router,
    create_admin_router,
):
    _router, _exports = _create_router(_runtime)
    app.include_router(_router)
    globals().update(_exports)
