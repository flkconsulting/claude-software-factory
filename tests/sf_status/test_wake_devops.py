import json
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace

from sf_status import devops_cli, devops_pr, devops_pull, wake
from sf_status.devops_client import DevopsError
from sf_status.projects import Project

T0 = datetime(2026, 12, 12, 8, 0, 0, tzinfo=timezone.utc)
OWNER = "u-1"


class FakeClient:
    def __init__(self, threads=(), pipeline=None, votes=None, status="active", error=None):
        self.s = SimpleNamespace(owner_id=OWNER)
        self.threads_ = list(threads)
        self.pipeline = pipeline
        self.votes = votes or {}
        self.status_ = status
        self.error = error
        self.calls = []

    def pr(self, pr_id):
        self.calls.append("pr")
        if self.error:
            raise self.error
        return {"pullRequestId": pr_id, "status": self.status_,
                "reviewers": [{"id": i, "vote": v} for i, v in self.votes.items()]}

    def threads(self, pr_id):
        self.calls.append("threads")
        return [{"id": i, "status": "active", "comments": [{"commentType": "text", "content": "secret words"}]}
                for i in self.threads_]

    def pr_statuses(self, pr_id):
        self.calls.append("statuses")
        return [{"state": self.pipeline, "context": {"genre": "g", "name": "n"}, "id": 1}] if self.pipeline else []


def setup(tmp_path, source="azure-devops", role="main", watched=True):
    from sf_status.config import ServerConfig
    cfg = ServerConfig(enabled=True, state_dir=tmp_path, usage_report=False, role=role)
    proj = Project(name="proj-a", title="A", folder=str(tmp_path / "w"), supervisor=True, ticket_source=source)
    if watched:
        devops_pr.save_prs(tmp_path, "proj-a", {"7": {"open_threads": [], "pipeline": "none", "owner_vote": 0}})
    return cfg, proj


def run(cfg, proj, state, client, commit=True):
    t = wake.collect_triggers(cfg, [proj], state, T0, devops_client_for=lambda p: client)
    if commit:
        wake.commit_triggers(state, t, T0)
    return [x for x in t if x.startswith("devops-pr:")]


def test_manual_project_makes_no_query(tmp_path):
    cfg, proj = setup(tmp_path, source="manual")
    c = FakeClient(threads=[3])
    assert run(cfg, proj, tmp_path, c) == [] and c.calls == []


def test_other_role_makes_no_query(tmp_path):
    cfg, proj = setup(tmp_path, role="workbench")
    c = FakeClient(threads=[3])
    assert run(cfg, proj, tmp_path, c) == [] and c.calls == []


def test_default_makes_no_query(tmp_path):
    cfg, proj = setup(tmp_path)
    assert [x for x in wake.collect_triggers(cfg, [proj], tmp_path, T0) if x.startswith("devops-pr:")] == []


def test_new_thread_wakes(tmp_path):
    cfg, proj = setup(tmp_path)
    c = FakeClient(threads=[3])
    assert run(cfg, proj, tmp_path, c) == ["devops-pr:proj-a:7:thread:3"]
    assert run(cfg, proj, tmp_path, c) == []


def test_pipeline_failure_wakes_once(tmp_path):
    cfg, proj = setup(tmp_path)
    c = FakeClient(pipeline="failed")
    assert run(cfg, proj, tmp_path, c) == ["devops-pr:proj-a:7:pipeline-failed"]
    assert run(cfg, proj, tmp_path, c) == []


def test_owner_vote_change_wakes(tmp_path):
    cfg, proj = setup(tmp_path)
    assert run(cfg, proj, tmp_path, FakeClient(votes={"other": 10})) == []
    assert run(cfg, proj, tmp_path, FakeClient(votes={OWNER: 10})) == ["devops-pr:proj-a:7:owner-vote"]
    assert run(cfg, proj, tmp_path, FakeClient(votes={OWNER: 10})) == []
    assert run(cfg, proj, tmp_path, FakeClient(votes={OWNER: 0})) == ["devops-pr:proj-a:7:owner-vote"]


