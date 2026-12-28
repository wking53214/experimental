#!/usr/bin/env python3
"""Add the shadow hook to your Claude Code settings, or take it out again. Standard library only.

  python3 tools/shadow/install.py            add it for all your projects (~/.claude/settings.json)
  python3 tools/shadow/install.py --remove   take it out; your recordings stay in ~/.stack_shadow

Your other settings and hooks are kept, and the old file is saved beside it as settings.json.before-shadow. The hook runs in
the background (async) and its command always ends in success. Both matter: Claude Code BLOCKS a tool call when a PreToolUse
hook exits with 2, and 2 is what python3 returns when the script it was given is missing, for example after this
repository is moved."""
import argparse, json, os, shlex, shutil, sys
from pathlib import Path

HOOK = Path(__file__).resolve().with_name("shadow_hook.py")
EVENTS = ("PreToolUse", "PostToolUse", "PostToolUseFailure")
MARK = "shadow_hook.py"

def without_ours(settings):
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        return
    for ev in list(hooks):
        kept = []
        for group in hooks[ev]:
            had = group.get("hooks", [])
            left = [h for h in had if MARK not in str(h.get("command", "")) + " ".join(map(str, h.get("args", [])))]
            if left or not had:
                kept.append({**group, "hooks": left} if had else group)
        if kept:
            hooks[ev] = kept
        else:
            del hooks[ev]
    if not hooks:
        del settings["hooks"]

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--remove", action="store_true")
    ap.add_argument("--settings", default=os.path.expanduser("~/.claude/settings.json"))
    a = ap.parse_args(argv)
    path = Path(a.settings)
    before = path.read_text(encoding="utf-8") if path.exists() else None
    try:
        settings = json.loads(before) if before and before.strip() else {}
        if not isinstance(settings, dict) or not isinstance(settings.get("hooks", {}), dict):
            raise ValueError("unexpected shape")
        without_ours(settings)
    except (ValueError, AttributeError, TypeError) as e:
        print(f"{path} could not be read as Claude Code settings ({e}). Nothing was changed.", file=sys.stderr)
        return 1
    if not a.remove:
        command = f"python3 {shlex.quote(str(HOOK))} 2>/dev/null || true"
        for ev in EVENTS:
            settings.setdefault("hooks", {}).setdefault(ev, []).append(
                {"matcher": "*", "hooks": [{"type": "command", "command": command, "async": True}]})
    path.parent.mkdir(parents=True, exist_ok=True)
    if before is not None:
        shutil.copy2(path, path.with_name(path.name + ".before-shadow"))
    target = Path(os.path.realpath(path))            # keep a symlinked settings file a symlink
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(settings, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if before is not None:
        shutil.copymode(target, tmp)
    os.replace(tmp, target)
    print(f"Removed from {path}. Recordings are still in ~/.stack_shadow." if a.remove else
          f"Added to {path}. New Claude Code sessions on this computer will record timing only.\n"
          "After a few days of work, run: python3 tools/shadow/advise.py")
    return 0

if __name__ == "__main__":
    sys.exit(main())
