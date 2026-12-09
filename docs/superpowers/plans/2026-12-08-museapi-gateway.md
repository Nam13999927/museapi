# Muse API Gateway (`museapi`) Implementation Plan

> **For agentic workers:** Executed task-by-task in `<repo-dir>` (leaving `<legacy-gateway>` untouched).

**Goal:** Turn upstream `muse2api` into a standalone, multi-protocol local API Gateway (`museapi`) for Claude Code (`/v1/messages`), Codex CLI (`/v1/responses`), and OpenAI clients (`/v1/chat/completions`), running natively on WSL2/Linux with `<legacy-gateway>`'s reliability & tool-calling optimizations.

**Spec:** [`docs/superpowers/specs/2026-12-08-museapi-design.md`](../specs/2026-12-08-museapi-design.md)

## Tasks
1. **Task 1:** Update `config.py` defaults (`127.0.0.1`, `tool_protocol=1`, `estimate_usage=1`, Playwright Chromium glob detection, `max_thread_turns=18`, `max_prompt_chars=80000`) + `scripts/start-wsl.sh` + `scripts/test-wsl.sh` + `tests/test_museapi_config.py`.
2. **Task 2:** Build `tool_bridge.py` (canonical models, spike-proven `<role>`/`<protocol>` framing, `build_delta_prompt`, split-header Muse DOM parser, 1-turn `build_repair_prompt`, `StreamPrefixGate`) + `tests/test_tool_bridge.py`.
3. **Task 3:** Build `thread_state.py` (`ThreadStateStore` LRU prefix matching + `compact_messages` deterministic zero-LLM compaction) + `tests/test_thread_state.py`.
4. **Task 4:** Build `protocol_adapters.py` (Anthropic `/v1/messages` + `count_tokens`, OpenAI `/v1/responses` with `function` + `custom`, OpenAI `/v1/chat/completions`, multimodal images, SSE generators) + `tests/test_protocol_adapters.py`.
5. **Task 5:** Add `dom_capture.js` + upgrade `engine.py` (`_poll_chat_rich`, `current_thread_url`, `reuse_thread_url`, `reference_images`, 12s stuck-page failover, `chat_followup_stream`) + `tests/test_engine_capture.py`.
6. **Task 6:** Wire all upgrades into `app.py` + `tests/test_gateway_integration.py` + regression checks.
7. **Task 7:** Add `docs/CLIENT-SETUP.md` + final syntax/test/git verification.
