from pathlib import Path

from sf_status import events, slots
from sf_status.config import ServerConfig, Workbench
from sf_status.projects import Project


def _cfg(tmp_path, max_strands=6):
    wb = Workbench("server-b", "user@server-b", "proj-a", Path("/home/user/proj-a"), "sf-status", 2)
    return ServerConfig(name="server-a", max_strands=max_strands, state_dir=tmp_path, workbenches=(wb,))


def test_capacity_main_workbench_unknown(tmp_path):
    cfg = _cfg(tmp_path)
    assert slots.capacity(cfg, "server-a") == 6
    assert slots.capacity(cfg, "server-b") == 2
    assert slots.capacity(cfg, "nope") == 0


def test_used_main_counts_all_projects(tmp_path):
    items = [Project("proj-a", "A", str(tmp_path / "a")), Project("proj-b", "B", str(tmp_path / "b"))]
    listing = [("proj-a-s1", str(tmp_path / "a-s1")), ("proj-b-s2", str(tmp_path / "b-s2")),
               ("proj-a-supervisor", str(tmp_path / "a")), ("other-x", str(tmp_path / "x"))]
    assert slots.used(_cfg(tmp_path), items, "server-a", listing) == 2


def test_used_main_skips_finished_of_other_project(tmp_path):
    items = [Project("proj-a", "A", str(tmp_path / "a")), Project("proj-b", "B", str(tmp_path / "b"))]
    listing = [("proj-a-s1", str(tmp_path / "a-s1")), ("proj-b-s2", str(tmp_path / "b-s2")),
               ("proj-a-supervisor", str(tmp_path / "a")), ("other-x", str(tmp_path / "x"))]
    events.append(tmp_path, "proj-b", {"kind": "report", "strand": "s2", "state": "done", "text": "x"})
    assert slots.used(_cfg(tmp_path), items, "server-a", listing) == 1


def test_used_workbench_counts_own_project_only(tmp_path):
    items = [Project("proj-a", "A", str(tmp_path / "a")), Project("proj-b", "B", str(tmp_path / "b"))]
    listing = [("proj-a-r1", "/home/user/proj-a-r1"), ("proj-b-r2", "/home/user/proj-b-r2")]
    assert slots.used(_cfg(tmp_path), items, "server-b", listing) == 1
    assert slots.used(_cfg(tmp_path), [items[1]], "server-b", listing) == 0


def test_free(tmp_path):
    cfg = _cfg(tmp_path)
    items = [Project("proj-a", "A", str(tmp_path))]
    two = [("proj-a-s1", str(tmp_path / "x")), ("proj-a-s2", str(tmp_path / "y"))]
    three = two + [("proj-a-s3", str(tmp_path / "z"))]
    cfg = ServerConfig(name="server-a", max_strands=2, state_dir=tmp_path)
    assert slots.free(cfg, items, "server-a", two) is False
    assert slots.free(cfg, items, "server-a", two[:1]) is True
    assert slots.free(cfg, items, "server-a", None) is False
    assert slots.free(cfg, items, "server-a", two, extra=1) is True
    assert slots.free(cfg, items, "server-a", three, extra=1) is False


def test_used_main_counts_symlinked_registration(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    items = [Project("proj-a", "A", str(link))]
    listing = [("proj-a-s1", str(real) + "-s1")]  # tmux reports resolved paths
    assert slots.used(_cfg(tmp_path), items, "server-a", listing) == 1


def test_follow_up_and_restart_take_the_slot_again():
    from sf_status.collect import strand_states
    done = {"kind": "report", "strand": "a", "state": "done"}
    assert strand_states([done]) == {"a": "done"}
    assert strand_states([done, {"kind": "delivered", "strand": "a", "seq": 1}]) == {"a": "running"}
    assert strand_states([done, {"kind": "start", "strand": "a"}]) == {"a": "running"}
    assert strand_states([done, {"kind": "delivered", "strand": "a", "seq": 1}, done]) == {"a": "done"}
