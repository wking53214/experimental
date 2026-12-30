#!/usr/bin/env python3
"""Claude Code hook (PreToolUse, PostToolUse, PostToolUseFailure): record call metadata only. Never blocks, never prints,
never raises.

Stores: event type, tool_use_id, session id (hashed), tool name, timestamp, whether the call succeeded, Claude Code's own
duration_ms (which leaves out time spent waiting for you at a permission prompt), and the pid of the Claude process for the
watcher. It does NOT store commands, file paths, arguments, outputs or error text."""
import hashlib, json, os, sys, time
LOG = os.environ.get("STACK_SHADOW_LOG", os.path.expanduser("~/.stack_shadow/calls.jsonl"))
KINDS = {"PreToolUse": "start", "PostToolUse": "end", "PostToolUseFailure": "end"}   # a failed call has its own event

def claude_pid():
    """The process that ran this hook, looking past the shell Claude Code starts it with (that shell exits at once)."""
    pid = os.getppid()
    try:
        for _ in range(3):
            st = open(f"/proc/{pid}/stat").read()
            if st[st.index("(") + 1:st.rindex(")")] not in ("sh", "bash", "dash", "zsh"):
                break
            pid = int(st[st.rindex(")") + 2:].split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return pid

def main():
    try:
        ev = json.load(sys.stdin)
        name = ev.get("hook_event_name", "")
        kind = KINDS.get(name)
        if kind is None:
            return
        rec = {"t": kind, "id": str(ev.get("tool_use_id", ""))[:80], "ts": time.time(), "tool": str(ev.get("tool_name", ""))[:60],
               "sess": hashlib.sha256(str(ev.get("session_id", "")).encode()).hexdigest()[:10], "ppid": claude_pid()}
        if kind == "end":
            ms = ev.get("duration_ms")
            rec["ok"] = name == "PostToolUse"
            rec["dur_ms"] = ms if isinstance(ms, (int, float)) and not isinstance(ms, bool) else None
        os.makedirs(os.path.dirname(LOG), mode=0o700, exist_ok=True)
        with open(LOG, "a") as f:
            f.write(json.dumps(rec) + "\n")
    except Exception:
        pass

if __name__ == "__main__":
    main()
