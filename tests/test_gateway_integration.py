"""End-to-end ASGI integration tests for museapi (Claude Code, Codex CLI, OpenAI Chat)."""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

HOME = tempfile.TemporaryDirectory(prefix="museapi-int-test-")
os.environ.update(
    MUSE2API_HOME=HOME.name,
    MUSE2API_PROFILE_ROOT=HOME.name,
    MUSE2API_KEY="gateway-test-key",
    MUSE2API_AUTO_UPDATE="0",
)

import app  # noqa: E402


async def _asgi_req(method: str, path: str, payload: dict | None = None, headers: dict[str, str] | None = None):
    body = json.dumps(payload).encode("utf-8") if payload is not None else b""
    req_headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("ascii")),
    ]
    for k, v in (headers or {}).items():
        req_headers.append((k.lower().encode("ascii"), v.encode("utf-8")))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "root_path": "",
        "client": ("127.0.0.1", 1),
        "server": ("127.0.0.1", 18610),
        "headers": req_headers,
    }
    sent, out = [False], {"status": 0, "headers": {}, "body": b""}
    done = asyncio.Event()

    async def receive():
        if sent[0]:
            await done.wait()
            return {"type": "http.disconnect"}
        sent[0] = True
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(msg):
        if msg["type"] == "http.response.start":
            out["status"] = msg["status"]
            out["headers"] = {k.decode().lower(): v.decode() for k, v in msg["headers"]}
        elif msg["type"] == "http.response.body":
            out["body"] += msg.get("body", b"")
            if not msg.get("more_body", False):
                done.set()

    await app.app(scope, receive, send)
    return out


