import json
import subprocess

from sf_status import effects


def _git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def test_git_remote_head_parses_ls_remote(tmp_path):
    bare = tmp_path / "origin.git"
    work = tmp_path / "work"
    _git("init", "--bare", str(bare), cwd=tmp_path)
    _git("clone", str(bare), str(work), cwd=tmp_path)
    (work / "f.txt").write_text("x\n")
    _git("add", "f.txt", cwd=work)
    _git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-m", "init", cwd=work)
    _git("push", "origin", "HEAD:refs/heads/feature/x", cwd=work)
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=work, check=True,
                         capture_output=True, text=True).stdout.strip()
    assert effects.git_remote_head(work, "feature/x") == sha
    assert effects.git_remote_head(work, "nope") is None


def test_git_remote_head_disables_prompts(tmp_path, monkeypatch):
    seen = {}

    def fake_run(args, timeout=10, env=None):
        seen["env"] = env
        return None

    monkeypatch.setattr(effects, "_run", fake_run)
    assert effects.git_remote_head(tmp_path, "x") is None
    assert seen["env"]["GIT_TERMINAL_PROMPT"] == "0"


def _commit(work, name, text="x\n"):
    (work / name).write_text(text)
    _git("add", name, cwd=work)
    _git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-m", name, cwd=work)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=work, check=True,
                          capture_output=True, text=True).stdout.strip()


def test_git_cherry_with_real_repo(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    _git("init", "-b", "main", cwd=work)
    _commit(work, "base.txt")
    _git("checkout", "-b", "release/1.0.0", cwd=work)
    sha = _commit(work, "fix.txt", "fix\n")
    _git("checkout", "main", cwd=work)
    assert effects.git_cherry(work, "main", "release/1.0.0") == [sha]
    _git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "cherry-pick", sha, cwd=work)
    assert effects.git_cherry(work, "main", "release/1.0.0") == []
    assert effects.git_cherry(work, "main", "release/9.9.9") is None


def test_git_cherry_timeout_or_missing_git_is_none(tmp_path, monkeypatch):
    monkeypatch.setattr(effects, "_run", lambda *a, **k: None)
    assert effects.git_cherry(tmp_path, "main", "release/1.0.0") is None


def test_git_path_clean_and_commit_path(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    _git("init", "-b", "main", cwd=work)
    _commit(work, "a.txt")
    _commit(work, "b.txt")
    assert effects.git_path_clean(work, "a.txt") is True
    (work / "a.txt").write_text("changed\n")
    (work / "b.txt").write_text("changed too\n")
    assert effects.git_path_clean(work, "a.txt") is False

    def count():
        return int(subprocess.run(["git", "-C", str(work), "rev-list", "--count", "HEAD"],
                                  capture_output=True, text=True).stdout)

    before = count()
    assert effects.git_commit_path(work, "a.txt", "chore: a") is True
    assert count() == before + 1
    names = subprocess.run(["git", "-C", str(work), "show", "--name-only", "--format=", "HEAD"],
                           capture_output=True, text=True).stdout.split()
    assert names == ["a.txt"]
    assert effects.git_path_clean(work, "a.txt") is True and effects.git_path_clean(work, "b.txt") is False
    author = subprocess.run(["git", "-C", str(work), "log", "-1", "--format=%an <%ae>"],
                            capture_output=True, text=True).stdout.strip()
    assert author == "sf-status <sf-status@localhost>"
    assert effects.git_commit_path(work, "nope.txt", "x") is False


def test_git_path_clean_not_a_repo_is_none(tmp_path):
    assert effects.git_path_clean(tmp_path / "missing", "a.txt") is None


def test_failed_commit_leaves_index_clean(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    _git("init", "-b", "main", cwd=work)
    _commit(work, "a.txt")
    hook = work / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    original = (work / "a.txt").read_bytes()
    (work / "a.txt").write_text("x\nadded row\n")
    assert effects.git_commit_path(work, "a.txt", "chore: a") is False
    staged = subprocess.run(["git", "-C", str(work), "diff", "--cached", "--name-only"],
                            capture_output=True, text=True).stdout
    assert staged == ""
    (work / "a.txt").write_bytes(original)
    assert effects.git_path_clean(work, "a.txt") is True


def test_ssh_argv_and_timeout(monkeypatch):
    seen = []

    def fake_run(argv, **kw):
        seen.append((argv, kw))
        return subprocess.CompletedProcess(argv, 3, "out", "err")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert effects.ssh("user@server-b", "echo hi", timeout=7, stdin="data") == (3, "out", "err")
    argv, kw = seen[0]
    assert argv[0] == "ssh" and "BatchMode=yes" in argv
    assert argv[-3:] == ["--", "user@server-b", "echo hi"]
    assert kw["timeout"] == 7 and kw["input"] == "data"

    def timeout_run(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 7)

    monkeypatch.setattr(subprocess, "run", timeout_run)
    assert effects.ssh("user@server-b", "x") is None

    def oserror_run(argv, **kw):
        raise OSError("no ssh")

    monkeypatch.setattr(subprocess, "run", oserror_run)
    assert effects.ssh("user@server-b", "x") is None


def test_scp_argv(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: seen.append(argv) or subprocess.CompletedProcess(argv, 0, "", ""))
    assert effects.scp("user@server-b", tmp_path / "f.png", "/home/user/f.png") is True
    assert seen[0][0] == "scp" and "BatchMode=yes" in seen[0]
    assert seen[0][-3:] == ["--", str(tmp_path / "f.png"), "user@server-b:/home/user/f.png"]
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "", "no"))
    assert effects.scp("user@server-b", tmp_path / "f.png", "/home/user/f.png") is False


