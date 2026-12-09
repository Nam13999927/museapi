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
        self.queued_replies.append(["Done reading app.py."])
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

        self.queued_replies.append(["Patched cleanly."])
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
        self.assertIn('"name": "exec"', sent_prompt)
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
            yield "Rebuilt OK"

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


if __name__ == "__main__":
    unittest.main()
