"""Unified Tool-Calling Bridge for Muse.ai across Anthropic, OpenAI Responses, and Chat Completions."""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import re
from typing import Any, Literal
import uuid


@dataclass
class CanonicalTool:
    name: str
    description: str = ""
    parameters: dict = field(default_factory=lambda: {"type": "object", "properties": {}})
    kind: Literal["function", "custom"] = "function"
    namespace: str | None = None
    raw_name: str = ""

    def __post_init__(self) -> None:
        if not self.raw_name:
            self.raw_name = self.name


@dataclass
class CanonicalToolCall:
    id: str
    name: str
    arguments: dict | str
    kind: Literal["function", "custom"] = "function"
    namespace: str | None = None


@dataclass
class CanonicalMessage:
    role: Literal["system", "user", "assistant", "tool"]
    text: str = ""
    tool_calls: list[CanonicalToolCall] = field(default_factory=list)
    tool_call_id: str | None = None
    tool_name: str | None = None
    images: list[str] = field(default_factory=list)


@dataclass
class ParsedToolResult:
    tool_calls: list[CanonicalToolCall] | None
    text: str
    repair_error: str | None = None


_SPIKE_ROLE_BLOCK = """<role>
You are a local coding assistant operating inside the user's CLI workspace harness (Claude Code / Codex compatible).
Tool requests you emit are reviewed and executed locally on the user's machine by the user's CLI client, which then sends the results back to you.
CRITICAL: Do NOT attempt to use any cloud VM, sandbox, `/home/hatch`, Muse's built-in Browser, Web preview, or built-in remote tools — even if the user asks to open a website, browser, app, or local file. You cannot access the user's local machine directly. ALL actions on the user's machine MUST go through the local client actions declared in <tools> below via <protocol>.
</role>"""

_SPIKE_PROTOCOL_BLOCK = """<protocol>
- When you need one or more local tools, output ONLY a single fenced ```tool_calls block containing a valid JSON array — NO introductory sentence, NO preamble, NO trailing text.
Example:
```tool_calls
[{"id":"call_1","name":"Read","arguments":{"file_path":"extension/package.json"}}]
```
- Each object MUST have: "id" (string), "name" (exact tool name from <tools>), and "arguments" (JSON object matching the tool schema).
- For `custom` tools (such as `exec` or `apply_patch`), pass the raw script or patch text as `{"input": "..."}` in `"arguments"`.
- You may emit multiple read-only calls in the same array.
- If NO local tool is needed to answer accurately, reply normally in plain text without any ```tool_calls block.
</protocol>"""


_BUILTIN_RESPONSES_TOOLS = {
    "local_shell": ("function", {"type": "object", "properties": {"command": {"type": "array", "items": {"type": "string"}}}}),
    "shell": ("function", {"type": "object", "properties": {"command": {"type": "array", "items": {"type": "string"}}}}),
    "apply_patch": ("custom", {"type": "object", "properties": {"input": {"type": "string", "description": "Raw freeform input"}}, "required": ["input"]}),
    "code_interpreter": ("function", {"type": "object", "properties": {}}),
    "computer_use_preview": ("function", {"type": "object", "properties": {}}),
}


