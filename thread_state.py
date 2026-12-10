"""Delta-turn LRU thread tracking and deterministic zero-LLM conversation compaction."""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, replace
import hashlib
import json
import os
from pathlib import Path
import re
import threading
import time

from tool_bridge import CanonicalMessage, CanonicalTool


def hash_text(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8", "replace")).hexdigest()[:24]


def hash_tools(tools: list[CanonicalTool]) -> str:
    if not tools:
        return "no-tools"
    payload = [
        {"name": t.name, "kind": t.kind, "namespace": t.namespace, "parameters": t.parameters}
        for t in tools
    ]
    return hash_text(json.dumps(payload, sort_keys=True, ensure_ascii=False))


def hash_message(msg: CanonicalMessage) -> str:
    payload = {
        "role": msg.role,
        "text": msg.text,
        "tool_call_id": msg.tool_call_id,
        "tool_name": msg.tool_name,
        "tool_calls": [
            {"id": c.id, "name": c.name, "arguments": c.arguments, "kind": c.kind, "namespace": c.namespace}
            for c in msg.tool_calls
        ],
        "images": len(msg.images),
    }
    return hash_text(json.dumps(payload, sort_keys=True, ensure_ascii=False))


@dataclass
class ThreadEntry:
    account_id: str
    thread_url: str
    system_hash: str
    tools_hash: str
    message_hashes: list[str]
    turn_count: int
    last_used_at: float


class ThreadStateStore:
    def __init__(
        self,
        max_entries: int = 64,
        max_turns: int = 18,
        ttl_seconds: float = 1800.0,
        storage_path: str | Path | None = None,
    ):
        self.max_entries = max_entries
        self.max_turns = max_turns
        self.ttl_seconds = ttl_seconds
        self._storage_path: Path | None = Path(storage_path) if storage_path else None
        self._lock = threading.Lock()
        self._entries: OrderedDict[tuple[str, str], ThreadEntry] = OrderedDict()
        self._response_index: dict[str, tuple[str, str]] = {}
        if self._storage_path is not None:
            with self._lock:
                self._load_locked()

    def _load_locked(self) -> None:
        if self._storage_path is None or not self._storage_path.is_file():
            return
        try:
            raw = json.loads(self._storage_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return
        if not isinstance(raw, dict):
            return
        for item in raw.get("entries") or []:
            if not isinstance(item, dict):
                continue
            acc_id = str(item.get("account_id") or "")
            thread_url = str(item.get("thread_url") or "")
            if not acc_id or not thread_url:
                continue
            try:
                entry = ThreadEntry(
                    account_id=acc_id,
                    thread_url=thread_url,
                    system_hash=str(item.get("system_hash") or ""),
                    tools_hash=str(item.get("tools_hash") or ""),
                    message_hashes=[str(x) for x in (item.get("message_hashes") or [])],
                    turn_count=int(item.get("turn_count") or 0),
                    last_used_at=float(item.get("last_used_at") or 0.0),
                )
            except (TypeError, ValueError):
                continue
            self._entries[(acc_id, thread_url)] = entry
        for rid, pair in (raw.get("response_index") or {}).items():
            if isinstance(pair, list) and len(pair) == 2:
                self._response_index[str(rid)] = (str(pair[0]), str(pair[1]))
        self._prune_locked(time.time())

    def _save_locked(self) -> None:
        if self._storage_path is None:
            return
        payload = {
            "entries": [
                {
                    "account_id": e.account_id,
                    "thread_url": e.thread_url,
                    "system_hash": e.system_hash,
                    "tools_hash": e.tools_hash,
                    "message_hashes": e.message_hashes,
                    "turn_count": e.turn_count,
                    "last_used_at": e.last_used_at,
                }
                for e in self._entries.values()
            ],
            "response_index": {rid: [k[0], k[1]] for rid, k in self._response_index.items()},
        }
        tmp_path = self._storage_path.with_name(
            f"{self._storage_path.name}.tmp.{os.getpid()}.{threading.get_ident()}"
        )
        try:
            os.makedirs(self._storage_path.parent, exist_ok=True)
            tmp_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp_path, self._storage_path)
        except OSError:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass

    def _prune_locked(self, now: float) -> None:
        expired = [k for k, v in self._entries.items() if (now - v.last_used_at) > self.ttl_seconds]
        for k in expired:
            self._entries.pop(k, None)
        while len(self._entries) > self.max_entries:
            self._entries.popitem(last=False)
        valid_keys = set(self._entries.keys())
        self._response_index = {rid: key for rid, key in self._response_index.items() if key in valid_keys}

    def match(
        self,
        system_hash: str,
        tools_hash: str,
        message_hashes: list[str],
        previous_response_id: str | None = None,
    ) -> tuple[ThreadEntry, int] | None:
        now = time.time()
        with self._lock:
            self._prune_locked(now)
            candidates: list[ThreadEntry] = []
            if previous_response_id and previous_response_id in self._response_index:
                key = self._response_index[previous_response_id]
                if key in self._entries:
                    candidates.append(self._entries[key])
            # Prefer most recently used matching thread
            for key, entry in reversed(list(self._entries.items())):
                if entry not in candidates:
                    candidates.append(entry)

            for entry in candidates:
                if entry.system_hash != system_hash or entry.tools_hash != tools_hash:
                    continue
                if entry.turn_count >= self.max_turns:
                    continue
                n = len(entry.message_hashes)
                if n == 0 or len(message_hashes) <= n:
                    continue
                if message_hashes[:n] == entry.message_hashes:
                    return entry, n
            return None

    def record(
        self,
        account_id: str,
        thread_url: str,
        system_hash: str,
        tools_hash: str,
        message_hashes: list[str],
        response_id: str | None = None,
        turn_increment: int = 1,
    ) -> ThreadEntry:
        if not thread_url:
            return ThreadEntry(account_id, "", system_hash, tools_hash, list(message_hashes), turn_increment, time.time())
        now = time.time()
        key = (account_id, thread_url)
        with self._lock:
            self._prune_locked(now)
            prev = self._entries.get(key)
            turns = (prev.turn_count if prev else 0) + turn_increment
            entry = ThreadEntry(
                account_id=account_id,
                thread_url=thread_url,
                system_hash=system_hash,
                tools_hash=tools_hash,
                message_hashes=list(message_hashes),
                turn_count=turns,
                last_used_at=now,
            )
            self._entries[key] = entry
            self._entries.move_to_end(key)
            if response_id:
                self._response_index[response_id] = key
            self._prune_locked(now)
            self._save_locked()
            return entry

    def invalidate(self, account_id: str, thread_url: str | None = None) -> None:
        with self._lock:
            keys = [
                k for k in self._entries
                if k[0] == account_id and (thread_url is None or k[1] == thread_url)
            ]
            for k in keys:
                self._entries.pop(k, None)
            valid_keys = set(self._entries.keys())
            self._response_index = {rid: key for rid, key in self._response_index.items() if key in valid_keys}
            self._save_locked()


def _clip(text: str, limit: int) -> str:
    collapsed = re.sub(r"\s+", " ", text or "").strip()
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: max(0, limit - 1)].rstrip() + "…"


