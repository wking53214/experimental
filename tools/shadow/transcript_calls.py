"""Read tool-call timings out of a Claude Code session's own transcript, for places where a recorder cannot be installed
beforehand (a cloud session is a new machine every time). Reads only; keeps tool name, times and success, never content.

A transcript has no duration, only when a call was written and when its result was, so two things need care:
- Calls sent in one message run side by side and their results are written together: a one-second call beside a one-minute
  call looks like a minute. Such calls are left out and counted.
- Waiting at a permission prompt cannot be told apart from running. Sessions that ask before commands will look slow."""
from __future__ import annotations

import json
import os
from collections import defaultdict
from datetime import datetime
from pathlib import Path

PROJECTS = Path(os.path.expanduser("~/.claude/projects"))


def newest(projects=PROJECTS) -> Path:
    """The transcript of the session running on this machine: the main one written to last."""
    files = [p for p in Path(projects).glob("*/*.jsonl")]
    if not files:
        raise SystemExit(f"No Claude Code transcript found under {projects}.")
    return max(files, key=lambda p: p.stat().st_mtime)


def _entries(path):
    """Every transcript line of the session and of the helper agents it started."""
    path = Path(path)
    for p in [path, *sorted((path.parent / path.stem / "subagents").glob("*.jsonl"))]:
        with open(p, encoding="utf-8", errors="replace") as f:
            for n, line in enumerate(f):
                try:
                    e = json.loads(line)
                    yield p.name, n, datetime.fromisoformat(e["timestamp"].replace("Z", "+00:00")).timestamp(), e["message"]
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue


def _blocks(message):
    content = message.get("content") if isinstance(message, dict) else None
    return [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []


def read(path) -> dict:
    """{"calls": [hook-style records], "shared": n left out because they shared a message, "unfinished": n without a result}"""
    use, ended, by_message = {}, {}, defaultdict(set)
    for name, n, ts, m in _entries(path):
        for b in _blocks(m):
            if b.get("type") == "tool_use" and b.get("id"):
                use.setdefault(b["id"], (ts, str(b.get("name", ""))[:60]))
                by_message[(name, m.get("id") or n)].add(b["id"])
            elif b.get("type") == "tool_result" and b.get("tool_use_id"):
                ended.setdefault(b["tool_use_id"], (ts, not b.get("is_error")))
    shared = {i for ids in by_message.values() if len(ids) > 1 for i in ids}
    records = []
    for i, (ts, tool) in sorted(use.items(), key=lambda kv: kv[1][0]):
        if i in shared or i not in ended:
            continue
        end, ok = ended[i]
        records.append({"t": "start", "id": i, "ts": ts, "tool": tool})
        records.append({"t": "end", "id": i, "ts": end, "tool": tool, "ok": ok, "dur_ms": round(max(0.0, end - ts) * 1000)})
    return {"calls": records, "shared": len(shared), "unfinished": sum(i not in ended for i in use)}


def what_they_were(path, ids) -> dict:
    """{call id: one line about it}. To show the person who decides; this is content, so nothing here is ever saved."""
    out = {}
    for _name, _n, _ts, m in _entries(path):
        for b in _blocks(m):
            if b.get("type") == "tool_use" and b.get("id") in ids:
                i = b.get("input") if isinstance(b.get("input"), dict) else {}
                text = i.get("description") or i.get("command") or json.dumps(i)
                out[b["id"]] = " ".join(str(text).split())[:200]
    return out
