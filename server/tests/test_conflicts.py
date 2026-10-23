"""P5-02: the verifier records where the excerpts disagree with each other, and a correction has to
say so instead of picking one side silently."""

import json

from mad_api.models import Evidence, Verification
from mad_api.prompts import correction_user, parse_verification

from .conftest import wait_done
from .test_brain import setup_people


def excerpt(n: int) -> Evidence:
    return Evidence(
        id=f"S{n}",
        collection="c",
        collection_name="kb",
        source=f"d{n}.md",
        start_line=1,
        end_line=2,
        excerpt="x",
        task_id="r1",
    )


def test_conflicts_need_two_known_excerpts_and_are_bounded():
    known = [excerpt(1), excerpt(2), excerpt(3)]
    text = json.dumps(
        {
            "claims": [{"claim": "El plazo es 5 días", "status": "supported", "sources": ["S1"]}],
            "conflicts": [
                {"topic": "Plazo de aprobación", "sources": ["S1", "[S3]", "S1"], "note": "S1: 5 días; S3: 10 días"},
                {"topic": "Solo una fuente", "sources": ["S2", "S9"]},
                {"topic": "", "sources": ["S1", "S2"]},
                "basura",
                *({"topic": f"t{n}", "sources": ["S1", "S2"]} for n in range(20)),
            ],
            "summary": "ok",
        }
    )
    v = parse_verification(text, known)
    assert v.conflicts[0].model_dump() == {
        "topic": "Plazo de aprobación",
        "sources": ["S1", "S3"],
        "note": "S1: 5 días; S3: 10 días",
    }
    assert len(v.conflicts) <= 10 and all(len(c.sources) >= 2 for c in v.conflicts)
    assert parse_verification('{"claims": [], "summary": "", "conflicts": "x"}', known).conflicts == []
    prompt = correction_user("Respuesta", v)
    assert "disagree with each other" in prompt and "- Plazo de aprobación (S1, S3)" in prompt
    old = Verification.model_validate(
        {"supported": 1, "unsupported": 0, "contradicted": 0, "claims": [], "summary": ""}
    )
    assert old.conflicts == []  # goals stored before conflicts existed still load


async def test_a_goal_keeps_the_conflicts_its_verifier_found(env):
    _, ana = await setup_people(env)
    env.pool.verdicts = [
        json.dumps(
            {
                "claims": [{"claim": "MADI aprueba permisos", "status": "supported", "sources": ["S1"]}],
                "conflicts": [{"topic": "Quién aprueba", "sources": ["S1", "S1"]}],
                "summary": "Respaldado.",
            }
        )
    ]
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "¿Cómo aprueba permisos MADI?", [], None, "es")
    await wait_done(q)
    goal = env.brain.goal(ana, gid)
    # The same excerpt twice is not a disagreement between sources.
    assert goal.verification is not None and goal.verification.conflicts == []
    assert "conflicts" in goal.verification.dump()


async def test_sources_that_disagree_get_one_rewrite_that_says_so(env):
    dept, ana = await setup_people(env)
    text = "# Aprobaciones\nMADI aprueba permisos con Permitir o Denegar.\nEl plazo es de diez días.\n"
    n = await env.kb.ingest(dept.id, "doc-2", "plazos.md", text)
    env.store.upsert_document(dept.id, "plazos.md", n, ana.id)
    conflict = {
        "claims": [{"claim": "MADI aprueba permisos", "status": "supported", "sources": ["S1"]}],
        "conflicts": [{"topic": "Plazo", "sources": ["S1", "S2"], "note": "difieren"}],
        "summary": "Respaldado con fuentes en desacuerdo.",
    }
    env.pool.verdicts = [json.dumps(conflict), json.dumps(conflict)]
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "¿Cómo aprueba permisos MADI y en qué plazo?", [], None, "es")
    await wait_done(q)
    goal = env.brain.goal(ana, gid)
    assert len(goal.evidence) >= 2, "the test needs two excerpts"
    rewrites = [c for c in env.pool.calls if "disagree with each other" in json.dumps(c["messages"])]
    assert len(rewrites) == 1  # one rewrite, even though the verifier still sees the conflict after it
    assert goal.verification is not None and [c.topic for c in goal.verification.conflicts] == ["Plazo"]
    trail = [e["detail"] for e in env.store.audit_of(gid)]
    assert any("1 source conflicts" in d for d in trail) and any("conflicts=1" in d for d in trail)
