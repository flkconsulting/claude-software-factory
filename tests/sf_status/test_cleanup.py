from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from sf_status import cleanup, effects, events
from sf_status.config import ServerConfig, Workbench
from sf_status.pickup import Snapshot
from sf_status.projects import Project

REAL_PS, REAL_RM = effects.docker_ps, effects.docker_rm  # the autouse fixture stubs them per test
REAL_IMAGES, REAL_RMI, REAL_IMAGE_PRUNE = effects.docker_images, effects.docker_rmi, effects.docker_image_prune
REAL_BUILDER_PRUNE, REAL_ROOT_DIR = effects.docker_builder_prune, effects.docker_root_dir
NOW = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)


def c(cid, project="", image="img", age_h=0.0, name=None):
    created = (NOW - timedelta(hours=age_h)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"id": cid, "name": name or cid, "project": project, "image": image, "created": created}


def ids(plan_result):
    return sorted(x["id"] for x in plan_result)


def test_removes_stack_of_done_strand_only():
    cs = [c("1", "proj-a-alpha"), c("2", "proj-a-beta"), c("3", name="monitoring")]
    got = cleanup.plan(cs, "proj-a", {"alpha": "done", "beta": "running"}, NOW)
    assert ids(got) == ["1"]


def test_blocked_counts_as_finished():
    assert ids(cleanup.plan([c("1", "proj-a-alpha")], "proj-a", {"alpha": "blocked"}, NOW)) == ["1"]


def test_prefix_collision_longest_match_wins():
    cs = [c("1", "proj-a-x-y"), c("2", "proj-a-x"), c("3", "proj-a-x-y-db")]
    got = cleanup.plan(cs, "proj-a", {"x": "done", "x-y": "running"}, NOW)
    assert ids(got) == ["2"]


def test_name_without_dash_boundary_not_matched():
    assert cleanup.plan([c("1", "proj-a-xy")], "proj-a", {"x": "done"}, NOW) == []


def test_foreign_project_prefix_not_matched():
    assert cleanup.plan([c("1", "other-alpha")], "proj-a", {"alpha": "done"}, NOW) == []


def test_ryuk_older_than_two_hours_removed_younger_kept():
    cs = [c("1", image="testcontainers/ryuk:0.5", age_h=3), c("2", image="testcontainers/ryuk:0.5", age_h=1),
          c("3", image="registry.example/testcontainers/ryuk:0.5", age_h=5)]
    assert ids(cleanup.plan(cs, "proj-a", {}, NOW)) == ["1", "3"]


def test_ryuk_lookalike_image_kept():
    cs = [c("1", image="ryuk-tools/x", age_h=9), c("2", image="mytestcontainers/ryuk", age_h=9)]
    assert cleanup.plan(cs, "proj-a", {}, NOW) == []


def test_resumed_strand_running_report_not_removed(tmp_path):
    p = Project(name="proj-a", title="A", folder=str(tmp_path))
    events.append(tmp_path, "proj-a", {"kind": "report", "strand": "alpha", "state": "done", "text": "x"})
    events.append(tmp_path, "proj-a", {"kind": "report", "strand": "alpha", "state": "running", "text": "x"})
    assert cleanup.strand_states(tmp_path, p.name) == {"alpha": "running"}


def test_strand_states_started_without_report_is_running(tmp_path):
    events.append(tmp_path, "proj-a", {"kind": "start", "strand": "beta", "topic": "t", "text": "go"})
    assert cleanup.strand_states(tmp_path, "proj-a") == {"beta": "running"}


@pytest.fixture
def env(tmp_path):
    cfg = ServerConfig(enabled=True, state_dir=tmp_path, usage_report=False, name="server-a",
                       workbenches=(Workbench("server-b", "user@server-b", "proj-a", Path("/home/user/proj-a")),))
    projects = [Project(name="proj-a", title="A", folder=str(tmp_path / "proj-a"))]
    events.append(tmp_path, "proj-a", {"kind": "report", "strand": "alpha", "state": "done", "text": "x"})
    return cfg, projects, tmp_path