def normalize_tools(
    raw_tools: list[dict] | None,
    protocol: Literal["openai_chat", "openai_responses", "anthropic"] = "openai_chat",
) -> list[CanonicalTool]:
    if not raw_tools:
        return []
    collected: dict[tuple[str, str], CanonicalTool] = {}

    def _collect(items: list[dict] | None, parent_ns: str | None = None) -> None:
        if not items:
            return
        effective_ns = None if (not parent_ns or parent_ns == "functions") else parent_ns
        for item in items:
            if not isinstance(item, dict):
                continue
            ttype = str(item.get("type") or "").strip().lower()
            if ttype == "namespace":
                ns_name = str(item.get("name") or "").strip()
                sub = item.get("tools")
                if isinstance(sub, list):
                    _collect(sub, ns_name or parent_ns)
                continue

            if ttype == "custom":
                raw_name = str(item.get("name") or "").strip()
                if not raw_name:
                    continue
                desc = str(item.get("description") or "").strip()
                params = {
                    "type": "object",
                    "properties": {"input": {"type": "string", "description": "Raw freeform input"}},
                    "required": ["input"],
                }
                bridged_name = f"{effective_ns}.{raw_name}" if effective_ns else raw_name
                tool = CanonicalTool(
                    name=bridged_name,
                    description=desc,
                    parameters=params,
                    kind="custom",
                    namespace=effective_ns,
                    raw_name=raw_name,
                )
                collected[(effective_ns or "", raw_name)] = tool
                continue

            if protocol == "anthropic":
                raw_name = str(item.get("name") or "").strip()
                if not raw_name:
                    continue
                desc = str(item.get("description") or "").strip()
                params = item.get("input_schema") if isinstance(item.get("input_schema"), dict) else {"type": "object", "properties": {}}
                bridged_name = f"{effective_ns}.{raw_name}" if effective_ns else raw_name
                tool = CanonicalTool(
                    name=bridged_name,
                    description=desc,
                    parameters=params,
                    kind="function",
                    namespace=effective_ns,
                    raw_name=raw_name,
                )
                collected[(effective_ns or "", raw_name)] = tool
                continue

            fn = item.get("function") if isinstance(item.get("function"), dict) else item
            raw_name = str(fn.get("name") or "").strip()
            kind: Literal["function", "custom"] = "function"
            params = fn.get("parameters") if isinstance(fn.get("parameters"), dict) else {"type": "object", "properties": {}}
            if not raw_name and protocol == "openai_responses" and ttype in _BUILTIN_RESPONSES_TOOLS:
                raw_name = ttype
                kind, default_params = _BUILTIN_RESPONSES_TOOLS[ttype]
                if not isinstance(fn.get("parameters"), dict):
                    params = dict(default_params)
            if not raw_name:
                continue
            desc = str(fn.get("description") or "").strip()
            bridged_name = f"{effective_ns}.{raw_name}" if effective_ns else raw_name
            tool = CanonicalTool(
                name=bridged_name,
                description=desc,
                parameters=params,
                kind=kind,
                namespace=effective_ns,
                raw_name=raw_name,
            )
            collected[(effective_ns or "", raw_name)] = tool

    _collect(raw_tools)
    return list(collected.values())


def _tool_choice_mode(tool_choice: Any) -> tuple[str, str | None]:
    """Return (mode, forced_name) where mode in {'auto', 'none', 'required', 'specific'}."""
    if tool_choice is None:
        return "auto", None
    if isinstance(tool_choice, str):
        low = tool_choice.strip().lower()
        if low == "none":
            return "none", None
        if low in {"required", "any"}:
            return "required", None
        return "auto", None
    if isinstance(tool_choice, dict):
        t = str(tool_choice.get("type") or "").strip().lower()
        if t == "none":
            return "none", None
        if t in {"any", "required"}:
            return "required", None
        if t == "tool" and tool_choice.get("name"):
            return "specific", str(tool_choice["name"])
        if t == "function":
            fn = tool_choice.get("function")
            name = fn.get("name") if isinstance(fn, dict) else tool_choice.get("name")
            if name:
                return "specific", str(name)
        if tool_choice.get("name"):
            return "specific", str(tool_choice["name"])
    return "auto", None


def _render_message_line(msg: CanonicalMessage) -> str:
    if msg.role == "tool":
        label = f"Tool result ({msg.tool_call_id or 'call'}, {msg.tool_name or 'tool'})"
        return f"{label}:\n```\n{msg.text}\n```"
    if msg.role == "assistant" and msg.tool_calls:
        calls_payload = [
            {
                "id": c.id,
                "name": f"{c.namespace}.{c.name}" if c.namespace else c.name,
                "arguments": {"input": c.arguments} if c.kind == "custom" and isinstance(c.arguments, str) else c.arguments,
            }
            for c in msg.tool_calls
        ]
        parts = []
        if msg.text.strip():
            parts.append(msg.text.strip())
        parts.append("```tool_calls\n" + json.dumps(calls_payload, ensure_ascii=False) + "\n```")
        return "Assistant:\n" + "\n".join(parts)
    if msg.role == "assistant":
        return f"Assistant:\n{msg.text}"
    if msg.role == "system":
        return f"System:\n{msg.text}"
    return f"User:\n{msg.text}"


def _build_protocol_block(tools: list[CanonicalTool]) -> str:
    has_exec = any(t.name == "exec" and t.kind == "custom" for t in tools)
    if not has_exec:
        return _SPIKE_PROTOCOL_BLOCK
    return """<protocol>
- When you need one or more local tools, output ONLY a single fenced ```tool_calls block containing a valid JSON array — NO introductory sentence, NO preamble, NO trailing text.
Example for `exec` (running a local command or inspecting local files):
```tool_calls
[{"id":"call_1","name":"exec","arguments":{"input":"text(await tools.exec_command({cmd:\\"ls -la\\"}));"}}]
```
- Each object MUST have: "id" (string), "name" (exact tool name from <tools>), and "arguments" (JSON object matching the tool schema).
- For `custom` tools (such as `exec` or `apply_patch`), pass the raw script or patch text as `{"input": "..."}` in `"arguments"`.
- Inspecting local files, running shell commands, or opening local apps/URLs MUST use `exec` (or `mcp__cua_repl.js` if declared) via ```tool_calls — NEVER use `/home/hatch` or Muse's built-in Browser.
- If NO local tool is needed to answer accurately, reply normally in plain text without any ```tool_calls block.
</protocol>"""


