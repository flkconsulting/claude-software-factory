"""The secret-scan hook for any project (templates/git-hooks/pre-push), with a fake and, if installed, the real gitleaks."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HOOK = ROOT / "templates" / "git-hooks" / "pre-push"
NULL = "0" * 40
SECRET = "aws_key = \"AKIA" + "Z7QX4MPLR2TWVN3B\"\n"


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                          capture_output=True, text=True, check=True).stdout.strip()


def make_repo(tmp_path, text="x\n"):
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    (repo / "f.txt").write_text(text)
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "init")
    return repo, git(repo, "rev-parse", "HEAD")


def fake(tmp_path, body):
    d = tmp_path / "bin"
    d.mkdir()
    (d / "gitleaks").write_text("#!/usr/bin/env bash\n" + body)
    (d / "gitleaks").chmod(0o755)
    return dict(os.environ, PATH=f"{d}{os.pathsep}{os.environ['PATH']}")


def push(repo, sha, remote=NULL, env=None):
    return subprocess.run([str(HOOK)], input=f"refs/heads/x {sha} refs/heads/x {remote}\n", capture_output=True,
                          text=True, cwd=repo, env=env)


def test_executable_and_generic():
    assert os.access(HOOK, os.X_OK)
    text = HOOK.read_text()
    assert "blocklist" not in text and "devops hook" not in text


def test_clean_finding_and_incomplete_scan(tmp_path):
    repo, sha = make_repo(tmp_path)
    for i, (body, code, said) in enumerate((("exit 0\n", 0, ""), ("exit 1\n", 1, "possible secrets"),
                                            ("echo '1:00PM ERR [git] fatal: bad' >&2\nexit 0\n", 1, "scan incomplete"))):
        (tmp_path / str(i)).mkdir()
        r = push(repo, sha, env=fake(tmp_path / str(i), body))
        assert r.returncode == code and said in r.stderr, r.stderr


def test_missing_gitleaks_aborts(tmp_path):
    repo, sha = make_repo(tmp_path)
    d = tmp_path / "bin"
    d.mkdir()
    for tool in ("bash", "git", "mktemp", "rm", "cat", "grep"):
        (d / tool).symlink_to(shutil.which(tool))
    r = push(repo, sha, env={"PATH": str(d), "HOME": str(tmp_path)})
    assert r.returncode == 1 and "gitleaks is missing" in r.stderr


def test_range_new_branch_unknown_remote_commit_and_deletion(tmp_path):
    repo, sha = make_repo(tmp_path)
    env = fake(tmp_path, f'echo "$*" >> {tmp_path}/args\nexit 0\n')
    (repo / "g.txt").write_text("y\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "two")
    tip = git(repo, "rev-parse", "HEAD")
    for remote in (NULL, sha, "a" * 40):  # new branch, known base, remote commit this clone does not have
        assert push(repo, tip, remote, env).returncode == 0
    assert push(repo, NULL, sha, env).returncode == 0
    args = (tmp_path / "args").read_text().splitlines()
    assert len(args) == 3
    assert f"{tip} --not --remotes" in args[0] and f"{sha}..{tip}" in args[1] and f"{tip} --not --remotes" in args[2]


@pytest.mark.skipif(shutil.which("gitleaks") is None, reason="gitleaks not installed")
def test_real_gitleaks_stops_a_secret(tmp_path):
    repo, sha = make_repo(tmp_path, SECRET)
    r = push(repo, sha)
    assert r.returncode == 1 and "possible secrets" in r.stderr
    assert "Z7QX4MPLR2TWVN3B" not in r.stdout + r.stderr


OWN = ROOT / "scripts" / "git-hooks" / "pre-push"


def test_the_hook_of_this_repository_scans_the_same_way():
    for line in ("show=", "--log-opts="):
        pick = [ln.strip() for ln in HOOK.read_text().splitlines() if line in ln]
        assert pick and pick == [ln.strip() for ln in OWN.read_text().splitlines() if line in ln]


@pytest.mark.skipif(shutil.which("gitleaks") is None, reason="gitleaks not installed")
@pytest.mark.parametrize("key,value", [("color.ui", "always"), ("color.diff", "always"), ("diff.noprefix", "true"),
                                       ("diff.mnemonicPrefix", "true")])
def test_real_gitleaks_with_git_settings_of_the_user(tmp_path, key, value):
    repo, sha = make_repo(tmp_path, SECRET)
    git(repo, "config", key, value)
    assert push(repo, sha).returncode == 1


@pytest.mark.skipif(shutil.which("gitleaks") is None, reason="gitleaks not installed")
def test_real_gitleaks_merge_commit(tmp_path):
    """A secret added while resolving a conflict is found; an old one that only comes in with main is not repeated."""
    repo, _ = make_repo(tmp_path)
    git(repo, "checkout", "-qb", "feature/x")
    (repo / "f.txt").write_text("b\n")
    git(repo, "commit", "-qam", "b")
    git(repo, "checkout", "-q", "main")
    (repo / "f.txt").write_text("c\n")
    (repo / "old.txt").write_text(SECRET)
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "c")
    git(repo, "update-ref", "refs/remotes/origin/main", "main")
    git(repo, "checkout", "-q", "feature/x")
    for text, code in (("clean\n", 0), (SECRET.replace("Z7QX", "Q4WX"), 1)):
        subprocess.run(["git", "-C", str(repo), "merge", "-q", "main"], capture_output=True)
        (repo / "f.txt").write_text(text)
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "merge")
        r = push(repo, git(repo, "rev-parse", "HEAD"))
        assert r.returncode == code, r.stderr
        git(repo, "reset", "-q", "--hard", "HEAD^1")


def test_setup_and_docs_point_to_the_template():
    setup = (ROOT / "commands" / "setup-workflow.md").read_text(encoding="utf-8")
    assert "templates/git-hooks/pre-push" in setup.split("7. **", 1)[1].split("8. **", 1)[0]  # both variants
    assert "do not write the hook yourself" not in setup
    doc = (ROOT / "docs" / "05-server-setup.md").read_text(encoding="utf-8")
    assert "templates/git-hooks/pre-push" in doc
    errors = (ROOT / "scripts" / "sf_status" / "projects.py").read_text(encoding="utf-8")
    assert "templates/git-hooks/pre-push" in errors and "install scripts/git-hooks" not in errors
