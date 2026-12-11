"""Multi-protocol adapters for Anthropic Messages, OpenAI Responses, and OpenAI Chat Completions."""
from __future__ import annotations

from dataclasses import dataclass
import json
import logging
from typing import Any, Callable, Iterable

from services.chat_gateway import estimate_tokens

log = logging.getLogger("muse2api")
from tool_bridge import (
    BRIDGE_REFUSAL_REPAIR_REASON,
    CanonicalMessage,
    CanonicalTool,
    CanonicalToolCall,
    ParsedToolResult,
    StreamPrefixGate,
    looks_like_bridge_refusal,
    looks_like_narration_without_tool,
    normalize_tools,
    parse_bridged_reply,
    tools_enabled,
)

MAX_CHAT_IMAGES = 10


@dataclass
class ParsedClientRequest:
    protocol: str
    model: str
    system_text: str
    messages: list[CanonicalMessage]
    tools: list[CanonicalTool]
    tool_choice: Any
    images: list[str]
    previous_response_id: str | None = None


def _add_image(images: list[str], url: str) -> None:
    if not url:
        return
    if len(images) >= MAX_CHAT_IMAGES:
        images.pop(0)
    images.append(url)


def _extract_anthropic_blocks(
    raw_content: Any,
    images: list[str],
) -> tuple[str, list[CanonicalToolCall], list[tuple[str, str]]]:
    """Return (plain_text, tool_uses, tool_results[(tool_use_id, text)])."""
    if isinstance(raw_content, str):
        return raw_content, [], []
    if not isinstance(raw_content, list):
        return "", [], []

    texts: list[str] = []
    tool_uses: list[CanonicalToolCall] = []
    tool_results: list[tuple[str, str]] = []

    for block in raw_content:
        if isinstance(block, str):
            texts.append(block)
            continue
        if not isinstance(block, dict):
            continue
        btype = str(block.get("type") or "").strip().lower()
        if btype == "text":
            t = block.get("text")
            if t is not None:
                texts.append(str(t))
        elif btype == "image":
            src = block.get("source") if isinstance(block.get("source"), dict) else {}
            stype = str(src.get("type") or "").strip().lower()
            if stype == "base64":
                mime = str(src.get("media_type") or "image/png")
                data = str(src.get("data") or "")
                _add_image(images, f"data:{mime};base64,{data}")
            elif stype == "url" and src.get("url"):
                _add_image(images, str(src["url"]))
            else:
                raise ValueError("Unsupported Anthropic image source type; expected 'base64' or 'url'")
        elif btype == "tool_use":
            cid = str(block.get("id") or "")
            name = str(block.get("name") or "")
            inp = block.get("input") if isinstance(block.get("input"), dict) else {}
            tool_uses.append(CanonicalToolCall(id=cid, name=name, arguments=inp, kind="function"))
        elif btype == "tool_result":
            tuid = str(block.get("tool_use_id") or "")
            sub = block.get("content")
            if isinstance(sub, str):
                tool_results.append((tuid, sub, []))
            elif isinstance(sub, list):
                sub_imgs: list[str] = []
                sub_t, _, _ = _extract_anthropic_blocks(sub, sub_imgs)
                for u in sub_imgs:
                    _add_image(images, u)
                tool_results.append((tuid, sub_t, sub_imgs))
            elif sub is not None:
                tool_results.append((tuid, json.dumps(sub, ensure_ascii=False), []))
            else:
                tool_results.append((tuid, "", []))
        elif btype in {"thinking", "redacted_thinking"}:
            continue
        else:
            raise ValueError(
                f"Unsupported content block type '{btype or 'unknown'}' in v1; "
                "only text, image, tool_use, and tool_result are supported"
            )
    return "\n".join(t for t in texts if t), tool_uses, tool_results


