"""Source snapshots remain immutable, department scoped and usable by the real Git worktree flow."""

import pytest

from mad_api.code.imports import SnapshotIn, SourceFile, import_snapshot, validate_files
from mad_api.code.projects import ProjectError, ProjectStore, load_registry
from mad_api.code.repos import Git

from .test_projects import api  # noqa: F401


async def test_import_is_immutable_and_follows_the_selected_branch(tmp_path):
    store = ProjectStore(tmp_path / "projects", tmp_path / "work" / "projects.json", Git(tmp_path / "work"))
    body = SnapshotIn(
        name="S4B frontend",
        branch="feature/new",
        files=[SourceFile(path="src/a.ts", content="v1\n"), SourceFile(path=".gitignore", content="src/\n")],
    )
    first = await import_snapshot(store, body, "ana", "sales")
    assert first == await import_snapshot(store, body, "ana", "sales")
    cfg = load_registry(store.registry)[first["repo"]]
    assert not cfg.push and cfg.commands == {} and cfg.departments == ["sales"]
    assert cfg.branch == "feature/new"
    worktree = await store.git.worktree(first["repo"], cfg, "g-1", "p1")
    assert (worktree / "src/a.ts").read_text() == "v1\n"
    body.files[0].content = "v2\n"
    second = await import_snapshot(store, body, "ana", "sales")
    assert second["repo"] != first["repo"]
    assert (worktree / "src/a.ts").read_text() == "v1\n"
    assert (await import_snapshot(store, body, "eva", "hr"))["repo"] != second["repo"]


@pytest.mark.parametrize(
    "path",
    ["../x", "/x", "C:/x", "a\\x", ".git/config", ".env", "src/.env.local", "node_modules/x", "a.key", "a//b", "a\nx"],
)
def test_unsafe_paths_are_refused(path):
    with pytest.raises(ProjectError):
        validate_files([SourceFile(path=path, content="x")])


def test_duplicates_parent_collisions_and_total_size_are_refused():
    for files in (
        [SourceFile(path="A.ts", content="a"), SourceFile(path="a.ts", content="b")],
        [SourceFile(path="a", content="a"), SourceFile(path="a/b", content="b")],
        [SourceFile(path=f"{i}.txt", content="x" * 1_000_000) for i in range(9)],
    ):
        with pytest.raises(ProjectError):
            validate_files(files)


def test_api_import_and_department_access(api):  # noqa: F811
    client, _, headers = api
    body = {
        "name": "demo",
        "branch": "feature/code",
        "commit": "a" * 40,
        "files": [{"path": "index.ts", "content": "hello"}],
    }
    response = client.post("/v1/repos/import", json=body, headers=headers["ana"])
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["branch"] == "feature/code" and result["files"] == 1 and result["commit"] == "a" * 40
    assert result["repo"] in [r["name"] for r in client.get("/v1/repos", headers=headers["ana"]).json()]
    assert client.get("/v1/repos", headers=headers["eva"]).json() == []
    assert client.post("/v1/repos/import", json=body).status_code == 401
    body["files"][0]["path"] = "../escape"
    assert client.post("/v1/repos/import", json=body, headers=headers["ana"]).status_code == 422