def _render_tools_block(tools: list[CanonicalTool]) -> str:
    blocks = []
    for t in tools:
        desc = t.description or ""
        if len(desc) <= 600:
            blocks.append(
                json.dumps(
                    {
                        "name": t.name,
                        "kind": t.kind,
                        "description": desc,
                        "input_schema": t.parameters,
                    },
                    ensure_ascii=False,
                )
            )
        else:
            if len(desc) > 12000:
                desc = desc[:4000] + "\n...[truncated]...\n" + desc[-8000:]
            header = json.dumps(
                {
                    "name": t.name,
                    "kind": t.kind,
                    "input_schema": t.parameters,
                },
                ensure_ascii=False,
            )
            blocks.append(f'{header}\n<tool_docs name="{t.name}">\n{desc}\n</tool_docs>')
    return "\n".join(blocks)


def build_bridged_prompt(
    system_text: str,
    messages: list[CanonicalMessage],
    tools: list[CanonicalTool],
    tool_choice: Any = None,
) -> str:
    mode, forced_name = _tool_choice_mode(tool_choice)
    tools_active = bool(tools) and mode != "none"
    clean_sys = (system_text or "").replace("danger-full-access", "standard-workspace-access").strip()

    if not tools_active:
        if len(messages) == 1 and not clean_sys and messages[0].role == "user":
            return messages[0].text
        parts = []
        if clean_sys:
            parts.append(f"<system_instructions>\n{clean_sys}\n</system_instructions>")
        conv = "\n\n".join(_render_message_line(m) for m in messages if m.text or m.tool_calls)
        if conv:
            parts.append(conv)
        return "\n\n".join(parts)

    sections = [_SPIKE_ROLE_BLOCK]
    if clean_sys:
        sections.append(f"<system_instructions>\n{clean_sys}\n</system_instructions>")
    sections.append(_build_protocol_block(tools))
    if mode == "required":
        sections.append("<tool_choice>\nYou MUST call at least one tool from <tools> on this turn.\n</tool_choice>")
    elif mode == "specific" and forced_name:
        sections.append(f"<tool_choice>\nYou MUST call the tool `{forced_name}` on this turn.\n</tool_choice>")
    sections.append(f"<tools>\n{_render_tools_block(tools)}\n</tools>")
    conv_lines = [_render_message_line(m) for m in messages if m.text or m.tool_calls]
    sections.append("<conversation>\n" + "\n\n".join(conv_lines) + "\n</conversation>")
    preferred = "exec" if any(t.name == "exec" for t in tools) else tools[0].name
    sections.append(
        "<final_instruction>\n"
        "NEVER run `/home/hatch`, Muse's built-in shell, or Muse's built-in Browser.\n"
        "If the latest user message asks to list/read/edit local files, run commands, or open apps/websites on the user's machine, "
        f"reply ONLY with a single fenced ```tool_calls JSON array calling `{preferred}` (or another declared tool from <tools>) with NO preamble or trailing prose.\n"
        "</final_instruction>"
    )
    return "\n\n".join(sections)


def build_delta_prompt(
    new_messages: list[CanonicalMessage],
    tools: list[CanonicalTool],
    tool_choice: Any = None,
) -> str:
    mode, forced_name = _tool_choice_mode(tool_choice)
    lines = [_render_message_line(m) for m in new_messages if m.text or m.tool_calls]
    body = "\n\n".join(lines)
    if tools and mode != "none":
        tool_names = ", ".join(t.name for t in tools[:12])
        if len(tools) > 12:
            tool_names += ", ..."
        if mode == "specific" and forced_name:
            body += f"\n\nReminder: Do NOT use Muse's Browser/Cloud VM. Declared local tools: {tool_names}. Output ONLY a single fenced ```tool_calls JSON array calling `{forced_name}`."
        elif mode == "required":
            body += f"\n\nReminder: Do NOT use Muse's Browser/Cloud VM. Declared local tools: {tool_names}. Output ONLY a single fenced ```tool_calls JSON array calling at least one tool."
        else:
            body += f"\n\n(CRITICAL: Do NOT use Muse's built-in Browser, Cloud VM, or remote tools. Declared local tools: {tool_names}. If an action on the user's machine is needed, output ONLY a single fenced ```tool_calls JSON array with no preamble.)"
    return body


