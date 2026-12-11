"""Tests for Delta-Turn ThreadStateStore and deterministic zero-LLM compaction."""
from pathlib import Path
import sys
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from thread_state import (
    ThreadStateStore,
    compact_messages,
    hash_message,
    hash_text,
    hash_tools,
)
from tool_bridge import CanonicalMessage, CanonicalTool, CanonicalToolCall


class ThreadStateTests(unittest.TestCase):
    def setUp(self):
        self.tools = [CanonicalTool(name="Read", description="Read", parameters={"type": "object", "required": ["file_path"]})]
        self.sys_h = hash_text("System instructions")
        self.tools_h = hash_tools(self.tools)

    def test_exact_prefix_match_returns_delta_index(self):
        store = ThreadStateStore(max_entries=8, max_turns=18, ttl_seconds=600)
        m1 = CanonicalMessage(role="user", text="Read a.py")
        m2 = CanonicalMessage(role="assistant", tool_calls=[CanonicalToolCall(id="c1", name="Read", arguments={"file_path": "a.py"})])
        h1, h2 = hash_message(m1), hash_message(m2)
        store.record("acc1", "https://muse.ai/thread/t1", self.sys_h, self.tools_h, [h1, h2], response_id="resp_1")

        m3 = CanonicalMessage(role="tool", text="print(1)", tool_call_id="c1", tool_name="Read")
        h3 = hash_message(m3)
        matched = store.match(self.sys_h, self.tools_h, [h1, h2, h3])
        self.assertIsNotNone(matched)
        entry, idx = matched
        self.assertEqual(entry.account_id, "acc1")
        self.assertEqual(entry.thread_url, "https://muse.ai/thread/t1")
        self.assertEqual(idx, 2)

        # previous_response_id lookup also works
        matched_prev = store.match(self.sys_h, self.tools_h, [h1, h2, h3], previous_response_id="resp_1")
        self.assertIsNotNone(matched_prev)
        self.assertEqual(matched_prev[1], 2)

    def test_diverged_history_or_turn_cap_or_ttl_returns_none(self):
        store = ThreadStateStore(max_entries=8, max_turns=2, ttl_seconds=600)
        m1 = CanonicalMessage(role="user", text="Hi")
        h1 = hash_message(m1)
        store.record("acc1", "https://muse.ai/thread/t1", self.sys_h, self.tools_h, [h1], turn_increment=1)

        # Diverged first message
        h_other = hash_message(CanonicalMessage(role="user", text="Different"))
        h2 = hash_message(CanonicalMessage(role="user", text="Next"))
        self.assertIsNone(store.match(self.sys_h, self.tools_h, [h_other, h2]))

        # Turn cap hit (turn_count reaches 2)
        store.record("acc1", "https://muse.ai/thread/t1", self.sys_h, self.tools_h, [h1, h2], turn_increment=1)
        h3 = hash_message(CanonicalMessage(role="user", text="Third"))
        self.assertIsNone(store.match(self.sys_h, self.tools_h, [h1, h2, h3]))

        # TTL expired
        short_store = ThreadStateStore(max_entries=8, max_turns=18, ttl_seconds=0.01)
        short_store.record("acc1", "https://muse.ai/thread/t2", self.sys_h, self.tools_h, [h1])
        time.sleep(0.03)
        self.assertIsNone(short_store.match(self.sys_h, self.tools_h, [h1, h2]))

    def test_invalidate_removes_account_threads(self):
        store = ThreadStateStore()
        h1 = hash_message(CanonicalMessage(role="user", text="Hi"))
        h2 = hash_message(CanonicalMessage(role="user", text="Next"))
        store.record("acc1", "https://muse.ai/thread/t1", self.sys_h, self.tools_h, [h1])
        store.invalidate("acc1")
        self.assertIsNone(store.match(self.sys_h, self.tools_h, [h1, h2]))

    def test_compact_messages_shrinks_oversized_history_and_preserves_key_facts(self):
        msgs = [CanonicalMessage(role="user", text="Fix auth bug in backend/app.py")]
        for i in range(15):
            msgs.append(
                CanonicalMessage(
                    role="assistant",
                    tool_calls=[CanonicalToolCall(id=f"c{i}", name="Read", arguments={"file_path": f"src/mod_{i}.py"})],
                )
            )
            msgs.append(
                CanonicalMessage(
                    role="tool",
                    tool_call_id=f"c{i}",
                    tool_name="Read",
                    text=("error: syntax issue\n" if i == 3 else "") + ("x" * 7000),
                )
            )
        msgs.append(CanonicalMessage(role="user", text="Now apply the final fix"))

        compacted = compact_messages(msgs, max_chars=25000, keep_recent=4)
        total_len = sum(len(m.text) for m in compacted)
        self.assertLessEqual(total_len, 25000)
        self.assertIn("<compacted_history>", compacted[0].text)
        self.assertIn("Fix auth bug in backend/app.py", compacted[0].text)
        self.assertIn("src/mod_0.py", compacted[0].text)
        self.assertIn("Now apply the final fix", compacted[-1].text)

    def test_compact_messages_preserves_long_user_prompt_and_codex_exec_history(self):
        long_prompt = (
            "Optimize WarpSmart installer under 40MB without changing the design system. "
            + " ".join(f"Requirement_{i}" for i in range(120))
            + " FINAL_MARKER_2000"
        )
        self.assertGreater(len(long_prompt), 1800)

        msgs = [
            CanonicalMessage(role="user", text="<environment_context>\n  <cwd>G:\\wireguardcustom</cwd>\n</environment_context>"),
            CanonicalMessage(role="user", text=long_prompt),
            CanonicalMessage(
                role="assistant",
                text="Measured baseline installer at 110MB; trimming WinForms dependencies next.",
                tool_calls=[
                    CanonicalToolCall(
                        id="c_exec",
                        name="exec",
                        arguments="text(await tools.exec_command({cmd:'dotnet publish -p:PublishTrimmed=true'}));",
                        kind="custom",
                    ),
                    CanonicalToolCall(
                        id="c_patch",
                        name="apply_patch",
                        arguments="*** Begin Patch\n*** Update File: src/WarpSmart.UI/WarpSmart.UI.csproj\n@@\n*** End Patch",
                        kind="custom",
                    ),
                ],
            ),
        ]
        for i in range(8):
            msgs.append(
                CanonicalMessage(
                    role="assistant",
                    tool_calls=[CanonicalToolCall(id=f"c{i}", name="exec", arguments=f"step_{i}")],
                )
            )
            msgs.append(
                CanonicalMessage(
                    role="tool",
                    tool_call_id=f"c{i}",
                    tool_name="exec",
                    text="y" * 5000,
                )
            )

        compacted = compact_messages(msgs, max_chars=25000, keep_recent=4)
        total_len = sum(len(m.text) for m in compacted)
        self.assertLessEqual(total_len, 25000)
        summary = compacted[0].text
        self.assertIn("FINAL_MARKER_2000", summary)
        self.assertNotIn("<environment_context>", summary)
        self.assertIn("src/WarpSmart.UI/WarpSmart.UI.csproj", summary)
        self.assertIn("exec: text(await tools.exec_command", summary)
        self.assertIn("Measured baseline installer at 110MB", summary)

    def test_compact_messages_protects_recent_user_prompt_avoids_orphan_tool_and_caps_last(self):
        recent_prompt = "ACTIVE_RECENT_PROMPT " + ("Z" * 1600) + " END_RECENT_PROMPT"
        msgs = [
            CanonicalMessage(role="user", text="Old task"),
            CanonicalMessage(role="assistant", tool_calls=[CanonicalToolCall(id="c0", name="exec", arguments="s0")]),
            CanonicalMessage(role="tool", tool_call_id="c0", tool_name="exec", text="a" * 3000),
            CanonicalMessage(role="user", text="<turn_aborted>interrupted</turn_aborted>"),
            CanonicalMessage(role="assistant", tool_calls=[CanonicalToolCall(id="c1", name="exec", arguments="s1")]),
            CanonicalMessage(role="tool", tool_call_id="c1", tool_name="exec", text="b" * 3000),
            CanonicalMessage(role="user", text=recent_prompt),
            CanonicalMessage(role="assistant", tool_calls=[CanonicalToolCall(id="c2", name="exec", arguments="s2")]),
            CanonicalMessage(role="tool", tool_call_id="c2", tool_name="exec", text="c" * 7000),
        ]
        # keep_recent=4 would land on c1's tool output (index 5) -> should pull back to include c1's assistant call
        compacted_pair = compact_messages(msgs, max_chars=13000, keep_recent=4)
        self.assertEqual(compacted_pair[1].role, "assistant")
        self.assertEqual(compacted_pair[1].tool_calls[0].id, "c1")

        # Tight budget: giant last tool output must be trimmed before dropping recent user prompt
        compacted = compact_messages(msgs, max_chars=8000, keep_recent=4)
        self.assertLessEqual(sum(len(m.text) for m in compacted), 8000)
        # <turn_aborted> must not replace "Old task" in summary
        self.assertIn("Old task", compacted[0].text)
        self.assertNotIn("<turn_aborted>", compacted[0].text)
        # Recent user prompt must remain intact (not truncated at 1200 chars or popped)
        joined = "\n".join(m.text for m in compacted)
        self.assertIn("END_RECENT_PROMPT", joined)
        self.assertNotEqual(compacted[1].role, "tool")

    def test_thread_store_persists_across_restarts_and_prunes_expired(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "threads.json"
            s1 = ThreadStateStore(max_entries=8, max_turns=18, ttl_seconds=600, storage_path=path)
            h1 = hash_message(CanonicalMessage(role="user", text="Hi"))
            h2 = hash_message(CanonicalMessage(role="assistant", text="Hello"))
            s1.record("acc1", "https://muse.ai/thread/persist_1", self.sys_h, self.tools_h, [h1, h2], response_id="resp_p1")
            self.assertTrue(path.is_file())

            # Simulate server restart with a fresh ThreadStateStore loading the same file
            s2 = ThreadStateStore(max_entries=8, max_turns=18, ttl_seconds=600, storage_path=path)
            h3 = hash_message(CanonicalMessage(role="user", text="Follow up"))
            matched = s2.match(self.sys_h, self.tools_h, [h1, h2, h3], previous_response_id="resp_p1")
            self.assertIsNotNone(matched)
            self.assertEqual(matched[0].thread_url, "https://muse.ai/thread/persist_1")
            self.assertEqual(matched[1], 2)

            # Invalidate also persists removal
            s2.invalidate("acc1", "https://muse.ai/thread/persist_1")
            s3 = ThreadStateStore(max_entries=8, max_turns=18, ttl_seconds=600, storage_path=path)
            self.assertIsNone(s3.match(self.sys_h, self.tools_h, [h1, h2, h3], previous_response_id="resp_p1"))

            # Expired entries are pruned when a fresh store loads from disk
            s_exp1 = ThreadStateStore(max_entries=8, max_turns=18, ttl_seconds=0.01, storage_path=path)
            s_exp1.record("acc1", "https://muse.ai/thread/expired_1", self.sys_h, self.tools_h, [h1, h2], response_id="resp_exp")
            time.sleep(0.03)
            s_exp2 = ThreadStateStore(max_entries=8, max_turns=18, ttl_seconds=0.01, storage_path=path)
            self.assertIsNone(s_exp2.match(self.sys_h, self.tools_h, [h1, h2, h3], previous_response_id="resp_exp"))


if __name__ == "__main__":
    unittest.main()
