import io
import json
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


GITLEAKS_HOOK = "#!/bin/sh\n# gitleaks scan\ncat >/dev/null\nexit 0\n"


def _gitleaks_repo(tmp_path, body=GITLEAKS_HOOK):
    repo = make_repo(tmp_path)
    hooks = repo / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    (hooks / "pre-push").write_text(body)
    (hooks / "pre-push").chmod(0o755)
    return repo, hooks


def test_install_chains_gitleaks_hook(tmp_path):
    repo, hooks = _gitleaks_repo(tmp_path)
    first = devops_hooks.install(repo)
    assert (hooks / "pre-push.gitleaks").read_text() == GITLEAKS_HOOK
    assert os.access(hooks / "pre-push.gitleaks", os.X_OK)
    assert (hooks / "pre-push").read_text() == (TEMPLATES / "pre-push-chained").read_text()
    assert os.access(hooks / "pre-push", os.X_OK)
    assert hooks / "pre-push" in first
    assert devops_hooks.skipped(repo) == []
    assert devops_hooks.install(repo) == first  # idempotent
    assert (hooks / "pre-push.gitleaks").read_text() == GITLEAKS_HOOK
    assert (hooks / "pre-push").read_text() == (TEMPLATES / "pre-push-chained").read_text()
    from sf_status import projects
    assert projects.has_gitleaks_pre_push(repo)


SECRET_SCAN = Path(devops_hooks.__file__).resolve().parents[2] / "templates" / "git-hooks" / "pre-push"


@pytest.mark.parametrize("before", ["no pre-push", "devops check without a scan"])
def test_install_brings_the_secret_scan(tmp_path, before):
    from sf_status import projects
    repo = make_repo(tmp_path)
    hooks = repo / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    if before != "no pre-push":  # left by an install before 0.21.0
        (hooks / "pre-push").write_text((TEMPLATES / "pre-push").read_text())
        (hooks / "pre-push").chmod(0o755)
    first = devops_hooks.install(repo)
    assert (hooks / "pre-push.gitleaks").read_text() == SECRET_SCAN.read_text()
    assert os.access(hooks / "pre-push.gitleaks", os.X_OK)
    assert (hooks / "pre-push").read_text() == (TEMPLATES / "pre-push-chained").read_text()
    assert hooks / "pre-push.gitleaks" in first
    assert projects.has_gitleaks_pre_push(repo) and devops_hooks.skipped(repo) == []
    devops_hooks.install(repo)
    assert (hooks / "pre-push.gitleaks").read_text() == SECRET_SCAN.read_text()


def test_install_leaves_the_scan_out_behind_a_foreign_hook_and_says_so(tmp_path, capsys):
    repo = make_repo(tmp_path)
    hooks = repo / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    (hooks / "pre-push").write_text("#!/bin/sh\necho foreign\n")
    assert devops_cli.hook_install(str(repo)) == 0
    assert not (hooks / "pre-push.gitleaks").exists()
    assert "no secret scan" in capsys.readouterr().err


@pytest.mark.parametrize("case", ["hooksPath without pre-push", "scan not executable", "chained file scans nothing"])
def test_install_reports_a_missing_scan(tmp_path, capsys, case):
    repo, hooks = _gitleaks_repo(tmp_path)
    code = 0
    if case == "hooksPath without pre-push":
        (repo / ".githooks").mkdir()
        run_git(repo, "config", "core.hooksPath", ".githooks")
        code = 2
    elif case == "scan not executable":
        (hooks / "pre-push").chmod(0o644)
    else:
        (hooks / "pre-push").unlink()
        (hooks / "pre-push.gitleaks").write_text("#!/bin/sh\nexit 0\n")
        (hooks / "pre-push.gitleaks").chmod(0o755)
    assert devops_cli.hook_install(str(repo)) == code
    assert "no secret scan" in capsys.readouterr().err


def test_install_with_a_scan_reports_nothing(tmp_path, capsys):
    repo, _ = _gitleaks_repo(tmp_path)
    assert devops_cli.hook_install(str(repo)) == 0
    assert capsys.readouterr().err == ""


def test_install_does_not_overwrite_existing_chained(tmp_path):
    repo, hooks = _gitleaks_repo(tmp_path)
    (hooks / "pre-push.gitleaks").write_text("#!/bin/sh\n# other gitleaks\n")
    devops_hooks.install(repo)
    assert (hooks / "pre-push.gitleaks").read_text() == "#!/bin/sh\n# other gitleaks\n"
    assert (hooks / "pre-push").read_text() == GITLEAKS_HOOK  # kept as foreign
    assert devops_hooks.skipped(repo) == [hooks / "pre-push"]


