"""Stands in for the Claude Code CLI: echoes back what it was asked, as `claude -p --output-format json` would."""
import json
import os
import sys

sys.stdin.reconfigure(encoding="utf-8")  # like the real one, whatever the system code page is
args = sys.argv[1:]
prompt = sys.stdin.read()
stream = "stream-json" in args  # how pictures are sent
if stream:
    content = json.loads(prompt)["message"]["content"]
    if os.environ.get("FAKE_CLAUDE_BLIND"):
        print(json.dumps({"type": "result", "subtype": "success", "is_error": True, "result": "Could not process image"}))
        sys.exit(1)
    prompt = "\n".join(c.get("text") or f"<{c['source']['media_type']} {len(c['source']['data'])}>" for c in content)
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
elif "outcome" in schema["properties"]:
    out = {"outcome": "works", "summary": "looks right", "problems": ""}
else:
    out = {"passed": True, "summary": "looks done", "feedback": ""}
if stream:
    print(json.dumps({"type": "system", "subtype": "init"}))
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": json.dumps(out),
                  "structured_output": out}))