def parse_anthropic_request(req_dict: dict) -> ParsedClientRequest:
    sys_raw = req_dict.get("system")
    sys_parts: list[str] = []
    if isinstance(sys_raw, str):
        sys_parts.append(sys_raw)
    elif isinstance(sys_raw, list):
        for item in sys_raw:
            if isinstance(item, str):
                sys_parts.append(item)
            elif isinstance(item, dict) and item.get("text"):
                sys_parts.append(str(item["text"]))
    system_text = "\n".join(sys_parts).strip()

    images: list[str] = []
    messages: list[CanonicalMessage] = []
    tool_id_to_name: dict[str, str] = {}

    for m in req_dict.get("messages") or []:
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "user").strip().lower()
        msg_imgs: list[str] = []
        text, tool_uses, tool_results = _extract_anthropic_blocks(m.get("content"), msg_imgs)
        for u in msg_imgs:
            _add_image(images, u)
        for tc in tool_uses:
            if tc.id and tc.name:
                tool_id_to_name[tc.id] = tc.name
        if role == "assistant":
            if text or tool_uses or msg_imgs:
                messages.append(CanonicalMessage(role="assistant", text=text, tool_calls=tool_uses, images=msg_imgs))
        else:
            if text or (msg_imgs and not tool_results):
                messages.append(CanonicalMessage(role="user", text=text, images=[] if tool_results else msg_imgs))
            for tuid, res_text, res_imgs in tool_results:
                messages.append(
                    CanonicalMessage(
                        role="tool",
                        text=res_text,
                        tool_call_id=tuid,
                        tool_name=tool_id_to_name.get(tuid, "tool"),
                        images=res_imgs,
                    )
                )

    tools = normalize_tools(req_dict.get("tools"), protocol="anthropic")
    return ParsedClientRequest(
        protocol="anthropic",
        model=str(req_dict.get("model") or "claude-sonnet-4-5"),
        system_text=system_text,
        messages=messages,
        tools=tools,
        tool_choice=req_dict.get("tool_choice"),
        images=images,
    )


def estimate_anthropic_input_tokens(req_dict: dict) -> int:
    total_chars = 0
    sys_raw = req_dict.get("system")
    if isinstance(sys_raw, str):
        total_chars += len(sys_raw)
    elif isinstance(sys_raw, list):
        total_chars += sum(len(json.dumps(x, ensure_ascii=False)) for x in sys_raw)

    image_count = 0
    for m in req_dict.get("messages") or []:
        if not isinstance(m, dict):
            continue
        content = m.get("content")
        if isinstance(content, str):
            total_chars += len(content)
        elif isinstance(content, list):
            for b in content:
                if isinstance(b, dict) and b.get("type") == "image":
                    image_count += 1
                else:
                    total_chars += len(json.dumps(b, ensure_ascii=False))
    if req_dict.get("tools"):
        total_chars += len(json.dumps(req_dict["tools"], ensure_ascii=False))
    return estimate_tokens("x" * total_chars) + image_count * 1000


def _parse_removed_tools_notice(
    text: str,
    removed_namespaces: set[str],
    removed_tools: set[str],
) -> None:
    if "no longer available" not in text:
        return
    section: str | None = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            section = None
            continue
        low = line.lower()
        if "namespaces are no longer available" in low:
            section = "ns"
            continue
        if "tools are no longer available" in low:
            section = "tool"
            continue
        if line.startswith("- ") and section:
            name = line[2:].strip()
            if name:
                if section == "ns":
                    removed_namespaces.add(name)
                else:
                    removed_tools.add(name)


def _mark_redefined_tools(
    added: list[dict],
    removed_namespaces: set[str],
    removed_tools: set[str],
    parent_ns: str | None = None,
) -> None:
    for item in added:
        if not isinstance(item, dict):
            continue
        ttype = str(item.get("type") or "").strip().lower()
        if ttype == "namespace":
            ns = str(item.get("name") or "").strip()
            if ns:
                removed_namespaces.discard(ns)
            sub = item.get("tools")
            if isinstance(sub, list):
                _mark_redefined_tools(sub, removed_namespaces, removed_tools, ns or parent_ns)
            continue
        fn = item.get("function") if isinstance(item.get("function"), dict) else item
        raw_name = str(fn.get("name") or "").strip()
        if not raw_name:
            continue
        eff_ns = parent_ns or "functions"
        removed_tools.discard(raw_name)
        removed_tools.discard(f"{eff_ns}.{raw_name}")
        if eff_ns == "functions":
            removed_namespaces.discard("functions")