class FakeDocker:
    def __init__(self, monkeypatch, listing=None, rm_ok=True):
        self.listing = listing if listing is not None else {}
        self.rm_ok = rm_ok
        self.rm_calls = []
        monkeypatch.setattr(effects, "docker_ps", lambda host=None: self.listing.get(host.name if host else None))
        monkeypatch.setattr(effects, "docker_rm", self._rm)

    def _rm(self, ids_, host=None):
        self.rm_calls.append((host.name if host else None, list(ids_)))
        return self.rm_ok


def notices(state):
    return [e for e in events.read(state, "proj-a")[0] if e.get("kind") == "notice"]


def test_no_docker_no_error(env, monkeypatch):
    cfg, projects, state = env
    fake = FakeDocker(monkeypatch, {})
    cleanup.run(cfg, projects, state, NOW, {})
    assert fake.rm_calls == [] and notices(state) == []


def test_run_removes_locally_and_notices(env, monkeypatch):
    cfg, projects, state = env
    fake = FakeDocker(monkeypatch, {None: [c("1", "proj-a-alpha"), c("2", name="monitoring")]})
    cleanup.run(cfg, projects, state, NOW, {})
    assert fake.rm_calls == [(None, ["1"])]
    n = notices(state)
    assert len(n) == 1 and n[0]["level"] == "info" and n[0]["title"] == "cleaned 1 containers on server-a"


def test_run_on_workbench_via_ssh_only_when_picked_ok(env, monkeypatch):
    cfg, projects, state = env
    fake = FakeDocker(monkeypatch, {"server-b": [c("9", "proj-a-alpha")]})
    cleanup.run(cfg, projects, state, NOW, {})
    cleanup.run(cfg, projects, state, NOW, {"server-b": Snapshot("server-b", ok=False, reachable=True)})
    assert fake.rm_calls == []
    cleanup.run(cfg, projects, state, NOW, {"server-b": Snapshot("server-b", ok=True, reachable=True)})
    assert fake.rm_calls == [("server-b", ["9"])]
    assert notices(state)[-1]["title"] == "cleaned 1 containers on server-b"


def test_notice_only_when_something_removed(env, monkeypatch):
    cfg, projects, state = env
    FakeDocker(monkeypatch, {None: [c("2", "proj-a-beta")]})
    cleanup.run(cfg, projects, state, NOW, {})
    assert notices(state) == []


def test_docker_rm_failure_logged_not_raised(env, monkeypatch):
    cfg, projects, state = env
    FakeDocker(monkeypatch, {None: [c("1", "proj-a-alpha")]}, rm_ok=False)
    cleanup.run(cfg, projects, state, NOW, {})
    assert notices(state) == []
    assert "cleanup" in (state / "run.log").read_text()


def test_docker_ps_raising_is_logged_not_raised(env, monkeypatch):
    cfg, projects, state = env

    def boom(host=None):
        raise RuntimeError("x")
    monkeypatch.setattr(effects, "docker_ps", boom)
    cleanup.run(cfg, projects, state, NOW, {})
    assert "cleanup" in (state / "run.log").read_text()


def test_workbench_only_cleans_its_own_project(env, monkeypatch):
    cfg, projects, state = env
    projects.append(Project(name="proj-b", title="B", folder=str(state / "proj-b")))
    events.append(state, "proj-b", {"kind": "report", "strand": "alpha", "state": "done", "text": "x"})
    fake = FakeDocker(monkeypatch, {"server-b": [c("1", "proj-b-alpha"), c("2", "proj-a-alpha")]})
    cleanup.run(cfg, projects, state, NOW, {"server-b": Snapshot("server-b", ok=True, reachable=True)})
    assert fake.rm_calls == [("server-b", ["2"])]


def test_cross_project_longer_name_keeps_container(env, monkeypatch):
    cfg, projects, state = env
    # project "proj-a" strand "b-x" (done) vs project "proj-a-b" strand "x" (running): stack proj-a-b-x is the latter's
    projects.append(Project(name="proj-a-b", title="B", folder=str(state / "pab")))
    events.append(state, "proj-a", {"kind": "report", "strand": "b-x", "state": "done", "text": "x"})
    events.append(state, "proj-a-b", {"kind": "start", "strand": "x", "topic": "t", "text": "go"})
    fake = FakeDocker(monkeypatch, {None: [c("1", "proj-a-b-x")]})
    cleanup.run(cfg, projects, state, NOW, {})
    assert fake.rm_calls == []


