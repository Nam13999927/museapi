"""Unified chat/agent gateway helpers and canonical token estimation."""
from __future__ import annotations

from dataclasses import dataclass
import json
import queue
import re
import threading
import time
from typing import Any

from fastapi import HTTPException

from tool_bridge import (
    BRIDGE_REFUSAL_REPAIR_REASON,
    ParsedToolResult,
    looks_like_bridge_refusal,
    looks_like_narration_without_tool,
    new_request_id,
    parse_bridged_reply,
    tools_enabled,
)

_CJK_CHARS = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff]")
ZERO_USAGE = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "X-Accel-Buffering": "no",
    "Connection": "keep-alive",
}


def estimate_tokens(text: str | None) -> int:
    """Estimate tokens: 1 per CJK char, 1 per 4 non-CJK chars (rounded up)."""
    if not text:
        return 0
    cjk = len(_CJK_CHARS.findall(text))
    return cjk + -(-(len(text) - cjk) // 4)


def sse_json(obj: dict) -> str:
    return "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n"


def sse_event(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def sse_with_keepalive(gen, interval: float = 15.0):
    """Wrap a sync SSE generator and emit ': keepalive\\n\\n' comments during silent periods."""
    q: queue.Queue = queue.Queue(maxsize=64)
    cancel = threading.Event()

    def _put(item) -> None:
        while not cancel.is_set():
            try:
                q.put(item, timeout=0.2)
                return
            except queue.Full:
                continue

    def _producer() -> None:
        try:
            for item in gen:
                if cancel.is_set():
                    break
                _put(("chunk", item))
        except Exception as exc:  # noqa: BLE001
            _put(("err", exc))
        finally:
            try:
                if hasattr(gen, "close"):
                    gen.close()
            except Exception:
                pass
            _put(("done", None))

    threading.Thread(target=_producer, daemon=True).start()
    try:
        while True:
            try:
                kind, val = q.get(timeout=interval)
            except queue.Empty:
                yield ": keepalive\n\n"
                continue
            if kind == "chunk":
                yield val
            elif kind == "err":
                raise val
            else:
                break
    finally:
        cancel.set()
        while not q.empty():
            try:
                q.get_nowait()
            except queue.Empty:
                break


def chat_chunk(cid: str, created: int, model: str, delta: dict, finish: str | None = None) -> dict:
    return {
        "id": cid,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }


def want_usage(stream_options: Any) -> bool:
    if isinstance(stream_options, dict):
        return bool(stream_options.get("include_usage"))
    return False


def pace_text(text: str, chunk_size: int = 2, delay: float = 0.0):
    """Smooth large DOM chunks into micro-streamed pieces."""
    if not text:
        return
    if len(text) <= 3 or delay <= 0:
        yield text
        return
    for i in range(0, len(text), chunk_size):
        yield text[i:i + chunk_size]
        if i + chunk_size < len(text):
            time.sleep(delay)


def chat_usage(cfg: Any, prompt: str, completion: str) -> dict:
    if not cfg.estimate_usage:
        return dict(ZERO_USAGE)
    p, c = estimate_tokens(prompt), estimate_tokens(completion)
    return {"prompt_tokens": p, "completion_tokens": c, "total_tokens": p + c}


def usage_headers(cfg: Any, headers: dict | None = None) -> dict:
    out = dict(headers or {})
    if cfg.estimate_usage:
        out["X-Muse2api-Usage"] = "estimated"
    return out


@dataclass
class BridgedTurnContext:
    parsed: Any
    acc: dict
    acc_id: str
    cookies: dict
    expires: dict | None
    prompt: str
    fallback_prompt: str
    reuse_url: str | None
    ref_images: list[str]
    model: str
    timeout: int
    sys_h: str
    tools_h: str
    msg_hashes: list[str]
    prompt_tokens: int
    est_fn: Any
    meta: dict
    request_id: str | None = None
    fallback_ref_images: Any = None


def _collect_delta_images(parsed: Any, delta_idx: int, max_images: int = 10) -> list[str]:
    msgs = getattr(parsed, "messages", None) or []
    if not any(getattr(m, "images", None) for m in msgs):
        return list(getattr(parsed, "images", None) or [])
    delta_imgs: list[str] = []
    for m in msgs[max(0, delta_idx):]:
        for url in (getattr(m, "images", None) or []):
            if not url:
                continue
            if len(delta_imgs) >= max_images:
                delta_imgs.pop(0)
            delta_imgs.append(url)
    return delta_imgs


def prepare_bridged_turn(
    rt: Any,
    parsed: Any,
    raw_model: str | None,
    *,
    timeout: int | None = None,
    default_model: str = "muse-spark",
    ref_images: list[str] | None = None,
) -> BridgedTurnContext:
    active_tools = tools_enabled(parsed.tools, parsed.tool_choice)
    req_id = new_request_id() if active_tools else None
    try:
        acc, prompt, reuse_url, fallback_prompt, sys_h, tools_h, msg_hashes = rt._select_account_and_prompt(
            parsed, request_id=req_id
        )
    except TypeError:
        acc, prompt, reuse_url, fallback_prompt, sys_h, tools_h, msg_hashes = rt._select_account_and_prompt(parsed)
    if not acc:
        raise HTTPException(400, "No available account; please import cookies on the Admin page first")
    rt.log.info(
        "%s req: model=%s msgs=%d tools=%d reuse=%s req_id=%s",
        parsed.protocol,
        raw_model,
        len(parsed.messages),
        len(parsed.tools),
        bool(reuse_url),
        req_id or "-",
    )
    if not prompt.strip() and parsed.images:
        prompt = "Please analyze the attached image(s)."
    if not fallback_prompt.strip() and parsed.images:
        fallback_prompt = "Please analyze the attached image(s)."

    fallback_ref_images = None
    if ref_images is None:
        all_imgs = list(getattr(parsed, "images", None) or [])
        if reuse_url and all_imgs and hasattr(rt, "THREAD_STORE"):
            matched = rt.THREAD_STORE.match(
                sys_h,
                tools_h,
                msg_hashes,
                previous_response_id=getattr(parsed, "previous_response_id", None),
            )
            if matched is not None:
                delta_raw = _collect_delta_images(parsed, matched[1])
                ref_images = rt._prepare_reference_images(delta_raw) if delta_raw else []
                if delta_raw != all_imgs:
                    fallback_ref_images = lambda raw=all_imgs: rt._prepare_reference_images(raw)
            else:
                ref_images = rt._prepare_reference_images(all_imgs)
        else:
            ref_images = rt._prepare_reference_images(all_imgs) if all_imgs else []
    model = rt.resolve_model(raw_model, default=default_model)
    eff_timeout = int(timeout or rt.CFG.chat_timeout)
    prompt_tokens = estimate_tokens(prompt) if rt.CFG.estimate_usage else 0
    est_fn = estimate_tokens if rt.CFG.estimate_usage else (lambda _: 0)
    return BridgedTurnContext(
        parsed=parsed,
        acc=acc,
        acc_id=acc["id"],
        cookies=acc["cookies"],
        expires=acc.get("cookies_exp"),
        prompt=prompt,
        fallback_prompt=fallback_prompt,
        reuse_url=reuse_url,
        ref_images=ref_images,
        model=model,
        timeout=eff_timeout,
        sys_h=sys_h,
        tools_h=tools_h,
        msg_hashes=msg_hashes,
        prompt_tokens=prompt_tokens,
        est_fn=est_fn,
        meta={},
        request_id=req_id,
        fallback_ref_images=fallback_ref_images,
    )


def stream_bridged_capture(rt: Any, ctx: BridgedTurnContext, raw_out: list[str]):
    kwargs: dict[str, Any] = {
        "reuse_thread_url": ctx.reuse_url,
        "reference_images": ctx.ref_images or None,
        "meta": ctx.meta,
        "fallback_prompt": ctx.fallback_prompt,
    }
    if ctx.fallback_ref_images is not None:
        kwargs["fallback_reference_images"] = ctx.fallback_ref_images
    for ch in rt._call_chat_stream(
        ctx.cookies,
        ctx.prompt,
        ctx.expires,
        ctx.timeout,
        ctx.acc_id,
        **kwargs,
    ):
        raw_out.append(ch)
        yield ch


def execute_bridged_non_stream(rt: Any, ctx: BridgedTurnContext):
    kwargs: dict[str, Any] = {
        "reuse_thread_url": ctx.reuse_url,
        "reference_images": ctx.ref_images or None,
        "meta": ctx.meta,
        "fallback_prompt": ctx.fallback_prompt,
    }
    if ctx.fallback_ref_images is not None:
        kwargs["fallback_reference_images"] = ctx.fallback_ref_images
    text = "".join(
        rt._call_chat_stream(
            ctx.cookies,
            ctx.prompt,
            ctx.expires,
            ctx.timeout,
            ctx.acc_id,
            **kwargs,
        )
    )
    active_tools = tools_enabled(ctx.parsed.tools, ctx.parsed.tool_choice)
    res = parse_bridged_reply(text, ctx.parsed.tools, tool_choice=ctx.parsed.tool_choice, request_id=ctx.request_id)
    repair_reason = res.repair_error
    if active_tools and not res.tool_calls:
        if looks_like_bridge_refusal(res.text):
            repair_reason = BRIDGE_REFUSAL_REPAIR_REASON
        elif looks_like_narration_without_tool(res.text):
            repair_reason = (
                "You replied with only a progress/narration message without calling any tool. "
                "Do NOT narrate without emitting a tool call — output ONLY a single fenced JSON action to perform that step now."
            )
    if repair_reason and active_tools:
        try:
            runner = rt._make_repair_runner(
                ctx.acc, ctx.timeout, ctx.meta, fallback_prompt=ctx.fallback_prompt, request_id=ctx.request_id
            )
        except TypeError:
            runner = rt._make_repair_runner(
                ctx.acc, ctx.timeout, ctx.meta, fallback_prompt=ctx.fallback_prompt
            )
        fixed = runner(repair_reason, [t.name for t in ctx.parsed.tools])
        text_fixed = parse_bridged_reply(
            fixed, ctx.parsed.tools, tool_choice=ctx.parsed.tool_choice, request_id=ctx.request_id
        )
        if text_fixed.tool_calls or (not text_fixed.repair_error and not looks_like_bridge_refusal(text_fixed.text)):
            res = text_fixed
            text = fixed
        elif text_fixed.text:
            res = ParsedToolResult(tool_calls=None, text=text_fixed.text, repair_error=text_fixed.repair_error)
            text = fixed
    if (
        active_tools
        and not res.tool_calls
        and (looks_like_bridge_refusal(res.text) or bool(res.repair_error))
        and hasattr(rt, "_make_fresh_retry_runner")
    ):
        try:
            fresh_raw, fresh_rid = rt._make_fresh_retry_runner(
                ctx.parsed, ctx.acc, ctx.timeout, ctx.meta, ref_images=ctx.ref_images
            )()
        except Exception as exc:  # noqa: BLE001
            rt.log.warning("Bridge Stage-2 fresh-thread retry failed, keeping fallback reply: %s", exc)
            fresh_raw, fresh_rid = "", ""
        if fresh_raw:
            fresh_parsed = parse_bridged_reply(
                fresh_raw, ctx.parsed.tools, tool_choice=ctx.parsed.tool_choice, request_id=fresh_rid
            )
            if fresh_parsed.tool_calls or (not fresh_parsed.repair_error and not looks_like_bridge_refusal(fresh_parsed.text)):
                res = fresh_parsed
                text = fresh_raw
            else:
                fallback_txt = (fresh_parsed.text or res.text or "").strip()
                res = ParsedToolResult(tool_calls=None, text=fallback_txt, repair_error=fresh_parsed.repair_error)
                text = fresh_raw or text
    return text, res