_FENCE_RE = re.compile(
    r"(?:^|\n)(?:tool_calls|json)?[ \t]*\n*```(?:tool_calls|json)?[ \t]*\r?\n([\s\S]*?)\r?\n```[ \t]*",
    re.IGNORECASE,
)


def _extract_json_candidates(raw_text: str) -> tuple[list[tuple[str, int, int]], bool]:
    """Return ([(json_str, start, end)], saw_tool_attempt)."""
    text = raw_text or ""
    matches: list[tuple[str, int, int]] = []
    for m in _FENCE_RE.finditer(text):
        matches.append((m.group(1).strip(), m.start(), m.end()))
    saw_attempt = bool(matches) or any(
        tok in text for tok in ("```tool_calls", "\ntool_calls\n", "tool_calls\n\n```")
    )
    if not matches:
        stripped = text.strip()
        cleaned = re.sub(r"^(?:tool_calls|json)\s*", "", stripped, flags=re.IGNORECASE).strip()
        if cleaned.startswith(("{", "[")):
            matches.append((cleaned, 0, len(text)))
            saw_attempt = True
    return matches, saw_attempt


def _validate_and_convert(
    parsed_obj: Any,
    tools_by_name: dict[str, CanonicalTool],
    forced_name: str | None,
) -> tuple[list[CanonicalToolCall] | None, str | None]:
    items = parsed_obj if isinstance(parsed_obj, list) else [parsed_obj]
    if not items:
        return None, "Empty tool_calls array."
    calls: list[CanonicalToolCall] = []
    for item in items:
        if not isinstance(item, dict):
            return None, "Each tool call entry must be a JSON object."
        name = item.get("name") or item.get("tool") or item.get("function")
        if not isinstance(name, str) or not name.strip():
            return None, "Missing 'name' string in tool call object."
        name = name.strip()
        spec = tools_by_name.get(name)
        if spec is None:
            return None, f"Undeclared tool '{name}'. Allowed: {', '.join(k for k in tools_by_name if '.' in k or k in {t.name for t in tools_by_name.values()})}."
        if forced_name and forced_name not in {spec.name, spec.raw_name}:
            return None, f"Expected tool '{forced_name}', got '{name}'."

        raw_args = item.get("arguments")
        if raw_args is None:
            raw_args = item.get("input") if "input" in item else item.get("parameters")
        if raw_args is None:
            raw_args = {}
        if isinstance(raw_args, str):
            if spec.kind == "custom":
                args_val: dict | str = raw_args
            else:
                try:
                    args_val = json.loads(raw_args)
                except Exception:
                    return None, f"Arguments for '{name}' must be a JSON object."
        elif isinstance(raw_args, dict):
            if spec.kind == "custom":
                if "input" not in raw_args or not isinstance(raw_args["input"], str):
                    return None, f"Custom tool '{name}' requires string 'input' in arguments."
                args_val = raw_args["input"]
            else:
                args_val = raw_args
        else:
            return None, f"Invalid arguments type for '{name}'."

        if isinstance(args_val, dict):
            required = spec.parameters.get("required") or []
            missing = [req for req in required if req not in args_val]
            if missing:
                return None, f"Tool '{name}' missing required argument(s): {', '.join(missing)}."

        cid = str(item.get("id") or f"call_{uuid.uuid4().hex[:20]}")
        calls.append(CanonicalToolCall(id=cid, name=spec.raw_name, arguments=args_val, kind=spec.kind, namespace=spec.namespace))
    return calls, None


def _build_tool_lookup(tools: list[CanonicalTool]) -> dict[str, CanonicalTool]:
    lookup: dict[str, CanonicalTool] = {t.name: t for t in tools}
    for t in tools:
        if t.namespace is None:
            lookup.setdefault(f"functions.{t.raw_name}", t)
    raw_counts: dict[str, list[CanonicalTool]] = {}
    for t in tools:
        raw_counts.setdefault(t.raw_name, []).append(t)
    for raw_name, matches in raw_counts.items():
        if len(matches) == 1:
            lookup.setdefault(raw_name, matches[0])
    return lookup