def _msg_char_len(msg: CanonicalMessage) -> int:
    tc_len = sum(len(json.dumps(c.arguments, ensure_ascii=False)) + len(c.name) for c in msg.tool_calls)
    return len(msg.text) + tc_len + 32


def compact_messages(
    messages: list[CanonicalMessage],
    max_chars: int = 80000,
    keep_recent: int = 8,
) -> list[CanonicalMessage]:
    """Deterministically summarize older turns when payload exceeds max_chars."""
    if not messages:
        return []
    total = sum(_msg_char_len(m) for m in messages)
    if total <= max_chars:
        return messages

    split_idx = max(0, len(messages) - keep_recent)
    older = messages[:split_idx]
    recent = [replace(m) for m in messages[split_idx:]]

    goals: list[str] = []
    files: list[str] = []
    commands: list[str] = []
    errors: list[str] = []

    for msg in older:
        if msg.role == "user" and msg.text.strip():
            g = _clip(msg.text, 220)
            if g and g not in goals:
                goals.append(g)
        for tc in msg.tool_calls:
            args = tc.arguments if isinstance(tc.arguments, dict) else {}
            path = args.get("file_path") or args.get("path") or args.get("notebook_path")
            if isinstance(path, str) and path and path not in files:
                files.append(path)
            cmd = args.get("command") or args.get("cmd")
            if isinstance(cmd, str) and cmd:
                c_str = _clip(cmd, 100)
                if c_str not in commands:
                    commands.append(c_str)
        if msg.role == "tool" and msg.text:
            low = msg.text.lower()
            if any(tok in low for tok in ("error", "exception", "traceback", "failed")):
                errors.append(_clip(f"{msg.tool_name or 'tool'}: {msg.text}", 160))

    summary_parts = [f"<compacted_history>\nOmitted earlier messages: {len(older)}"]
    if goals:
        kept_goals = goals if len(goals) <= 4 else [goals[0], *goals[-3:]]
        summary_parts.append("Goals:\n" + "\n".join(f"- {g}" for g in kept_goals))
    if files:
        summary_parts.append("Files touched:\n" + "\n".join(f"- {f}" for f in files[-25:]))
    if commands:
        summary_parts.append("Commands run:\n" + "\n".join(f"- {c}" for c in commands[-10:]))
    if errors:
        summary_parts.append("Notable errors:\n" + "\n".join(f"- {e}" for e in errors[-6:]))
    summary_parts.append("</compacted_history>")

    summary_msg = CanonicalMessage(role="user", text="\n\n".join(summary_parts))
    result = [summary_msg, *recent]

    # If recent messages themselves exceed max_chars, clip oversized tool/assistant bodies except the last turn.
    budget = max_chars - _msg_char_len(summary_msg)
    used = sum(_msg_char_len(m) for m in recent)
    if used > budget and len(recent) > 1:
        for i in range(len(recent) - 1):
            if used <= budget:
                break
            m = recent[i]
            if len(m.text) > 1200:
                saved = len(m.text) - 1200
                m.text = m.text[:1200] + "\n...[truncated during compaction]"
                used -= saved
    while sum(_msg_char_len(m) for m in result) > max_chars and len(result) > 2:
        result.pop(1)
    if len(result[-1].text) > max_chars - 500:
        result[-1].text = result[-1].text[: max(500, max_chars - 500)] + "\n...[truncated]"
    return result
