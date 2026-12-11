"""Anthropic Messages API routes: /v1/messages/count_tokens and /v1/messages."""
import asyncio
import json
import uuid

from fastapi import APIRouter, Body, Depends, HTTPException, Response
from fastapi.responses import StreamingResponse

from protocol_adapters import (
    estimate_anthropic_input_tokens,
    format_anthropic_message,
    iter_anthropic_sse,
    parse_anthropic_request,
)
from services.chat_gateway import (
    SSE_HEADERS,
    chat_usage,
    execute_bridged_non_stream,
    pace_text,
    prepare_bridged_turn,
    sse_event,
    sse_with_keepalive,
    stream_bridged_capture,
    usage_headers,
)
from tool_bridge import parse_bridged_reply


def create_router(rt) -> tuple[APIRouter, dict]:
    router = APIRouter()

    @router.post("/v1/messages/count_tokens")
    async def anthropic_count_tokens(payload: dict = Body(...), _=Depends(rt.auth)):
        return {"input_tokens": estimate_anthropic_input_tokens(payload)}

    @router.post("/v1/messages")
    async def anthropic_messages(req: rt.AnthropicMessagesRequest, response: Response = None, _=Depends(rt.auth)):
        """Anthropic Messages API 兼容端点。"""
        if rt.CFG.tool_protocol:
            try:
                parsed = parse_anthropic_request(req.model_dump())
            except ValueError as exc:
                raise HTTPException(400, str(exc))
            if not parsed.messages and not parsed.images:
                raise HTTPException(400, "messages cannot be empty")

            ctx = await asyncio.to_thread(prepare_bridged_turn, rt, parsed, req.model)
            msg_id = "msg_" + uuid.uuid4().hex[:24]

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
                        yield from iter_anthropic_sse(
                            msg_id,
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
                        rt._record_thread_turn(
                            ctx.acc_id,
                            ctx.meta,
                            ctx.sys_h,
                            ctx.tools_h,
                            ctx.msg_hashes,
                            final_parsed,
                            tools_active=bool(ctx.request_id),
                        )
                    except rt.MuseAuthError as exc:
                        yield sse_event("error", {"type": "error", "error": {"type": "authentication_error", "message": str(exc)}})
                    except rt.MuseGenerationError as exc:
                        yield sse_event("error", {"type": "error", "error": {"type": "api_error", "message": str(exc)}})
                    except Exception as exc:  # noqa: BLE001
                        rt.log.warning("anthropic messages stream failed: %s", exc)
                        yield sse_event("error", {"type": "error", "error": {"type": "api_error", "message": str(exc)}})

                return StreamingResponse(
                    sse_with_keepalive(sync_stream()),
                    media_type="text/event-stream; charset=utf-8",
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
            out_tokens = ctx.est_fn(raw_text)
            if response is not None:
                response.headers.update(usage_headers(rt.CFG))
            return format_anthropic_message(msg_id, ctx.model, parsed_res, ctx.prompt_tokens, out_tokens)

        system_text = ""
        if isinstance(req.system, str):
            system_text = req.system.strip()
        elif isinstance(req.system, list):
            parts = []
            for item in req.system:
                if isinstance(item, dict) and item.get("text"):
                    parts.append(str(item["text"]))
                elif isinstance(item, str):
                    parts.append(item)
            system_text = "\n".join(parts).strip()

        turns = []
        for m in req.messages:
            role = (m.get("role") or "").strip().lower()
            content = m.get("content")
            text = ""
            if isinstance(content, str):
                text = content
            elif isinstance(content, list):
                text_blocks = []
                for block in content:
                    if isinstance(block, dict):
                        if block.get("type") == "text":
                            text_blocks.append(str(block.get("text") or ""))
                        elif block.get("type") == "tool_result":
                            content_sub = block.get("content")
                            if isinstance(content_sub, list):
                                sub_texts = [str(x.get("text") or "") for x in content_sub if isinstance(x, dict)]
                                text_blocks.append("【工具结果】\n" + "\n".join(sub_texts))
                            else:
                                text_blocks.append("【工具结果】\n" + str(content_sub or ""))
                        elif block.get("type") == "tool_use":
                            text_blocks.append(f"【调用工具 {block.get('name')}】: {json.dumps(block.get('input') or {}, ensure_ascii=False)}")
                    elif isinstance(block, str):
                        text_blocks.append(block)
                text = "\n".join(text_blocks)
            if text.strip():
                turns.append((role, text.strip()))

        full_parts = []
        if system_text:
            full_parts.append(f"【系统设定】\n{system_text}\n")
        for r, t in turns:
            r_name = "User" if r == "user" else "Assistant"
            full_parts.append(f"{r_name}: {t}")
        prompt = "\n\n".join(full_parts)
        if not turns or not prompt:
            raise HTTPException(400, "messages cannot be empty")

        model = rt.resolve_model(req.model, default="muse-spark")
        acc = rt.store.pick_account(rotate=True)
        if not acc:
            raise HTTPException(400, "No available account; please import cookies on the Admin page first")

        msg_id = "msg_" + uuid.uuid4().hex[:24]
        acc_id, cookies, expires = acc["id"], acc["cookies"], acc.get("cookies_exp")
        timeout = int(rt.CFG.chat_timeout)

        if req.stream:
            def sync_stream_legacy():
                try:
                    start_usage = chat_usage(rt.CFG, prompt, "")
                    yield sse_event("message_start", {
                        "type": "message_start",
                        "message": {
                            "id": msg_id,
                            "type": "message",
                            "role": "assistant",
                            "content": [],
                            "model": model,
                            "stop_reason": None,
                            "stop_sequence": None,
                            "usage": {
                                "input_tokens": start_usage["prompt_tokens"],
                                "output_tokens": 0,
                            },
                        },
                    })
                    yield sse_event("content_block_start", {
                        "type": "content_block_start",
                        "index": 0,
                        "content_block": {"type": "text", "text": ""},
                    })
                    raw_out: list[str] = []
                    for chunk in rt.safe_chat_stream(cookies, prompt, expires, timeout, account_id=acc_id):
                        raw_out.append(chunk)
                        for piece in pace_text(chunk):
                            yield sse_event("content_block_delta", {
                                "type": "content_block_delta",
                                "index": 0,
                                "delta": {"type": "text_delta", "text": piece},
                            })
                    yield sse_event("content_block_stop", {"type": "content_block_stop", "index": 0})
                    final_usage = chat_usage(rt.CFG, prompt, "".join(raw_out))
                    yield sse_event("message_delta", {
                        "type": "message_delta",
                        "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                        "usage": {"output_tokens": final_usage["completion_tokens"]},
                    })
                    yield sse_event("message_stop", {"type": "message_stop"})
                except rt.MuseAuthError as exc:
                    yield sse_event("error", {"type": "error", "error": {"type": "authentication_error", "message": str(exc)}})
                except rt.MuseGenerationError as exc:
                    yield sse_event("error", {"type": "error", "error": {"type": "api_error", "message": str(exc)}})
                except Exception as exc:  # noqa: BLE001
                    rt.log.warning("anthropic messages stream failed: %s", exc)
                    yield sse_event("error", {"type": "error", "error": {"type": "api_error", "message": str(exc)}})

            return StreamingResponse(
                sync_stream_legacy(),
                media_type="text/event-stream; charset=utf-8",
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
            "id": msg_id,
            "type": "message",
            "role": "assistant",
            "model": model,
            "content": [{"type": "text", "text": text}],
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": {
                "input_tokens": usage["prompt_tokens"],
                "output_tokens": usage["completion_tokens"],
            },
        }

    exports = {
        "anthropic_count_tokens": anthropic_count_tokens,
        "anthropic_messages": anthropic_messages,
    }
    return router, exports
