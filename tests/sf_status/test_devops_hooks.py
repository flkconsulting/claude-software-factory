import os
import subprocess
import sys
from pathlib import Path

import pytest

from sf_status import devops_cli, devops_hooks

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = ROOT / "templates" / "server" / "devops-hooks"
NULL = "0" * 40


def run_git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                          capture_output=True, text=True, check=True).stdout


def make_repo(tmp_path, messages=("init",)):
    repo = tmp_path / "proj-a"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    for i, m in enumerate(messages):
        (repo / f"f{i}.txt").write_text(str(i))
        run_git(repo, "add", ".")
        run_git(repo, "commit", "-qm", m)
    return repo


def git_of(repo):
    return lambda args: run_git(repo, *args)


def head(repo):
    return run_git(repo, "rev-parse", "HEAD").strip()


def test_commit_message_rules():
    assert devops_hooks.check_commit_message("fix: handle empty list") == []
    assert devops_hooks.check_commit_message("fix: x (D-12)")
    assert devops_hooks.check_commit_message("fix: x\n\nsee planning/TICKETS.md")


def test_commit_message_checks_every_line_but_hook_strips_git_comments(tmp_path):
    assert devops_hooks.check_commit_message("fix: ok\n# D-12 heading\n")
    assert devops_hooks.strip_git_comments("fix: ok\n# D-12 in git comment\n") == "fix: ok"
    f = tmp_path / "m"
    f.write_text("fix: ok\n# D-12 in git comment\n")
    assert devops_cli.hook_commit_msg(str(f)) == 0


def test_pre_push_checks_full_message_with_hash_lines(tmp_path):
    repo = make_repo(tmp_path, ("init", "fix: x\n\n# D-12 hours: 5"))
    assert devops_hooks.check_push([("refs/heads/feature/ok", head(repo), "refs/heads/feature/ok")], git_of(repo))


def test_pre_push_blocks_remote_ref_name(tmp_path):
    repo = make_repo(tmp_path, ("init", "fix: second"))
    sha = head(repo)
    git = git_of(repo)
    assert devops_hooks.check_push([("refs/heads/local", sha, "refs/heads/feature/D-12")], git)
    assert devops_hooks.check_push([("refs/heads/local", sha, "refs/heads/feature/ok")], git) == []
    assert devops_hooks.check_push([("refs/heads/local", NULL, "refs/heads/feature/D-12")], git) == []


def test_commit_msg_blocks_d_numbers_and_planning(tmp_path):
    bad = tmp_path / "m1"
    bad.write_text("fix: x (D-12)\n")
    ok = tmp_path / "m2"
    ok.write_text("fix: handle empty list\n")
    assert devops_cli.hook_commit_msg(str(bad)) == 1
    assert devops_cli.hook_commit_msg(str(ok)) == 0
    assert devops_cli.hook_commit_msg(str(tmp_path / "missing")) == 1  # fail closed


def test_pre_push_blocks_bad_branch_and_message(tmp_path):
    repo = make_repo(tmp_path, ("init", "fix: second"))
    sha = head(repo)
    git = git_of(repo)
    assert devops_hooks.check_push([("refs/heads/feature/ticket-5", sha)], git) == []
    assert devops_hooks.check_push([("refs/heads/feature/D-12", sha)], git)
    bad = make_repo(tmp_path / "x", ("init", "chore: see planning/ notes"))
    assert devops_hooks.check_push([("refs/heads/feature/ok", head(bad))], git_of(bad))


def test_pre_push_skips_deletion_and_known_commits(tmp_path):
    repo = make_repo(tmp_path, ("init", "fix: D-12 old"))
    git = git_of(repo)
    assert devops_hooks.check_push([("refs/heads/gone", NULL)], git) == []
    # commit already on a remote-tracking ref is not checked again
    run_git(repo, "update-ref", "refs/remotes/origin/main", head(repo))
    assert devops_hooks.check_push([("refs/heads/feature/ok", head(repo))], git) == []


def test_install_keeps_foreign_hook(tmp_path):
    repo = make_repo(tmp_path)
    hooks = repo / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    foreign = hooks / "pre-push"
    foreign.write_text("#!/bin/sh\necho foreign\n")
    first = devops_hooks.install(repo)
    assert foreign.read_text() == "#!/bin/sh\necho foreign\n"
    assert hooks / "commit-msg" in first and foreign not in first
    assert (hooks / "commit-msg").read_text() == (TEMPLATES / "commit-msg").read_text()
    assert os.access(hooks / "commit-msg", os.X_OK)
    assert devops_hooks.install(repo) == first  # idempotent
    assert devops_hooks.skipped(repo) == [foreign]


def test_cli_hook_install_reports_foreign(tmp_path, capsys):
    repo = make_repo(tmp_path)
    (repo / ".git" / "hooks").mkdir(exist_ok=True)
    (repo / ".git" / "hooks" / "pre-push").write_text("#!/bin/sh\n")
    assert devops_cli.hook_install(str(repo)) == 0
    assert "pre-push" in capsys.readouterr().err
    assert devops_cli.hook_install(str(tmp_path / "nope")) == 2


def test_templates_only_call_sf_status():
    for name in ("commit-msg", "pre-push"):
        text = (TEMPLATES / name).read_text()
        assert "devops hook" in text
        assert "D-" not in text and "planning" not in text


@pytest.mark.parametrize("name,args,stdin", [("commit-msg", ["MSG"], ""), ("pre-push", ["origin", "u"], "")])
def test_hook_fail_closed(tmp_path, name, args, stdin):
    env = dict(os.environ, SF_STATUS=str(tmp_path / "no-such-sf-status"))
    r = subprocess.run([str(TEMPLATES / name), *args], input=stdin, capture_output=True, text=True, env=env, cwd=tmp_path)
    assert r.returncode == 1 and "sf-status" in r.stderr


def test_hook_passes_through_exit_code(tmp_path):
    fake = tmp_path / "sf"
    fake.write_text("#!/bin/sh\nexit 1\n")
    fake.chmod(0o755)
    env = dict(os.environ, SF_STATUS=str(fake))
    r = subprocess.run([str(TEMPLATES / "pre-push"), "o", "u"], input="", capture_output=True, text=True, env=env)
    assert r.returncode == 1
    fake.write_text("#!/bin/sh\nexit 0\n")
    r = subprocess.run([str(TEMPLATES / "pre-push"), "o", "u"], input="", capture_output=True, text=True, env=env)
    assert r.returncode == 0