def parse_responses_request(req_dict: dict) -> ParsedClientRequest:
    system_text = str(req_dict.get("instructions") or "").strip()
    images: list[str] = []
    messages: list[CanonicalMessage] = []
    call_id_to_name: dict[str, str] = {}
    raw_tools: list[dict] = list(req_dict.get("tools") or [])
    removed_namespaces: set[str] = set()
    removed_tools: set[str] = set()

    inp = req_dict.get("input")
    if isinstance(inp, str):
        if inp.strip():
            messages.append(CanonicalMessage(role="user", text=inp))
    elif isinstance(inp, list):
        for item in inp:
            if isinstance(item, str):
                messages.append(CanonicalMessage(role="user", text=item))
                continue
            if not isinstance(item, dict):
                continue
            itype = str(item.get("type") or "").strip().lower()
            if itype == "additional_tools":
                added = item.get("tools") or []
                if isinstance(added, list):
                    raw_tools.extend(added)
                    _mark_redefined_tools(added, removed_namespaces, removed_tools)
                continue
            if item.get("role") and itype in {"", "message"}:
                role = str(item["role"]).strip().lower()
                if role in {"system", "developer"}:
                    msg_imgs: list[str] = []
                    txt = _extract_oa_content(item.get("content"), msg_imgs)
                    for u in msg_imgs:
                        _add_image(images, u)
                    if txt:
                        _parse_removed_tools_notice(txt, removed_namespaces, removed_tools)
                    if not messages:
                        if txt:
                            system_text = f"{system_text}\n\n{txt}".strip() if system_text else txt
                    elif txt or msg_imgs:
                        messages.append(
                            CanonicalMessage(role="system", text=txt, images=msg_imgs)
                        )
                else:
                    msg_imgs: list[str] = []
                    txt = _extract_oa_content(item.get("content"), msg_imgs)
                    for u in msg_imgs:
                        _add_image(images, u)
                    if txt or msg_imgs:
                        messages.append(
                            CanonicalMessage(
                                role="assistant" if role == "assistant" else "user",
                                text=txt,
                                images=msg_imgs,
                            )
                        )
            elif itype == "input_text":
                messages.append(CanonicalMessage(role="user", text=str(item.get("text") or "")))
            elif itype == "input_image":
                url = item.get("image_url") or item.get("url")
                if isinstance(url, dict):
                    url = url.get("url")
                if url:
                    url_str = str(url)
                    _add_image(images, url_str)
                    messages.append(CanonicalMessage(role="user", text="", images=[url_str]))
            elif itype in {"function_call", "custom_tool_call"}:
                cid = str(item.get("call_id") or item.get("id") or "")
                name = str(item.get("name") or "")
                ns_raw = str(item.get("namespace") or "").strip()
                ns = None if ns_raw in {"", "functions"} else ns_raw
                call_id_to_name[cid] = f"{ns}.{name}" if ns else name
                if itype == "custom_tool_call":
                    args: dict | str = str(item.get("input") or "")
                    kind = "custom"
                else:
                    raw_args = item.get("arguments")
                    try:
                        args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
                    except Exception:
                        args = {"raw": str(raw_args or "")}
                    kind = "function"
                messages.append(
                    CanonicalMessage(
                        role="assistant",
                        tool_calls=[CanonicalToolCall(id=cid, name=name, arguments=args, kind=kind, namespace=ns)],
                    )
                )
            elif itype in {"function_call_output", "custom_tool_call_output"}:
                cid = str(item.get("call_id") or "")
                out = item.get("output")
                out_imgs: list[str] = []
                if isinstance(out, str):
                    out_str = out
                elif isinstance(out, list):
                    parts: list[str] = []
                    for blk in out:
                        if isinstance(blk, str):
                            parts.append(blk)
                        elif isinstance(blk, dict):
                            btype = str(blk.get("type") or "").strip().lower()
                            if btype in {"text", "input_text", "output_text"} and blk.get("text") is not None:
                                parts.append(str(blk["text"]))
                            elif btype in {"input_image", "image_url"}:
                                val = blk.get("image_url")
                                url = val.get("url") if isinstance(val, dict) else (val or blk.get("url"))
                                if url:
                                    url_str = str(url)
                                    out_imgs.append(url_str)
                                    _add_image(images, url_str)
                                parts.append("[image]")
                            else:
                                parts.append(json.dumps(blk, ensure_ascii=False))
                    out_str = "\n".join(p for p in parts if p)
                else:
                    out_str = json.dumps(out or "", ensure_ascii=False)
                messages.append(
                    CanonicalMessage(
                        role="tool",
                        text=out_str,
                        tool_call_id=cid,
                        tool_name=call_id_to_name.get(cid, "tool"),
                        images=out_imgs,
                    )
                )

    tools = normalize_tools(raw_tools, protocol="openai_responses")
    if removed_namespaces or removed_tools:
        tools = [
            t for t in tools
            if (t.namespace or "functions") not in removed_namespaces
            and t.name not in removed_tools
            and f"{t.namespace or 'functions'}.{t.raw_name}" not in removed_tools
        ]
    return ParsedClientRequest(
        protocol="openai_responses",
        model=str(req_dict.get("model") or "gpt-5-codex"),
        system_text=system_text,
        messages=messages,
        tools=tools,
        tool_choice=req_dict.get("tool_choice"),
        images=images,
        previous_response_id=req_dict.get("previous_response_id"),
    )


def _extract_oa_content(raw_content: Any, images: list[str]) -> str:
    if isinstance(raw_content, str):
        return raw_content
    if not isinstance(raw_content, list):
        return ""
    parts: list[str] = []
    for block in raw_content:
        if isinstance(block, str):
            parts.append(block)
            continue
        if not isinstance(block, dict):
            continue
        btype = str(block.get("type") or "").strip().lower()
        if btype in {"text", "input_text", "output_text"}:
            if block.get("text") is not None:
                parts.append(str(block["text"]))
        elif btype in {"image_url", "input_image"}:
            val = block.get("image_url")
            url = val.get("url") if isinstance(val, dict) else val
            if not url:
                url = block.get("url")
            if url:
                _add_image(images, str(url))
        else:
            raise ValueError(f"Unsupported content block type '{btype or 'unknown'}'")
    return "\n".join(p for p in parts if p)


