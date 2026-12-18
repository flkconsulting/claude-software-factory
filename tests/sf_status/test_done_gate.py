import json
import subprocess
from pathlib import Path

import pytest

from sf_status import done_gate


def git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
                        "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "HOME": str(cwd)})


@pytest.fixture
def repo(tmp_path):
    bare = tmp_path / "remote.git"
    work = tmp_path / "work"
    bare.mkdir()
    work.mkdir()
    git(bare, "init", "--bare", "-b", "main")
    git(work, "init", "-b", "main")
    git(work, "commit", "--allow-empty", "-m", "one")
    git(work, "remote", "add", "origin", str(bare))
    git(work, "push", "-u", "origin", "main")
    return work


def write_report(state, text, project="proj-a", strand="strang-a"):
    p = state / "reports" / project / f"{strand}.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def check(state, repo):
    return done_gate.problems(state, "proj-a", "strang-a", repo)


def test_gate_no_report_file_blocks(tmp_path, repo):
    state = tmp_path / "state"
    assert check(state, repo) == ["report file missing: reports/proj-a/strang-a.md"]


@pytest.mark.parametrize("first", ["T DONE.", "DONE", "T BLOCKED"])
def test_gate_wrong_first_line_blocks(tmp_path, repo, first):
    state = tmp_path / "state"
    write_report(state, first + "\nbody\n")
    assert check(state, repo) == ['first line of the report does not end with " DONE"']


def test_gate_any_topic_ok(tmp_path, repo):
    state = tmp_path / "state"
    write_report(state, "STRANG-X DONE\nbody\n")
    assert check(state, repo) == []


def test_gate_no_upstream_blocks(tmp_path, repo):
    state = tmp_path / "state"
    write_report(state, "T DONE\n")
    git(repo, "checkout", "-b", "feature/x")
    assert check(state, repo) == ["branch has no upstream"]


def test_gate_unpushed_commit_blocks(tmp_path, repo):
    state = tmp_path / "state"
    write_report(state, "T DONE\n")
    git(repo, "commit", "--allow-empty", "-m", "two")
    assert check(state, repo) == ["branch not pushed: HEAD differs from @{u}"]


def test_gate_pushed_ok(tmp_path, repo):
    state = tmp_path / "state"
    write_report(state, "T DONE\n")
    git(repo, "commit", "--allow-empty", "-m", "two")
    git(repo, "push")
    assert check(state, repo) == []


def test_gate_git_timeout_fails_open(tmp_path, repo, monkeypatch):
    state = tmp_path / "state"
    write_report(state, "T DONE\n")

    def boom(*a, **k):
        raise subprocess.TimeoutExpired("git", 3)
    monkeypatch.setattr(done_gate.subprocess, "run", boom)
    with pytest.raises(done_gate.GateError):
        check(state, repo)


def test_gate_detached_head(tmp_path, repo):
    state = tmp_path / "state"
    write_report(state, "T DONE\n")
    git(repo, "checkout", "--detach")
    assert check(state, repo) == ["branch has no upstream"]


def test_last_own_report(tmp_path):
    from sf_status import events
    events.append(tmp_path, "proj-a", {"kind": "report", "strand": "strang-a", "state": "running", "text": "a"})
    events.append(tmp_path, "proj-a", {"kind": "report", "strand": "strang-b", "state": "done", "text": "b"})
    assert done_gate.last_own_report(tmp_path, "proj-a", "strang-a")["state"] == "running"
    assert done_gate.last_own_report(tmp_path, "proj-a", "strang-c") is None


def test_last_own_report_reads_only_the_tail(tmp_path, monkeypatch):
    from sf_status import events
    events.append(tmp_path, "proj-a", {"kind": "report", "strand": "strang-a", "state": "running", "text": "old"})
    path = events.events_file(tmp_path, "proj-a")
    with open(path, "a", encoding="utf-8") as f:  # a long history after the old report
        for i in range(2000):
            f.write(json.dumps({"kind": "notice", "strand": "strang-b", "text": "x" * 100 + str(i)}) + "\n")
    events.append(tmp_path, "proj-a", {"kind": "report", "strand": "strang-a", "state": "done", "text": "new"})
    assert path.stat().st_size > done_gate.TAIL_BYTES
    reads = []
    real = events.read
    monkeypatch.setattr(events, "read", lambda *a, **k: reads.append(a) or real(*a, **k))
    assert done_gate.last_own_report(tmp_path, "proj-a", "strang-a")["state"] == "done"
    assert reads == []  # the whole file is not parsed


def test_gate_total_budget_shared_by_git_calls(tmp_path, repo, monkeypatch):
    state = tmp_path / "state"
    write_report(state, "T DONE\n")
    clock = [100.0]
    monkeypatch.setattr(done_gate.time, "monotonic", lambda: clock[0])
    timeouts = []

    def fake_run(cmd, **kw):
        timeouts.append(kw["timeout"])
        clock[0] += 2.0  # first call eats most of the budget
        return subprocess.CompletedProcess(cmd, 0, stdout="abc\n", stderr="")
    monkeypatch.setattr(done_gate.subprocess, "run", fake_run)
    assert done_gate.problems(state, "proj-a", "strang-a", repo, timeout_s=2.5) == []
    assert timeouts == [2.5, 0.5]
    clock[0] = 100.0
    timeouts.clear()
    clock[0] = 100.0

    def slow_run(cmd, **kw):
        timeouts.append(kw["timeout"])
        clock[0] += 3.0
        return subprocess.CompletedProcess(cmd, 0, stdout="abc\n", stderr="")
    monkeypatch.setattr(done_gate.subprocess, "run", slow_run)
    with pytest.raises(done_gate.GateError):
        done_gate.problems(state, "proj-a", "strang-a", repo, timeout_s=2.5)
    assert len(timeouts) == 1  # second call never started


def test_gate_accepts_a_push_without_upstream(tmp_path, repo):
    state = tmp_path / "state"
    write_report(state, "T DONE\n")
    git(repo, "checkout", "-b", "feature/x", "--track", "origin/main")
    git(repo, "commit", "--allow-empty", "-m", "two")
    assert check(state, repo) == ["branch not pushed: HEAD differs from @{u}"]
    git(repo, "push", "origin", "feature/x")
    assert check(state, repo) == []
