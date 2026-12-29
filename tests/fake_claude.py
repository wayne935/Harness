"""Stands in for the Claude Code CLI: echoes back what it was asked, as `claude -p --output-format json` would."""
import json
import os
import sys

sys.stdin.reconfigure(encoding="utf-8")  # like the real one, whatever the system code page is
args = sys.argv[1:]
prompt = sys.stdin.read()
schema = json.loads(args[args.index("--json-schema") + 1])
log = os.environ.get("FAKE_CLAUDE_LOG")
if log:
    with open(log, "w", encoding="utf-8") as f:
        json.dump({"args": args, "prompt": prompt, "api_key": os.environ.get("ANTHROPIC_API_KEY")}, f)
if "FAIL" in prompt:
    print(json.dumps({"type": "result", "subtype": "error_during_execution", "is_error": True, "result": "Not logged in"}))
    sys.exit(1)
if "answer" in schema["properties"]:
    out = {"answer": 5}
else:
    out = {"passed": True, "summary": "looks done", "feedback": ""}
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": json.dumps(out),
                  "structured_output": out}))