def test_parse_panes():
    out = "proj-a-x|/home/user/a\nproj-a-x|/home/user/b\nbad line\n|/p\nproj-a-y|/home/user/c\n"
    assert effects.parse_panes(out) == [("proj-a-x", "/home/user/a"), ("proj-a-y", "/home/user/c")]
    assert effects.parse_panes("") == []


def test_remote_tmux_sessions(monkeypatch):
    calls = []

    def fake(target, command, timeout=30, stdin=None):
        calls.append((target, command))
        return (0, "proj-a-x|/home/user/a\n", "")

    monkeypatch.setattr(effects, "ssh", fake)
    assert effects.remote_tmux_sessions("user@server-b") == [("proj-a-x", "/home/user/a")]
    assert calls[0][0] == "user@server-b" and "tmux list-panes" in calls[0][1]
    monkeypatch.setattr(effects, "ssh", lambda *a, **k: None)
    assert effects.remote_tmux_sessions("user@server-b") is None
    monkeypatch.setattr(effects, "ssh", lambda *a, **k: (255, "", "refused"))
    assert effects.remote_tmux_sessions("user@server-b") is None


def test_guard_blocks_real_ssh():
    import pytest
    with pytest.raises(AssertionError):
        subprocess.run(["ssh", "-V"])


def test_last_transcript_message_returns_only_time(tmp_path, monkeypatch):
    f = tmp_path / "t.jsonl"
    lines = [
        {"type": "user", "timestamp": "2026-01-02T03:00:00.000Z", "message": {"content": "SECRET one"}},
        {"type": "assistant", "timestamp": "2026-01-02T03:04:05.123Z", "message": {"content": "SECRET two"}},
        {"type": "summary", "timestamp": "2026-01-02T09:00:00.000Z"},
    ]
    f.write_text("\n".join(json.dumps(x) for x in lines) + "\nnot json\n", encoding="utf-8")
    monkeypatch.setattr(effects, "_transcripts", lambda session: [f])
    assert effects.last_transcript_message("proj-a-x") == "2026-01-02T03:04:05Z"
    monkeypatch.setattr(effects, "_transcripts", lambda session: [])
    assert effects.last_transcript_message("proj-a-x") is None


def test_running_helpers_counts_recent_subagent_transcripts(tmp_path, monkeypatch):
    import os
    from datetime import datetime, timezone
    main = tmp_path / "abc.jsonl"
    main.write_text("{}\n", encoding="utf-8")
    folder = tmp_path / "abc" / "subagents"
    folder.mkdir(parents=True)
    now = datetime(2030, 1, 1, 12, 0, tzinfo=timezone.utc)
    for name, age in (("agent-a.jsonl", 10), ("agent-b.jsonl", 299), ("agent-c.jsonl", 301), ("agent-a.meta.json", 1)):
        f = folder / name
        f.write_text("{}", encoding="utf-8")
        os.utime(f, (now.timestamp() - age, now.timestamp() - age))
    monkeypatch.setattr(effects, "now", lambda: now)
    monkeypatch.setattr(effects, "_transcripts", lambda session: [main])
    assert effects.running_helpers("proj-a-x") == 2
    monkeypatch.setattr(effects, "_transcripts", lambda session: [tmp_path / "none.jsonl"])
    assert effects.running_helpers("proj-a-x") == 0
    monkeypatch.setattr(effects, "_transcripts", lambda session: (_ for _ in ()).throw(OSError("x")))
    assert effects.running_helpers("proj-a-x") is None


def test_ssh_and_scp_survive_undecodable_output(monkeypatch, tmp_path):
    def bad_run(argv, **kw):
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

    monkeypatch.setattr(subprocess, "run", bad_run)
    assert effects.ssh("user@server-b", "x") is None
    assert effects.scp("user@server-b", tmp_path / "f", "/home/user/f") is False


def test_ssh_without_stdin_uses_devnull(monkeypatch):
    seen = []
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: seen.append(kw) or subprocess.CompletedProcess(argv, 0, "", ""))
    effects.ssh("user@server-b", "x")
    assert seen[0]["stdin"] == subprocess.DEVNULL and "input" not in seen[0]
    assert seen[0]["errors"] == "replace"


def test_read_meminfo_remote_via_ssh(fake_ssh):
    from pathlib import Path
    from sf_status.config import Workbench
    wb = Workbench("server-b", "user@server-b", "proj-a", Path("/home/user/proj-a"))
    fake_ssh.routes["user@server-b"] = lambda cmd, stdin: (0, "MemTotal: 1 kB\n", "")
    assert effects.read_meminfo(wb) == "MemTotal: 1 kB\n"
    assert fake_ssh.calls == [("ssh", "user@server-b", "cat /proc/meminfo", None)]
    fake_ssh.routes["user@server-b"] = lambda cmd, stdin: (1, "x", "")
    assert effects.read_meminfo(wb) is None
    del fake_ssh.routes["user@server-b"]  # timeout
    assert effects.read_meminfo(wb) is None
