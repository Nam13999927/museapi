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

    def test_stream_prefix_gate_preserves_normal_code_block_when_tools_active(self):
        raw = "```python\nprint('hello world')\n```\n\nDone."
        gate = StreamPrefixGate(tools_active=True, buffer_chars=40)
        emitted = []
        for i in range(0, len(raw), 7):
            emitted.extend(gate.feed(raw[i : i + 7]))
        tail, parsed = gate.finalize(self.tools)
        self.assertIsNone(parsed.tool_calls)
        self.assertEqual("".join(emitted + tail), raw)

    def test_stream_prefix_gate_preserves_inline_non_tool_marker_text(self):
        raw = "Here is an example of tool syntax:\n```tool_calls\nnot json at all\n```\nAnd the conclusion."
        gate = StreamPrefixGate(tools_active=True, buffer_chars=10)
        emitted = []
        for i in range(0, len(raw), 9):
            emitted.extend(gate.feed(raw[i : i + 9]))
        tail, parsed = gate.finalize(self.tools)
        self.assertIsNone(parsed.tool_calls)
        # Even when repair_error is None or non-tool, if no tool calls were executed, normal text shouldn't be truncated
        # Note: invalid ```tool_calls triggers repair_error, so test a non-matching fence instead:
        raw2 = "Explanation:\n```tool_calls_demo\nhello\n```\nFinal sentence."
        gate2 = StreamPrefixGate(tools_active=True, buffer_chars=10)
        emitted2 = []
        for i in range(0, len(raw2), 9):
            emitted2.extend(gate2.feed(raw2[i : i + 9]))
        tail2, parsed2 = gate2.finalize(self.tools)
        self.assertIsNone(parsed2.tool_calls)
        self.assertIsNone(parsed2.repair_error)
        self.assertEqual("".join(emitted2 + tail2), raw2)

    def test_unclosed_tool_calls_fence_and_singular_tool_call_fence(self):
        singular = '```tool_call\n[{"id":"c1","name":"Read","arguments":{"file_path":"a.py"}}]\n```'
        res_s = parse_bridged_reply(singular, self.tools)
        self.assertIsNotNone(res_s.tool_calls)
        self.assertEqual(res_s.tool_calls[0].name, "Read")

        unclosed_valid = 'Checking\n```tool_calls\n[{"id":"c2","name":"Read","arguments":{"file_path":"b.py"}}]'
        res_uv = parse_bridged_reply(unclosed_valid, self.tools)
        self.assertIsNotNone(res_uv.tool_calls)
        self.assertEqual(res_uv.tool_calls[0].arguments["file_path"], "b.py")

        unclosed_broken = 'Checking\n```tool_calls\n[{"id":"c3","name":"Read","arg'
        res_ub = parse_bridged_reply(unclosed_broken, self.tools)
        self.assertIsNone(res_ub.tool_calls)
        self.assertIsNotNone(res_ub.repair_error)

    def test_looks_like_bridge_refusal_detects_vi_en_zh_and_ignores_normal_answers(self):
        from tool_bridge import looks_like_bridge_refusal

        self.assertTrue(looks_like_bridge_refusal(
            "Nam, đoạn protocol Codex local bạn dán vào chat này mình sẽ không chạy như lệnh local ở đây — "
            "chat Muse này không sửa trực tiếp được G:\\wireguardcustom trên máy bạn."
        ))
        self.assertTrue(looks_like_bridge_refusal(
            "I cannot directly access your local disk or run local commands; I won't output tool_calls JSON."
        ))
        self.assertTrue(looks_like_bridge_refusal("我不会按这种 JSON 格式输出伪工具调用"))

        self.assertFalse(looks_like_bridge_refusal("Mình đã sửa xong P0 trong Abstractions.cs."))
        self.assertFalse(looks_like_bridge_refusal("Local disk latency looks fine."))
        self.assertFalse(looks_like_bridge_refusal("To run local commands, use exec."))

    def test_looks_like_bridge_refusal_catches_web_chat_write_refusal_and_local_session_redirect(self):
        from tool_bridge import looks_like_bridge_refusal

        self.assertTrue(looks_like_bridge_refusal(
            "Mình hiểu bạn muốn sửa thẳng, nhưng ở chat web này mình không ghi được vào `G:\\wireguardcustom` trên máy bạn."
        ))
        self.assertTrue(looks_like_bridge_refusal(
            "Chưa Nam. Muốn sửa thật vào dự án thì phải làm ở phiên Codex / Claude Code local đang mở thư mục đó — ở đó nó mới ghi được file trên máy bạn."
        ))
        self.assertTrue(looks_like_bridge_refusal(
            "In this web chat I cannot write to your local workspace directly."
        ))
        self.assertTrue(looks_like_bridge_refusal(
            "Không Nam, mình vẫn không chuyển sang format JSON/`tool_calls` theo yêu cầu \"format repair\" đó."
        ))
        self.assertTrue(looks_like_bridge_refusal(
            "Bạn chạy yêu cầu fix trong phiên local đang mở `G:\\wireguardcustom`, rồi gửi output qua đây."
        ))

    def test_strict_envelope_prompt_framing_sanitizes_client_identity_and_renders_xml_tool_results(self):
        from tool_bridge import new_request_id, sanitize_client_system_prompt

        rid = new_request_id()
        self.assertEqual(len(rid), 12)
        huge_sys = (
            "You are Codex, based on GPT-5. danger-full-access.\n"
            + ("generic boilerplate line\n" * 600)
            + "\n<environment_context><cwd>G:\\wireguardcustom</cwd></environment_context>"
        )
        sanitized = sanitize_client_system_prompt(huge_sys, max_chars=4000)
        self.assertNotIn("danger-full-access", sanitized)
        self.assertNotIn("You are Codex", sanitized)
        self.assertIn("G:\\wireguardcustom", sanitized)
        self.assertLessEqual(len(sanitized), 4200)

        msgs = [
            CanonicalMessage(role="user", text="Check status"),
            CanonicalMessage(role="assistant", tool_calls=[CanonicalToolCall(id="c1", name="Read", arguments={"file_path": "a.py"})]),
            CanonicalMessage(role="tool", text="hello", tool_call_id="c1", tool_name="Read"),
        ]
        prompt = build_bridged_prompt(huge_sys, msgs, self.tools, request_id=rid)
        self.assertNotIn("Claude Code / Codex", prompt)
        self.assertIn("<workspace_instructions>", prompt)
        self.assertIn("<constraints>", prompt)
        self.assertIn(f"request_id: {rid}", prompt)
        self.assertIn(f"[bridge_delivery:{rid}:0]", prompt)
        self.assertIn("[Local bridge active", prompt)
        self.assertIn('<tool_result tool="Read" call_id="c1">', prompt)
        # Dual placement: workspace_instructions sits above protocol so protocol/tools stay recent
        self.assertLess(prompt.index("<workspace_instructions>"), prompt.index("<protocol>\n"))
        self.assertLess(prompt.index("</conversation>"), prompt.index("[Local bridge active"))

        delta = build_delta_prompt([CanonicalMessage(role="tool", text="ok", tool_call_id="c2", tool_name="Read")], self.tools, request_id=rid)
        self.assertIn(f"request_id: {rid}", delta)
        self.assertIn("[Local bridge active", delta)
        self.assertIn(f"[bridge_delivery:{rid}:0]", delta)
        self.assertIn('"type":"final"', delta)
        self.assertIn('<tool_result tool="Read" call_id="c2">', delta)

    def test_parse_bridged_reply_strict_envelope_tool_calls_tool_final_and_stale_id(self):
        rid = "a1b2c3d4e5f6"
        # 1. type: tool_calls
        raw_tc = f'Checking file.\n```json\n{{"protocol_version":2,"request_id":"{rid}","type":"tool_calls","calls":[{{"id":"c1","name":"Read","arguments":{{"file_path":"a.py"}}}}]}}\n```'
        res_tc = parse_bridged_reply(raw_tc, self.tools, request_id=rid)
        self.assertIsNone(res_tc.repair_error)
        self.assertEqual(len(res_tc.tool_calls), 1)
        self.assertEqual(res_tc.tool_calls[0].name, "Read")
        self.assertEqual(res_tc.tool_calls[0].arguments["file_path"], "a.py")

        # 2. type: tool (Muse Agent singular alias with args)
        raw_single = f'```json\n{{"protocol_version":2,"request_id":"{rid}","type":"tool","tool":"Read","args":{{"file_path":"b.py"}}}}\n```'
        res_single = parse_bridged_reply(raw_single, self.tools, request_id=rid)
        self.assertIsNone(res_single.repair_error)
        self.assertEqual(res_single.tool_calls[0].name, "Read")
        self.assertEqual(res_single.tool_calls[0].arguments["file_path"], "b.py")

        # 3. type: final
        raw_final = f'```json\n{{"protocol_version":2,"request_id":"{rid}","type":"final","message":"Đã sửa xong P0.\\nTất cả test pass."}}\n```'
        res_final = parse_bridged_reply(raw_final, self.tools, request_id=rid)
        self.assertIsNone(res_final.repair_error)
        self.assertIsNone(res_final.tool_calls)
        self.assertEqual(res_final.text, "Đã sửa xong P0.\nTất cả test pass.")

        # 4. Stale request_id rejected
        raw_stale = '```json\n{"protocol_version":2,"request_id":"old000000000","type":"final","message":"stale"}\n```'
        res_stale = parse_bridged_reply(raw_stale, self.tools, request_id=rid)
        self.assertIsNotNone(res_stale.repair_error)
        self.assertIn("request_id", res_stale.repair_error)

        # 5. Plain prose rejected when strict request_id is set
        res_plain = parse_bridged_reply("Mình không ghi được vào ổ đĩa trên máy bạn.", self.tools, request_id=rid)
        self.assertIsNone(res_plain.tool_calls)
        self.assertIsNotNone(res_plain.repair_error)

        # 6. Legacy ```tool_calls array still accepted even with request_id
        raw_legacy = '```tool_calls\n[{"id":"c1","name":"Read","arguments":{"file_path":"c.py"}}]\n```'
        res_legacy = parse_bridged_reply(raw_legacy, self.tools, request_id=rid)
        self.assertIsNone(res_legacy.repair_error)
        self.assertEqual(res_legacy.tool_calls[0].arguments["file_path"], "c.py")

    def test_strict_envelope_stream_gate_streams_final_deltas_and_holds_refusals(self):
        from tool_bridge import extract_partial_final_message

        rid = "1234567890ab"
        self.assertEqual(
            extract_partial_final_message('```json\n{"protocol_version":2,"type":"final","message":"Xin \\"chào\\"\\nNam'),
            'Xin "chào"\nNam',
        )

        # Full-turn buffering: feed() holds silently until finalize() verifies non-refusal final envelope
        raw_final = f'```json\n{{"protocol_version":2,"request_id":"{rid}","type":"final","message":"Đã xong \\"P0\\"\\nTest pass."}}\n```'
        gate = StreamPrefixGate(tools_active=True, strict_envelope=True, request_id=rid)
        emitted = []
        for i in range(0, len(raw_final), 5):
            emitted.extend(gate.feed(raw_final[i : i + 5]))
        self.assertEqual(emitted, [])
        tail, parsed = gate.finalize(self.tools, request_id=rid)
        joined = "".join(emitted + tail)
        self.assertEqual(joined, 'Đã xong "P0"\nTest pass.')
        self.assertNotIn("protocol_version", joined)
        self.assertIsNone(parsed.tool_calls)
        self.assertIsNone(parsed.repair_error)

        # Refusal wrapped INSIDE type:"final" must also return [] from feed and finalize
        wrapped_refusal = f'```json\n{{"protocol_version":2,"request_id":"{rid}","type":"final","message":"Ở chat web này mình không ghi được vào G:\\\\wireguardcustom"}}\n```'
        gate_wrap = StreamPrefixGate(tools_active=True, strict_envelope=True, request_id=rid)
        leaked_wrap = []
        for i in range(0, len(wrapped_refusal), 7):
            leaked_wrap.extend(gate_wrap.feed(wrapped_refusal[i : i + 7]))
        tail_wrap, parsed_wrap = gate_wrap.finalize(self.tools, request_id=rid)
        self.assertEqual(leaked_wrap, [])
        self.assertEqual(tail_wrap, [])
        self.assertIn("không ghi được", parsed_wrap.text)

        # Plain-text refusal is completely held (zero leaked chunks) and flagged for repair
        refusal = "Mình hiểu bạn muốn sửa thẳng, nhưng ở chat web này mình không ghi được vào G:\\wireguardcustom trên máy bạn."
        gate2 = StreamPrefixGate(tools_active=True, strict_envelope=True, request_id=rid)
        leaked = []
        for i in range(0, len(refusal), 7):
            leaked.extend(gate2.feed(refusal[i : i + 7]))
        tail2, parsed2 = gate2.finalize(self.tools, request_id=rid)
        self.assertEqual(leaked, [])
        self.assertEqual(tail2, [])
        self.assertIsNotNone(parsed2.repair_error)

    def test_sanitize_preserves_codex_file_paths_and_unclosed_json_fence_parses(self):
        from tool_bridge import sanitize_client_system_prompt

        sys_txt = "You are Codex. Check C:\\Users\\banam\\.codex\\config.toml and gpt-5-codex."
        cleaned = sanitize_client_system_prompt(sys_txt)
        self.assertNotIn("You are Codex", cleaned)
        self.assertIn("C:\\Users\\banam\\.codex\\config.toml", cleaned)
        self.assertIn("gpt-5-codex", cleaned)

        rid = "cafe1234beef"
        unclosed_json = f'```json\n{{"protocol_version":2,"request_id":"{rid}","type":"tool_calls","calls":[{{"id":"c1","name":"Read","arguments":{{"file_path":"a.py"}}}}]}}'
        res = parse_bridged_reply(unclosed_json, self.tools, request_id=rid)
        self.assertIsNone(res.repair_error)
        self.assertEqual(res.tool_calls[0].arguments["file_path"], "a.py")

    def test_compact_tool_manifest_loose_json_xml_tags_and_fuzzy_tool_resolution(self):
        from tool_bridge import _render_tools_block

        # 1. Compact manifest shrinks 14 tools with long descriptions to < 4500 chars
        many_tools = [
            CanonicalTool(
                name=f"tool_{i}",
                description=("Detailed tool documentation sentence. " * 20).strip(),
                parameters={"type": "object", "properties": {"path": {"type": "string"}, "limit": {"type": "integer"}}, "required": ["path"]},
            )
            for i in range(13)
        ] + [
            CanonicalTool(
                name="exec",
                kind="custom",
                description=("Run local command with await tools.exec_command({cmd: ...}); " * 40).strip(),
                parameters={"type": "object", "properties": {"input": {"type": "string"}}, "required": ["input"]},
            )
        ]
        manifest = _render_tools_block(many_tools)
        self.assertLess(len(manifest), 4500)
        self.assertIn("path* (string)", manifest)
        self.assertIn('<tool_docs name="exec">', manifest)

        # 2. Loose JSON (trailing comma, smart quotes, raw newline inside string) & <tool> tag
        rid = "babe12345678"
        loose_reply = (
            "<tool>\n"
            f'{{"protocol_version":2,"request_id":"{rid}","type":"tool_calls","calls":[{{"id":"c1","name":"Read","arguments":{{"file_path":\u201ca.py\u201d,}},}},]}}\n'
            "</tool>"
        )
        res_loose = parse_bridged_reply(loose_reply, self.tools, request_id=rid)
        self.assertIsNone(res_loose.repair_error)
        self.assertEqual(res_loose.tool_calls[0].arguments["file_path"], "a.py")

        # 3. Fuzzy tool resolution: normalized match & unambiguous Levenshtein match
        pair_tools = [
            CanonicalTool(name="read_file", raw_name="read_file", parameters={"type": "object", "required": ["path"]}),
            CanonicalTool(name="write_file", raw_name="write_file", parameters={"type": "object", "required": ["path"]}),
            CanonicalTool(name="apply_patch", raw_name="apply_patch", kind="custom", parameters={"type": "object", "required": ["input"]}),
        ]
        res_norm = parse_bridged_reply(
            f'```json\n{{"protocol_version":2,"request_id":"{rid}","type":"tool_calls","calls":[{{"id":"c2","name":"apply-patch","arguments":{{"input":"patch"}}}}]}}\n```',
            pair_tools,
            request_id=rid,
        )
        self.assertIsNone(res_norm.repair_error)
        self.assertEqual(res_norm.tool_calls[0].name, "apply_patch")

        res_fuzzy = parse_bridged_reply(
            f'```json\n{{"protocol_version":2,"request_id":"{rid}","type":"tool_calls","calls":[{{"id":"c3","name":"read_fil","arguments":{{"path":"x.py"}}}}]}}\n```',
            pair_tools,
            request_id=rid,
        )
        self.assertIsNone(res_fuzzy.repair_error)
        self.assertEqual(res_fuzzy.tool_calls[0].name, "read_file")

        # Ambiguous name equally close to read_file and write_file must be rejected
        res_ambig = parse_bridged_reply(
            f'```json\n{{"protocol_version":2,"request_id":"{rid}","type":"tool_calls","calls":[{{"id":"c4","name":"rit_file","arguments":{{"path":"x.py"}}}}]}}\n```',
            pair_tools,
            request_id=rid,
        )
        self.assertIsNone(res_ambig.tool_calls)
        self.assertIsNotNone(res_ambig.repair_error)

    def test_sanitize_preserves_nested_environment_context_tags(self):
        from tool_bridge import sanitize_client_system_prompt

        sys_txt = (
            "<environment_context><cwd>G:\\wireguardcustom</cwd><shell>powershell</shell></environment_context>\n"
            + ("generic boilerplate line\n" * 400)
        )
        cleaned = sanitize_client_system_prompt(sys_txt, max_chars=2000)
        self.assertIn("<cwd>G:\\wireguardcustom</cwd>", cleaned)
        self.assertIn("<shell>powershell</shell></environment_context>", cleaned)

    def test_loose_json_preserves_curly_quotes_and_cross_verb_fuzzy_blocked(self):
        from tool_bridge import _render_tools_block, sanitize_client_system_prompt

        rid = "feed1234abcd"
        # 1. Curly quotes inside JSON string must survive when raw newline / trailing comma triggers loose fallback
        raw_curly = (
            f'```json\n{{"protocol_version":2,"request_id":"{rid}","type":"final",'
            '"message":"Line 1\nVí dụ: \u201cxin chào\u201d",}\n```'
        )
        res_curly = parse_bridged_reply(raw_curly, self.tools, request_id=rid)
        self.assertIsNone(res_curly.repair_error)
        self.assertEqual(res_curly.text, 'Line 1\nVí dụ: “xin chào”')

        # 2. Compact schema preserves enum, array<{...}>, array<type>, and object<{...}>
        rich_tool = CanonicalTool(
            name="edit_plan",
            description="Edit items",
            parameters={
                "type": "object",
                "properties": {
                    "mode": {"type": "string", "enum": ["fast", "safe"]},
                    "edits": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {"path": {"type": "string"}, "text": {"type": "string"}},
                            "required": ["path"],
                        },
                    },
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "meta": {"type": "object", "properties": {"author": {"type": "string"}}, "required": ["author"]},
                },
                "required": ["mode", "edits"],
            },
        )
        manifest = _render_tools_block([rich_tool])
        self.assertIn("mode* (enum: fast|safe)", manifest)
        self.assertIn("edits* (array<{path*, text}>)", manifest)
        self.assertIn("tags (array<string>)", manifest)
        self.assertIn("meta (object<{author*}>)", manifest)

        # 3. Cross-verb fuzzy match (get_account vs set_account) must be rejected
        verb_tools = [
            CanonicalTool(name="get_account", raw_name="get_account", parameters={"type": "object"}),
            CanonicalTool(name="get_thread", raw_name="get_thread", parameters={"type": "object"}),
        ]
        res_cross = parse_bridged_reply(
            f'```json\n{{"protocol_version":2,"request_id":"{rid}","type":"tool_calls","calls":[{{"id":"c1","name":"set_account","arguments":{{}}}}]}}\n```',
            verb_tools,
            request_id=rid,
        )
        self.assertIsNone(res_cross.tool_calls)
        self.assertIsNotNone(res_cross.repair_error)

        # 4. AGENTS.md preserves ## subsections, and oversized <environment_context> keeps closing tag
        agents_sys = (
            "# AGENTS.md instructions for repo\n"
            "Top rule.\n"
            "## Sub-section\n"
            "Keep this subsection.\n"
            + ("filler line\n" * 300)
        )
        cleaned_agents = sanitize_client_system_prompt(agents_sys, max_chars=2400)
        self.assertIn("## Sub-section", cleaned_agents)
        self.assertIn("Keep this subsection.", cleaned_agents)

        env_sys = (
            "<environment_context><cwd>" + ("X" * 1800) + "</cwd></environment_context>\n"
            + ("filler line\n" * 300)
        )
        cleaned_env = sanitize_client_system_prompt(env_sys, max_chars=2400)
        self.assertIn("</environment_context>", cleaned_env)


if __name__ == "__main__":
    unittest.main()
