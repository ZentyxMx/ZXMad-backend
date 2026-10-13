"""Record the new import response using a disposable API and real Git (no live credentials)."""

import json
import tempfile
from pathlib import Path

from .test_projects import api


def capture() -> dict:
    with tempfile.TemporaryDirectory(prefix="mad-import-contract-") as temp:
        context = api.__wrapped__(Path(temp))
        client, _, headers = next(context)
        try:
            response = client.post(
                "/v1/repos/import",
                json={
                    "name": "fixture",
                    "branch": "feature/demo",
                    "commit": "a" * 40,
                    "files": [{"path": "README.md", "content": "# Demo\n"}],
                },
                headers=headers["ana"],
            )
            response.raise_for_status()
            return response.json()
        finally:
            context.close()


if __name__ == "__main__":
    path = Path(__file__).with_name("mad-contract.json")
    fixture = json.loads(path.read_text(encoding="utf-8"))
    fixture["repoImport"] = capture()
    path.write_text(json.dumps(fixture, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print("Recorded repository import contract")