def parse_openai_chat_request(req_dict: dict) -> ParsedClientRequest:
    sys_parts: list[str] = []
    images: list[str] = []
    messages: list[CanonicalMessage] = []
    tool_id_to_name: dict[str, str] = {}

    for m in req_dict.get("messages") or []:
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "user").strip().lower()
        msg_imgs: list[str] = []
        txt = _extract_oa_content(m.get("content"), msg_imgs)
        for u in msg_imgs:
            _add_image(images, u)
        if role in {"system", "developer"}:
            if not messages:
                if txt.strip():
                    sys_parts.append(txt.strip())
            elif txt or msg_imgs:
                messages.append(CanonicalMessage(role="system", text=txt, images=msg_imgs))
        elif role == "assistant":
            tcs: list[CanonicalToolCall] = []
            for raw_tc in m.get("tool_calls") or []:
                if not isinstance(raw_tc, dict):
                    continue
                fn = raw_tc.get("function") if isinstance(raw_tc.get("function"), dict) else {}
                cid = str(raw_tc.get("id") or "")
                name = str(fn.get("name") or "")
                if cid and name:
                    tool_id_to_name[cid] = name
                raw_args = fn.get("arguments")
                try:
                    args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
                except Exception:
                    args = {"raw": str(raw_args or "")}
                tcs.append(CanonicalToolCall(id=cid, name=name, arguments=args, kind="function"))
            if txt or tcs or msg_imgs:
                messages.append(CanonicalMessage(role="assistant", text=txt, tool_calls=tcs, images=msg_imgs))
        elif role == "tool":
            cid = str(m.get("tool_call_id") or "")
            messages.append(
                CanonicalMessage(
                    role="tool",
                    text=txt,
                    tool_call_id=cid,
                    tool_name=tool_id_to_name.get(cid, "tool"),
                    images=msg_imgs,
                )
            )
        else:
            if txt or msg_imgs:
                messages.append(CanonicalMessage(role="user", text=txt, images=msg_imgs))

    if not messages and req_dict.get("prompt"):
        messages.append(CanonicalMessage(role="user", text=str(req_dict["prompt"])))

    tools = normalize_tools(req_dict.get("tools"), protocol="openai_chat")
    return ParsedClientRequest(
        protocol="openai_chat",
        model=str(req_dict.get("model") or "muse-spark"),
        system_text="\n\n".join(sys_parts),
        messages=messages,
        tools=tools,
        tool_choice=req_dict.get("tool_choice"),
        images=images,
    )


