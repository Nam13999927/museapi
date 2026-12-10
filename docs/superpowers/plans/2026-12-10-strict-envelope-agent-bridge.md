# Strict-Envelope Agent Bridge Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Eliminate Muse.ai web-chat refusals and unrecovered plain-text drops in `museapi` by adopting Muse Agent's proven strict-envelope protocol (`protocol_version: 2` + per-turn `request_id`), clean local-bridge prompt framing, live `"type":"final"` delta streaming, and automatic poisoned-thread invalidation.

**Architecture:** `tool_bridge.py` becomes the single source of truth for the strict JSON envelope (`type: "tool_calls" | "tool" | "final"`), per-turn `request_id` generation, client system-prompt sanitization (`<workspace_instructions>`), `<tool_result>` XML rendering, and expanded refusal detection. `protocol_adapters.py` and `services/chat_gateway.py` propagate `request_id`, hold non-envelope prose during streaming (while live-streaming `"type":"final"` message deltas), and trigger 1-turn repair on any non-envelope reply; `app.py` and route handlers invalidate `THREAD_STORE` entries whenever a Muse thread remains in bridge-refusal state after repair.

**Tech Stack:** Python 3.12, FastAPI, unittest/pytest.

**Spec:** Based on root-cause comparison against `local-muse.muse-agent-trial-0.5.0` and `docs/superpowers/specs/2026-12-10-agent-bridge-hardening-design.md`.

## Global Constraints
- Backwards-compatible parsing: `parse_bridged_reply` must still accept legacy fenced ```` ```tool_calls [...] ``` ```` arrays and bare tool-call JSON when `request_id=None` or when Muse emits legacy format.
- Zero leakage of refusal prose or tool JSON during SSE streaming when `tools_active=True` and `request_id` is set.
- Zero regression across all existing gateway, protocol adapter, thread state, and hardening tests.
- Never write test state to production `data/threads.json`.

## Review Focus
1. **Muse emits Vietnamese/English web-chat refusal in novel phrasing** (e.g. *"ở chat web này mình không ghi được vào G:\wireguardcustom"*, *"phải làm ở phiên Codex local"*) → held by `StreamPrefixGate`, caught by strict envelope + expanded `_BRIDGE_REFUSAL_RE`, repaired cleanly in 1 turn without leaking refusal text to the client.
2. **Muse returns a genuine `"type":"final"` JSON reply containing escaped quotes/newlines/unicode** → streamed incrementally via partial JSON string decoding with exact final text and zero JSON wrapper characters leaked.
3. **Muse replies with Muse Agent's singular `"type":"tool"` + `"args"` schema** → accepted as a valid `CanonicalToolCall` seamlessly.
4. **Muse returns a stale `request_id` from an earlier turn** → rejected with mismatch error and repaired with the current `request_id`.
5. **Muse persists in refusing even after repair** → fallback text returned cleanly (no HTTP 500 or empty body) AND `THREAD_STORE` invalidates the poisoned `(account_id, thread_url)` so the next turn starts on a fresh thread.

---

### Task 1: Strict-Envelope Framing, Sanitization, Parser, and Refusal Detection (`tool_bridge.py`)

**Files:**
- Modify: `tool_bridge.py`
- Test: `tests/test_tool_bridge.py`

**Interfaces:**
- Produces:
  - `new_request_id() -> str` (12-char hex ID)
  - `sanitize_client_system_prompt(system_text: str, max_chars: int = 12000) -> str`
  - `extract_partial_final_message(raw: str) -> str | None`
  - `build_bridged_prompt(system_text, messages, tools, tool_choice=None, *, request_id: str | None = None) -> str`
  - `build_delta_prompt(new_messages, tools, tool_choice=None, *, request_id: str | None = None) -> str`
  - `build_repair_prompt(error_reason: str, allowed_names: list[str], *, request_id: str | None = None) -> str`
  - `parse_bridged_reply(raw_text, tools, tool_choice=None, *, request_id: str | None = None) -> ParsedToolResult`
  - `StreamPrefixGate(tools_active: bool, buffer_chars: int = 40, strict_envelope: bool = False)` with `finalize(tools, tool_choice=None, request_id: str | None = None)`