def _push(repo, stdin="refs/heads/x %s refs/heads/x %s\n" % ("a" * 40, NULL), sf_status=None, cwd=None):
    env = dict(os.environ)
    if sf_status:
        env["SF_STATUS"] = sf_status
    return subprocess.run([str(repo / ".git" / "hooks" / "pre-push"), "origin", "u"], input=stdin, text=True,
                          capture_output=True, env=env, cwd=cwd)


def _fake_sf(tmp_path, code):
    f = tmp_path / "fake-sf"
    f.write_text(f"#!/bin/sh\ncat > {tmp_path}/sf.in\nexit {code}\n")
    f.chmod(0o755)
    return str(f)


def test_chained_hook_runs_both_with_same_stdin(tmp_path):
    body = f"#!/bin/sh\n# gitleaks\ncat > {tmp_path}/gl.in\nexit 0\n"
    repo, hooks = _gitleaks_repo(tmp_path, body)
    devops_hooks.install(repo)
    r = _push(repo, sf_status=_fake_sf(tmp_path, 0))
    assert r.returncode == 0, r.stderr
    line = "refs/heads/x %s refs/heads/x %s\n" % ("a" * 40, NULL)
    assert (tmp_path / "sf.in").read_text() == line
    assert (tmp_path / "gl.in").read_text() == line


def test_chained_hook_either_failure_aborts(tmp_path):
    repo, hooks = _gitleaks_repo(tmp_path, "#!/bin/sh\n# gitleaks\ncat >/dev/null\nexit 1\n")
    devops_hooks.install(repo)
    assert _push(repo, sf_status=_fake_sf(tmp_path, 0)).returncode != 0
    (hooks / "pre-push.gitleaks").write_text("#!/bin/sh\n# gitleaks\ncat >/dev/null\nexit 0\n")
    assert _push(repo, sf_status=_fake_sf(tmp_path, 1)).returncode != 0
    assert _push(repo, sf_status=_fake_sf(tmp_path, 0)).returncode == 0


def test_plain_devops_hook_with_foreign_gitleaks_file_not_recognised(tmp_path):
    from sf_status import projects
    repo = make_repo(tmp_path)
    hooks = repo / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    (hooks / "pre-push").write_text("#!/bin/sh\n# devops hook\nexit 0\n")
    (hooks / "pre-push").chmod(0o755)
    (hooks / "pre-push.gitleaks").write_text("#!/bin/sh\n# gitleaks\nexit 0\n")
    (hooks / "pre-push.gitleaks").chmod(0o755)
    assert not projects.has_gitleaks_pre_push(repo)


def test_chained_hook_fails_closed(tmp_path):
    repo, hooks = _gitleaks_repo(tmp_path)
    devops_hooks.install(repo)
    assert _push(repo, sf_status=str(tmp_path / "missing-sf")).returncode == 1
    (hooks / "pre-push.gitleaks").unlink()
    r = _push(repo, sf_status=_fake_sf(tmp_path, 0))
    assert r.returncode == 1 and "missing" in r.stderr


def test_cli_hook_install_reports_foreign(tmp_path, capsys):
    repo = make_repo(tmp_path)
    (repo / ".git" / "hooks").mkdir(exist_ok=True)
    (repo / ".git" / "hooks" / "pre-push").write_text("#!/bin/sh\n")
    assert devops_cli.hook_install(str(repo)) == 0
    assert "pre-push" in capsys.readouterr().err
    assert devops_cli.hook_install(str(tmp_path / "nope")) == 2


def test_templates_only_call_sf_status():
    for name in ("commit-msg", "pre-commit", "pre-push"):
        text = (TEMPLATES / name).read_text()
        assert "devops hook" in text
        assert "D-" not in text and "planning" not in text


@pytest.mark.parametrize("name,args,stdin", [("commit-msg", ["MSG"], ""), ("pre-commit", [], ""), ("pre-push", ["origin", "u"], "")])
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


def _stage(repo, rel, text):
    f = repo / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text, encoding="utf-8")
    run_git(repo, "add", rel)


def _pre_commit(repo, monkeypatch):
    monkeypatch.chdir(repo)
    return devops_cli.hook_pre_commit()