def _sse_named(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _sse_data(data: dict) -> str:
    return f"data: {json.dumps(data, ensure_ascii=False)}\n\n"


def _consume_with_gate(
    raw_chunks: Iterable[str],
    tools: list[CanonicalTool],
    tool_choice: Any,
    repair_runner: Callable[[str, list[str]], str] | None,
    *,
    request_id: str | None = None,
    fresh_retry_runner: Callable[[], tuple[str, str]] | None = None,
):
    """Generator yielding safe live text strings and returning final (ParsedToolResult, raw_total_text)."""
    active_tools = tools_enabled(tools, tool_choice)
    strict = bool(active_tools and request_id)
    gate = StreamPrefixGate(tools_active=active_tools, strict_envelope=strict, request_id=request_id)
    raw_parts: list[str] = []
    emitted_parts: list[str] = []
    for chunk in raw_chunks:
        raw_parts.append(chunk)
        for piece in gate.feed(chunk):
            emitted_parts.append(piece)
            yield ("text", piece)

    emitted_any = bool(emitted_parts)
    tail, parsed = gate.finalize(tools, tool_choice=tool_choice, request_id=request_id)
    repair_reason = parsed.repair_error
    narration_nudge = False
    if active_tools and not parsed.tool_calls:
        if looks_like_bridge_refusal(parsed.text):
            narration_nudge = not strict
            repair_reason = BRIDGE_REFUSAL_REPAIR_REASON
        elif looks_like_narration_without_tool(parsed.text):
            narration_nudge = not strict
            repair_reason = (
                "You replied with only a progress/narration message without calling any tool. "
                "Do NOT narrate without emitting a tool call — output ONLY a single fenced JSON action to perform that step now."
            )
    if repair_reason and repair_runner is not None and active_tools:
        repaired_raw = repair_runner(repair_reason, [t.name for t in tools])
        raw_parts.append(repaired_raw)
        repaired = parse_bridged_reply(repaired_raw, tools, tool_choice=tool_choice, request_id=request_id)
        if repaired.tool_calls or (not repaired.repair_error and not looks_like_bridge_refusal(repaired.text)):
            parsed = repaired
            if not narration_nudge:
                tail = []
            if not parsed.tool_calls and parsed.text and not tail:
                if not emitted_any:
                    tail = [parsed.text]
                else:
                    already = "".join(emitted_parts)
                    if parsed.text != already:
                        sep = "\n\n" if already and not already.endswith("\n") else ""
                        tail = [sep + parsed.text]
                        parsed = ParsedToolResult(tool_calls=None, text=already + sep + parsed.text, repair_error=None)
        elif strict and not emitted_any and not tail:
            fallback_txt = (repaired.text or parsed.text or "").strip()
            if fallback_txt:
                parsed = ParsedToolResult(tool_calls=None, text=fallback_txt, repair_error=repaired.repair_error)
                tail = [fallback_txt]
    elif strict and not parsed.tool_calls and not emitted_any and not tail and parsed.text:
        tail = [parsed.text]

    # Stage 2: If Stage 1 still ended in a bridge refusal OR unresolved protocol error, rotate to a fresh thread / alternate account.
    if (
        active_tools
        and not parsed.tool_calls
        and (looks_like_bridge_refusal(parsed.text) or bool(parsed.repair_error))
        and fresh_retry_runner is not None
    ):
        try:
            fresh_raw, fresh_rid = fresh_retry_runner()
        except Exception as exc:  # noqa: BLE001
            log.warning("Bridge Stage-2 fresh-thread retry failed, keeping fallback reply: %s", exc)
            fresh_raw, fresh_rid = "", ""
        if fresh_raw:
            raw_parts.append(fresh_raw)
            fresh_parsed = parse_bridged_reply(fresh_raw, tools, tool_choice=tool_choice, request_id=fresh_rid)
            if fresh_parsed.tool_calls or (not fresh_parsed.repair_error and not looks_like_bridge_refusal(fresh_parsed.text)):
                if fresh_parsed.tool_calls:
                    parsed = fresh_parsed
                    tail = []
                elif not emitted_parts:
                    parsed = fresh_parsed
                    tail = [fresh_parsed.text] if fresh_parsed.text else []
                else:
                    already = "".join(emitted_parts)
                    if fresh_parsed.text and fresh_parsed.text != already:
                        sep = "\n\n" if already and not already.endswith("\n") else ""
                        tail = [sep + fresh_parsed.text]
                        parsed = ParsedToolResult(tool_calls=None, text=already + sep + fresh_parsed.text, repair_error=None)
                    else:
                        parsed = fresh_parsed
                        tail = []
            else:
                fallback_txt = (fresh_parsed.text or parsed.text or "").strip()
                parsed = ParsedToolResult(tool_calls=None, text=fallback_txt, repair_error=fresh_parsed.repair_error)
                if not emitted_parts:
                    tail = [fallback_txt] if fallback_txt else []
        elif not emitted_parts and not tail and parsed.text:
            tail = [parsed.text]

    for piece in tail:
        yield ("text", piece)
    yield ("done", (parsed, "".join(raw_parts)))


# ---- Anthropic formatters ----

def format_anthropic_message(
    msg_id: str,
    model: str,
    parsed_result: ParsedToolResult,
    input_tokens: int,
    output_tokens: int,
) -> dict:
    content: list[dict] = []
    if parsed_result.text:
        content.append({"type": "text", "text": parsed_result.text})
    if parsed_result.tool_calls:
        for tc in parsed_result.tool_calls:
            inp = tc.arguments if isinstance(tc.arguments, dict) else {"input": tc.arguments}
            content.append({"type": "tool_use", "id": tc.id, "name": tc.name, "input": inp})
        stop_reason = "tool_use"
    else:
        if not content:
            content.append({"type": "text", "text": ""})
        stop_reason = "end_turn"
    return {
        "id": msg_id,
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens},
    }