- [ ] **Step 1: Add failing unit tests in `tests/test_tool_bridge.py`** covering:
  - Clean `<role>` without "Codex / Claude Code", `<workspace_instructions>` sanitization & head+tail truncation preserving `<environment_context>`/`<cwd>`, `<tool_result ...>` XML rendering, `request_id` + `[bridge_delivery:<id>:0]` marker.
  - `parse_bridged_reply` with `request_id`: accepts `type:"tool_calls"`, `type:"tool"` (with `args`), `type:"final"`, legacy ```` ```tool_calls [...] ``` ````; rejects stale `request_id`; rejects plain prose as `repair_error` when `request_id` is set.
  - Expanded `looks_like_bridge_refusal` catching Screenshot 1's exact phrases (`"ở chat web này mình không ghi được vào G:\\wireguardcustom"`, `"phải làm ở phiên Codex / Claude Code local"`).
  - `extract_partial_final_message` and `StreamPrefixGate(tools_active=True, strict_envelope=True)` streaming `"type":"final"` deltas live while holding plain-text refusals completely silent.
- [ ] **Step 2: Run targeted tests to verify failures** (`pytest tests/test_tool_bridge.py -q`).
- [ ] **Step 3: Implement changes in `tool_bridge.py`**.
- [ ] **Step 4: Re-run `pytest tests/test_tool_bridge.py -q` and verify PASS**.

---

### Task 2: Strict-Envelope Streaming Gate & Repair Flow (`protocol_adapters.py`, `services/chat_gateway.py`)

**Files:**
- Modify: `protocol_adapters.py`
- Modify: `services/chat_gateway.py`
- Test: `tests/test_protocol_adapters.py`

**Interfaces:**
- Consumes: Task 1 exports from `tool_bridge.py`
- Produces:
  - `BridgedTurnContext.request_id: str | None`
  - `iter_anthropic_sse(..., request_id: str | None = None)`
  - `iter_responses_sse(..., request_id: str | None = None)`
  - `iter_openai_chat_sse(..., request_id: str | None = None)`
  - `execute_bridged_non_stream(rt, ctx)` propagating `ctx.request_id` and handling refusal/envelope repair + fallback cleanly.

- [ ] **Step 1: Add failing unit tests in `tests/test_protocol_adapters.py`** verifying:
  - Streaming with `request_id` holds plain-text refusal completely, runs `repair_runner`, and emits repaired `tool_calls` OR repaired `"type":"final"` text without leaking refusal text.
  - Streaming `"type":"final"` with `request_id` emits live `text_delta`/`output_text.delta` chunks with zero JSON syntax leaked.
  - Fallback when repair still returns plain prose emits text cleanly (never blank).
- [ ] **Step 2: Run `pytest tests/test_protocol_adapters.py -q` to verify failures**.
- [ ] **Step 3: Update `_consume_with_gate`, SSE iterators in `protocol_adapters.py`, and `BridgedTurnContext` / `prepare_bridged_turn` / `execute_bridged_non_stream` in `services/chat_gateway.py`**.
- [ ] **Step 4: Re-run `pytest tests/test_protocol_adapters.py -q` and verify PASS**.

---

### Task 3: Gateway Wiring & Poisoned-Thread Invalidation (`app.py`, `routes/openai_compat.py`, `routes/anthropic.py`)

**Files:**
- Modify: `app.py`
- Modify: `routes/openai_compat.py`
- Modify: `routes/anthropic.py`
- Test: `tests/test_gateway_integration.py`

**Interfaces:**
- Consumes: `new_request_id`, `build_bridged_prompt(..., request_id=...)`, `build_delta_prompt(..., request_id=...)`, `build_repair_prompt(..., request_id=...)`, `looks_like_bridge_refusal`
- Produces:
  - `_select_account_and_prompt(parsed, request_id: str | None = None)`
  - `_make_repair_runner(acc, timeout, meta, fallback_prompt=None, *, request_id: str | None = None)`
  - `_record_thread_turn(...)` invalidating `THREAD_STORE` instead of saving when `parsed_result` is an unrecovered bridge refusal while tools were active.

- [ ] **Step 1: Update & add integration tests in `tests/test_gateway_integration.py`** covering:
  - Strict-envelope `type:"final"` and `type:"tool_calls"` end-to-end across Anthropic, OpenAI Responses, and OpenAI Chat.
  - Screenshot-1 refusal (`"ở chat web này mình không ghi được vào G:\\wireguardcustom"`) held silently during SSE, repaired into `custom_tool_call` with zero refusal text leaked in SSE output.
  - Persistent refusal after repair invalidates the thread in `THREAD_STORE` so the subsequent request uses `reuse=False` with a fresh full prompt.
- [ ] **Step 2: Run `pytest tests/test_gateway_integration.py -q` to verify failures**.
- [ ] **Step 3: Update `app.py`, `routes/openai_compat.py`, and `routes/anthropic.py`**.
- [ ] **Step 4: Run full test suite and verify all tests pass**.
