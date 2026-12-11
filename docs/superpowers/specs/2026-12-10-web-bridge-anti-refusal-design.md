# MuseAPI Web-Cookie Anti-Refusal Bridge Design (Approach B)

**Date:** 2026-12-10  
**Status:** Approved  
**Scope:** Upgrade to MuseAPI's web-cookie agent bridge (`tool_bridge.py`, `protocol_adapters.py`, `services/chat_gateway.py`, `app.py`, `routes/openai_compat.py`, `routes/anthropic.py`, and tests).

---

## 1. Intent & Why

Users running coding agents (Codex CLI, Claude Code, Cline, Roo Code) through `museapi` with standard `muse.ai` web cookies (`hatch_sess`) encounter periodic web-chat refusals (*"ở chat web này mình không ghi được vào..."*, *"phải làm ở phiên Codex local"*) and brittle JSON/tool-name errors.

Comparison across **Muse Agent VS Code** (which runs 28+ consecutive file-edit steps reliably on `muse.ai`) and **`decolua/9router`** (`webTools.js`, `chatgptWebTools.js`) revealed why:
1. `muse.ai` Hatch is itself an agent with `SOUL.md`, Daily Notes, and a `/home/hatch` Cloud VM. Dumping 15–35 KB of raw Codex/Claude system instructions + 14 verbose tool schemas + `<tool_docs>` triggers Muse's web-chat refusal reflex.
2. Putting the tool protocol at the head of a huge prompt causes web models to lose sight of it (`9router`'s dual-placement finding).
3. Streaming tokens early while tools are active can leak refusal prose or break `THREAD_STORE` hashes when a refusal is wrapped inside `"type":"final"`.
4. A single same-thread repair turn is often insufficient once a Muse thread has been poisoned with refusal turns.

**Core Priority:** Maximize **connection stability and refusal resistance over raw latency/TTFT**.

---

## 2. Approaches Considered

| Approach | Summary | Trade-off | Decision |
|---|---|---|---|
| **A. Native Meta Model API (`api.meta.ai/v1`)** | OAuth Device Code (`muse-code/key`) + direct HTTP Responses API like `9router/muse`. | Fastest & zero refusals, but requires Meta accounts with active Muse Code API access (unusable on cookie-only `muse.ai` web accounts). | Rejected (doesn't fit cookie-only accounts) |
| **B. Hardened Web-Cookie Bridge (Muse Agent + `9router/webTools.js`)** | Keep `hatch_sess` web cookies; distill prompts & tools, add dual placement, full-turn buffering, fuzzy/loose parsing, and 2-stage fresh-thread refusal recovery. | Trades ~3–10s TTFT (full buffering + occasional Stage-2 retry) for dramatically higher stability and refusal immunity on all existing `muse.ai` accounts. | **Selected** |
| **C. Hybrid (A + B)** | Native API when OAuth key exists, web-cookie fallback otherwise. | Larger scope (new OAuth UI + dual transport); deferred unless OAuth support is added later. | Deferred |

---

## 3. Five-Pillar Design

1. **Prompt & Tool Distillation (`tool_bridge.py`):**
   - `sanitize_client_system_prompt(system_text, max_chars=4500)` preserves high-signal blocks (`<environment_context>`, `<cwd>`, `<shell>`, `AGENTS.md` / `<INSTRUCTIONS>`) and tail developer instructions while trimming generic boilerplate from the head.
   - `_render_tools_block(tools)` compacts `function` tools to 1 line each (`- name (function): desc | params: {req*, opt}`) and caps `custom` `<tool_docs>` at 1,200 chars.
2. **Dual Placement (`tool_bridge.py`):**
   - Full prompt order: `<role>` → `<workspace_instructions>` → `<protocol>` → `<tool_choice>` → `<tools>` → `<constraints>` → `request_id` + `<conversation>` → `<final_instruction>` + 1-line tail reminder + `[bridge_delivery:<id>:0]`.
   - Delta prompt includes the same 1-line tail reminder right before `[bridge_delivery:<id>:0]`.
3. **Full-Turn Buffering When `tools_active=True` (`tool_bridge.py`, `protocol_adapters.py`):**
   - `StreamPrefixGate(..., strict_envelope=True)` buffers the entire turn silently during `feed()` and only emits validated output in `finalize()`, preventing any leaked refusal prose (even when wrapped inside `{"type":"final"}`).
4. **Loose JSON + `<tool>` Tag Aliases + Fuzzy Tool-Name Resolution (`tool_bridge.py`):**
   - Accepts `<tool>{...}</tool>` and `<tool_call>{...}</tool_call>` alongside fenced/bare JSON.
   - `_loads_loose_json` repairs smart quotes, trailing commas, and unescaped control newlines/tabs inside string literals.
   - `_resolve_tool_spec` resolves exact → normalized alphanumeric → unambiguous Levenshtein match (`dist <= 2`, `sim >= 0.80`, `margin >= 0.15`).
5. **2-Stage Anti-Refusal Recovery (`protocol_adapters.py`, `services/chat_gateway.py`, `app.py`, `routes/*`):**
   - Stage 1: Same-thread `repair_runner` on parse error, missing envelope, refusal, or narration.
   - Stage 2: If Stage 1 still returns a bridge refusal, invalidate the poisoned thread in `THREAD_STORE`, generate a fresh `request_id`, rebuild a clean full prompt (scrubbing prior refusal turns), and retry once on an alternate non-busy account or a fresh thread (`reuse_thread_url=None`).