def test_trigger_has_no_free_text(tmp_path):
    cfg, proj = setup(tmp_path)
    got = run(cfg, proj, tmp_path, FakeClient(threads=[3]))
    assert all("secret" not in x for x in got)
    assert "secret" not in (tmp_path / "supervisor" / "triggers.json").read_text()


def test_query_failure_does_not_break_collect(tmp_path):
    cfg, proj = setup(tmp_path)
    t = wake.collect_triggers(cfg, [proj], tmp_path, T0, devops_client_for=lambda p: FakeClient(error=DevopsError("x")))
    assert "safety" in t
    wake.commit_triggers(tmp_path, t, T0)
    assert devops_pull.load_health(tmp_path, "proj-a")["pull_failures"] == 1
    assert devops_pr.load_prs(tmp_path, "proj-a")["7"]["open_threads"] == []


def test_client_factory_failure_counts(tmp_path):
    cfg, proj = setup(tmp_path)

    def boom(p):
        raise ValueError("bad settings")

    t = wake.collect_triggers(cfg, [proj], tmp_path, T0, devops_client_for=boom)
    wake.commit_triggers(tmp_path, t, T0)
    assert devops_pull.load_health(tmp_path, "proj-a")["pull_failures"] == 1


def test_collect_reads_only(tmp_path):
    cfg, proj = setup(tmp_path)
    store = tmp_path / "devops" / "proj-a.prs.json"
    before = store.read_text()
    files = {p for p in tmp_path.rglob("*")}
    t = wake.collect_triggers(cfg, [proj], tmp_path, T0, devops_client_for=lambda p: FakeClient(threads=[3]))
    assert list(t) and store.read_text() == before and {p for p in tmp_path.rglob("*")} == files
    wake.commit_triggers(tmp_path, t, T0)
    assert json.loads(store.read_text())["7"]["open_threads"] == [3]


def test_completed_pr_leaves_store(tmp_path):
    cfg, proj = setup(tmp_path)
    assert run(cfg, proj, tmp_path, FakeClient(threads=[3], status="completed")) == []
    assert devops_pr.load_prs(tmp_path, "proj-a") == {}
    devops_pr.save_prs(tmp_path, "proj-a", {"7": {}})
    assert run(cfg, proj, tmp_path, FakeClient(status="abandoned")) == []
    assert devops_pr.load_prs(tmp_path, "proj-a") == {}


def test_record_on_create_fires_nothing_at_once(tmp_path):
    cfg, proj = setup(tmp_path, watched=False)
    c = FakeClient(threads=[2], pipeline="failed", votes={OWNER: 5})
    devops_pr.record(tmp_path, "proj-a", c, 7)
    assert devops_pr.load_prs(tmp_path, "proj-a") == {
        "7": {"open_threads": [2], "pipeline": "failed", "owner_vote": 5}}
    assert run(cfg, proj, tmp_path, c) == []


def test_cli_create_records_pr(tmp_path, monkeypatch):
    from sf_status import projects
    state = tmp_path / "state"
    state.mkdir()
    projects._save(state, [Project(name="proj-a", title="A", folder=str(tmp_path), ticket_source="azure-devops")])

    class C(FakeClient):
        def create_pr(self, source, title, body, draft, target="main"):
            return {"pullRequestId": 9}

    c = C()
    monkeypatch.setattr(devops_cli, "_load_server", lambda: SimpleNamespace(role="main", state_dir=state))
    monkeypatch.setattr(devops_cli, "_settings_of", lambda p: object())
    monkeypatch.setattr(devops_cli, "_client_for", lambda s: c)
    body = tmp_path / "b.md"
    body.write_text("Fixes it.", encoding="utf-8")
    args = SimpleNamespace(devops_command="pr", pr_command="create", project="proj-a", source="feature/x",
                           ticket="T-5", title="Fix", body_file=str(body))
    assert devops_cli.run(args) == 0
    assert "9" in devops_pr.load_prs(state, "proj-a")
