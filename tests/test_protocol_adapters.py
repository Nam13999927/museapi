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

        with self.assertRaises(ValueError):
            parse_anthropic_request(
                {
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AA=="}}
                                for _ in range(5)
                            ],
                        }
                    ]
                }
            )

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


if __name__ == "__main__":
    unittest.main()