def test_ryuk_removed_once_with_several_projects(env, monkeypatch):
    cfg, projects, state = env
    projects.append(Project(name="proj-b", title="B", folder=str(state / "proj-b")))
    fake = FakeDocker(monkeypatch, {None: [c("1", image="testcontainers/ryuk", age_h=3)]})
    cleanup.run(cfg, projects, state, NOW, {})
    assert fake.rm_calls == [(None, ["1"])]


def test_effects_docker_ps_parses_and_rm_quotes(monkeypatch):
    out = ('{"ID":"abc","Names":"web-1","Image":"img:1","CreatedAt":"2026-12-07 10:00:00 +0000 UTC",'
           '"Labels":"a=b,com.docker.compose.project=proj-a-x,c=d"}\n'
           'garbage\n'
           '{"ID":"def","Names":"ryuk","Image":"testcontainers/ryuk:0.5","CreatedAt":"2026-12-07 08:00:00 +0200 CEST","Labels":""}\n')
    seen = []

    def fake_run(args, timeout=10, env=None):
        import subprocess
        seen.append(args)
        return subprocess.CompletedProcess(args, 0, out, "")
    monkeypatch.setattr(effects, "_run", fake_run)
    monkeypatch.setattr(effects, "docker_ps", REAL_PS)
    monkeypatch.setattr(effects, "docker_rm", REAL_RM)
    got = effects.docker_ps()
    assert [x["id"] for x in got] == ["abc", "def"]
    assert got[0]["project"] == "proj-a-x" and got[1]["project"] == ""
    assert got[0]["created"] == "2026-12-07T10:00:00Z" and got[1]["created"] == "2026-12-07T06:00:00Z"
    assert effects.docker_rm(["abc"]) is True
    assert seen[-1] == ["docker", "rm", "-f", "-v", "abc"]


def test_effects_docker_remote_uses_quoted_ssh(monkeypatch):
    calls = []
    monkeypatch.setattr(effects, "ssh", lambda t, cmd, timeout=30, stdin=None: calls.append((t, cmd)) or (0, "", ""))
    monkeypatch.setattr(effects, "docker_ps", REAL_PS)
    monkeypatch.setattr(effects, "docker_rm", REAL_RM)
    wb = Workbench("server-b", "user@server-b", "proj-a", Path("/home/user/proj-a"))
    assert effects.docker_ps(wb) == []
    assert effects.docker_rm(["a;b", "c"], wb) is True
    assert calls[1] == ("user@server-b", "docker rm -f -v 'a;b' c")
    assert effects.docker_rm([], wb) is True and len(calls) == 2


def _fake_run(monkeypatch, code=0, out=""):
    import subprocess
    seen = []

    def fake_run(args, timeout=10, env=None):
        seen.append(args)
        return subprocess.CompletedProcess(args, code, out, "")
    monkeypatch.setattr(effects, "_run", fake_run)
    return seen


def test_effects_docker_images_parses_rows(monkeypatch):
    out = ('{"Repository":"proj-a-x","Tag":"proj-a-alpha","ID":"sha256:aa"}\n'
           'garbage\n'
           '{"Repository":"<none>","Tag":"<none>","ID":"sha256:bb"}\n')
    seen = _fake_run(monkeypatch, 0, out)
    monkeypatch.setattr(effects, "docker_images", REAL_IMAGES)
    got = effects.docker_images()
    assert got == [{"repo": "proj-a-x", "tag": "proj-a-alpha", "id": "sha256:aa"},
                   {"repo": "<none>", "tag": "<none>", "id": "sha256:bb"}]
    assert seen[-1] == ["docker", "images", "--no-trunc", "--format", "{{json .}}"]
    _fake_run(monkeypatch, 1, "")
    assert effects.docker_images() is None


def test_effects_rmi_without_force_and_remote_quoting(monkeypatch):
    seen = _fake_run(monkeypatch)
    monkeypatch.setattr(effects, "docker_rmi", REAL_RMI)
    assert effects.docker_rmi(["proj-a-x:proj-a-alpha"]) is True
    assert seen[-1] == ["docker", "rmi", "proj-a-x:proj-a-alpha"]
    calls = []
    monkeypatch.setattr(effects, "ssh", lambda t, cmd, timeout=30, stdin=None: calls.append((t, cmd)) or (0, "", ""))
    wb = Workbench("server-b", "user@server-b", "proj-a", Path("/home/user/proj-a"))
    assert effects.docker_rmi(["a;b"], wb) is True
    assert calls == [("user@server-b", "docker rmi 'a;b'")]
    assert effects.docker_rmi([], wb) is True and len(calls) == 1 and len(seen) == 1


