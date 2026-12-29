"""Stands in for Claude Code doing a task alone: writes a file, remembers its session, and fails when told to."""
import json
import os
import sys

sys.stdin.reconfigure(encoding="utf-8")
args, prompt = sys.argv[1:], sys.stdin.read()
with open(os.environ["FAKE_WORKER_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps({"args": args, "prompt": prompt, "cwd": os.getcwd(), "api_key": os.environ.get("ANTHROPIC_API_KEY")}) + "\n")


def say(text, **kw):
    print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": text, "session_id": "s-1", **kw}))


if "LIMIT" in prompt:
    say("You've hit your session limit · resets 3:45pm", is_error=True)
elif "BROKEN" in prompt:
    say("something odd happened", is_error=True)
else:
    fixed = "--resume" in args
    with open("done.txt", "w", encoding="utf-8") as f:
        f.write("right" if fixed or "SLIP" not in prompt else "wrong")
    say("fixed it" if fixed else "did it")
