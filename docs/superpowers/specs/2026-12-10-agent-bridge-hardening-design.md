# Agent Bridge Hardening Design (2026-12-10)

## Context & Problem
Live testing on Muse.ai revealed three remaining failure modes in multi-turn coding agent sessions (Codex / Claude Code):
1. **Muse refusal via `SOUL.md` + Daily Notes:** Even with `MEMORY.md` authorizing `<role>/<protocol>/<tools>`, Muse's default `SOUL.md` ("disagree", personal-assistant persona) + Daily Notes caused Muse to refuse bridged requests as "pasted Codex protocol" and mention overlapping earlier chats.
2. **Follow-up suggestion chips polluting DOM capture:** Muse renders clickable follow-up suggestion pills inside or alongside the assistant message DOM while streaming, causing trailing junk lines and mid-stream offset shifts.
3. **In-memory `THREAD_STORE` lost on server restart:** Every restart wiped `THREAD_STORE`, forcing `reuse=False` and spawning duplicate Muse threads that further polluted Muse's Daily Notes.

## Approaches Considered
- **Approach A (Code-only framing rewrite):** Replace `<role>/<protocol>/<tools>` with neutral prose without touching Muse Soul/Memory. *Rejected by live Spike Test 1* — neutral prompts without `<tools>` were still refused because Muse's `MEMORY.md` explicitly whitelists `<tools>` and Daily Notes retained prior refusals.
- **Approach B (Disable tool-calling bridge):** Use Muse for plain chat/patch proposals only. *Rejected* — breaks the core coding-agent workflow.
- **Approach C (Picked — Two-layer Soul + Gateway Hardening):** Pair a concise `## Local API Bridge Mode` section in Muse `SOUL.md` (matching existing `MEMORY.md` tags) with three targeted `museapi` upgrades below.

## Design
1. **DOM chip filtering ([dom_capture.js](file:///d:/museapi/dom_capture.js)):** Exclude interactive UI chrome (`role="button"`, `toolbar`, `menu`, `aria-hidden`, suggestion/follow-up `data-testid`/class patterns, and non-prose `tabindex="0"` pills) from `nodeToMd` and bubble filtering.
2. **Disk-backed `THREAD_STORE` ([thread_state.py](file:///d:/museapi/thread_state.py), [config.py](file:///d:/museapi/config.py), [app.py](file:///d:/museapi/app.py)):** Switch `last_used_at` to wall-clock Unix timestamps (`time.time()`), add atomic JSON persistence (`data/threads.json`) with TTL pruning on load, and isolate unit tests from writing to real `data/threads.json`.
3. **1-turn bridge-refusal recovery ([tool_bridge.py](file:///d:/museapi/tool_bridge.py), [protocol_adapters.py](file:///d:/museapi/protocol_adapters.py), [services/chat_gateway.py](file:///d:/museapi/services/chat_gateway.py)):** Detect Vietnamese/English/Chinese bridge refusal replies when tools are active and send a single authoritative confirmation turn referencing `MEMORY.md`/`SOUL.md` so the agent loop recovers automatically.