def iter_anthropic_sse(
    msg_id: str,
    model: str,
    raw_chunks: Iterable[str],
    tools: list[CanonicalTool],
    tool_choice: Any,
    input_tokens: int,
    estimate_fn: Callable[[str | None], int],
    repair_runner: Callable[[str, list[str]], str] | None = None,
    result_out: dict | None = None,
    *,
    request_id: str | None = None,
    fresh_retry_runner: Callable[[], tuple[str, str]] | None = None,
):
    yield _sse_named(
        "message_start",
        {
            "type": "message_start",
            "message": {
                "id": msg_id,
                "type": "message",
                "role": "assistant",
                "content": [],
                "model": model,
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": input_tokens, "output_tokens": 0},
            },
        },
    )

    block_idx = 0
    text_block_open = False
    streamed_text_parts: list[str] = []
    parsed: ParsedToolResult | None = None
    raw_total = ""

    for kind, payload in _consume_with_gate(
        raw_chunks,
        tools,
        tool_choice,
        repair_runner,
        request_id=request_id,
        fresh_retry_runner=fresh_retry_runner,
    ):
        if kind == "text":
            if not text_block_open:
                yield _sse_named(
                    "content_block_start",
                    {"type": "content_block_start", "index": block_idx, "content_block": {"type": "text", "text": ""}},
                )
                text_block_open = True
            streamed_text_parts.append(payload)
            yield _sse_named(
                "content_block_delta",
                {"type": "content_block_delta", "index": block_idx, "delta": {"type": "text_delta", "text": payload}},
            )
        else:
            parsed, raw_total = payload

    if text_block_open:
        yield _sse_named("content_block_stop", {"type": "content_block_stop", "index": block_idx})
        block_idx += 1

    if parsed and parsed.tool_calls:
        for tc in parsed.tool_calls:
            inp = tc.arguments if isinstance(tc.arguments, dict) else {"input": tc.arguments}
            yield _sse_named(
                "content_block_start",
                {
                    "type": "content_block_start",
                    "index": block_idx,
                    "content_block": {"type": "tool_use", "id": tc.id, "name": tc.name, "input": {}},
                },
            )
            yield _sse_named(
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "index": block_idx,
                    "delta": {"type": "input_json_delta", "partial_json": json.dumps(inp, ensure_ascii=False)},
                },
            )
            yield _sse_named("content_block_stop", {"type": "content_block_stop", "index": block_idx})
            block_idx += 1
        stop_reason = "tool_use"
    else:
        if not text_block_open:
            yield _sse_named(
                "content_block_start",
                {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
            )
            yield _sse_named("content_block_stop", {"type": "content_block_stop", "index": 0})
        stop_reason = "end_turn"

    if result_out is not None:
        result_out["raw_total"] = raw_total
        streamed_text = "".join(streamed_text_parts)
        if parsed is not None:
            if text_block_open and parsed.tool_calls and not parsed.text and streamed_text:
                result_out["parsed"] = ParsedToolResult(tool_calls=parsed.tool_calls, text=streamed_text)
            else:
                result_out["parsed"] = parsed
        else:
            result_out["parsed"] = ParsedToolResult(None, streamed_text)
    out_tokens = estimate_fn(raw_total)
    yield _sse_named(
        "message_delta",
        {
            "type": "message_delta",
            "delta": {"stop_reason": stop_reason, "stop_sequence": None},
            "usage": {"output_tokens": out_tokens},
        },
    )
    yield _sse_named("message_stop", {"type": "message_stop"})


# ---- OpenAI Responses formatters ----

def format_responses_envelope(
    resp_id: str,
    msg_id: str,
    created: int,
    model: str,
    parsed_result: ParsedToolResult,
    status: str,
    input_tokens: int,
    output_tokens: int,
) -> dict:
    output: list[dict] = []
    if parsed_result.text or not parsed_result.tool_calls:
        output.append(
            {
                "type": "message",
                "id": msg_id,
                "role": "assistant",
                "status": "completed" if status == "completed" else "in_progress",
                "content": ([{"type": "output_text", "text": parsed_result.text, "annotations": []}] if parsed_result.text else []),
            }
        )
    if parsed_result.tool_calls:
        for i, tc in enumerate(parsed_result.tool_calls):
            if tc.kind == "custom":
                item_id = f"ctc_{resp_id[-8:]}_{i}"
                item = {
                    "type": "custom_tool_call",
                    "id": item_id,
                    "call_id": tc.id,
                    "name": tc.name,
                    "input": tc.arguments if isinstance(tc.arguments, str) else json.dumps(tc.arguments, ensure_ascii=False),
                    "status": "completed",
                }
            else:
                item_id = f"fc_{resp_id[-8:]}_{i}"
                item = {
                    "type": "function_call",
                    "id": item_id,
                    "call_id": tc.id,
                    "name": tc.name,
                    "arguments": json.dumps(tc.arguments, ensure_ascii=False) if isinstance(tc.arguments, dict) else str(tc.arguments),
                    "status": "completed",
                }
            if tc.namespace and tc.namespace != "functions":
                item["namespace"] = tc.namespace
            output.append(item)
    return {
        "id": resp_id,
        "object": "response",
        "created_at": created,
        "status": status,
        "model": model,
        "output": output,
        "usage": {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
        },
    }


def iter_responses_sse(
    resp_id: str,
    msg_id: str,
    created: int,
    model: str,
    raw_chunks: Iterable[str],
    tools: list[CanonicalTool],
    tool_choice: Any,
    input_tokens: int,
    estimate_fn: Callable[[str | None], int],
    repair_runner: Callable[[str, list[str]], str] | None = None,
    result_out: dict | None = None,
    *,
    request_id: str | None = None,
    fresh_retry_runner: Callable[[], tuple[str, str]] | None = None,
):
    yield _sse_named(
        "response.created",
        {"type": "response.created", "response": format_responses_envelope(resp_id, msg_id, created, model, ParsedToolResult(None, ""), "in_progress", 0, 0)},
    )

    out_idx = 0
    msg_open = False
    full_text_parts: list[str] = []
    parsed: ParsedToolResult | None = None
    raw_total = ""

    for kind, payload in _consume_with_gate(
        raw_chunks,
        tools,
        tool_choice,
        repair_runner,
        request_id=request_id,
        fresh_retry_runner=fresh_retry_runner,
    ):
        if kind == "text":
            if not msg_open:
                yield _sse_named(
                    "response.output_item.added",
                    {
                        "type": "response.output_item.added",
                        "output_index": out_idx,
                        "item": {"id": msg_id, "type": "message", "role": "assistant", "status": "in_progress", "content": []},
                    },
                )
                yield _sse_named(
                    "response.content_part.added",
                    {
                        "type": "response.content_part.added",
                        "item_id": msg_id,
                        "output_index": out_idx,
                        "content_index": 0,
                        "part": {"type": "output_text", "text": "", "annotations": []},
                    },
                )
                msg_open = True
            full_text_parts.append(payload)
            yield _sse_named(
                "response.output_text.delta",
                {"type": "response.output_text.delta", "item_id": msg_id, "output_index": out_idx, "content_index": 0, "delta": payload},
            )
        else:
            parsed, raw_total = payload

    if msg_open:
        full_text = "".join(full_text_parts)
        yield _sse_named(
            "response.output_text.done",
            {"type": "response.output_text.done", "item_id": msg_id, "output_index": out_idx, "content_index": 0, "text": full_text},
        )
        yield _sse_named(
            "response.output_item.done",
            {
                "type": "response.output_item.done",
                "output_index": out_idx,
                "item": {"id": msg_id, "type": "message", "role": "assistant", "status": "completed", "content": [{"type": "output_text", "text": full_text, "annotations": []}]},
            },
        )
        out_idx += 1

    if parsed and parsed.tool_calls:
        for tc in parsed.tool_calls:
            if tc.kind == "custom":
                item_id = f"ctc_{resp_id[-8:]}_{out_idx}"
                inp_str = tc.arguments if isinstance(tc.arguments, str) else json.dumps(tc.arguments, ensure_ascii=False)
                item_base = {"id": item_id, "type": "custom_tool_call", "call_id": tc.id, "name": tc.name, "input": "", "status": "in_progress"}
                if tc.namespace and tc.namespace != "functions":
                    item_base["namespace"] = tc.namespace
                yield _sse_named("response.output_item.added", {"type": "response.output_item.added", "output_index": out_idx, "item": item_base})
                yield _sse_named(
                    "response.custom_tool_call_input.delta",
                    {"type": "response.custom_tool_call_input.delta", "item_id": item_id, "output_index": out_idx, "delta": inp_str},
                )
                yield _sse_named(
                    "response.output_item.done",
                    {"type": "response.output_item.done", "output_index": out_idx, "item": {**item_base, "input": inp_str, "status": "completed"}},
                )
            else:
                item_id = f"fc_{resp_id[-8:]}_{out_idx}"
                arg_str = json.dumps(tc.arguments, ensure_ascii=False) if isinstance(tc.arguments, dict) else str(tc.arguments)
                item_base = {"id": item_id, "type": "function_call", "call_id": tc.id, "name": tc.name, "arguments": "", "status": "in_progress"}
                if tc.namespace and tc.namespace != "functions":
                    item_base["namespace"] = tc.namespace
                yield _sse_named("response.output_item.added", {"type": "response.output_item.added", "output_index": out_idx, "item": item_base})
                yield _sse_named(
                    "response.function_call_arguments.delta",
                    {"type": "response.function_call_arguments.delta", "item_id": item_id, "output_index": out_idx, "delta": arg_str},
                )
                yield _sse_named(
                    "response.output_item.done",
                    {"type": "response.output_item.done", "output_index": out_idx, "item": {**item_base, "arguments": arg_str, "status": "completed"}},
                )
            out_idx += 1

    streamed_text = "".join(full_text_parts)
    if parsed is not None:
        if msg_open and parsed.tool_calls and not parsed.text and streamed_text:
            final_res = ParsedToolResult(tool_calls=parsed.tool_calls, text=streamed_text)
        else:
            final_res = parsed
    else:
        final_res = ParsedToolResult(None, streamed_text)
    if result_out is not None:
        result_out["parsed"] = final_res
        result_out["raw_total"] = raw_total
    out_tokens = estimate_fn(raw_total)
    yield _sse_named(
        "response.completed",
        {"type": "response.completed", "response": format_responses_envelope(resp_id, msg_id, created, model, final_res, "completed", input_tokens, out_tokens)},
    )


# ---- OpenAI Chat Completions formatters ----

def _to_openai_tool_calls(tool_calls: list[CanonicalToolCall]) -> list[dict]:
    return [
        {
            "id": tc.id,
            "type": "function",
            "function": {
                "name": tc.name,
                "arguments": json.dumps(tc.arguments, ensure_ascii=False) if isinstance(tc.arguments, dict) else str(tc.arguments),
            },
        }
        for tc in tool_calls
    ]


def format_openai_chat_response(
    cid: str,
    created: int,
    model: str,
    parsed_result: ParsedToolResult,
    usage: dict,
) -> dict:
    if parsed_result.tool_calls:
        return {
            "id": cid,
            "object": "chat.completion",
            "created": created,
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "tool_calls",
                    "message": {
                        "role": "assistant",
                        "content": parsed_result.text or None,
                        "tool_calls": _to_openai_tool_calls(parsed_result.tool_calls),
                    },
                }
            ],
            "usage": usage,
        }
    return {
        "id": cid,
        "object": "chat.completion",
        "created": created,
        "model": model,
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": parsed_result.text},
            }
        ],
        "usage": usage,
    }


