"""Coverage reports of the repository's own test commands: what the tool measured, bounded."""

import asyncio
import sys

from mad_api.code import testparse
from mad_api.code.coverage import parse_coverage
from mad_api.code.exec import Limits
from mad_api.code.repos import ReposConfig
from mad_api.code.runner_client import execute

COBERTURA = """<?xml version="1.0" ?>
<coverage version="7.6" line-rate="0.75" branches-covered="1" branches-valid="2" lines-covered="3" lines-valid="4">
  <packages><package name="app"><classes>
    <class name="main.py" filename="app/main.py"><lines>
      <line number="1" hits="1"/><line number="2" hits="0"/>
    </lines></class>
    <class name="util.py" filename="/abs/app/util.py"><lines>
      <line number="1" hits="3"/><line number="2" hits="1"/>
    </lines></class>
  </classes></package></packages>
</coverage>
"""
LCOV = """TN:
SF:src/a.ts
LF:10
LH:9
BRF:4
BRH:2
end_of_record
SF:src/b.ts
LF:10
LH:1
end_of_record
"""


def test_cobertura_and_lcov_are_normalized():
    cobertura = parse_coverage(COBERTURA)
    assert cobertura.dump() == {
        "format": "cobertura",
        "lineRate": 0.75,
        "linesCovered": 3,
        "linesValid": 4,
        "files": 2,
        "lowest": [{"file": "app/main.py", "lineRate": 0.5}, {"file": "util.py", "lineRate": 1.0}],
        "branchRate": 0.5,
    }
    lcov = parse_coverage(LCOV)
    assert lcov.format == "lcov" and lcov.line_rate == 0.5 and lcov.dump()["branchRate"] == 0.5
    assert lcov.lowest[0] == {"file": "src/b.ts", "lineRate": 0.1}
    assert lcov.for_agent().startswith("Coverage (lcov): 50.0% of lines (10/20); least covered: src/b.ts 10%")
    for bad in ("", "<html/>", "<coverage", "random text"):
        assert parse_coverage(bad) is None


def test_a_test_command_returns_its_coverage_through_the_runner(tmp_path):
    work = tmp_path / "work"
    (work / "tasks" / "g-1" / "t1").mkdir(parents=True)
    script = f"import pathlib\npathlib.Path('lcov.info').write_text({LCOV!r})\nprint('2 passed in 0.1s')\n"
    config = ReposConfig.model_validate(
        {
            "repos": {
                "app": {
                    "url": "/r",
                    "departments": ["*"],
                    "commands": {"test": {"argv": [sys.executable, "-c", script], "coverage": "lcov.info"}},
                }
            }
        }
    )
    out = asyncio.run(execute(config, work, "app", "test", "tasks/g-1/t1", Limits(timeout_s=60)))
    report = testparse.parse(out.result, out.junit, out.sarif, out.coverage)
    assert report.passed and report.dump()["coverage"]["lineRate"] == 0.5
    assert "Coverage (lcov)" in report.for_agent("")
