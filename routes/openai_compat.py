"""OpenAI-compatible routes: /healthz, /readyz, /v1/models, /v1/chat/completions, /v1/responses."""
import asyncio
import time
import uuid

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import StreamingResponse

from protocol_adapters import (
    format_openai_chat_response,
    format_responses_envelope,
    iter_openai_chat_sse,
    iter_responses_sse,
    parse_openai_chat_request,
    parse_responses_request,
)
from services.chat_gateway import (
    SSE_HEADERS,
    ZERO_USAGE,
    chat_chunk,
    chat_usage,
    execute_bridged_non_stream,
    pace_text,
    prepare_bridged_turn,
    sse_event,
    sse_json,
    sse_with_keepalive,
    stream_bridged_capture,
    usage_headers,
    want_usage,
)
from tool_bridge import parse_bridged_reply


def create_router(rt) -> tuple[APIRouter, dict]:
    router = APIRouter()

    @router.get("/healthz")
    def healthz():
        return {"status": "ok", "time": int(time.time())}

    @router.get("/readyz")
    def readyz():
        accs = [a for a in rt.store.list_accounts() if a.get("enabled", True)]
        return {
            "status": "ready" if accs else "no_account",
            "accounts": len(accs),
            "browser_running": bool(rt.engine.proc and rt.engine.proc.poll() is None),
        }

    @router.get("/v1/models")
    def models(_=Depends(rt.auth)):
        return {"object": "list", "data": rt.MODELS}

    @router.post("/v1/chat/completions")
    async def chat_completions(req: rt.ChatRequest, response: Response = None, _=Depends(rt.auth)):
        """OpenAI 兼容的对话接口 —— 各类智能体客户端都能接。"""
        if rt.CFG.tool_protocol:
            try:
                parsed = parse_openai_chat_request(req.model_dump())
            except ValueError as exc:
                raise HTTPException(400, str(exc))
            if not parsed.messages and not parsed.images:
                raise HTTPException(400, "messages cannot be empty")

            ctx = await asyncio.to_thread(prepare_bridged_turn, rt, parsed, req.model, timeout=req.timeout)
            cid = "chatcmpl-" + uuid.uuid4().hex[:24]
            created = int(time.time())
            want = want_usage(req.stream_options)

            if req.stream:
                def sync_stream():
                    try:
                        raw_out: list[str] = []
                        repair = (
                            rt._make_repair_runner(
                                ctx.acc,
                                ctx.timeout,
                                ctx.meta,
                                fallback_prompt=ctx.fallback_prompt,
                                request_id=ctx.request_id,
                            )
                            if parsed.tools
                            else None
                        )
                        fresh_retry = (
                            rt._make_fresh_retry_runner(
                                parsed, ctx.acc, ctx.timeout, ctx.meta, ref_images=ctx.ref_images
                            )
                            if ctx.request_id and hasattr(rt, "_make_fresh_retry_runner")
                            else None
                        )
                        result_out: dict = {}
                        yield from iter_openai_chat_sse(
                            cid,
                            created,
                            ctx.model,
                            stream_bridged_capture(rt, ctx, raw_out),
                            parsed.tools,
                            parsed.tool_choice,
                            want,
                            ctx.prompt_tokens,
                            ctx.est_fn,
                            repair_runner=repair,
                            result_out=result_out,
                            request_id=ctx.request_id,
                            fresh_retry_runner=fresh_retry,
                        )
                        final_parsed = result_out.get("parsed") or parse_bridged_reply(
                            "".join(raw_out), parsed.tools, tool_choice=parsed.tool_choice, request_id=ctx.request_id
                        )
                        rt._record_thread_turn(
                            ctx.acc_id,
                            ctx.meta,
                            ctx.sys_h,
                            ctx.tools_h,
                            ctx.msg_hashes,
                            final_parsed,
                            tools_active=bool(ctx.request_id),
                        )
                        rt.store.mark(ctx.meta.get("account_id") or ctx.acc_id, True, "")
                    except rt.MuseAuthError as exc:
                        rt.store.mark(ctx.meta.get("account_id") or ctx.acc_id, False, str(exc))
                        yield sse_json({"error": {"message": str(exc), "type": "auth_error", "code": 401}})
                    except rt.MuseGenerationError as exc:
                        rt.store.mark(ctx.meta.get("account_id") or ctx.acc_id, True, f"Assistant timeout: {str(exc)[:60]}")
                        yield sse_json({"error": {"message": str(exc), "type": "server_error", "code": 502}})
                    except Exception as exc:
                        yield sse_json({"error": {"message": f"Internal error: {exc}", "type": "server_error", "code": 500}})

                return StreamingResponse(
                    sse_with_keepalive(sync_stream()),
                    media_type="text/event-stream",
                    headers=usage_headers(rt.CFG, SSE_HEADERS),
                )

            try:
                raw_text, parsed_res = await asyncio.to_thread(execute_bridged_non_stream, rt, ctx)
            except rt.MuseAuthError as exc:
                raise HTTPException(401, str(exc))
            except rt.MuseGenerationError as exc:
                raise HTTPException(502, str(exc))

            rt._record_thread_turn(
                ctx.acc_id,
                ctx.meta,
                ctx.sys_h,
                ctx.tools_h,
                ctx.msg_hashes,
                parsed_res,
                tools_active=bool(ctx.request_id),
            )
            usage = chat_usage(rt.CFG, ctx.prompt, raw_text)
            if response is not None:
                response.headers.update(usage_headers(rt.CFG))
            return format_openai_chat_response(cid, created, ctx.model, parsed_res, usage)

        prompt = rt.build_chat_prompt(req.messages) or (req.prompt or "").strip()
        if not prompt:
            raise HTTPException(400, "messages cannot be empty")

        model = rt.resolve_model(req.model, default="muse-spark")
        timeout = int(req.timeout or rt.CFG.chat_timeout)
        acc = rt.store.pick_account(rotate=True)
        if not acc:
            raise HTTPException(400, "No available account; please import cookies on the Admin page first")

        cid = "chatcmpl-" + uuid.uuid4().hex[:24]
        created = int(time.time())
        acc_id, cookies, expires = acc["id"], acc["cookies"], acc.get("cookies_exp")

        if req.stream:
            def sync_stream_legacy():
                try:
                    yield sse_json(chat_chunk(cid, created, model, {"role": "assistant"}))
                    raw_out: list[str] = []

                    def _tee(gen):
                        for piece in gen:
                            raw_out.append(piece)
                            yield piece

                    stream_gen = _tee(rt.safe_chat_stream(cookies, prompt, expires, timeout, account_id=acc_id))
                    for chunk in stream_gen:
                        for piece in pace_text(chunk):
                            yield sse_json(chat_chunk(cid, created, model, {"content": piece}))
                    yield sse_json(chat_chunk(cid, created, model, {}, finish="stop"))
                    if want_usage(req.stream_options):
                        yield sse_json({
                            "id": cid,
                            "object": "chat.completion.chunk",
                            "created": created,
                            "model": model,
                            "choices": [],
                            "usage": chat_usage(rt.CFG, prompt, "".join(raw_out)),
                        })
                    yield "data: [DONE]\n\n"
                    rt.store.mark(acc_id, True, "")
                except rt.MuseAuthError as exc:
                    rt.store.mark(acc_id, False, str(exc))
                    yield sse_json({"error": {"message": str(exc), "type": "auth_error", "code": 401}})
                except rt.MuseGenerationError as exc:
                    rt.store.mark(acc_id, True, f"Assistant timeout: {str(exc)[:60]}")
                    try:
                        rt.engine.reset_thread()
                    except Exception:
                        pass
                    yield sse_json({"error": {"message": str(exc), "type": "server_error", "code": 502}})
                except Exception as exc:
                    yield sse_json({"error": {"message": f"Internal error: {exc}", "type": "server_error", "code": 500}})

            return StreamingResponse(
                sync_stream_legacy(),
                media_type="text/event-stream",
                headers=usage_headers(rt.CFG, SSE_HEADERS),
            )

        def run() -> str:
            return "".join(rt.safe_chat_stream(cookies, prompt, expires, timeout, account_id=acc_id))

        try:
            text = await asyncio.to_thread(run)
        except rt.MuseAuthError as exc:
            raise HTTPException(401, str(exc))
        except rt.MuseGenerationError as exc:
            raise HTTPException(502, str(exc))

        usage = chat_usage(rt.CFG, prompt, text)
        if response is not None:
            response.headers.update(usage_headers(rt.CFG))
        return {
            "id": cid,
            "object": "chat.completion",
            "created": created,
            "model": model,
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": text}}],
            "usage": usage,
        }

    def _responses_messages(req: rt.ResponsesRequest) -> list[rt.ChatMessage]:
        """把 Responses API 的 instructions / input 归一成 messages。"""
        msgs: list[rt.ChatMessage] = []
        if req.instructions:
            msgs.append(rt.ChatMessage(role="system", content=req.instructions))
        inp = req.input
        if isinstance(inp, str):
            msgs.append(rt.ChatMessage(role="user", content=inp))
            return msgs
        if isinstance(inp, list):
            for item in inp:
                if isinstance(item, str):
                    msgs.append(rt.ChatMessage(role="user", content=item))
                    continue
                if not isinstance(item, dict):
                    continue
                itype = item.get("type")
                if item.get("role"):
                    msgs.append(rt.ChatMessage(role=item["role"], content=item.get("content")))
                elif itype == "input_text":
                    msgs.append(rt.ChatMessage(role="user", content=item.get("text")))
                elif itype == "function_call_output":
                    msgs.append(rt.ChatMessage(role="user", content="【工具执行结果】\n" + str(item.get("output") or "")))
                elif itype == "function_call":
                    msgs.append(rt.ChatMessage(role="assistant", content="【请求调用工具】" + str(item.get("name") or "")))
        return msgs

    @router.post("/v1/responses")
    async def responses_api(req: rt.ResponsesRequest, response: Response = None, _=Depends(rt.auth)):
        """OpenAI Responses API —— 新版 Codex 默认走这个端点。"""
        if rt.CFG.tool_protocol:
            try:
                parsed = parse_responses_request(req.model_dump())
            except ValueError as exc:
                raise HTTPException(400, str(exc))
            if not parsed.messages and not parsed.images:
                raise HTTPException(400, "input cannot be empty")

            ctx = await asyncio.to_thread(prepare_bridged_turn, rt, parsed, req.model, timeout=req.timeout)
            rid = "resp_" + uuid.uuid4().hex[:24]
            mid = "msg_" + uuid.uuid4().hex[:24]
            created = int(time.time())

            if req.stream:
                def sync_stream():
                    try:
                        raw_out: list[str] = []
                        repair = (
                            rt._make_repair_runner(
                                ctx.acc,
                                ctx.timeout,
                                ctx.meta,
                                fallback_prompt=ctx.fallback_prompt,
                                request_id=ctx.request_id,
                            )
                            if parsed.tools
                            else None
                        )
                        fresh_retry = (
                            rt._make_fresh_retry_runner(
                                parsed, ctx.acc, ctx.timeout, ctx.meta, ref_images=ctx.ref_images
                            )
                            if ctx.request_id and hasattr(rt, "_make_fresh_retry_runner")
                            else None
                        )
                        result_out: dict = {}
                        yield from iter_responses_sse(
                            rid,
                            mid,
                            created,
                            ctx.model,
                            stream_bridged_capture(rt, ctx, raw_out),
                            parsed.tools,
                            parsed.tool_choice,
                            ctx.prompt_tokens,
                            ctx.est_fn,
                            repair_runner=repair,
                            result_out=result_out,
                            request_id=ctx.request_id,
                            fresh_retry_runner=fresh_retry,
                        )
                        final_parsed = result_out.get("parsed") or parse_bridged_reply(
                            "".join(raw_out), parsed.tools, tool_choice=parsed.tool_choice, request_id=ctx.request_id
                        )
                        rt.log.info(
                            "%s done: reuse=%s raw_len=%d tool_calls=%d repair=%s",
                            parsed.protocol,
                            bool(ctx.reuse_url),
                            len(result_out.get("raw_total", "")) or sum(len(x) for x in raw_out),
                            len(final_parsed.tool_calls or []),
                            bool(final_parsed.repair_error),
                        )
                        rt._record_thread_turn(
                            ctx.acc_id,
                            ctx.meta,
                            ctx.sys_h,
                            ctx.tools_h,
                            ctx.msg_hashes,
                            final_parsed,
                            response_id=rid,
                            tools_active=bool(ctx.request_id),
                        )
                    except Exception as exc:  # noqa: BLE001
                        rt.log.warning("responses stream failed: %s", exc)
                        yield sse_event("response.failed", {
                            "type": "response.failed",
                            "response": {
                                "id": rid,
                                "object": "response",
                                "created_at": created,
                                "status": "failed",
                                "model": ctx.model,
                                "error": {
                                    "code": "auth_error" if isinstance(exc, rt.MuseAuthError) else "server_error",
                                    "message": str(exc),
                                },
                                "output": [],
                                "usage": ZERO_USAGE,
                            },
                        })

                return StreamingResponse(
                    sse_with_keepalive(sync_stream()),
                    media_type="text/event-stream",
                    headers=usage_headers(rt.CFG, SSE_HEADERS),
                )

            try:
                raw_text, parsed_res = await asyncio.to_thread(execute_bridged_non_stream, rt, ctx)
            except rt.MuseAuthError as exc:
                raise HTTPException(401, str(exc))
            except rt.MuseGenerationError as exc:
                raise HTTPException(502, str(exc))

            rt._record_thread_turn(
                ctx.acc_id,
                ctx.meta,
                ctx.sys_h,
                ctx.tools_h,
                ctx.msg_hashes,
                parsed_res,
                response_id=rid,
                tools_active=bool(ctx.request_id),
            )
            out_tokens = ctx.est_fn(raw_text)
            if response is not None:
                response.headers.update(usage_headers(rt.CFG))
            return format_responses_envelope(
                rid, mid, created, ctx.model, parsed_res, "completed", ctx.prompt_tokens, out_tokens
            )

        prompt = rt.build_chat_prompt(_responses_messages(req))
        if not prompt:
            raise HTTPException(400, "input cannot be empty")

        model = rt.resolve_model(req.model, default="muse-spark")
        timeout = int(req.timeout or rt.CFG.chat_timeout)
        acc = rt.store.pick_account(rotate=True)
        if not acc:
            raise HTTPException(400, "No available account; please import cookies on the Admin page first")

        rid = "resp_" + uuid.uuid4().hex[:24]
        mid = "msg_" + uuid.uuid4().hex[:24]
        created = int(time.time())
        acc_id, cookies, expires = acc["id"], acc["cookies"], acc.get("cookies_exp")

        def envelope(status: str, text: str = "") -> dict:
            done = status == "completed"
            u = chat_usage(rt.CFG, prompt, text) if done else ZERO_USAGE
            return {
                "id": rid,
                "object": "response",
                "created_at": created,
                "status": status,
                "model": model,
                "output": [{
                    "type": "message",
                    "id": mid,
                    "role": "assistant",
                    "status": "completed" if done else "in_progress",
                    "content": ([{"type": "output_text", "text": text, "annotations": []}] if text else []),
                }],
                "usage": {
                    "input_tokens": u["prompt_tokens"],
                    "output_tokens": u["completion_tokens"],
                    "total_tokens": u["total_tokens"],
                },
            }

        if req.stream:
            def sync_stream_legacy():
                try:
                    yield sse_event("response.created", {"type": "response.created", "response": envelope("in_progress")})
                    yield sse_event("response.output_item.added", {
                        "type": "response.output_item.added",
                        "output_index": 0,
                        "item": {"id": mid, "type": "message", "role": "assistant", "status": "in_progress", "content": []},
                    })
                    yield sse_event("response.content_part.added", {
                        "type": "response.content_part.added",
                        "item_id": mid,
                        "output_index": 0,
                        "content_index": 0,
                        "part": {"type": "output_text", "text": "", "annotations": []},
                    })
                    full = ""
                    for chunk in rt.safe_chat_stream(cookies, prompt, expires, timeout, account_id=acc_id):
                        full += chunk
                        yield sse_event("response.output_text.delta", {
                            "type": "response.output_text.delta",
                            "item_id": mid,
                            "output_index": 0,
                            "content_index": 0,
                            "delta": chunk,
                        })
                    yield sse_event("response.output_text.done", {
                        "type": "response.output_text.done",
                        "item_id": mid,
                        "output_index": 0,
                        "content_index": 0,
                        "text": full,
                    })
                    yield sse_event("response.output_item.done", {
                        "type": "response.output_item.done",
                        "output_index": 0,
                        "item": {
                            "id": mid,
                            "type": "message",
                            "role": "assistant",
                            "status": "completed",
                            "content": [{"type": "output_text", "text": full, "annotations": []}],
                        },
                    })
                    yield sse_event("response.completed", {"type": "response.completed", "response": envelope("completed", full)})
                except Exception as exc:  # noqa: BLE001
                    rt.log.warning("responses stream failed: %s", exc)
                    failed_resp = envelope("failed")
                    failed_resp["error"] = {
                        "code": "auth_error" if isinstance(exc, rt.MuseAuthError) else "server_error",
                        "message": str(exc),
                    }
                    yield sse_event("response.failed", {"type": "response.failed", "response": failed_resp})

            return StreamingResponse(
                sync_stream_legacy(),
                media_type="text/event-stream",
                headers=usage_headers(rt.CFG, SSE_HEADERS),
            )

        def run() -> str:
            return "".join(rt.safe_chat_stream(cookies, prompt, expires, timeout, account_id=acc_id))

        try:
            text = await asyncio.to_thread(run)
        except rt.MuseAuthError as exc:
            raise HTTPException(401, str(exc))
        except rt.MuseGenerationError as exc:
            raise HTTPException(502, str(exc))

        if response is not None:
            response.headers.update(usage_headers(rt.CFG))
        return envelope("completed", text)

    exports = {
        "healthz": healthz,
        "readyz": readyz,
        "models": models,
        "chat_completions": chat_completions,
        "responses_api": responses_api,
        "_responses_messages": _responses_messages,
    }
    return router, exports
