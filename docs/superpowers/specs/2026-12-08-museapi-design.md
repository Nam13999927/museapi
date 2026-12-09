# Muse API Gateway (`museapi`) — Design Document

## 1. Intent & Why

Currently, `<legacy-gateway>` (Muse Agent) is a VS Code extension that implements its own custom chat UI, system prompt, and 6-tool local agent loop around `muse.ai` via Playwright. Maintaining a custom coding-agent harness duplicates work that dedicated tools — **Claude Code**, **OpenAI Codex CLI**, **OpenCode**, **Cline / Roo Code**, **Cursor**, and **Aider** — already solve far better (mature system prompts, diff review, multi-tool harnesses, compaction, subagents, IDE/CLI UX).

The goal of this new, separate project (`museapi` in `<repo-dir>`, leaving `<legacy-gateway>` completely untouched) is to turn **Muse.ai** into a **reliable, standalone, multi-protocol local API Gateway** with a standard Base URL and API key so the user can plug it into any coding agent or OpenAI/Anthropic-compatible client — leveraging each platform's built-in prompts and agent loop while keeping the smoothness, speed, and low error rate already achieved in `<legacy-gateway>`.

---

## 2. Goals, Non-Goals, and Anti-Goals

### Goals
1. **Drop-in coding agent support across 3 wire protocols:**
   - **Anthropic Messages API** (`/v1/messages`, `/v1/messages/count_tokens`) with native `tool_use` / `tool_result` blocks and SSE streaming — targeting **Claude Code** (`ANTHROPIC_BASE_URL` + `ANTHROPIC_API_KEY`).
   - **OpenAI Responses API** (`/v1/responses`) over HTTP SSE with both JSON `type: "function"` tools (`function_call` / `function_call_output`) and freeform `type: "custom"` tools (e.g., `apply_patch`), plus `previous_response_id` — targeting **OpenAI Codex CLI**.
   - **OpenAI Chat Completions API** (`/v1/chat/completions`, `/v1/models`) with `tools`, `tool_calls`, `role: "tool"`, images, and SSE streaming — targeting **OpenCode, Cline, Roo Code, Cursor, Aider**, and general OpenAI clients.
   - **Multimodal images across all 3 protocols** (Anthropic `image` base64 blocks, Responses `input_image`, Chat Completions `image_url`); non-image binary blocks (such as PDF `document`) return a clear 400 error / safe fallback in v1.
2. **Reliable Tool-Calling Bridge on Muse.ai:** Emulate native tool calling cleanly despite Muse.ai having no official function-calling API, without Muse refusing ("pseudo tool calls") or silently executing commands in its own Cloud VM.
3. **Preserve `muse2api`'s full gateway foundation:** Keep multi-account pool rotation, cooldown & failover, 48h auto-renewal, VM keepalive, Admin Web UI, Chrome/Edge cookie-sync extension, Docker support (`Dockerfile`), and image/video endpoints intact.
4. **Match or beat `<legacy-gateway>`'s speed & reliability:** Delta-turn thread reuse (sending only new turns instead of re-pasting full history), clean DOM-to-Markdown capture, fast stuck-page detection (12s vs 180s timeout), and 1-turn automatic format repair.
5. **WSL2 / Linux Native Runtime (Option 1):**
   - Project source lives in `<repo-dir>` (accessed in WSL2 at `<wsl-repo-dir>`).
   - Python venv lives in WSL2 at `~/.cache/museapi/.venv`, runtime state/cookies/profiles at `~/.local/share/museapi` (`MUSE2API_HOME`), and headless Chromium runs natively in WSL2 (reusing `~/.cache/ms-playwright/chromium-1243` or equivalent), making it 100% portable to native Linux/VPS later.
   - Default bind `127.0.0.1:<port>`: reachable directly from both WSL2 clients (Claude Code / Codex CLI) and Windows Chrome/Edge (Admin UI + cookie-sync extension) via WSL2 localhost forwarding.

### Non-Goals
- **Antigravity IDE built-in model selector:** Antigravity does not allow plugging arbitrary third-party Base URLs + API keys as its core agent model; out of scope.
- **Modifying `<legacy-gateway>`:** The existing VS Code extension repo remains intact and independent.
- **Building a new VS Code extension or chat frontend:** Upstream `muse2api`'s Admin UI for account/session management is sufficient.
- **Codex Responses WebSocket transport:** Deferred to v2; v1 uses HTTP SSE.
- **Replacing `muse2api`'s cookie-based multi-account ingestion in v1:** Keep upstream's account pool & cookie-sync extension (MIT base).