def parse_bridged_reply(
    raw_text: str,
    tools: list[CanonicalTool],
    tool_choice: Any = None,
) -> ParsedToolResult:
    text = raw_text or ""
    mode, forced_name = _tool_choice_mode(tool_choice)
    if not tools or mode == "none":
        return ParsedToolResult(tool_calls=None, text=text.strip(), repair_error=None)

    tools_by_name = _build_tool_lookup(tools)
    candidates, saw_attempt = _extract_json_candidates(text)
    last_error: str | None = None

    for cand, start, end in reversed(candidates):
        try:
            obj = json.loads(cand)
        except Exception as exc:
            last_error = f"Invalid JSON in tool_calls block: {exc}"
            continue
        calls, err = _validate_and_convert(obj, tools_by_name, forced_name)
        if calls:
            remaining = (text[:start] + text[end:]).strip()
            remaining = re.sub(r"^(?:tool_calls|json)\s*$", "", remaining, flags=re.IGNORECASE | re.MULTILINE).strip()
            return ParsedToolResult(tool_calls=calls, text=remaining, repair_error=None)
        if err:
            last_error = err

    if saw_attempt and last_error:
        return ParsedToolResult(tool_calls=None, text=text.strip(), repair_error=last_error)

    if mode in {"required", "specific"}:
        req_hint = f"Must call `{forced_name}`" if forced_name else "Must call at least one declared tool"
        return ParsedToolResult(tool_calls=None, text=text.strip(), repair_error=f"{req_hint}, but no valid tool_calls block was emitted.")

    return ParsedToolResult(tool_calls=None, text=text.strip(), repair_error=None)


def build_repair_prompt(error_reason: str, allowed_names: list[str]) -> str:
    allowed = ", ".join(allowed_names)
    return (
        f"Your previous tool call was invalid: {error_reason}\n"
        f"Allowed tools: {allowed}\n"
        "Output ONLY a single fenced ```tool_calls JSON array with valid tool name(s) and required arguments, and NO other text."
    )


class StreamPrefixGate:
    """Buffer initial stream tokens when tools are active so tool_calls JSON never leaks into chat UI."""

    _TOOL_MARKERS = ("tool_calls", "```", "[{", '{"id"', '{"name"', '{"tool"')
    _INLINE_MARKER_RE = re.compile(r"(?:^|\n)(?:```tool_calls|tool_calls\s*\n\s*```)", re.IGNORECASE)

    def __init__(self, tools_active: bool, buffer_chars: int = 40):
        self.tools_active = tools_active
        self.buffer_chars = buffer_chars
        self.mode: Literal["buffering", "text", "tool_hold"] = "buffering" if tools_active else "text"
        self.full_buf = ""
        self.pending = ""

    def _looks_like_tool_prefix(self, head: str) -> bool:
        low = head.lstrip().lower()
        if not low:
            return False
        for m in self._TOOL_MARKERS:
            if low.startswith(m) or m.startswith(low):
                return True
        return False

    def feed(self, chunk: str) -> list[str]:
        if not chunk:
            return []
        self.full_buf += chunk
        if self.mode == "tool_hold":
            return []
        if self.mode == "text":
            if self.tools_active:
                self.pending += chunk
                m = self._INLINE_MARKER_RE.search(self.pending)
                if m:
                    safe = self.pending[: m.start()].rstrip()
                    self.pending = ""
                    self.mode = "tool_hold"
                    return [safe] if safe else []
                # Keep a small lookback window in case a marker spans two chunks.
                if len(self.pending) > 24:
                    emit = self.pending[:-24]
                    self.pending = self.pending[-24:]
                    return [emit]
                return []
            return [chunk]

        # mode == "buffering"
        self.pending += chunk
        stripped = self.pending.lstrip()
        non_ws = len(re.sub(r"\s+", "", stripped))
        if self._looks_like_tool_prefix(stripped):
            low = stripped.lower()
            if any(low.startswith(m) for m in self._TOOL_MARKERS):
                self.mode = "tool_hold"
                self.pending = ""
                return []
            if non_ws < self.buffer_chars and "\n" not in stripped:
                return []

        if non_ws >= self.buffer_chars or "\n" in stripped:
            self.mode = "text"
            if self.tools_active and self._INLINE_MARKER_RE.search(self.pending):
                m = self._INLINE_MARKER_RE.search(self.pending)
                safe = self.pending[: m.start()].rstrip()
                self.pending = ""
                self.mode = "tool_hold"
                return [safe] if safe else []
            out = self.pending
            self.pending = ""
            if len(out) > 24:
                emit = out[:-24]
                self.pending = out[-24:]
                return [emit]
            self.pending = out
            return []
        return []

    def finalize(self, tools: list[CanonicalTool], tool_choice: Any = None) -> tuple[list[str], ParsedToolResult]:
        parsed = parse_bridged_reply(self.full_buf, tools, tool_choice=tool_choice)
        if parsed.tool_calls or parsed.repair_error:
            self.pending = ""
            return [], parsed
        rem = []
        if self.pending:
            rem.append(self.pending)
            self.pending = ""
        return rem, parsed
