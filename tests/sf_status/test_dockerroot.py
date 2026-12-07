from datetime import datetime, timezone

from sf_status import dockerroot, effects, events
from sf_status.config import ServerConfig
from sf_status.projects import Project

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
TITLE = "Docker data on the system disk on server-a"


def make(tmp_path, role="main"):
    return ServerConfig(enabled=True, state_dir=tmp_path, usage_report=False, role=role, name="server-a")


def projects():
    return [Project(name="proj-b", title="B", folder="/home/user/b"),
            Project(name="proj-a", title="A", folder="/home/user/a")]


def notices(tmp_path, project="proj-a"):
    evs, _ = events.read(tmp_path, project)
    return [e for e in evs if e.get("title") == TITLE]


def fake(monkeypatch, answers, root="/var/lib/docker"):
    calls = []
    it = iter(answers)
    monkeypatch.setattr(effects, "docker_root_dir", lambda: calls.append(1) or root)
    monkeypatch.setattr(dockerroot, "same_disk", lambda path, root="/": next(it))
    return calls


def test_local_role_never_checks(tmp_path, monkeypatch):
    calls = fake(monkeypatch, [True])
    dockerroot.check(make(tmp_path, "local"), projects(), tmp_path, NOW)
    assert notices(tmp_path) == [] and calls == []


def test_main_on_system_disk_warns_once(tmp_path, monkeypatch):
    fake(monkeypatch, [True, True])
    for _ in range(2):
        dockerroot.check(make(tmp_path), projects(), tmp_path, NOW)
    assert len(notices(tmp_path)) == 1
    assert notices(tmp_path, "proj-b") == []


def test_warns_again_after_fix_and_relapse(tmp_path, monkeypatch):
    fake(monkeypatch, [True, False, True])
    for _ in range(3):
        dockerroot.check(make(tmp_path), projects(), tmp_path, NOW)
    assert len(notices(tmp_path)) == 2


def test_docker_info_failing_no_notice(tmp_path, monkeypatch):
    fake(monkeypatch, [True], root=None)
    dockerroot.check(make(tmp_path), projects(), tmp_path, NOW)
    assert notices(tmp_path) == []
    assert not (tmp_path / "markers" / "docker-root.json").exists()


def test_same_disk_real_paths(tmp_path):
    assert dockerroot.same_disk(str(tmp_path), str(tmp_path)) is True
    assert dockerroot.same_disk(str(tmp_path / "missing"), str(tmp_path)) is None


def test_check_never_raises(tmp_path, monkeypatch):
    def boom():
        raise RuntimeError("x")
    monkeypatch.setattr(effects, "docker_root_dir", boom)
    dockerroot.check(make(tmp_path), projects(), tmp_path, NOW)
    assert len((tmp_path / "run.log").read_text().splitlines()) == 1