def iter_openai_chat_sse(
    cid: str,
    created: int,
    model: str,
    raw_chunks: Iterable[str],
    tools: list[CanonicalTool],
    tool_choice: Any,
    want_usage: bool,
    prompt_tokens: int,
    estimate_fn: Callable[[str | None], int],
    repair_runner: Callable[[str, list[str]], str] | None = None,
    result_out: dict | None = None,
    *,
    request_id: str | None = None,
    fresh_retry_runner: Callable[[], tuple[str, str]] | None = None,
):
    yield _sse_data(
        {
            "id": cid,
            "object": "chat.completion.chunk",
            "created": created,
            "model": model,
            "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}],
        }
    )

    parsed: ParsedToolResult | None = None
    raw_total = ""
    streamed_text_parts: list[str] = []
    for kind, payload in _consume_with_gate(
        raw_chunks,
        tools,
        tool_choice,
        repair_runner,
        request_id=request_id,
        fresh_retry_runner=fresh_retry_runner,
    ):
        if kind == "text":
            streamed_text_parts.append(payload)
            yield _sse_data(
                {
                    "id": cid,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model,
                    "choices": [{"index": 0, "delta": {"content": payload}, "finish_reason": None}],
                }
            )
        else:
            parsed, raw_total = payload

    if parsed and parsed.tool_calls:
        oa_calls = _to_openai_tool_calls(parsed.tool_calls)
        head = [
            {"index": i, "id": c["id"], "type": "function", "function": {"name": c["function"]["name"], "arguments": ""}}
            for i, c in enumerate(oa_calls)
        ]
        body = [{"index": i, "function": {"arguments": c["function"]["arguments"]}} for i, c in enumerate(oa_calls)]
        yield _sse_data({"id": cid, "object": "chat.completion.chunk", "created": created, "model": model, "choices": [{"index": 0, "delta": {"tool_calls": head}, "finish_reason": None}]})
        yield _sse_data({"id": cid, "object": "chat.completion.chunk", "created": created, "model": model, "choices": [{"index": 0, "delta": {"tool_calls": body}, "finish_reason": None}]})
        yield _sse_data({"id": cid, "object": "chat.completion.chunk", "created": created, "model": model, "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]})
    else:
        yield _sse_data({"id": cid, "object": "chat.completion.chunk", "created": created, "model": model, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})

    if result_out is not None:
        result_out["raw_total"] = raw_total
        streamed_text = "".join(streamed_text_parts)
        if parsed is not None:
            if streamed_text and parsed.tool_calls and not parsed.text:
                result_out["parsed"] = ParsedToolResult(tool_calls=parsed.tool_calls, text=streamed_text)
            else:
                result_out["parsed"] = parsed
        else:
            result_out["parsed"] = ParsedToolResult(None, streamed_text)

    if want_usage:
        out_tokens = estimate_fn(raw_total)
        yield _sse_data(
            {
                "id": cid,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "choices": [],
                "usage": {
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": out_tokens,
                    "total_tokens": prompt_tokens + out_tokens,
                },
            }
        )
    yield "data: [DONE]\n\n"
