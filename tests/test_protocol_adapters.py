"""Tests for multi-protocol adapters: Anthropic Messages, OpenAI Responses, OpenAI Chat Completions."""
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from protocol_adapters import (
    estimate_anthropic_input_tokens,
    estimate_tokens,
    format_anthropic_message,
    format_openai_chat_response,
    format_responses_envelope,
    iter_anthropic_sse,
    iter_openai_chat_sse,
    iter_responses_sse,
    parse_anthropic_request,
    parse_openai_chat_request,
    parse_responses_request,
)
from tool_bridge import CanonicalTool, CanonicalToolCall, ParsedToolResult


def _parse_named_sse(raw_chunks: list[str]) -> list[tuple[str, dict]]:
    out = []
    for block in "".join(raw_chunks).strip().split("\n\n"):
        if not block.strip():
            continue
        ev = ""
        data = None
        for line in block.splitlines():
            if line.startswith("event: "):
                ev = line[7:].strip()
            elif line.startswith("data: "):
                raw = line[6:].strip()
                if raw != "[DONE]":
                    data = json.loads(raw)
        if data is not None:
            out.append((ev, data))
    return out


class ProtocolAdaptersTests(unittest.TestCase):
    def test_anthropic_request_parsing_images_and_rejects_pdf(self):
        parsed = parse_anthropic_request(
            {
                "model": "claude-sonnet-4-5",
                "system": [{"type": "text", "text": "Be terse."}],
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "Look at this"},
                            {
                                "type": "image",
                                "source": {"type": "base64", "media_type": "image/png", "data": "QUJD"},
                            },
                        ],
                    },
                    {
                        "role": "assistant",
                        "content": [{"type": "tool_use", "id": "tu_1", "name": "Read", "input": {"file_path": "a.py"}}],
                    },
                    {
                        "role": "user",
                        "content": [{"type": "tool_result", "tool_use_id": "tu_1", "content": "ok"}],
                    },
                ],
                "tools": [{"name": "Read", "description": "Read file", "input_schema": {"type": "object", "required": ["file_path"]}}],
            }
        )
        self.assertEqual(parsed.system_text, "Be terse.")
        self.assertEqual(parsed.images, ["data:image/png;base64,QUJD"])
        self.assertEqual(parsed.messages[1].tool_calls[0].name, "Read")
        self.assertEqual(parsed.messages[2].role, "tool")

        with self.assertRaises(ValueError) as ctx:
            parse_anthropic_request(
                {
                    "messages": [
                        {"role": "user", "content": [{"type": "document", "source": {"type": "base64", "data": "JVBERi0="}}]}
                    ]
                }
            )
        self.assertIn("document", str(ctx.exception))

        many_images = parse_anthropic_request(
            {
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": f"IMG{i}"}}
                            for i in range(12)
                        ],
                    }
                ]
            }
        )
        self.assertEqual(len(many_images.images), 10)
        self.assertEqual(many_images.images[0], "data:image/png;base64,IMG2")
        self.assertEqual(many_images.images[-1], "data:image/png;base64,IMG11")

    def test_anthropic_non_stream_and_sse_tool_use_and_count_tokens(self):
        tools = [CanonicalTool(name="Read", parameters={"type": "object", "required": ["file_path"]})]
        msg = format_anthropic_message(
            "msg_1",
            "claude-sonnet-4-5",
            ParsedToolResult(tool_calls=[CanonicalToolCall(id="call_1", name="Read", arguments={"file_path": "x.py"})], text=""),
            input_tokens=100,
            output_tokens=20,
        )
        self.assertEqual(msg["stop_reason"], "tool_use")
        self.assertEqual(msg["content"][0]["type"], "tool_use")

        raw = ['tool_calls\n\n```\n[{"id":"call_1","name":"Read","arguments":{"file_path":"x.py"}}]\n```']
        sse = list(iter_anthropic_sse("msg_1", "claude-sonnet-4-5", raw, tools, "auto", 100, estimate_tokens))
        events = _parse_named_sse(sse)
        names = [n for n, _ in events]
        self.assertIn("message_start", names)
        self.assertIn("content_block_start", names)
        self.assertIn("message_stop", names)
        deltas = [d for n, d in events if n == "content_block_delta"]
        self.assertTrue(any(d["delta"]["type"] == "input_json_delta" for d in deltas))
        msg_delta = [d for n, d in events if n == "message_delta"][0]
        self.assertEqual(msg_delta["delta"]["stop_reason"], "tool_use")

        toks = estimate_anthropic_input_tokens({"system": "Hello", "messages": [{"role": "user", "content": "World"}]})
        self.assertGreater(toks, 0)

    def test_responses_custom_and_function_tools_and_sse(self):
        parsed = parse_responses_request(
            {
                "model": "gpt-5-codex",
                "instructions": "Code cleanly",
                "previous_response_id": "resp_prev",
                "input": [
                    {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Patch it"}, {"type": "input_image", "image_url": "data:image/png;base64,QUJD"}]},
                    {"type": "custom_tool_call", "call_id": "c1", "name": "apply_patch", "input": "*** Begin Patch"},
                    {"type": "custom_tool_call_output", "call_id": "c1", "output": "applied"},
                ],
                "tools": [
                    {"type": "function", "name": "shell", "parameters": {"type": "object", "required": ["command"]}},
                    {"type": "custom", "name": "apply_patch", "description": "Apply patch"},
                ],
            }
        )
        self.assertEqual(parsed.previous_response_id, "resp_prev")
        self.assertEqual(parsed.images, ["data:image/png;base64,QUJD"])
        self.assertEqual(parsed.messages[1].tool_calls[0].kind, "custom")
        self.assertEqual(parsed.messages[2].role, "tool")

        env = format_responses_envelope(
            "resp_1",
            "msg_1",
            1700000000,
            "gpt-5-codex",
            ParsedToolResult(tool_calls=[CanonicalToolCall(id="c2", name="apply_patch", arguments="*** Patch", kind="custom")], text=""),
            "completed",
            50,
            10,
        )
        self.assertEqual(env["output"][0]["type"], "custom_tool_call")
        self.assertEqual(env["output"][0]["input"], "*** Patch")

        raw = ['```tool_calls\n[{"id":"c2","name":"apply_patch","arguments":{"input":"*** Patch"}}]\n```']
        sse = list(iter_responses_sse("resp_1", "msg_1", 1700000000, "gpt-5-codex", raw, parsed.tools, "auto", 50, estimate_tokens))
        events = _parse_named_sse(sse)
        names = [n for n, _ in events]
        self.assertIn("response.created", names)
        self.assertIn("response.custom_tool_call_input.delta", names)
        self.assertIn("response.completed", names)

    def test_openai_chat_repair_runner_invoked_once_on_malformed_json(self):
        parsed = parse_openai_chat_request(
            {
                "model": "gpt-4o",
                "messages": [
                    {"role": "user", "content": [{"type": "text", "text": "Hi"}, {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,QUJD"}}]},
                    {"role": "assistant", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "Read", "arguments": "{\"file_path\":\"a.py\"}"}}]},
                    {"role": "tool", "tool_call_id": "c1", "content": "ok"},
                ],
                "tools": [{"type": "function", "function": {"name": "Read", "parameters": {"type": "object", "required": ["file_path"]}}}],
            }
        )
        self.assertEqual(parsed.images, ["data:image/jpeg;base64,QUJD"])

        repair_calls = []

        def repair_runner(err: str, allowed: list[str]) -> str:
            repair_calls.append(err)
            return '```tool_calls\n[{"id":"c9","name":"Read","arguments":{"file_path":"fixed.py"}}]\n```'

        bad_stream = ['tool_calls\n\n```\n[{"id":"c9","name":"Read","arguments":bad}]\n```']
        sse = list(
            iter_openai_chat_sse(
                "cid_1",
                1700000000,
                "gpt-4o",
                bad_stream,
                parsed.tools,
                "auto",
                True,
                20,
                estimate_tokens,
                repair_runner=repair_runner,
            )
        )
        self.assertEqual(len(repair_calls), 1)
        joined = "".join(sse)
        self.assertIn('"finish_reason": "tool_calls"', joined)
        self.assertIn("fixed.py", joined)
        self.assertNotIn(":bad", joined)

    def test_responses_codex_additional_tools_removals_and_namespace_output(self):
        parsed = parse_responses_request(
            {
                "model": "gpt-5.6-sol",
                "instructions": "Codex",
                "input": [
                    {
                        "type": "additional_tools",
                        "tools": [
                            {"type": "namespace", "name": "functions", "tools": [{"type": "custom", "name": "exec", "description": "v1"}]},
                            {"type": "namespace", "name": "clock", "tools": [{"type": "function", "name": "sleep"}]},
                            {"type": "namespace", "name": "mcp__cua_repl", "tools": [{"type": "function", "name": "js", "parameters": {"type": "object", "required": ["code"]}}]},
                        ],
                    },
                    {
                        "type": "message",
                        "role": "developer",
                        "content": [{"type": "input_text", "text": "The following namespaces are no longer available:\n- clock"}],
                    },
                    {
                        "type": "additional_tools",
                        "tools": [
                            {"type": "namespace", "name": "functions", "tools": [{"type": "custom", "name": "exec", "description": "v2"}]},
                        ],
                    },
                    {"type": "custom_tool_call_output", "call_id": "c_prev", "output": [{"type": "input_text", "text": "done"}]},
                    {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "run"}]},
                ],
            }
        )
        self.assertEqual([t.name for t in parsed.tools], ["exec", "mcp__cua_repl.js"])
        self.assertEqual(parsed.tools[0].description, "v2")
        self.assertEqual(parsed.messages[0].text, "done")

        env = format_responses_envelope(
            "resp_1",
            "msg_1",
            1700000000,
            "gpt-5.6-sol",
            ParsedToolResult(
                tool_calls=[
                    CanonicalToolCall(id="c1", name="exec", arguments="text(1)", kind="custom", namespace=None),
                    CanonicalToolCall(id="c2", name="js", arguments={"code": "1+1"}, kind="function", namespace="mcp__cua_repl"),
                ],
                text="",
            ),
            "completed",
            10,
            5,
        )
        self.assertNotIn("namespace", env["output"][0])
        self.assertTrue(env["output"][0]["id"].startswith("ctc_"))
        self.assertEqual(env["output"][1]["namespace"], "mcp__cua_repl")
        self.assertEqual(env["output"][1]["name"], "js")

        raw = ['```tool_calls\n[{"id":"c2","name":"mcp__cua_repl.js","arguments":{"code":"1+1"}}]\n```']
        sse = list(iter_responses_sse("resp_2", "msg_2", 1700000000, "gpt-5.6-sol", raw, parsed.tools, "auto", 10, estimate_tokens))
        events = _parse_named_sse(sse)
        done_items = [d["item"] for n, d in events if n == "response.output_item.done"]
        self.assertEqual(done_items[0]["namespace"], "mcp__cua_repl")
        self.assertEqual(done_items[0]["name"], "js")

    def test_strict_envelope_sse_holds_refusal_and_repairs_without_leaking(self):
        rid = "abc123def456"
        tools = [CanonicalTool(name="exec", kind="custom", parameters={"type": "object", "required": ["input"]})]
        refusal_chunks = [
            "Mình hiểu bạn muốn sửa thẳng, ",
            "nhưng ở chat web này mình không ghi được vào G:\\wireguardcustom trên máy bạn.",
        ]
        repair_reasons = []

        def repair_runner(reason: str, allowed: list[str]) -> str:
            repair_reasons.append(reason)
            return f'```json\n{{"protocol_version":2,"request_id":"{rid}","type":"tool_calls","calls":[{{"id":"c1","name":"exec","arguments":{{"input":"ls"}}}}]}}\n```'

        result_out = {}
        sse = list(
            iter_responses_sse(
                "resp_strict_1",
                "msg_strict_1",
                1700000000,
                "gpt-6.2-sol",
                refusal_chunks,
                tools,
                "auto",
                50,
                estimate_tokens,
                repair_runner=repair_runner,
                result_out=result_out,
                request_id=rid,
            )
        )
        raw_sse = "".join(sse)
        self.assertEqual(len(repair_reasons), 1)
        self.assertIn("active local workspace bridge", repair_reasons[0])
        # Zero refusal text leaked to client SSE!
        self.assertNotIn("chat web này", raw_sse)
        self.assertNotIn("không ghi được", raw_sse)
        self.assertIn("response.custom_tool_call_input.delta", raw_sse)
        self.assertEqual(result_out["parsed"].tool_calls[0].name, "exec")

    def test_strict_envelope_sse_streams_final_and_falls_back_cleanly_if_repair_stays_plain(self):
        rid = "fedcba654321"
        tools = [CanonicalTool(name="Read", parameters={"type": "object", "required": ["file_path"]})]

        # 1. Valid type:final streams clean message text with zero JSON wrapper
        final_chunks = [
            '```json\n{"protocol_version":2,',
            f'"request_id":"{rid}","type":"final","message":"Đã sửa ',
            'xong P0.\\nTest OK."}\n```',
        ]
        sse1 = list(
            iter_anthropic_sse(
                "msg_f1",
                "claude-sonnet-4-5",
                final_chunks,
                tools,
                "auto",
                10,
                estimate_tokens,
                request_id=rid,
            )
        )
        events1 = _parse_named_sse(sse1)
        deltas1 = [d["delta"]["text"] for n, d in events1 if n == "content_block_delta" and d["delta"]["type"] == "text_delta"]
        self.assertEqual("".join(deltas1), "Đã sửa xong P0.\nTest OK.")
        self.assertNotIn("protocol_version", "".join(sse1))

        # 2. Plain text repaired into valid type:final emits repaired text (not blank!)
        sse2 = list(
            iter_openai_chat_sse(
                "cid_f2",
                1700000000,
                "gpt-4o",
                ["Plain answer without JSON wrapper."],
                tools,
                "auto",
                False,
                10,
                estimate_tokens,
                repair_runner=lambda err, allowed: f'```json\n{{"protocol_version":2,"request_id":"{rid}","type":"final","message":"Wrapped final answer."}}\n```',
                request_id=rid,
            )
        )
        raw2 = "".join(sse2)
        self.assertIn("Wrapped final answer.", raw2)
        self.assertNotIn("Plain answer without JSON wrapper.", raw2)

        # 3. Persistent plain text after repair falls back to text instead of empty output
        sse3 = list(
            iter_responses_sse(
                "resp_f3",
                "msg_f3",
                1700000000,
                "gpt-5-codex",
                ["Still plain text 1"],
                tools,
                "auto",
                10,
                estimate_tokens,
                repair_runner=lambda err, allowed: "Still plain text 2",
                request_id=rid,
            )
        )
        self.assertIn("Still plain text 2", "".join(sse3))

    def test_strict_envelope_final_refusal_repaired_to_final_keeps_stream_and_parsed_in_sync(self):
        rid = "112233445566"
        tools = [CanonicalTool(name="exec", kind="custom", parameters={"type": "object", "required": ["input"]})]
        wrapped_refusal = [
            f'```json\n{{"protocol_version":2,"request_id":"{rid}","type":"final","message":"Ở chat web này mình không ghi được vào G:\\\\wireguardcustom"}}\n```'
        ]
        result_out = {}
        sse = list(
            iter_responses_sse(
                "resp_sync",
                "msg_sync",
                1700000000,
                "gpt-6.2-sol",
                wrapped_refusal,
                tools,
                "auto",
                10,
                estimate_tokens,
                repair_runner=lambda err, allowed: f'```json\n{{"protocol_version":2,"request_id":"{rid}","type":"final","message":"Đã xác nhận cầu nối sẵn sàng."}}\n```',
                result_out=result_out,
                request_id=rid,
            )
        )
        events = _parse_named_sse(sse)
        streamed = "".join(d["delta"] for n, d in events if n == "response.output_text.delta")
        self.assertIn("Đã xác nhận cầu nối sẵn sàng.", streamed)
        self.assertNotIn("không ghi được", streamed)
        self.assertEqual(result_out["parsed"].text, streamed)

    def test_stage2_fresh_retry_triggers_only_when_stage1_still_refuses(self):
        rid1 = "aaaa11112222"
        rid2 = "bbbb33334444"
        tools = [CanonicalTool(name="exec", kind="custom", parameters={"type": "object", "required": ["input"]})]
        refusal = "Ở chat web này mình không ghi được vào G:\\wireguardcustom trên máy bạn."

        stage1_calls = []
        stage2_calls = []

        def repair_runner(reason: str, allowed: list[str]) -> str:
            stage1_calls.append(reason)
            return f'```json\n{{"protocol_version":2,"request_id":"{rid1}","type":"final","message":"{refusal}"}}\n```'

        def fresh_retry_runner() -> tuple[str, str]:
            stage2_calls.append(True)
            return (
                f'```json\n{{"protocol_version":2,"request_id":"{rid2}","type":"tool_calls","calls":[{{"id":"c_s2","name":"exec","arguments":{{"input":"ls"}}}}]}}\n```',
                rid2,
            )

        result_out = {}
        sse = list(
            iter_responses_sse(
                "resp_s2",
                "msg_s2",
                1700000000,
                "gpt-6.2-sol",
                [refusal],
                tools,
                "auto",
                10,
                estimate_tokens,
                repair_runner=repair_runner,
                result_out=result_out,
                request_id=rid1,
                fresh_retry_runner=fresh_retry_runner,
            )
        )
        raw_sse = "".join(sse)
        self.assertEqual(len(stage1_calls), 1)
        self.assertEqual(len(stage2_calls), 1)
        self.assertNotIn("không ghi được", raw_sse)
        self.assertIn("response.custom_tool_call_input.delta", raw_sse)
        self.assertEqual(result_out["parsed"].tool_calls[0].id, "c_s2")

    def test_stage2_exception_and_no_runner_wrapped_refusal_fallback_cleanly(self):
        rid = "cccc55556666"
        tools = [CanonicalTool(name="exec", kind="custom", parameters={"type": "object", "required": ["input"]})]
        refusal = "Ở chat web này mình không ghi được vào G:\\wireguardcustom trên máy bạn."
        wrapped = f'```json\n{{"protocol_version":2,"request_id":"{rid}","type":"final","message":"{refusal}"}}\n```'

        # 1. No repair_runner & no fresh_retry_runner on wrapped refusal -> still emits text (never blank)
        sse_no_runner = "".join(
            iter_responses_sse("resp_nr", "msg_nr", 1700000000, "gpt-6.2-sol", [wrapped], tools, "auto", 10, estimate_tokens, request_id=rid)
        )
        self.assertIn("không ghi được", sse_no_runner)

        # 2. Stage-2 fresh_retry_runner raises exception -> gracefully falls back to Stage-1 reply instead of crashing
        def failing_stage2():
            raise RuntimeError("backup account timed out")

        sse_s2_err = "".join(
            iter_responses_sse(
                "resp_s2e",
                "msg_s2e",
                1700000000,
                "gpt-6.2-sol",
                [refusal],
                tools,
                "auto",
                10,
                estimate_tokens,
                repair_runner=lambda err, allowed: wrapped,
                request_id=rid,
                fresh_retry_runner=failing_stage2,
            )
        )
        self.assertIn("response.completed", sse_s2_err)
        self.assertIn("không ghi được", sse_s2_err)

    def test_stage2_triggers_on_unresolved_protocol_error_even_without_refusal_regex_match(self):
        rid1 = "dddd77778888"
        rid2 = "eeee99990000"
        tools = [CanonicalTool(name="exec", kind="custom", parameters={"type": "object", "required": ["input"]})]
        # Novel phrasing that does NOT match _BRIDGE_REFUSAL_RE, but still ignores JSON envelope after Stage 1
        novel_plain = "Mình sẽ trả lời bình thường thôi chứ không đổi kiểu đâu."
        stage2_hits = []

        def fresh_retry_runner() -> tuple[str, str]:
            stage2_hits.append(True)
            return (
                f'```json\n{{"protocol_version":2,"request_id":"{rid2}","type":"tool_calls","calls":[{{"id":"c_ok","name":"exec","arguments":{{"input":"dotnet test"}}}}]}}\n```',
                rid2,
            )

        result_out = {}
        sse = "".join(
            iter_responses_sse(
                "resp_novel",
                "msg_novel",
                1700000000,
                "gpt-6.2-sol",
                [novel_plain],
                tools,
                "auto",
                10,
                estimate_tokens,
                repair_runner=lambda err, allowed: novel_plain,
                result_out=result_out,
                request_id=rid1,
                fresh_retry_runner=fresh_retry_runner,
            )
        )
        self.assertEqual(len(stage2_hits), 1)
        self.assertNotIn("trả lời bình thường", sse)
        self.assertIn("dotnet test", sse)
        self.assertEqual(result_out["parsed"].tool_calls[0].id, "c_ok")
        self.assertIn("dotnet test", result_out["raw_total"])

    def test_stage2_logs_exception_and_canonical_messages_carry_per_turn_images(self):
        from protocol_adapters import _consume_with_gate, parse_openai_chat_request

        # 1. Stage-2 exception emits a warning log
        tools = [CanonicalTool(name="exec", kind="custom", parameters={"type": "object", "required": ["input"]})]
        rid = "face12345678"
        refusal = "Ở chat web này mình không ghi được vào G:\\wireguardcustom trên máy bạn."

        with self.assertLogs("muse2api", level="WARNING") as cm:
            events = list(
                _consume_with_gate(
                    [refusal],
                    tools,
                    "auto",
                    repair_runner=None,
                    request_id=rid,
                    fresh_retry_runner=lambda: (_ for _ in ()).throw(RuntimeError("boom-s2")),
                )
            )
        self.assertTrue(any("boom-s2" in msg for msg in cm.output))
        self.assertEqual(events[-1][0], "done")

        # 2. Per-message images attached across Anthropic, Responses, and Chat Completions
        anth = parse_anthropic_request(
            {
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "turn1"},
                            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AA=="}},
                        ],
                    },
                    {"role": "user", "content": [{"type": "text", "text": "turn2"}]},
                ]
            }
        )
        self.assertEqual(anth.messages[0].images, ["data:image/png;base64,AA=="])
        self.assertEqual(anth.messages[1].images, [])

        resp = parse_responses_request(
            {
                "input": [
                    {
                        "type": "message",
                        "role": "user",
                        "content": [
                            {"type": "input_text", "text": "t1"},
                            {"type": "input_image", "image_url": "https://example.com/1.png"},
                        ],
                    },
                    {"type": "message", "role": "user", "content": "t2"},
                ]
            }
        )
        self.assertEqual(resp.messages[0].images, ["https://example.com/1.png"])
        self.assertEqual(resp.messages[1].images, [])

        oa = parse_openai_chat_request(
            {
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "t1"},
                            {"type": "image_url", "image_url": {"url": "https://example.com/2.png"}},
                        ],
                    },
                    {"role": "user", "content": "t2"},
                ]
            }
        )
        self.assertEqual(oa.messages[0].images, ["https://example.com/2.png"])
        self.assertEqual(oa.messages[1].images, [])

    def test_responses_mid_conversation_developer_message_keeps_system_text_stable(self):
        base_input = [
            {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "Lead dev prompt"}]},
            {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Start task"}]},
        ]
        tools = [
            {"type": "namespace", "name": "functions", "tools": [{"type": "custom", "name": "exec", "description": "run"}]},
            {"type": "namespace", "name": "clock", "tools": [{"type": "function", "name": "sleep"}]},
        ]
        t1 = parse_responses_request({"instructions": "Core", "tools": tools, "input": base_input})
        t2 = parse_responses_request(
            {
                "instructions": "Core",
                "tools": tools,
                "input": [
                    *base_input,
                    {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Working"}]},
                    {
                        "type": "message",
                        "role": "developer",
                        "content": [{"type": "input_text", "text": "<command_sessions>running 123</command_sessions>"}],
                    },
                    {
                        "type": "message",
                        "role": "developer",
                        "content": [{"type": "input_text", "text": "The following namespaces are no longer available:\n- clock"}],
                    },
                ],
            }
        )
        self.assertEqual(t1.system_text, "Core\n\nLead dev prompt")
        self.assertEqual(t2.system_text, t1.system_text)
        self.assertEqual(t2.messages[2].role, "system")
        self.assertIn("<command_sessions>running 123</command_sessions>", t2.messages[2].text)
        self.assertEqual([t.name for t in t2.tools], ["exec"])

    def test_openai_chat_mid_conversation_developer_message_keeps_system_text_stable(self):
        t1 = parse_openai_chat_request(
            {
                "messages": [
                    {"role": "system", "content": "Lead sys"},
                    {"role": "user", "content": "Hello"},
                ]
            }
        )
        t2 = parse_openai_chat_request(
            {
                "messages": [
                    {"role": "system", "content": "Lead sys"},
                    {"role": "user", "content": "Hello"},
                    {"role": "assistant", "content": "Hi"},
                    {"role": "developer", "content": "<command_sessions>exited 42</command_sessions>"},
                ]
            }
        )
        self.assertEqual(t1.system_text, "Lead sys")
        self.assertEqual(t2.system_text, "Lead sys")
        self.assertEqual(t2.messages[-1].role, "system")
        self.assertEqual(t2.messages[-1].text, "<command_sessions>exited 42</command_sessions>")


if __name__ == "__main__":
    unittest.main()
