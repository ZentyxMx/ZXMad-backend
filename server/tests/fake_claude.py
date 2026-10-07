"""A stand-in for the Claude Code CLI in the tests. It refuses to run without the safety flags
MAD must pass, records what it saw, fixes calc.py in its working directory and answers with the
same JSON shape as `claude -p --output-format json`."""

import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]


def value(flag: str) -> str | None:
    return args[args.index(flag) + 1] if flag in args else None


problems = []
if "--bare" not in args:
    problems.append("--bare missing")
if value("--permission-mode") != "dontAsk":
    problems.append("permission mode")
if value("--allowedTools") != "Read,Edit,Write,Glob,Grep":
    problems.append("allowed tools")
if "Bash" not in (value("--disallowedTools") or ""):
    problems.append("Bash not denied")
if value("--output-format") != "json":
    problems.append("output format")

(Path(os.environ["HOME"]).parent / "fake-claude-seen.json").write_text(
    json.dumps(
        {
            "cwd": os.getcwd(),
            "prompt": value("-p"),
            "env": sorted(k for k in os.environ if "KEY" in k or "SECRET" in k or k.startswith("DISABLE")),
            "problems": problems,
        }
    )
)
if problems:
    print(json.dumps({"type": "result", "is_error": True, "result": "; ".join(problems)}))
    sys.exit(1)
Path("calc.py").write_text("def add(a, b):\n    return a + b\n")
print(
    json.dumps(
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "result": "Fixed add: it subtracted instead of adding.",
            "num_turns": 3,
            "total_cost_usd": 0.12,
            "usage": {"input_tokens": 1200, "output_tokens": 300, "cache_read_input_tokens": 800},
            "session_id": "s-1",
        }
    )
)
