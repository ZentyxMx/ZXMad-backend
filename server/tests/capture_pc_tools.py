"""Records MAD's PC tool catalog as clients check it (`tests/mad-pc-tools.json`). MADI keeps a
copy in `src/panels/mad/model/mad-pc-tools.json` and its tests fail if the two drift: copy it
there after a change.

    uv run python -m tests.capture_pc_tools
"""

from __future__ import annotations

import json
from pathlib import Path

from mad_api.chat_mode import pc_tool_contract

OUT = Path(__file__).resolve().parent / "mad-pc-tools.json"


def main() -> None:
    OUT.write_text(json.dumps(pc_tool_contract(), indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
