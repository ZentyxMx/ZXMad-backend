from pathlib import Path

import mad_api.store
from mad_api.models import Goal, Task
from mad_api.store import Store


def make_store(tmp_path) -> Store:
    store = Store(f"sqlite:///{tmp_path / 'mad.db'}")
    store.create_all()
    return store


def test_tokens_are_hashed_and_scoped(tmp_path):
    store = make_store(tmp_path)
    dept = store.create_department("Ventas")
    emp, token = store.create_employee(dept.id, "Ana")
    assert token.startswith("mad_") and emp.token_hash != token
    assert store.employee_by_token(token).id == emp.id
    assert store.employee_by_token("mad_wrong") is None
    assert store.employee_by_token("not-a-token") is None


def test_goals_audit_documents_and_usage(tmp_path):
    store = make_store(tmp_path)
    dept = store.create_department("Ventas")
    ana, _ = store.create_employee(dept.id, "Ana")
    luis, _ = store.create_employee(dept.id, "Luis")
    goal = Goal(
        id="g-1",
        title="t",
        text="t",
        owner_id=ana.id,
        department_id=dept.id,
        tasks=[Task(id="r1", agent="retriever", title="x")],
    )
    store.save_goal(goal)
    goal.state = "done"
    store.save_goal(goal)
    assert store.load_goal("g-1").state == "done"
    assert [g.id for g in store.goals_of(ana.id)] == ["g-1"]
    assert store.goals_of(luis.id) == []
    store.audit("g-1", ana.id, "plan", None, "x" * 5_000)
    entries = store.audit_of("g-1")
    assert len(entries[0]["detail"]) == 2_000
    doc = store.upsert_document(dept.id, "guia.md", 4, ana.id)
    assert store.upsert_document(dept.id, "guia.md", 5, ana.id) == doc
    assert store.documents_of(dept.id)[0].chunks == 5
    assert not store.delete_document("otro", doc)
    assert store.delete_document(dept.id, doc)
    assert store.add_tokens(ana.id, 100) == 100
    assert store.add_tokens(ana.id, 50) == 150
    assert store.tokens_today(luis.id) == 0


def test_departments_are_unique_by_name(tmp_path):
    from mad_api.store import Store

    store = Store(f"sqlite:///{tmp_path / 'm.db'}")
    store.create_all()
    assert store.create_department("General").id == store.create_department("General").id
    assert store.create_department("Ventas").id != store.create_department("General").id


def test_audit_is_a_hash_chain_and_append_only(tmp_path):
    import pytest
    from sqlalchemy import text

    from mad_api import audit

    store = make_store(tmp_path)
    for i in range(3):
        store.audit("g-1", "e-1", "task", f"t{i}", f"paso {i}", actor="retriever", model="m")
    store.audit("g-2", "e-1", "goal", None, "otro objetivo")
    entries = store.audit_of("g-1")
    assert [e["seq"] for e in entries] == [1, 2, 3]
    assert entries[0]["prevHash"] == audit.GENESIS and entries[1]["prevHash"] == entries[0]["hash"]
    assert audit.verify(entries)["ok"]
    assert audit.verify(store.audit_of("g-2"))["entries"] == 1
    # A tampered copy breaks the chain from the changed entry on.
    tampered = [dict(e) for e in entries]
    tampered[1]["detail"] = "otra cosa"
    assert audit.verify(tampered) == {"ok": False, "entries": 3, "brokenAt": 2}
    assert audit.verify(entries[1:])["ok"] is False
    # The database refuses to change or delete entries.
    for stmt in ("UPDATE audit SET detail = 'x'", "DELETE FROM audit"):
        with pytest.raises(Exception, match="append-only"), store.engine.begin() as c:
            c.execute(text(stmt))
    assert len(store.audit_of("g-1")) == 3


def test_tokens_expire_rotate_and_revoke(tmp_path):
    from mad_api.models import now_ms

    store = make_store(tmp_path)
    dept = store.create_department("Ventas")
    ana, token = store.create_employee(dept.id, "Ana", ttl_days=30)
    assert store.employee_by_token(token).last_used_at is not None
    assert ana.expires_at > now_ms()
    new = store.rotate_token(ana.id, ttl_days=30)
    assert store.employee_by_token(token) is None and store.employee_by_token(new).id == ana.id
    assert store.set_active(ana.id, False) and store.employee_by_token(new) is None
    assert store.set_active(ana.id, True) and store.employee_by_token(new) is not None
    # Expired tokens stop working.
    from sqlalchemy import update

    from mad_api.store import Employee

    with store.session.begin() as s:
        s.execute(update(Employee).where(Employee.id == ana.id).values(expires_at=now_ms() - 1))
    assert store.employee_by_token(new) is None
    assert store.set_role(ana.id, "admin") and store.employee(ana.id).role == "admin"


def test_pending_items_are_decided_once_by_their_owner(tmp_path):
    from mad_api.models import now_ms

    store = make_store(tmp_path)
    future = now_ms() + 60_000
    store.open_pending("ap-1", "g-1", "e-ana", None, "approval", {"id": "ap-1"}, future, "h" * 64)
    assert [p.id for p in store.pending_of("e-ana")] == ["ap-1"]
    assert store.pending_of("e-luis") == []
    assert not store.decide_pending("ap-1", "e-luis", "approved")
    assert store.decide_pending("ap-1", "e-ana", "denied")
    assert not store.decide_pending("ap-1", "e-ana", "approved")
    item = store.pending_item("ap-1")
    assert item.status == "denied" and item.decided_by == "e-ana"
    store.open_pending("ap-2", "g-1", "e-ana", None, "approval", {"id": "ap-2"}, now_ms() - 1)
    assert not store.decide_pending("ap-2", "e-ana", "approved")  # expired
    assert store.close_pending_of_goal("g-1", "expired") == ["ap-2"]


def test_usage_by_employee_and_department(tmp_path):
    store = make_store(tmp_path)
    store.add_usage("e-1", "d-1", 100, 0.5)
    store.add_usage("e-2", "d-1", 50, 0.25)
    assert store.usage_today("e-1") == (100, 0.5)
    assert store.department_usage_today("d-1") == (150, 0.75)


def test_migrations_build_exactly_the_models_schema_and_0008_reverts(tmp_path):
    from alembic import command
    from alembic.autogenerate import compare_metadata
    from alembic.config import Config
    from alembic.runtime.migration import MigrationContext
    from sqlalchemy import inspect

    from mad_api.store import Base

    store = make_store(tmp_path)
    with store.engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == []
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(mad_api.store.__file__).parent / "migrations"))
    with store.engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "0007")
        assert not {"releases", "environment_locks"} & set(inspect(conn).get_table_names())
        command.upgrade(cfg, "head")
        assert {"releases", "environment_locks"} <= set(inspect(conn).get_table_names())