def test_effects_image_prune(monkeypatch):
    seen = _fake_run(monkeypatch)
    monkeypatch.setattr(effects, "docker_image_prune", REAL_IMAGE_PRUNE)
    assert effects.docker_image_prune() is True
    assert seen[-1] == ["docker", "image", "prune", "-f"]
    _fake_run(monkeypatch, 1)
    assert effects.docker_image_prune() is False


def test_effects_builder_prune_reports_reclaimed(monkeypatch):
    monkeypatch.setattr(effects, "docker_builder_prune", REAL_BUILDER_PRUNE)
    seen = _fake_run(monkeypatch, 0, "Deleted build cache objects:\nabc\n\nTotal reclaimed space: 1.2GB\n")
    assert effects.docker_builder_prune() == "1.2GB"
    assert seen[-1] == ["docker", "builder", "prune", "-f", "--filter", "until=72h"]
    _fake_run(monkeypatch, 0, "")
    assert effects.docker_builder_prune() == "0B"
    _fake_run(monkeypatch, 1, "")
    assert effects.docker_builder_prune() is None


def test_effects_docker_root_dir(monkeypatch):
    monkeypatch.setattr(effects, "docker_root_dir", REAL_ROOT_DIR)
    _fake_run(monkeypatch, 0, "/var/lib/docker\n")
    assert effects.docker_root_dir() == "/var/lib/docker"
    _fake_run(monkeypatch, 0, "\n")
    assert effects.docker_root_dir() is None
    _fake_run(monkeypatch, 1, "")
    assert effects.docker_root_dir() is None


def test_docker_ps_carries_image_id(monkeypatch):
    _fake_run(monkeypatch, 0, '{"ID":"abc","ImageID":"sha256:aa"}\n{"ID":"def"}\n')
    monkeypatch.setattr(effects, "docker_ps", REAL_PS)
    assert [x["image_id"] for x in effects.docker_ps()] == ["sha256:aa", ""]


def test_restart_after_done_report_counts_as_running(tmp_path):
    events.append(tmp_path, "proj-a", {"kind": "report", "strand": "alpha", "state": "done", "text": "x"})
    events.append(tmp_path, "proj-a", {"kind": "start", "strand": "alpha", "topic": "t", "text": "go"})
    assert cleanup.strand_states(tmp_path, "proj-a") == {"alpha": "running"}
    events.append(tmp_path, "proj-a", {"kind": "report", "strand": "alpha", "state": "done", "text": "x"})
    assert cleanup.strand_states(tmp_path, "proj-a") == {"alpha": "done"}


def test_follow_up_delivery_reopens_a_done_strand(tmp_path):
    events.append(tmp_path, "proj-a", {"kind": "report", "strand": "alpha", "state": "done", "text": "x"})
    assert cleanup.strand_states(tmp_path, "proj-a") == {"alpha": "done"}
    events.append(tmp_path, "proj-a", {"kind": "delivered", "strand": "alpha", "seq": 1})
    assert cleanup.strand_states(tmp_path, "proj-a") == {"alpha": "running"}
    events.append(tmp_path, "proj-a", {"kind": "report", "strand": "alpha", "state": "done", "text": "y"})
    assert cleanup.strand_states(tmp_path, "proj-a") == {"alpha": "done"}


def test_delivery_to_a_blocked_strand_reopens_only_that_strand(tmp_path):
    events.append(tmp_path, "proj-a", {"kind": "report", "strand": "alpha", "state": "blocked", "text": "x"})
    events.append(tmp_path, "proj-a", {"kind": "report", "strand": "beta", "state": "done", "text": "x"})
    events.append(tmp_path, "proj-a", {"kind": "delivered", "strand": "alpha", "seq": 1})
    assert cleanup.strand_states(tmp_path, "proj-a") == {"alpha": "running", "beta": "done"}