### Anti-Goals (Failures even if requests "technically succeed")
- **Leaked protocol JSON in chat UI:** Streaming raw ```` ```tool_calls ```` text into Claude Code / Codex before realizing it is a tool call.
- **Cloud VM hijacking:** Muse ignoring client tool definitions and running commands inside its own remote Cloud VM (reproduced in live spike T1).
- **Brittle agent loops:** Frequent `409 Conflict` errors when Claude Code fires parallel side-calls (e.g., title generation, `count_tokens`, subagents), `404`/`400` errors on unknown model names (`claude-sonnet-*`, `gpt-5*`), or broken tool loops from minor JSON glitches.
- **Silent 3-minute hangs:** Waiting 180–300s when Muse gets stuck on `"Still sending"` / `"Connecting..."` instead of detecting it early (~12s) and failing over to another account or retrying.
- **Secret leakage:** Printing API keys, `hatch_sess`, or raw cookies to stdout, logs, or error responses.

---

## 3. Constraints & Verified Live Spike Findings (2026-12-08)

Before committing to this design, we ran 2 rounds of live tests against real `muse.ai` (read-only, zero workspace modifications):
- **Round 1, T1 (naive `muse2api`-style JSON prompt, 1,710 chars):** **FAILED (14.84s)** — Muse ignored the tools and searched its own Cloud VM. Confirms why `muse2api` disabled `MUSE2API_TOOL_PROTOCOL` by default.
- **Round 1, T2 (XML `<role>` framing allowing leading prose, 2,524 chars):** **Early cut (6.44s)** — Muse emitted a 1-line intro before the code block and `settle=0.35s` terminated early before the `tool_calls` block appeared.
- **Round 2, T2 v2 (strict no-preamble `<role>` + `<protocol>`, 2,529 chars):** **PASS (6.75s)** — Emitted clean JSON array with BOTH `Read` and `Grep`.
- **Round 2, T3 v2 (Complex `Bash` with quotes/pipes + `Read`, 2,577 chars):** **PASS (8.16s)** — Properly escaped `grep -l "def " backend/*.py | sort` + `Read`.
- **Round 2, T4 v2 (Heavy Claude Code-scale prompt: 46,397 chars, 15 JSON tool schemas, 74 guidelines, 89 turns):** **PASS (7.23s)** — Emitted exact `Grep` call with zero refusal.
- **Round 2, T5 (General question needing no tool, 2,532 chars):** **PASS (7.28s)** — Replied naturally in plain Vietnamese without hallucinating tool calls.
- **DOM Quirk Observed:** Muse's DOM renders the fence language label on its own line above the code block (`tool_calls\n\n```\n[...]\n``` `), so the parser MUST handle both standard ```` ```tool_calls\n... ```` and Muse's split-label rendering.

### Exact Spike-Proven Prompt Framing (Verbatim Reference)

```text
<role>
You are a local coding assistant operating inside the user's CLI workspace harness (Claude Code compatible).
Tool requests you emit are reviewed and executed locally by the user's CLI client, which then sends the results back to you.
CRITICAL: Do NOT attempt to use any cloud VM, sandbox, or built-in remote tools; you cannot access the user's local disk directly. Use ONLY the local client actions declared in <tools> below via <protocol>.
</role>

<protocol>
- When you need one or more local tools, output ONLY a single fenced ```tool_calls block containing a valid JSON array — NO introductory sentence, NO preamble, NO trailing text.
Example:
```tool_calls
[{"id":"call_1","name":"Read","arguments":{"file_path":"extension/package.json"}}]
```
- Each object MUST have: "id" (string), "name" (exact tool name from <tools>), and "arguments" (JSON object matching the tool schema).
- You may emit multiple read-only calls in the same array.
- If NO local tool is needed to answer accurately, reply normally in plain text without any ```tool_calls block.
</protocol>
```

---

## 4. Approaches Considered

| Approach | Summary | Tradeoffs | Decision |
|---|---|---|---|
| **Approach A: Fork `muse2api` + transplant 6 Muse Agent optimizations** | Fork upstream `muse2api` (MIT) into `<repo-dir>`; keep multi-account pool, 48h auto-renew, Admin UI, Docker, media endpoints, and 3 protocol routes; replace/upgrade its disabled tool-calling layer, DOM capture, thread reuse, and coding-agent compatibility with proven patterns from `<legacy-gateway>`. | Adopts cookie-sync ingestion instead of single persistent browser profile; drops VS Code extension coupling. Saves ~75–80% of gateway infrastructure work. | **Picked by user** — best fit for a standalone multi-client, multi-account API gateway. |
| **Approach B: Upgrade `<legacy-gateway>` into a standalone Gateway** | Keep `<legacy-gateway>` as base, retain isolated `browser-profile/` (no cookie export), and add `/v1/messages`, `/v1/responses`, Tool-Calling Bridge, queueing, thread reuse, and standalone CLI mode. | Cleaner single-account local profile security, but requires rebuilding multi-account pooling, 48h auto-renewal, failover, Admin UI, Docker packaging, and media endpoints from scratch. | **Rejected** — duplicates solved gateway infrastructure and entangles the VS Code extension repo. |

---

## 5. System Architecture & 6 Core Upgrades

```text
Clients: Claude Code (/v1/messages) | Codex CLI (/v1/responses) | Cline/OpenCode/Cursor (/v1/chat/completions)
                                      │
                        [1. Auth & Model Alias Layer]
                   (Bearer / x-api-key, /v1/messages/count_tokens)
                                      │
                   [2. Protocol Adapters + Stream Prefix Buffer]
                (Anthropic SSE <-> Canonical <-> OpenAI / Responses SSE)
                                      │
                  [3. Tool-Calling Bridge + 1-Turn Auto-Repair]
               (<role> Cloud-VM lock, no-preamble, Muse DOM parser)
                                      │
                [4. Delta-Turn Thread State + Deterministic Compaction]
               (Prefix hash matching -> delta-only turns, turn-cap rotation)
                                      │
                [5. muse2api Account Pool + Queue + Failover + 48h Renew]
                                      │
                [6. Hardened MuseEngine + DOM Capture (from browser_dom.js)]
              (nodeToMd, data-message-id, auto-scroll, 12s stuck-page failover)
```

1. **Unified Tool-Calling Bridge + 1-Turn Auto-Repair:**
   - Canonical internal request/response model across all 3 APIs (`system_text`, `messages[]` with text/image/tool_call/tool_result, `tools[]`, `tool_choice`).
   - Spike-proven `<role>` + `<protocol>` framing honoring `tool_choice` (`none`, `auto`, `required`/`any`, specific tool).
   - Parser supporting ```` ```tool_calls ````, ```` ```json ````, Muse split-header `tool_calls\n\n```\n...\n``` `, and raw JSON; validates tool names and required args.
   - 1-turn in-thread auto-repair (`format_repair_hint`) for malformed JSON, undeclared tool name, missing required args, or dangling preamble when a tool is required.
2. **Full Multi-Protocol Adapters & Client Compatibility:**
   - Anthropic `/v1/messages` + local `/v1/messages/count_tokens` (accepts `x-api-key` and `Bearer`, full `tool_use`/`tool_result` + SSE `input_json_delta` lifecycle).
   - OpenAI `/v1/responses` (HTTP SSE, `instructions`, `input`, `previous_response_id`, both `type: "function"` and `type: "custom"` tools like `apply_patch`).
   - OpenAI `/v1/chat/completions` + `/v1/models` (`tool_calls`, `role: "tool"`, images, `stream_options.include_usage`).
   - Model aliasing (`claude-*`, `gpt-*`, `o3*`, `codex-*`, `muse-*`) and `ESTIMATE_USAGE=1` enabled by default.
3. **Stream Prefix Buffering:**
   - When `stream=true` and `tools` active: buffer ~40 non-whitespace chars or first newline; if starts with tool markers (`tool_calls`, ```` ``` ````, `[{`, `{"id":`, `{"name":`), hold silently until settled and emit native tool-call SSE events; otherwise flush and stream live. Handle unexpected trailing `tool_calls` blocks cleanly.
4. **Delta-Turn Thread Reuse, Deterministic Compaction & Parallel Queueing:**
   - In-memory LRU thread table keyed by `(account_id, thread_url)` storing `(system_hash, tools_hash, message_hashes[], turn_count, last_used_at)`.
   - Exact prefix match + `turn_count < 18` -> send only delta messages on the existing thread without navigating to `/thread/new`.
   - Mismatch / turn cap / >80k chars -> open fresh thread; run deterministic zero-LLM compaction (adapted from `<legacy-gateway>`'s `compaction.py`) if still over ceiling.
   - Parallel side-calls -> route to another idle account if available; otherwise queue with bounded wait timeout instead of immediate `409`.
5. **Hardened DOM Capture & Fast Stuck-Page Failover:**
   - Transplant `<legacy-gateway>`'s `browser_dom.js` mechanics: `nodeToMd`, `data-message-id` + `bridgeSeen`, auto-scroll `__bridgeScrollEl`, `MutationObserver` `__bridgeRevision`, early 12s detection of `"Still sending"` / `"Connecting..."` -> trigger account failover/retry.
6. **WSL2/Linux Runtime Ergonomics & Security:**
   - Unified `Authorization: Bearer` / `x-api-key` auth; default bind `127.0.0.1`; zero secret/cookie logging; ready-to-copy configs for Claude Code (WSL/Windows), Codex CLI, and OpenAI clients.

---

## 6. Verification Criteria

1. **Automated Unit & Protocol Tests (mocked Muse engine):**
   - Anthropic `/v1/messages` (non-stream + SSE) for text, single/parallel `tool_use`, `tool_result`, `tool_choice`, and `/v1/messages/count_tokens`.
   - OpenAI `/v1/responses` (non-stream + SSE) for text, `function_call`, `custom_tool_call`, `function_call_output`, and `previous_response_id`.
   - OpenAI `/v1/chat/completions` (non-stream + SSE) for `tool_calls`, `role: "tool"`, `stream_options.include_usage`, and images.
   - Tool-bridge parser (split-header Muse DOM, fenced JSON, 1-turn auto-repair), stream prefix buffering (zero leaked JSON), delta-turn matching, compaction, parallel queueing, and 12s stuck-page failover.
2. **End-to-End Live Smoke Tests (real Muse.ai):**
   - Claude Code on WSL2 pointed at `ANTHROPIC_BASE_URL=http://127.0.0.1:<port>` running a `Read` -> `Edit` -> `Bash` loop on a temporary workspace.
   - Codex CLI (or `/v1/responses` smoke client) on a temporary workspace.
   - Upstream Admin UI, health check, and account pool status regression check.
