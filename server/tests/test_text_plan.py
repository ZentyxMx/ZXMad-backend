import itertools

import pytest

from mad_api.plan import PlanError, extract_json, parse_plan
from mad_api.text import MAX_CHARS, chunk_file, fold, tokenize

AGENTS = ["retriever", "research", "analyst", "docs", "code"]


def test_tokenizer_folds_and_splits():
    assert tokenize("La configuración del Módulo") == ["configuracion", "modulo"]
    t = tokenize("parseHookEvent2 snake_case_name HTTPServer")
    for want in ["parsehookevent2", "parse", "hook", "event", "snake", "case", "name", "httpserver", "http", "server"]:
        assert want in t, (want, t)
    assert fold("Ñandú") == "nandu"


def test_markdown_chunks_keep_headings_and_lines():
    md = "# Guía\nIntro.\n\n## Instalación\nPaso uno.\n\n```bash\n# no es título\nnpm i\n```\n\n## Uso\nTexto de uso.\n"
    chunks = chunk_file("docs/guia.md", md)
    assert [c.heading for c in chunks] == ["Guía", "Guía › Instalación", "Guía › Uso"]
    assert "# no es título" in chunks[1].text
    assert chunks[2].start_line == 13


def test_code_windows_cover_all_lines():
    code = "".join(f"let value_{i} = compute({i});\n" for i in range(1, 401))
    chunks = chunk_file("src/a.rs", code)
    assert chunks[0].start_line == 1 and chunks[-1].end_line == 400
    for a, b in itertools.pairwise(chunks):
        assert b.start_line <= a.end_line + 1 and b.start_line > a.start_line
    assert all(len(c.text) <= MAX_CHARS + 100 for c in chunks)


def test_parses_and_sorts_plans():
    text = """Plan:
```json
{"summary":"x","tasks":[
 {"id":"d1","agent":"docs","title":"Doc","dependsOn":["r1","R2"]},
 {"id":"r1","agent":"retriever","title":"A"},
 {"id":"r2","agent":"Research","title":"B","instructions":"usa {llaves}"}]}
```"""
    plan = parse_plan(text, AGENTS, 30)
    assert [t.id for t in plan.tasks] == ["r1", "r2", "d1"]
    assert plan.tasks[1].agent == "research"
    assert plan.tasks[2].depends_on == ["r1", "r2"]


def test_reports_every_problem_and_cycles():
    bad = '{"tasks":[{"id":"A B","agent":"docs","title":"x"},{"id":"t1","agent":"hacker","title":""},{"id":"t1","agent":"docs","title":"y","dependsOn":["t1","zz"]}]}'
    with pytest.raises(PlanError) as e:
        parse_plan(bad, AGENTS, 30)
    joined = " | ".join(e.value.problems)
    for fragment in [
        "invalid task id 'A B'",
        "unknown agent 'hacker'",
        "has no title",
        "duplicate task id 't1'",
        "depends on itself",
        "unknown task 'zz'",
    ]:
        assert fragment in joined
    cycle = '{"tasks":[{"id":"a","agent":"docs","title":"a","dependsOn":["c"]},{"id":"b","agent":"docs","title":"b","dependsOn":["a"]},{"id":"c","agent":"docs","title":"c","dependsOn":["b"]}]}'
    with pytest.raises(PlanError, match="cycle"):
        parse_plan(cycle, AGENTS, 30)
    with pytest.raises(PlanError, match="no JSON"):
        parse_plan("nada", AGENTS, 30)
    with pytest.raises(PlanError, match="too many"):
        parse_plan(
            '{"tasks":[' + ",".join(f'{{"id":"t{i}","agent":"docs","title":"x"}}' for i in range(5)) + "]}", AGENTS, 4
        )


def test_extract_json_handles_strings():
    assert extract_json('x {"a":"}{","b":{"c":1}} y') == '{"a":"}{","b":{"c":1}}'
    assert extract_json("{ abierto") is None
