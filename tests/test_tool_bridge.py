"""Tests for unified tool_bridge: normalization, framing, Muse DOM parsing, repair hints, StreamPrefixGate."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tool_bridge import (
    CanonicalMessage,
    CanonicalTool,
    CanonicalToolCall,
    StreamPrefixGate,
    build_bridged_prompt,
    build_delta_prompt,
    build_repair_prompt,
    normalize_tools,
    parse_bridged_reply,
)


class ToolBridgeTests(unittest.TestCase):
    def setUp(self):
        self.tools = normalize_tools(
            [
                {
                    "name": "Read",
                    "description": "Read a file",
                    "input_schema": {
                        "type": "object",
                        "properties": {"file_path": {"type": "string"}},
                        "required": ["file_path"],
                    },
                },
                {
                    "name": "Grep",
                    "description": "Search code",
                    "input_schema": {
                        "type": "object",
                        "properties": {"pattern": {"type": "string"}, "path": {"type": "string"}},
                        "required": ["pattern"],
                    },
                },
            ],
            protocol="anthropic",
        )

    def test_normalize_tools_across_protocols(self):
        oa_chat = normalize_tools(
            [{"type": "function", "function": {"name": "Bash", "description": "Run", "parameters": {"type": "object", "required": ["command"]}}}],
            protocol="openai_chat",
        )
        self.assertEqual(oa_chat[0].name, "Bash")
        self.assertEqual(oa_chat[0].kind, "function")

        oa_resp = normalize_tools(
            [
                {"type": "function", "name": "shell", "parameters": {"type": "object", "required": ["cmd"]}},
                {"type": "custom", "name": "apply_patch", "description": "Apply unified patch"},
            ],
            protocol="openai_responses",
        )
        self.assertEqual(oa_resp[0].kind, "function")
        self.assertEqual(oa_resp[1].name, "apply_patch")
        self.assertEqual(oa_resp[1].kind, "custom")
        self.assertIn("input", oa_resp[1].parameters["properties"])

    def test_build_bridged_prompt_locks_cloud_vm_and_respects_tool_choice(self):
        msgs = [CanonicalMessage(role="user", text="Read package.json")]
        prompt = build_bridged_prompt("Be concise. danger-full-access.", msgs, self.tools, tool_choice="auto")
        self.assertIn("Do NOT attempt to use any cloud VM", prompt)
        self.assertIn("NO introductory sentence, NO preamble", prompt)
        self.assertIn("standard-workspace-access", prompt)
        self.assertNotIn("danger-full-access", prompt)

        none_prompt = build_bridged_prompt("Be concise.", msgs, self.tools, tool_choice="none")
        self.assertNotIn("```tool_calls", none_prompt)

        forced_prompt = build_bridged_prompt(
            "", msgs, self.tools, tool_choice={"type": "tool", "name": "Read"}
        )
        self.assertIn("MUST call the tool `Read`", forced_prompt)

    def test_build_delta_prompt_only_renders_new_turns(self):
        delta = [
            CanonicalMessage(role="tool", text='{"version":"0.5.0"}', tool_call_id="call_1", tool_name="Read"),
        ]
        out = build_delta_prompt(delta, self.tools)
        self.assertIn("call_1", out)
        self.assertIn("0.5.0", out)
        self.assertNotIn("Do NOT attempt to use any cloud VM", out)

    def test_parse_bridged_reply_handles_split_header_muse_dom(self):
        raw = 'tool_calls\n\n```\n[{"id":"call_1","name":"Read","arguments":{"file_path":"package.json"}},{"id":"call_2","name":"Grep","arguments":{"pattern":"app","path":"backend/"}}]\n```'
        parsed = parse_bridged_reply(raw, self.tools)
        self.assertIsNone(parsed.repair_error)
        self.assertEqual(len(parsed.tool_calls), 2)
        self.assertEqual(parsed.tool_calls[0].name, "Read")
        self.assertEqual(parsed.tool_calls[1].arguments["pattern"], "app")
        self.assertEqual(parsed.text, "")

    def test_parse_bridged_reply_custom_tool_unwraps_input(self):
        tools = normalize_tools([{"type": "custom", "name": "apply_patch", "description": "Patch"}], protocol="openai_responses")
        raw = '```tool_calls\n[{"id":"call_1","name":"apply_patch","arguments":{"input":"*** Begin Patch\\n*** End Patch"}}]\n```'
        parsed = parse_bridged_reply(raw, tools)
        self.assertIsNone(parsed.repair_error)
        self.assertEqual(parsed.tool_calls[0].kind, "custom")
        self.assertIn("*** Begin Patch", parsed.tool_calls[0].arguments)

    def test_parse_bridged_reply_detects_repair_errors(self):
        bad_json = 'tool_calls\n\n```\n[{"id":"call_1","name":"Read","arguments":broken}]\n```'
        res1 = parse_bridged_reply(bad_json, self.tools)
        self.assertIsNone(res1.tool_calls)
        self.assertIsNotNone(res1.repair_error)

        unknown_tool = '```tool_calls\n[{"id":"call_1","name":"DeleteAll","arguments":{}}]\n```'
        res2 = parse_bridged_reply(unknown_tool, self.tools)
        self.assertIsNone(res2.tool_calls)
        self.assertIn("DeleteAll", res2.repair_error)

        missing_req = '```tool_calls\n[{"id":"call_1","name":"Read","arguments":{}}]\n```'
        res3 = parse_bridged_reply(missing_req, self.tools)
        self.assertIsNone(res3.tool_calls)
        self.assertIn("file_path", res3.repair_error)

        missing_required_choice = "Checking the extension version now."
        res4 = parse_bridged_reply(missing_required_choice, self.tools, tool_choice="required")
        self.assertIsNone(res4.tool_calls)
        self.assertIsNotNone(res4.repair_error)

        repair_msg = build_repair_prompt(res3.repair_error, [t.name for t in self.tools])
        self.assertIn("file_path", repair_msg)
        self.assertIn("Read", repair_msg)

    def test_stream_prefix_gate_hides_tool_json_and_streams_prose(self):
        raw = 'tool_calls\n\n```\n[{"id":"call_1","name":"Read","arguments":{"file_path":"a.py"}}]\n```'
        gate = StreamPrefixGate(tools_active=True, buffer_chars=40)
        leaked = []
        for i in range(0, len(raw), 2):
            leaked.extend(gate.feed(raw[i : i + 2]))
        self.assertEqual(leaked, [])
        tail, parsed = gate.finalize(self.tools)
        self.assertEqual(tail, [])
        self.assertEqual(parsed.tool_calls[0].name, "Read")

        prose = "HTTP 409 Conflict xảy ra khi yêu cầu xung đột với trạng thái tài nguyên hiện tại trên server."
        gate2 = StreamPrefixGate(tools_active=True, buffer_chars=40)
        streamed = []
        for i in range(0, len(prose), 5):
            streamed.extend(gate2.feed(prose[i : i + 5]))
        tail2, parsed2 = gate2.finalize(self.tools)
        self.assertTrue(len(streamed) > 0)
        self.assertEqual("".join(streamed + tail2), prose)
        self.assertIsNone(parsed2.tool_calls)

    def test_stream_prefix_gate_holds_trailing_tool_block_after_prose(self):
        raw = 'Searching now.\n\ntool_calls\n\n```\n[{"id":"call_1","name":"Grep","arguments":{"pattern":"foo"}}]\n```'
        gate = StreamPrefixGate(tools_active=True, buffer_chars=12)
        emitted = []
        for i in range(0, len(raw), 4):
            emitted.extend(gate.feed(raw[i : i + 4]))
        tail, parsed = gate.finalize(self.tools)
        joined = "".join(emitted + tail)
        self.assertNotIn('"arguments"', joined)
        self.assertEqual(parsed.tool_calls[0].name, "Grep")

    def test_namespace_unwrapping_dedup_alias_and_cloud_vm_lock(self):
        raw_tools = [
            {
                "type": "namespace",
                "name": "functions",
                "tools": [
                    {"type": "custom", "name": "exec", "description": "Old exec"},
                    {"type": "function", "name": "wait", "parameters": {"type": "object"}},
                ],
            },
            {
                "type": "namespace",
                "name": "mcp__cua_repl",
                "tools": [
                    {"type": "function", "name": "js", "parameters": {"type": "object", "required": ["code"]}},
                ],
            },
            {
                "type": "namespace",
                "name": "functions",
                "tools": [
                    {"type": "custom", "name": "exec", "description": "Latest exec"},
                ],
            },
        ]
        tools = normalize_tools(raw_tools, protocol="openai_responses")
        self.assertEqual([t.name for t in tools], ["exec", "wait", "mcp__cua_repl.js"])
        self.assertEqual(tools[0].description, "Latest exec")
        self.assertIsNone(tools[0].namespace)
        self.assertEqual(tools[2].namespace, "mcp__cua_repl")
        self.assertEqual(tools[2].raw_name, "js")

        prompt = build_bridged_prompt("sys", [CanonicalMessage(role="user", text="open youtube")], tools)
        self.assertIn("built-in Browser", prompt)

        res1 = parse_bridged_reply('```tool_calls\n[{"id":"c1","name":"functions.exec","arguments":{"input":"text(1)"}}]\n```', tools)
        self.assertEqual(res1.tool_calls[0].name, "exec")
        self.assertIsNone(res1.tool_calls[0].namespace)
        self.assertEqual(res1.tool_calls[0].kind, "custom")

        res2 = parse_bridged_reply('```tool_calls\n[{"id":"c2","name":"mcp__cua_repl.js","arguments":{"code":"1+1"}}]\n```', tools)
        self.assertEqual(res2.tool_calls[0].name, "js")
        self.assertEqual(res2.tool_calls[0].namespace, "mcp__cua_repl")

    def test_exec_tool_renders_concrete_example_tool_docs_and_final_instruction(self):
        long_desc = ("Use await tools.exec_command({cmd: ...}); " * 30).strip()
        tools = [
            CanonicalTool(
                name="exec",
                description=long_desc,
                parameters={"type": "object", "properties": {"input": {"type": "string"}}, "required": ["input"]},
                kind="custom",
                raw_name="exec",
            )
        ]
        prompt = build_bridged_prompt("sys", [CanonicalMessage(role="user", text="list files")], tools)
        self.assertIn('tools.exec_command({cmd:', prompt)
        self.assertIn('<tool_docs name="exec">', prompt)
        self.assertIn("<final_instruction>", prompt)
        self.assertGreater(prompt.index("<final_instruction>"), prompt.index("</conversation>"))

    def test_delta_prompt_includes_declared_tools_and_case_insensitive_gate(self):
        delta = build_delta_prompt([CanonicalMessage(role="user", text="next")], self.tools)
        self.assertIn("Declared local tools: Read, Grep", delta)

        raw = "Checking now.\n\n```TOOL_CALLS\n[{\"id\":\"c1\",\"name\":\"Read\",\"arguments\":{\"file_path\":\"a.py\"}}]\n```"
        gate = StreamPrefixGate(tools_active=True, buffer_chars=10)
        emitted = []
        for i in range(0, len(raw), 5):
            emitted.extend(gate.feed(raw[i : i + 5]))
        tail, parsed = gate.finalize(self.tools)
        self.assertNotIn("TOOL_CALLS", "".join(emitted + tail))
        self.assertEqual(parsed.tool_calls[0].name, "Read")


if __name__ == "__main__":
    unittest.main()
