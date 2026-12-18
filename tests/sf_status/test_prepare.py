import dataclasses
import subprocess
from pathlib import Path

import pytest

from sf_status import cli, effects, prepare
from sf_status.config import Workbench
from sf_status.projects import Project


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    for k, v in (("NAME", "t"), ("EMAIL", "t@example.invalid")):
        monkeypatch.setenv(f"GIT_AUTHOR_{k}", v)
        monkeypatch.setenv(f"GIT_COMMITTER_{k}", v)
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    clone = tmp_path / "proj-a"
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True, capture_output=True)
    git("checkout", "-q", "-b", "main", cwd=clone)
    (clone / "f.txt").write_text("x")
    git("add", "f.txt", cwd=clone)
    git("commit", "-q", "-m", "first", cwd=clone)
    git("push", "-q", "origin", "main", cwd=clone)
    git("branch", "-q", "dev", cwd=clone)
    git("push", "-q", "origin", "dev", cwd=clone)
    return clone


@pytest.fixture
def project(repo):
    return Project(name="proj-a", title="Proj A", folder=str(repo), main_branch="main", supervisor=False,
                   approval_quote=None, wave_plan="planning/wave-plan.md", never_touch=[])


def test_new_branch_from_origin_base(cfg, project, repo):
    code, path = prepare.prepare(cfg, project, None, "alpha", "feature/alpha", "dev")
    assert code == 0 and path == f"{repo}-alpha"
    assert git("branch", "--show-current", cwd=path) == "feature/alpha"
    assert git("rev-parse", "HEAD", cwd=path) == git("rev-parse", "origin/dev", cwd=repo)


def test_existing_branch_no_dash_b(cfg, project, repo):
    git("branch", "feature/alpha", "main", cwd=repo)
    code, path = prepare.prepare(cfg, project, None, "alpha", "feature/alpha", "dev")
    assert code == 0 and git("branch", "--show-current", cwd=path) == "feature/alpha"


def test_missing_base_fails_exit_3_message(cfg, project, repo, capsys):
    code, path = prepare.prepare(cfg, project, None, "alpha", "feature/alpha", "nope")
    assert code == 3 and path == ""
    assert "origin/nope does not exist" in capsys.readouterr().err
    assert not Path(f"{repo}-alpha").exists()


def test_existing_worktree_is_noop(cfg, project, repo):
    assert prepare.prepare(cfg, project, None, "alpha", "feature/alpha", "")[0] == 0
    (Path(f"{repo}-alpha") / "marker").write_text("keep")
    code, path = prepare.prepare(cfg, project, "local", "alpha", "feature/alpha", "")
    assert code == 0 and (Path(path) / "marker").read_text() == "keep"


def test_empty_base_uses_main_branch(cfg, project, repo):
    code, path = prepare.prepare(cfg, project, None, "alpha", "feature/alpha", "")
    assert code == 0
    assert git("rev-parse", "HEAD", cwd=path) == git("rev-parse", "origin/main", cwd=repo)


def test_remote_runs_script_via_ssh(cfg, project, fake_ssh):
    wb = Workbench("server-b", "user@server-b", "proj-a", Path("/home/user/proj-a"))
    cfg = dataclasses.replace(cfg, name="server-a", workbenches=(wb,))
    fake_ssh.routes["user@server-b"] = lambda command, stdin: (0, "", "")
    code, path = prepare.prepare(cfg, project, "server-b", "alpha", "feature/alpha", "")
    assert (code, path) == (0, "/home/user/proj-a-alpha")
    assert len(fake_ssh.calls) == 1
    kind, target, command, _ = fake_ssh.calls[0]
    assert (kind, target) == ("ssh", "user@server-b")
    assert "git -C \"$F\" worktree add" in command and "/home/user/proj-a-alpha" in command


def test_remote_failure_returns_exit_and_message(cfg, project, fake_ssh, capsys):
    wb = Workbench("server-b", "user@server-b", "proj-a", Path("/home/user/proj-a"))
    cfg = dataclasses.replace(cfg, name="server-a", workbenches=(wb,))
    fake_ssh.routes["user@server-b"] = lambda command, stdin: (3, "", "origin/x does not exist\n")
    assert prepare.prepare(cfg, project, "server-b", "alpha", "feature/alpha", "x") == (3, "")
    assert "origin/x does not exist" in capsys.readouterr().err


def test_unknown_host_refused(cfg, project, fake_ssh):
    assert prepare.prepare(cfg, project, "server-c", "alpha", "feature/alpha", "")[0] == 1
    assert fake_ssh.calls == []


def test_azure_devops_worktree_only_on_the_main_server(cfg, project, repo, fake_ssh, capsys):
    wb = Workbench("server-b", "user@server-b", "proj-a", Path("/srv/proj-a"))
    cfg = dataclasses.replace(cfg, workbenches=(wb,))
    project = dataclasses.replace(project, ticket_source="azure-devops")
    origin = git("remote", "get-url", "origin", cwd=repo)
    git("remote", "set-url", "origin", "https://dev.azure.com/org/p/_git/r", cwd=repo)
    assert prepare.prepare(cfg, project, "server-b", "alpha", "feature/alpha", "dev") == (1, "")
    assert "azure-devops" in capsys.readouterr().err and not fake_ssh.calls
    git("remote", "set-url", "origin", origin, cwd=repo)
    assert prepare.prepare(cfg, project, None, "alpha", "feature/alpha", "dev")[0] == 0


def test_values_are_quoted():
    import shlex
    branch = "feat x; touch /tmp/pwned"
    script = prepare.worktree_script("/home/user/proj a", "/home/user/proj a-alpha", branch, "ma in")
    assert shlex.quote(branch) in script and shlex.quote("/home/user/proj a") in script
    assert shlex.quote("ma in") in script
    assert branch not in script.replace(shlex.quote(branch), "")


def test_cli_prepare_prints_worktree_path(cfg, project, repo, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_config", lambda: cfg)
    monkeypatch.setattr(cli, "_project", lambda name, state_dir: project)
    assert cli.main(["prepare", "--project", "proj-a", "--short", "alpha", "--branch", "feature/alpha"]) == 0
    assert capsys.readouterr().out.strip() == f"{repo}-alpha"


def test_new_branch_does_not_track_the_base(cfg, project, repo):
    code, path = prepare.prepare(cfg, project, None, "alpha", "feature/alpha", "main")
    assert code == 0
    got = subprocess.run(["git", "rev-parse", "--abbrev-ref", "@{u}"], cwd=path, capture_output=True, text=True)
    assert got.returncode != 0