class GatewayIntegrationTests(unittest.TestCase):
    def setUp(self):
        app.store.accounts = []
        app.store.tasks = {}
        app.store.add_account({"hatch_sess": "x"}, "acc-main")
        app.THREAD_STORE._entries.clear()
        app.THREAD_STORE._response_index.clear()
        self.calls: list[dict] = []
        self.queued_replies: list[list[str]] = []

        def fake_stream(cookies, prompt, expires, timeout, account_id=None, **kwargs):
            self.calls.append({"prompt": prompt, "account_id": account_id, "kwargs": kwargs})
            meta = kwargs.get("meta")
            if isinstance(meta, dict):
                meta["thread_url"] = "https://muse.ai/thread/thr_1"
                meta["account_id"] = account_id
            chunks = self.queued_replies.pop(0) if self.queued_replies else ["ok"]
            yield from chunks

        self.patches = [
            patch.object(app.THREAD_STORE, "_storage_path", None),
            patch.object(app, "safe_chat_stream", side_effect=fake_stream),
            patch.object(app.CFG, "api_key", "gateway-test-key"),
            patch.object(app.CFG, "tool_protocol", True),
            patch.object(app.CFG, "estimate_usage", True),
        ]
        for p in self.patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in reversed(self.patches)])

    def test_count_tokens_works_without_accounts_or_lock(self):
        app.store.accounts = []
        res = asyncio.run(
            _asgi_req(
                "POST",
                "/v1/messages/count_tokens",
                {"model": "claude-sonnet-4-5", "system": "Sys", "messages": [{"role": "user", "content": "Hello"}]},
                {"x-api-key": "gateway-test-key"},
            )
        )
        self.assertEqual(res["status"], 200)
        body = json.loads(res["body"])
        self.assertGreater(body["input_tokens"], 0)
        self.assertEqual(len(self.calls), 0)

    def test_claude_code_tool_use_sse_delta_reuse_and_repair(self):
        # Turn 1: SSE tool_use with Muse split-header DOM
        self.queued_replies.append(
            ['tool_calls\n\n```\n[{"id":"call_1","name":"Read","arguments":{"file_path":"app.py"}}]\n```']
        )
        tools = [{"name": "Read", "description": "Read", "input_schema": {"type": "object", "required": ["file_path"]}}]
        res1 = asyncio.run(
            _asgi_req(
                "POST",
                "/v1/messages",
                {
                    "model": "claude-sonnet-4-5",
                    "system": "Claude Code system prompt",
                    "messages": [{"role": "user", "content": "Read app.py"}],
                    "tools": tools,
                    "stream": True,
                },
                {"x-api-key": "gateway-test-key"},
            )
        )
        self.assertEqual(res1["status"], 200)
        sse_text = res1["body"].decode("utf-8")
        self.assertIn("input_json_delta", sse_text)
        self.assertIn('"stop_reason": "tool_use"', sse_text)
        self.assertNotIn("```", sse_text)
        self.assertIn("Do NOT attempt to use any cloud VM", self.calls[0]["prompt"])

        # Turn 2: tool_result -> matches THREAD_STORE -> delta prompt + reuse_thread_url!
        self.queued_replies.append(['```json\n{"protocol_version":2,"type":"final","message":"Done reading app.py."}\n```'])
        res2 = asyncio.run(
            _asgi_req(
                "POST",
                "/v1/messages",
                {
                    "model": "claude-sonnet-4-5",
                    "system": "Claude Code system prompt",
                    "messages": [
                        {"role": "user", "content": "Read app.py"},
                        {"role": "assistant", "content": [{"type": "tool_use", "id": "call_1", "name": "Read", "input": {"file_path": "app.py"}}]},
                        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "call_1", "content": "print(1)"}]},
                    ],
                    "tools": tools,
                    "stream": False,
                },
                {"x-api-key": "gateway-test-key"},
            )
        )
        self.assertEqual(res2["status"], 200)
        self.assertEqual(self.calls[1]["kwargs"].get("reuse_thread_url"), "https://muse.ai/thread/thr_1")
        self.assertNotIn("Claude Code system prompt", self.calls[1]["prompt"])
        self.assertIn("print(1)", self.calls[1]["prompt"])

        # PDF document block returns 400 clearly
        res_pdf = asyncio.run(
            _asgi_req(
                "POST",
                "/v1/messages",
                {
                    "model": "claude-sonnet-4-5",
                    "messages": [{"role": "user", "content": [{"type": "document", "source": {"type": "base64", "data": "AA=="}}]}],
                },
                {"x-api-key": "gateway-test-key"},
            )
        )
        self.assertEqual(res_pdf["status"], 400)

    def test_codex_responses_custom_tool_and_previous_response_id_reuse(self):
        self.queued_replies.append(
            ['```tool_calls\n[{"id":"call_p","name":"apply_patch","arguments":{"input":"*** Begin Patch"}}]\n```']
        )
        tools = [{"type": "custom", "name": "apply_patch", "description": "Apply patch"}]
        res1 = asyncio.run(
            _asgi_req(
                "POST",
                "/v1/responses",
                {
                    "model": "gpt-5-codex",
                    "instructions": "Codex instructions",
                    "input": [{"type": "message", "role": "user", "content": "Patch it"}],
                    "tools": tools,
                    "stream": False,
                },
                {"Authorization": "Bearer gateway-test-key"},
            )
        )
        self.assertEqual(res1["status"], 200)
        body1 = json.loads(res1["body"])
        self.assertEqual(body1["output"][0]["type"], "custom_tool_call")
        self.assertEqual(body1["output"][0]["input"], "*** Begin Patch")

        self.queued_replies.append(['```json\n{"protocol_version":2,"type":"final","message":"Patched cleanly."}\n```'])
        res2 = asyncio.run(
            _asgi_req(
                "POST",
                "/v1/responses",
                {
                    "model": "gpt-5-codex",
                    "instructions": "Codex instructions",
                    "previous_response_id": body1["id"],
                    "input": [
                        {"type": "message", "role": "user", "content": "Patch it"},
                        {"type": "custom_tool_call", "call_id": "call_p", "name": "apply_patch", "input": "*** Begin Patch"},
                        {"type": "custom_tool_call_output", "call_id": "call_p", "output": "ok"},
                    ],
                    "tools": tools,
                    "stream": True,
                },
                {"Authorization": "Bearer gateway-test-key"},
            )
        )
        self.assertEqual(res2["status"], 200)
        self.assertEqual(self.calls[1]["kwargs"].get("reuse_thread_url"), "https://muse.ai/thread/thr_1")
        self.assertIn("response.completed", res2["body"].decode("utf-8"))

    def test_openai_chat_completions_repair_and_models_list(self):
        models_res = asyncio.run(_asgi_req("GET", "/v1/models", headers={"Authorization": "Bearer gateway-test-key"}))
        self.assertEqual(models_res["status"], 200)
        ids = {m["id"] for m in json.loads(models_res["body"])["data"]}
        self.assertIn("claude-sonnet-4-5", ids)
        self.assertIn("gpt-5-codex", ids)

        self.queued_replies.append(['```tool_calls\n[{"id":"c1","name":"Read","arguments":{}}]\n```'])
        self.queued_replies.append(['```tool_calls\n[{"id":"c1","name":"Read","arguments":{"file_path":"ok.py"}}]\n```'])
        res = asyncio.run(
            _asgi_req(
                "POST",
                "/v1/chat/completions",
                {
                    "model": "unknown-custom-model",
                    "messages": [{"role": "user", "content": "Read ok.py"}],
                    "tools": [{"type": "function", "function": {"name": "Read", "parameters": {"type": "object", "required": ["file_path"]}}}],
                    "stream_options": {"include_usage": True},
                    "stream": False,
                },
                {"Authorization": "Bearer gateway-test-key"},
            )
        )
        self.assertEqual(res["status"], 200)
        body = json.loads(res["body"])
        self.assertEqual(body["choices"][0]["finish_reason"], "tool_calls")
        self.assertIn("ok.py", body["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"])
        self.assertEqual(len(self.calls), 2)

    def test_responses_codex_additional_tools_sse_emits_custom_tool_call(self):
        self.queued_replies.append(['```tool_calls\n[{"id":"call_ex1","name":"exec","arguments":{"input":"text(await tools.exec_command({cmd:\\"ls\\"}));"}}]\n```'])
        res = asyncio.run(
            _asgi_req(
                "POST",
                "/v1/responses",
                {
                    "model": "gpt-5.6-sol",
                    "instructions": "You are Codex",
                    "input": [
                        {
                            "type": "additional_tools",
                            "tools": [
                                {
                                    "type": "namespace",
                                    "name": "functions",
                                    "tools": [{"type": "custom", "name": "exec", "description": "Run JS"}],
                                }
                            ],
                        },
                        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "open youtube locally"}]},
                    ],
                    "stream": True,
                },
                {"Authorization": "Bearer gateway-test-key"},
            )
        )
        self.assertEqual(res["status"], 200)
        sent_prompt = self.calls[0]["prompt"]
        self.assertIn("<role>", sent_prompt)
        self.assertIn("built-in Browser", sent_prompt)
        self.assertIn("<tools>", sent_prompt)
        self.assertIn("- exec (custom):", sent_prompt)
        body = res["body"].decode("utf-8")
        self.assertIn("response.custom_tool_call_input.delta", body)
        self.assertIn("exec_command", body)

    def test_reuse_failover_switches_to_full_bridged_prompt_never_delta(self):
        # Stop the fake_stream patch from setUp so we test the REAL app.safe_chat_stream
        for p in reversed(self.patches):
            p.stop()
        self.patches.clear()

        app.store.accounts = []
        acc1 = app.store.add_account({"hatch_sess": "c1"}, "acc-1")
        acc2 = app.store.add_account({"hatch_sess": "c2"}, "acc-2")

        recorded_calls: list[dict] = []

        def fake_engine_chat_stream(cookies, prompt, expires=None, timeout=60, account_id=None, stop_event=None, **kwargs):
            recorded_calls.append({"account_id": account_id, "prompt": prompt, "reuse": kwargs.get("reuse_thread_url")})
            if len(recorded_calls) == 1:
                raise app.MuseGenerationError("等待助手首字响应超时")
            yield '```tool_calls\n[{"id":"c2","name":"exec","arguments":{"input":"ls"}}]\n```'

        with (
            patch.object(app.CFG, "api_key", "gateway-test-key"),
            patch.object(app.CFG, "tool_protocol", True),
            patch.object(app, "_renew_and_persist", side_effect=lambda aid, **kw: app.store.get_account(aid)),
            patch.object(app, "_sync_cookies", return_value={"synced": 0}),
            patch.object(app.engine, "start"),
            patch.object(app.engine, "close_current_page"),
            patch.object(app.engine, "reset_thread"),
            patch.object(app.engine, "current_thread_url", return_value="https://muse.ai/thread/thr_new"),
            patch.object(app.engine, "chat_stream", side_effect=fake_engine_chat_stream),
        ):
            # Seed THREAD_STORE so Turn 2 hits reuse=True on acc1
            from tool_bridge import CanonicalMessage, normalize_tools
            from thread_state import hash_message, hash_text, hash_tools

            raw_tools = [{"type": "custom", "name": "exec", "description": "Run JS"}]
            tools = normalize_tools(raw_tools, protocol="openai_responses")
            m1 = CanonicalMessage(role="user", text="hi")
            m2 = CanonicalMessage(role="assistant", text="hello")
            app.THREAD_STORE.record(
                acc1["id"],
                "https://muse.ai/thread/thr_old",
                hash_text("Codex sys"),
                hash_tools(tools),
                [hash_message(m1), hash_message(m2)],
            )

            res = asyncio.run(
                _asgi_req(
                    "POST",
                    "/v1/responses",
                    {
                        "model": "gpt-5.6-sol",
                        "instructions": "Codex sys",
                        "input": [
                            {"type": "message", "role": "user", "content": "hi"},
                            {"type": "message", "role": "assistant", "content": "hello"},
                            {"type": "message", "role": "user", "content": "open youtube"},
                        ],
                        "tools": raw_tools,
                        "stream": False,
                    },
                    {"Authorization": "Bearer gateway-test-key"},
                )
            )
        self.assertEqual(res["status"], 200)
        self.assertEqual(len(recorded_calls), 2)
        # Attempt 0: delta on acc1
        self.assertEqual(recorded_calls[0]["account_id"], acc1["id"])
        self.assertEqual(recorded_calls[0]["reuse"], "https://muse.ai/thread/thr_old")
        self.assertNotIn("<role>", recorded_calls[0]["prompt"])
        # Attempt 1: failover to acc2 MUST use full bridged prompt with <role> and <tools>
        self.assertEqual(recorded_calls[1]["account_id"], acc2["id"])
        self.assertIsNone(recorded_calls[1]["reuse"])
        self.assertIn("<role>", recorded_calls[1]["prompt"])
        self.assertIn("<tools>", recorded_calls[1]["prompt"])
        # Old poisoned thread on acc1 must be invalidated
        self.assertNotIn((acc1["id"], "https://muse.ai/thread/thr_old"), app.THREAD_STORE._entries)

    def test_reuse_single_account_failover_rebuilds_full_thread(self):
        for p in reversed(self.patches):
            p.stop()
        self.patches.clear()

        app.store.accounts = []
        acc1 = app.store.add_account({"hatch_sess": "c1"}, "acc-only")
        recorded_calls: list[dict] = []

        def fake_engine_chat_stream(cookies, prompt, expires=None, timeout=60, account_id=None, stop_event=None, **kwargs):
            recorded_calls.append({"account_id": account_id, "prompt": prompt, "reuse": kwargs.get("reuse_thread_url")})
            if len(recorded_calls) == 1:
                from engine import MuseThreadReuseError
                raise MuseThreadReuseError("empty hydration")
            yield '```json\n{"protocol_version":2,"type":"final","message":"Rebuilt OK"}\n```'

        with (
            patch.object(app.CFG, "api_key", "gateway-test-key"),
            patch.object(app.CFG, "tool_protocol", True),
            patch.object(app, "_renew_and_persist", side_effect=lambda aid, **kw: app.store.get_account(aid)),
            patch.object(app, "_sync_cookies", return_value={"synced": 0}),
            patch.object(app.engine, "start"),
            patch.object(app.engine, "close_current_page"),
            patch.object(app.engine, "reset_thread"),
            patch.object(app.engine, "current_thread_url", return_value="https://muse.ai/thread/thr_rebuilt"),
            patch.object(app.engine, "chat_stream", side_effect=fake_engine_chat_stream),
        ):
            from tool_bridge import CanonicalMessage, normalize_tools
            from thread_state import hash_message, hash_text, hash_tools

            raw_tools = [{"type": "custom", "name": "exec", "description": "Run JS"}]
            tools = normalize_tools(raw_tools, protocol="openai_responses")
            m1 = CanonicalMessage(role="user", text="hi")
            m2 = CanonicalMessage(role="assistant", text="hello")
            app.THREAD_STORE.record(
                acc1["id"],
                "https://muse.ai/thread/thr_lost",
                hash_text("Codex sys"),
                hash_tools(tools),
                [hash_message(m1), hash_message(m2)],
            )

            res = asyncio.run(
                _asgi_req(
                    "POST",
                    "/v1/responses",
                    {
                        "model": "gpt-5.6-sol",
                        "instructions": "Codex sys",
                        "input": [
                            {"type": "message", "role": "user", "content": "hi"},
                            {"type": "message", "role": "assistant", "content": "hello"},
                            {"type": "message", "role": "user", "content": "next"},
                        ],
                        "tools": raw_tools,
                        "stream": False,
                    },
                    {"Authorization": "Bearer gateway-test-key"},
                )
            )
        self.assertEqual(res["status"], 200)
        self.assertEqual(len(recorded_calls), 2)
        self.assertEqual(recorded_calls[1]["account_id"], acc1["id"])
        self.assertIsNone(recorded_calls[1]["reuse"])
        self.assertIn("<role>", recorded_calls[1]["prompt"])

    def test_repair_runner_uses_failover_account_cookies(self):
        app.store.accounts = []
        acc1 = app.store.add_account({"hatch_sess": "cookie-1"}, "acc-1")
        acc2 = app.store.add_account({"hatch_sess": "cookie-2"}, "acc-2")
        meta = {"account_id": acc2["id"], "thread_url": "https://muse.ai/thread/thr_2"}

        seen: list[dict] = []

        def fake_call(cookies, prompt, expires, timeout, account_id=None, **kwargs):
            seen.append({"cookies": cookies, "account_id": account_id, "fallback": kwargs.get("fallback_prompt")})
            yield "fixed"

        with patch.object(app, "_call_chat_stream", side_effect=fake_call):
            runner = app._make_repair_runner(acc1, 60, meta, fallback_prompt="<role>full</role>")
            out = runner("bad json", ["exec"])
        self.assertEqual(out, "fixed")
        self.assertEqual(seen[0]["account_id"], acc2["id"])
        self.assertEqual(seen[0]["cookies"], {"hatch_sess": "cookie-2"})
        self.assertIn("<role>full</role>", seen[0]["fallback"])

    def test_codex_responses_reuses_thread_across_text_plus_multi_tool_and_large_history(self):
        self.queued_replies.append(
            [
                'Checking two files.\n```tool_calls\n'
                '[{"id":"c1","name":"exec","arguments":{"input":"cat a.py"}},'
                '{"id":"c2","name":"exec","arguments":{"input":"cat b.py"}}]\n```'
            ]
        )
        tools = [{"type": "custom", "name": "exec", "description": "Run local command"}]
        res1 = asyncio.run(
            _asgi_req(
                "POST",
                "/v1/responses",
                {
                    "model": "gpt-5-codex",
                    "instructions": "Codex instructions",
                    "input": [{"type": "message", "role": "user", "content": "Inspect files"}],
                    "tools": tools,
                    "stream": False,
                },
                {"Authorization": "Bearer gateway-test-key"},
            )
        )
        self.assertEqual(res1["status"], 200)
        body1 = json.loads(res1["body"])
        self.assertEqual(len([x for x in body1["output"] if x["type"] == "custom_tool_call"]), 2)

        # Turn 2 sends back separate message + 2 custom_tool_call items + huge tool outputs (> max_prompt_chars)
        huge_out = "x" * 10000
        self.queued_replies.append(['```json\n{"protocol_version":2,"type":"final","message":"All done."}\n```'])
        with patch.object(app.CFG, "max_prompt_chars", 9000):
            res2 = asyncio.run(
                _asgi_req(
                    "POST",
                    "/v1/responses",
                    {
                        "model": "gpt-5-codex",
                        "instructions": "Codex instructions",
                        "previous_response_id": body1["id"],
                        "input": [
                            {"type": "message", "role": "user", "content": "Inspect files"},
                            {"type": "message", "role": "assistant", "content": "Checking two files."},
                            {"type": "custom_tool_call", "call_id": "c1", "name": "exec", "input": "cat a.py"},
                            {"type": "custom_tool_call", "call_id": "c2", "name": "exec", "input": "cat b.py"},
                            {"type": "custom_tool_call_output", "call_id": "c1", "output": huge_out},
                            {"type": "custom_tool_call_output", "call_id": "c2", "output": "ok b"},
                        ],
                        "tools": tools,
                        "stream": True,
                    },
                    {"Authorization": "Bearer gateway-test-key"},
                )
            )
        self.assertEqual(res2["status"], 200)
        self.assertEqual(self.calls[1]["kwargs"].get("reuse_thread_url"), "https://muse.ai/thread/thr_1")

    def test_codex_responses_recovers_from_narration_only_mid_loop_reply(self):
        # First reply: model only narrates intent without calling a tool
        self.queued_replies.append(["Đang đọc lại toàn bộ các file liên quan để triển khai P0"])
        # Repair nudge reply: model emits the actual tool_calls block
        self.queued_replies.append(
            ['```tool_calls\n[{"id":"c_next","name":"exec","arguments":{"input":"cat health.py"}}]\n```']
        )
        tools = [{"type": "custom", "name": "exec", "description": "Run local command"}]
        res = asyncio.run(
            _asgi_req(
                "POST",
                "/v1/responses",
                {
                    "model": "gpt-5-codex",
                    "instructions": "Codex instructions",
                    "input": [
                        {"type": "message", "role": "user", "content": "làm p0 trước"},
                        {"type": "custom_tool_call", "call_id": "c1", "name": "exec", "input": "ls"},
                        {"type": "custom_tool_call_output", "call_id": "c1", "output": "health.py\napp.py"},
                    ],
                    "tools": tools,
                    "stream": True,
                },
                {"Authorization": "Bearer gateway-test-key"},
            )
        )
        self.assertEqual(res["status"], 200)
        raw_sse = res["body"].decode("utf-8")
        self.assertIn("custom_tool_call", raw_sse)
        self.assertIn("cat health.py", raw_sse)
        # Strict envelope mode holds mid-loop narration silently so only the repaired tool call is emitted
        self.assertNotIn("Đang đọc lại toàn bộ các file liên quan để triển khai P0", raw_sse)
        self.assertEqual(len(self.calls), 2)

    def test_tool_choice_none_does_not_trigger_narration_repair(self):
        self.queued_replies.append(["Đang đọc lại toàn bộ các file liên quan để triển khai P0"])
        tools = [{"type": "custom", "name": "exec", "description": "Run local command"}]
        res = asyncio.run(
            _asgi_req(
                "POST",
                "/v1/responses",
                {
                    "model": "gpt-5-codex",
                    "instructions": "Codex instructions",
                    "input": [{"type": "message", "role": "user", "content": "status?"}],
                    "tools": tools,
                    "tool_choice": "none",
                    "stream": True,
                },
                {"Authorization": "Bearer gateway-test-key"},
            )
        )
        self.assertEqual(res["status"], 200)
        raw_sse = res["body"].decode("utf-8")
        self.assertNotIn("custom_tool_call", raw_sse)
        self.assertIn("Đang đọc lại toàn bộ các file liên quan để triển khai P0", raw_sse)
        self.assertEqual(len(self.calls), 1)

    def test_codex_responses_recovers_from_bridge_refusal_reply(self):
        refusal = (
            "Mình hiểu bạn muốn sửa thẳng, nhưng ở chat web này mình không ghi được vào "
            "`G:\\wireguardcustom` trên máy bạn."
        )
        self.queued_replies.append([refusal])
        self.queued_replies.append([
            '```json\n{"protocol_version":2,"type":"tool_calls","calls":[{"id":"c_recover","name":"exec","arguments":{"input":"cat Abstractions.cs"}}]}\n```'
        ])
        tools = [{"type": "custom", "name": "exec", "description": "Run local command"}]
        res = asyncio.run(
            _asgi_req(
                "POST",
                "/v1/responses",
                {
                    "model": "gpt-5-codex",
                    "instructions": "Codex instructions",
                    "input": [{"type": "message", "role": "user", "content": "sửa thẳng vào dự án cho tôi đi"}],
                    "tools": tools,
                    "stream": True,
                },
                {"Authorization": "Bearer gateway-test-key"},
            )
        )
        self.assertEqual(res["status"], 200)
        raw_sse = res["body"].decode("utf-8")
        self.assertIn("custom_tool_call", raw_sse)
        self.assertIn("cat Abstractions.cs", raw_sse)
        # Strict envelope gate must NOT leak refusal prose to client
        self.assertNotIn("chat web này", raw_sse)
        self.assertNotIn("không ghi được", raw_sse)
        self.assertEqual(len(self.calls), 2)

        # When tool_choice="none", refusal-like text must NOT trigger a second call
        self.calls.clear()
        self.queued_replies.clear()
        self.queued_replies.append([refusal])
        res_none = asyncio.run(
            _asgi_req(
                "POST",
                "/v1/responses",
                {
                    "model": "gpt-5-codex",
                    "instructions": "Codex instructions",
                    "input": [{"type": "message", "role": "user", "content": "sửa thẳng vào dự án cho tôi đi"}],
                    "tools": tools,
                    "tool_choice": "none",
                    "stream": True,
                },
                {"Authorization": "Bearer gateway-test-key"},
            )
        )
        self.assertEqual(res_none["status"], 200)
        self.assertEqual(len(self.calls), 1)

    def test_persistent_refusal_invalidates_poisoned_thread_and_recovers_via_stage2(self):
        refusal = (
            "Mình hiểu bạn muốn sửa thẳng, nhưng ở chat web này mình không ghi được vào "
            "G:\\wireguardcustom trên máy bạn."
        )
        # Case A: Stage 0 + Stage 1 refuse, Stage 2 fresh-thread retry succeeds!
        app.store.add_account({"hatch_sess": "y"}, "acc-backup")
        self.queued_replies.append([refusal])
        self.queued_replies.append([refusal])
        self.queued_replies.append([
            '```json\n{"protocol_version":2,"type":"tool_calls","calls":[{"id":"c_stage2","name":"exec","arguments":{"input":"cat ok.txt"}}]}\n```'
        ])
        tools = [{"type": "custom", "name": "exec", "description": "Run local command"}]
        res_s2 = asyncio.run(
            _asgi_req(
                "POST",
                "/v1/responses",
                {
                    "model": "gpt-5-codex",
                    "instructions": "Codex instructions",
                    "input": [{"type": "message", "role": "user", "content": "sửa thẳng vào dự án đi"}],
                    "tools": tools,
                    "stream": True,
                },
                {"Authorization": "Bearer gateway-test-key"},
            )
        )
        self.assertEqual(res_s2["status"], 200)
        raw_s2 = res_s2["body"].decode("utf-8")
        self.assertIn("cat ok.txt", raw_s2)
        self.assertNotIn("không ghi được", raw_s2)
        self.assertEqual(len(self.calls), 3)

        # Case B: All 3 stages (0, Stage 1, Stage 2) refuse -> invalidates THREAD_STORE and returns clean fallback
        self.calls.clear()
        self.queued_replies.clear()
        app.THREAD_STORE._entries.clear()
        app.THREAD_STORE._response_index.clear()
        self.queued_replies.append([refusal])
        self.queued_replies.append([refusal])
        self.queued_replies.append([refusal])
        res1 = asyncio.run(
            _asgi_req(
                "POST",
                "/v1/responses",
                {
                    "model": "gpt-5-codex",
                    "instructions": "Codex instructions",
                    "input": [{"type": "message", "role": "user", "content": "sửa thẳng vào dự án đi"}],
                    "tools": tools,
                    "stream": True,
                },
                {"Authorization": "Bearer gateway-test-key"},
            )
        )
        self.assertEqual(res1["status"], 200)
        self.assertIn("không ghi được", res1["body"].decode("utf-8"))
        # Poisoned thread must be invalidated from THREAD_STORE
        self.assertEqual(len(app.THREAD_STORE._entries), 0)

        # Turn 2: next request MUST start a fresh thread (reuse_thread_url=None) with full <role>/<tools>
        self.queued_replies.append([
            '```json\n{"protocol_version":2,"type":"tool_calls","calls":[{"id":"c_fresh","name":"exec","arguments":{"input":"ls"}}]}\n```'
        ])
        res2 = asyncio.run(
            _asgi_req(
                "POST",
                "/v1/responses",
                {
                    "model": "gpt-5-codex",
                    "instructions": "Codex instructions",
                    "input": [
                        {"type": "message", "role": "user", "content": "sửa thẳng vào dự án đi"},
                        {"type": "message", "role": "assistant", "content": refusal},
                        {"type": "message", "role": "user", "content": "thử lại đi"},
                    ],
                    "tools": tools,
                    "stream": False,
                },
                {"Authorization": "Bearer gateway-test-key"},
            )
        )
        self.assertEqual(res2["status"], 200)
        self.assertIsNone(self.calls[-1]["kwargs"].get("reuse_thread_url"))
        self.assertIn("<role>", self.calls[-1]["prompt"])
        # Prior assistant refusal carried in client history must be scrubbed from the rebuilt prompt
        self.assertNotIn("chat web này", self.calls[-1]["prompt"])
        self.assertEqual(json.loads(res2["body"])["output"][0]["type"], "custom_tool_call")

    def test_sse_with_keepalive_and_delta_images_on_reused_thread(self):
        import time
        from services.chat_gateway import sse_with_keepalive

        # 1. Keepalive comments emitted during silent producer pause, real chunks preserved
        def slow_gen():
            time.sleep(0.08)
            yield "data: hello\n\n"

        out = list(sse_with_keepalive(slow_gen(), interval=0.025))
        self.assertIn(": keepalive\n\n", out)
        self.assertEqual(out[-1], "data: hello\n\n")

        # 2. Reused thread skips re-uploading historical images on text-only turn 2
        prep_calls = []
        orig_prepare = app._prepare_reference_images

        def spy_prepare(imgs):
            prep_calls.append(list(imgs))
            return [f"/tmp/{i}.png" for i in range(len(imgs))]

        app._prepare_reference_images = spy_prepare
        try:
            self.queued_replies.append(["Saw image 1."])
            res1 = asyncio.run(
                _asgi_req(
                    "POST",
                    "/v1/responses",
                    {
                        "model": "gpt-5-codex",
                        "input": [
                            {
                                "type": "message",
                                "role": "user",
                                "content": [
                                    {"type": "input_text", "text": "describe"},
                                    {"type": "input_image", "image_url": "data:image/png;base64,AA=="},
                                ],
                            }
                        ],
                        "stream": False,
                    },
                    {"Authorization": "Bearer gateway-test-key"},
                )
            )
            self.assertEqual(res1["status"], 200)
            self.assertEqual(len(prep_calls), 1)
            self.assertEqual(self.calls[-1]["kwargs"].get("reference_images"), ["/tmp/0.png"])

            # Turn 2: text-only follow-up reuses thread and must NOT prepare or upload old image
            self.queued_replies.append(["Follow-up answer."])
            res2 = asyncio.run(
                _asgi_req(
                    "POST",
                    "/v1/responses",
                    {
                        "model": "gpt-5-codex",
                        "input": [
                            {
                                "type": "message",
                                "role": "user",
                                "content": [
                                    {"type": "input_text", "text": "describe"},
                                    {"type": "input_image", "image_url": "data:image/png;base64,AA=="},
                                ],
                            },
                            {"type": "message", "role": "assistant", "content": "Saw image 1."},
                            {"type": "message", "role": "user", "content": "what color?"},
                        ],
                        "stream": False,
                    },
                    {"Authorization": "Bearer gateway-test-key"},
                )
            )
            self.assertEqual(res2["status"], 200)
            self.assertEqual(len(prep_calls), 1)
            self.assertIsNotNone(self.calls[-1]["kwargs"].get("reuse_thread_url"))
            self.assertIsNone(self.calls[-1]["kwargs"].get("reference_images"))
        finally:
            app._prepare_reference_images = orig_prepare

    def test_codex_responses_reuses_thread_across_command_sessions_developer_updates(self):
        tools = [
            {
                "type": "namespace",
                "name": "functions",
                "tools": [{"type": "custom", "name": "exec", "description": "run js"}],
            }
        ]
        base_inp = [
            {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "Lead instructions"}]},
            {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Optimize project"}]},
        ]
        self.queued_replies.append([
            '```tool_calls\n[{"id":"c1","name":"exec","arguments":{"input":"text(1)"}}]\n```'
        ])
        r1 = asyncio.run(
            _asgi_req(
                "POST",
                "/v1/responses",
                {"model": "gpt-6.2-sol", "instructions": "Codex", "tools": tools, "input": base_inp, "stream": False},
                {"Authorization": "Bearer gateway-test-key"},
            )
        )
        self.assertEqual(r1["status"], 200)
        self.assertIsNone(self.calls[0]["kwargs"].get("reuse_thread_url"))
        acc_first = self.calls[0]["account_id"]

        turn2_inp = [
            *base_inp,
            {"type": "custom_tool_call", "call_id": "c1", "name": "exec", "input": "text(1)"},
            {"type": "custom_tool_call_output", "call_id": "c1", "output": "ok1"},
            {
                "type": "message",
                "role": "developer",
                "content": [{"type": "input_text", "text": "<command_sessions>running 101</command_sessions>"}],
            },
        ]
        self.queued_replies.append([
            '```tool_calls\n[{"id":"c2","name":"exec","arguments":{"input":"text(2)"}}]\n```'
        ])
        r2 = asyncio.run(
            _asgi_req(
                "POST",
                "/v1/responses",
                {"model": "gpt-6.2-sol", "instructions": "Codex", "tools": tools, "input": turn2_inp, "stream": False},
                {"Authorization": "Bearer gateway-test-key"},
            )
        )
        self.assertEqual(r2["status"], 200)
        self.assertEqual(self.calls[1]["kwargs"].get("reuse_thread_url"), "https://muse.ai/thread/thr_1")
        self.assertEqual(self.calls[1]["account_id"], acc_first)
        self.assertIn("<command_sessions>running 101</command_sessions>", self.calls[1]["prompt"])

        turn3_inp = [
            *turn2_inp,
            {"type": "custom_tool_call", "call_id": "c2", "name": "exec", "input": "text(2)"},
            {"type": "custom_tool_call_output", "call_id": "c2", "output": "ok2"},
            {
                "type": "message",
                "role": "developer",
                "content": [{"type": "input_text", "text": "<command_sessions>exited 101</command_sessions>"}],
            },
        ]
        self.queued_replies.append([
            '```json\n{"protocol_version":2,"type":"final","message":"All done"}\n```'
        ])
        r3 = asyncio.run(
            _asgi_req(
                "POST",
                "/v1/responses",
                {"model": "gpt-6.2-sol", "instructions": "Codex", "tools": tools, "input": turn3_inp, "stream": False},
                {"Authorization": "Bearer gateway-test-key"},
            )
        )
        self.assertEqual(r3["status"], 200)
        self.assertEqual(self.calls[2]["kwargs"].get("reuse_thread_url"), "https://muse.ai/thread/thr_1")
        self.assertEqual(self.calls[2]["account_id"], acc_first)
        self.assertIn("<command_sessions>exited 101</command_sessions>", self.calls[2]["prompt"])


if __name__ == "__main__":
    unittest.main()
