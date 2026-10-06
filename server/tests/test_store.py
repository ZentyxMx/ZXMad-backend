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
    store.audit("g-1", ana.id, "plan", None, "x" * 500)
    entries = store.audit_of("g-1")
    assert len(entries[0]["detail"]) == 300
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