def test_pre_commit_blocks_amount_in_docs(tmp_path, monkeypatch, capsys):
    repo = make_repo(tmp_path)
    _stage(repo, "docs/plan/angebot.md", "Total: 1.200 EUR\n")
    assert _pre_commit(repo, monkeypatch) == 1
    assert "docs/plan/angebot.md" in capsys.readouterr().err
    _stage(repo, "docs/plan/angebot.md", "Total: 1.200 \u20ac\n")
    assert _pre_commit(repo, monkeypatch) == 1
    _stage(repo, ".factory/devops-zerlegung.json", '{"cost": "1.200 \u20ac"}')
    assert any(r.startswith(".factory/devops-zerlegung.json:") for r in devops_hooks.check_files(
        [".factory/devops-zerlegung.json"], lambda p: '{"cost": "1.200 \u20ac"}'))


def test_pre_commit_ignores_code(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    _stage(repo, "src/preis.py", 'PRICE = "1.200 \u20ac"\n')
    assert _pre_commit(repo, monkeypatch) == 0


def test_pre_commit_allows_decision_numbers(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    _stage(repo, "docs/plan/notes.md", "See D-12 and F-3 for the decision.\n")
    assert _pre_commit(repo, monkeypatch) == 0


def test_check_files_unreadable_blocks_with_path():
    def read(p):
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad")
    r = devops_hooks.check_files(["docs/a.md", "src/x.py"], read)
    assert len(r) == 1 and r[0].startswith("docs/a.md:")


def test_pre_push_checks_docs_content(tmp_path):
    repo = make_repo(tmp_path)
    run_git(repo, "update-ref", "refs/remotes/origin/main", head(repo))
    _stage(repo, "docs/plan/angebot.md", "Total: 1.200 \u20ac\n")
    run_git(repo, "commit", "-qm", "docs: plan")
    reasons = devops_hooks.check_push([("refs/heads/feature/ok", head(repo))], git_of(repo))
    assert any("docs/plan/angebot.md" in r for r in reasons)
    # only commits not yet on the remote are checked
    run_git(repo, "update-ref", "refs/remotes/origin/main", head(repo))
    assert devops_hooks.check_push([("refs/heads/feature/ok", head(repo))], git_of(repo)) == []


def test_install_adds_pre_commit(tmp_path):
    repo = make_repo(tmp_path)
    devops_hooks.install(repo)
    hook = repo / ".git" / "hooks" / "pre-commit"
    assert hook.read_text() == (TEMPLATES / "pre-commit").read_text() and os.access(hook, os.X_OK)
    hook.write_text("#!/bin/sh\necho foreign\n")
    devops_hooks.install(repo)
    assert hook.read_text() == "#!/bin/sh\necho foreign\n" and hook in devops_hooks.skipped(repo)


def test_pre_commit_checks_non_ascii_path(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    _stage(repo, "docs/\u00dcbersicht.md", "Total: 1.200 \u20ac\n")
    assert _pre_commit(repo, monkeypatch) == 1


def test_pre_push_checks_non_ascii_path(tmp_path):
    repo = make_repo(tmp_path)
    run_git(repo, "update-ref", "refs/remotes/origin/main", head(repo))
    _stage(repo, "docs/\u00dcbersicht.md", "Total: 1.200 \u20ac\n")
    run_git(repo, "commit", "-qm", "docs: plan")
    reasons = devops_hooks.check_push([("refs/heads/feature/ok", head(repo))], git_of(repo))
    assert any("bersicht.md" in r for r in reasons)


def test_pre_push_checks_root_commit(tmp_path):
    repo = tmp_path / "proj-a"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    _stage(repo, "docs/x.md", "Total: 1.200 \u20ac\n")
    run_git(repo, "commit", "-qm", "docs: first")
    reasons = devops_hooks.check_push([("refs/heads/feature/ok", head(repo))], git_of(repo))
    assert any("docs/x.md" in r for r in reasons)


def test_pre_push_checks_merge_commit_content():
    sha = "a" * 40

    def git(args):
        if args[0] == "rev-list":
            return sha + "\n"
        if args[0] == "log":
            return "Merge branch 'feature/ok'\n"
        if args[0] == "diff-tree":
            # without -m git prints nothing for a merge commit
            return "docs/a.md\0docs/a.md\0" if "-m" in args else ""
        if args[0] == "show":
            return "Aufwand: 3,5 PT\n"
        raise AssertionError(args)

    reasons = devops_hooks.check_push([("refs/heads/feature/ok", sha)], git)
    assert any("docs/a.md" in r for r in reasons)
    assert len(reasons) == len(set(reasons))  # the doubled name from -m is checked once


def test_pre_commit_blocks_amount_in_evidence_file_via_hook():
    def git(args):
        if args[0] == "diff":
            return ".factory/devops-zerlegung.json\0"
        if args[0] == "show":
            return '{"cost": "1.200 €"}'
        raise AssertionError(args)

    assert devops_cli.hook_pre_commit(git=git) == 1


@pytest.mark.parametrize("failing", ["diff", "show"])
def test_pre_commit_fails_closed_on_git_error(failing, capsys):
    def git(args):
        if args[0] == failing:
            raise subprocess.CalledProcessError(128, ["git", *args], output="SENTINEL-CONTENT-42",
                                                stderr="SENTINEL-CONTENT-42")
        return "docs/a.md\0"  # diff succeeds in the "show" case

    assert devops_cli.hook_pre_commit(git=git) == 1
    err = capsys.readouterr().err
    assert "CalledProcessError" in err
    assert "SENTINEL-CONTENT-42" not in err  # never file content or git output


def _mode_file(repo, text):
    (repo / ".factory").mkdir(exist_ok=True)
    (repo / ".factory" / "devops.json").write_text(text, encoding="utf-8")


def _real_sf(tmp_path):
    f = tmp_path / "real-sf"
    f.write_text(f'#!/bin/sh\nPYTHONPATH="{ROOT / "scripts"}" exec "{sys.executable}" -m sf_status "$@"\n')
    f.chmod(0o755)
    return str(f)


@pytest.mark.parametrize("text,expected", [
    (None, "customer"), ("{}", "customer"), ('{"mode": "customer"}', "customer"), ('{"mode": "own-org"}', "own-org")])
def test_repo_mode_values(tmp_path, text, expected):
    repo = make_repo(tmp_path)
    if text is not None:
        _mode_file(repo, text)
    assert devops_hooks.repo_mode(repo) == expected


BROKEN = ["{kaputt", '{"mode": "x"}', "[]", '{"mode": 5}', '{"mode": ["own-org"]}']


@pytest.mark.parametrize("text", BROKEN)
def test_repo_mode_broken_raises(tmp_path, text):
    repo = make_repo(tmp_path)
    _mode_file(repo, text)
    with pytest.raises(ValueError):
        devops_hooks.repo_mode(repo)


@pytest.mark.parametrize("mode,code", [("own-org", 0), ("customer", 1)])
def test_commit_msg_follows_mode(tmp_path, mode, code):
    repo = make_repo(tmp_path)
    _mode_file(repo, json.dumps({"mode": mode}))
    f = tmp_path / "m"
    f.write_text("fix: D-123 export\n")
    assert devops_cli.hook_commit_msg(str(f), folder=str(repo)) == code


def _commit_mode(repo, mode, msg="chore: mode"):
    _stage(repo, ".factory/devops.json", json.dumps({"mode": mode}))
    run_git(repo, "commit", "-qm", msg)


def _pre_push(repo, msg="fix: D-123 export"):
    run_git(repo, "commit", "-q", "--allow-empty", "-m", msg)
    line = f"refs/heads/feature/x {head(repo)} refs/heads/feature/x {NULL}\n"
    return devops_cli.hook_pre_push(io.StringIO(line), git=git_of(repo), folder=str(repo))


@pytest.mark.parametrize("mode,code", [("own-org", 0), ("customer", 1)])
def test_pre_push_follows_mode(tmp_path, mode, code):
    repo = make_repo(tmp_path)
    _commit_mode(repo, mode)
    run_git(repo, "update-ref", "refs/remotes/origin/main", head(repo))  # the mode is already on the remote
    assert _pre_push(repo) == code


def test_pre_push_blocks_commit_that_switches_to_own_org(tmp_path, capsys):
    repo = make_repo(tmp_path)
    run_git(repo, "update-ref", "refs/remotes/origin/main", head(repo))
    _commit_mode(repo, "own-org")
    assert _pre_push(repo, "fix: export") == 1
    assert "devops.mode" in capsys.readouterr().err


def test_pre_push_blocks_root_commit_with_own_org(tmp_path):
    repo = tmp_path / "proj-a"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    _commit_mode(repo, "own-org")
    assert _pre_push(repo, "fix: export") == 1


def test_pre_push_blocks_uncommitted_own_org(tmp_path, capsys):
    repo = make_repo(tmp_path)
    run_git(repo, "update-ref", "refs/remotes/origin/main", head(repo))
    _mode_file(repo, json.dumps({"mode": "own-org"}))  # working tree only
    assert _pre_push(repo, "fix: export") == 1
    assert "devops.mode" in capsys.readouterr().err


def test_pre_push_allows_switch_back_to_customer(tmp_path):
    repo = make_repo(tmp_path)
    _commit_mode(repo, "own-org")
    run_git(repo, "update-ref", "refs/remotes/origin/main", head(repo))
    _commit_mode(repo, "customer")
    assert _pre_push(repo, "fix: export") == 0
    assert _pre_push(repo) == 1  # customer checks apply again


@pytest.mark.parametrize("mode,code", [("own-org", 0), ("customer", 1)])
def test_pre_commit_follows_mode(tmp_path, monkeypatch, mode, code):
    repo = make_repo(tmp_path)
    _mode_file(repo, json.dumps({"mode": mode}))
    _stage(repo, "docs/plan/angebot.md", "Total: 1.200 EUR\n")
    monkeypatch.chdir(repo)
    assert devops_cli.hook_pre_commit(folder=str(repo)) == code


@pytest.mark.parametrize("text", BROKEN + [None])  # None: devops.json is a directory (unreadable)
def test_all_hooks_block_on_broken_mode_file(tmp_path, monkeypatch, capsys, text):
    repo = make_repo(tmp_path)
    if text is None:
        (repo / ".factory" / "devops.json").mkdir(parents=True)
    else:
        _mode_file(repo, text)
    f = tmp_path / "m"
    f.write_text("fix: ok\n")
    deletion = f"(delete) {NULL} refs/heads/x {'a' * 40}\n"  # nothing to check: only the mode decides
    monkeypatch.chdir(repo)
    assert devops_cli.hook_commit_msg(str(f), folder=str(repo)) == 1
    assert devops_cli.hook_pre_commit(folder=str(repo)) == 1
    assert devops_cli.hook_pre_push(io.StringIO(deletion), folder=str(repo)) == 1
    err = capsys.readouterr().err
    assert err.count("check blocked") == 3 and "kaputt" not in err


@pytest.mark.parametrize("mode,code", [("own-org", 0), ("customer", 1)])
def test_hook_from_subfolder_uses_toplevel(tmp_path, monkeypatch, mode, code):
    repo = make_repo(tmp_path)
    _mode_file(repo, json.dumps({"mode": mode}))
    (repo / "sub").mkdir()
    f = tmp_path / "m"
    f.write_text("fix: D-123 export\n")
    monkeypatch.chdir(repo / "sub")
    assert devops_cli.hook_commit_msg(str(f)) == code


@pytest.mark.parametrize("mode", ["own-org", "customer"])
def test_chained_push_gitleaks_failure_aborts_in_both_modes(tmp_path, mode):
    marker = tmp_path / "gitleaks.ran"
    repo, hooks = _gitleaks_repo(tmp_path, f"#!/bin/sh\n# gitleaks\ncat >/dev/null\ntouch {marker}\nexit 1\n")
    _commit_mode(repo, mode)
    run_git(repo, "update-ref", "refs/remotes/origin/main", head(repo))
    devops_hooks.install(repo)
    r = _push(repo, stdin=f"(delete) {NULL} refs/heads/x {'a' * 40}\n", sf_status=_real_sf(tmp_path), cwd=repo)
    assert r.returncode != 0 and marker.exists(), r.stderr


def test_install_refuses_checked_in_hooks_dir(tmp_path, capsys):
    repo = make_repo(tmp_path)
    hooks = repo / "scripts" / "git-hooks"
    hooks.mkdir(parents=True)
    (hooks / "pre-push").write_text(GITLEAKS_HOOK)
    (hooks / "pre-push").chmod(0o755)
    run_git(repo, "config", "core.hooksPath", "scripts/git-hooks")
    before = {p.name: p.read_bytes() for p in hooks.iterdir()}
    assert devops_cli.hook_install(str(repo)) == 2
    err = capsys.readouterr().err
    assert "core.hooksPath" in err and "scripts/git-hooks" in err and "gitleaks" in err
    assert {p.name: p.read_bytes() for p in hooks.iterdir()} == before  # byte-identical, nothing added
    assert not (hooks / "pre-push.gitleaks").exists()
    with pytest.raises(devops_hooks.HooksPathError):
        devops_hooks.install(repo)


def test_install_in_linked_worktree_writes_to_common_hooks(tmp_path):
    repo = make_repo(tmp_path)
    wt = tmp_path / "wt-a"
    run_git(repo, "worktree", "add", "-q", "-b", "feature/x", str(wt))
    done = devops_hooks.install(wt)
    common = Path(os.path.realpath(repo / ".git" / "hooks"))
    assert {Path(os.path.realpath(p)).parent for p in done} == {common}
    assert devops_cli.hook_install(str(wt)) == 0
