import subprocess
from datetime import datetime, timezone

import pytest

from sf_status import approvals, events, plan_push, projects
from sf_status.projects import Project, ProjectError

NOW = datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc)
PLAN = ("| short | strand | approval | starts when | branch |\n| --- | --- | --- | --- | --- |\n"
        "| a | Alpha | requested | now | feature/a |\n")


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


def hook(repo):
    f = repo / ".git" / "hooks" / "pre-push"
    f.write_text("#!/bin/sh\n# gitleaks\nexit 0\n")
    f.chmod(0o755)


@pytest.fixture
def setup(tmp_path):
    """(project with its own planning repository, planning clone of the server, clone of the laptop, bare remote)"""
    code, plan, bare, laptop = (tmp_path / n for n in ("code", "plan", "plan.git", "laptop"))
    for repo in (code, plan):
        repo.mkdir()
        git(repo, "init", "-b", "main")
        hook(repo)
    (plan / "wave-plan.md").write_text(PLAN)
    git(plan, "add", ".")
    git(plan, "commit", "-m", "init")
    subprocess.run(["git", "clone", "-q", "--bare", str(plan), str(bare)], check=True, capture_output=True)
    git(plan, "remote", "add", "origin", str(bare))
    git(plan, "fetch", "-q", "origin")
    subprocess.run(["git", "clone", "-q", str(bare), str(laptop)], check=True, capture_output=True)
    state = tmp_path / "state"
    state.mkdir()
    return Project(name="proj-a", title="A", folder=str(code), wave_plan=str(plan / "wave-plan.md"),
                   push_plan=True), plan, laptop, bare, state


def run(project, state):
    lines = []
    plan_push.run([project], state, NOW, lambda _s, line: lines.append(line))
    return lines


def head(repo):
    return git(repo, "rev-parse", "main")


def test_approval_is_pushed_by_the_next_run(setup):
    project, plan, _, bare, state = setup
    assert plan_push.check(project) is None
    assert approvals.grant(state, project, "a", "human", "page", NOW) is None
    assert head(plan) != head(bare)
    assert run(project, state) == [] and head(plan) == head(bare)


def test_off_never_pushes(setup):
    project, plan, _, bare, state = setup
    project.push_plan = False
    approvals.grant(state, project, "a", "human", "page", NOW)
    assert run(project, state) == [] and head(plan) != head(bare)


def test_grant_takes_the_newer_remote_state_first(setup):
    project, plan, laptop, bare, state = setup
    (laptop / "notes.md").write_text("x")
    git(laptop, "add", ".")
    git(laptop, "commit", "-m", "laptop")
    git(laptop, "push", "-q", "origin", "main")
    assert approvals.grant(state, project, "a", "human", "page", NOW) is None
    assert run(project, state) == [] and head(plan) == head(bare) and (plan / "notes.md").exists()


def test_diverged_or_foreign_commits_wait_with_one_notice(setup):
    project, plan, laptop, bare, state = setup
    approvals.grant(state, project, "a", "human", "page", NOW)
    (laptop / "notes.md").write_text("x")
    git(laptop, "add", ".")
    git(laptop, "commit", "-m", "laptop")
    git(laptop, "push", "-q", "origin", "main")
    before = head(bare)
    for _ in range(7):
        assert "missing here" in run(project, state)[0]
    assert head(bare) == before
    ns = [e for e in events.read(state, "proj-a")[0] if e["kind"] == "notice"]
    assert [n["title"] for n in ns] == ["approval not pushed"]


def test_foreign_unpushed_commit_is_not_pushed(setup):
    project, plan, _, bare, state = setup
    (plan / "draft.md").write_text("x")
    git(plan, "add", ".")
    git(plan, "commit", "-m", "someone else")
    approvals.grant(state, project, "a", "human", "page", NOW)
    before = head(bare)
    assert "other commits" in run(project, state)[0] and head(bare) == before


def test_failing_hook_stops_the_push(setup):
    project, plan, _, bare, state = setup
    approvals.grant(state, project, "a", "human", "page", NOW)
    (plan / ".git" / "hooks" / "pre-push").write_text("#!/bin/sh\n# gitleaks\nexit 1\n")
    before = head(bare)
    assert "push refused" in run(project, state)[0] and head(bare) == before


def test_switch_is_refused_for_the_code_repository_and_without_hook(setup):
    project, plan, _, _, state = setup
    project.push_plan = False
    projects.add(state, project)
    (plan / ".git" / "hooks" / "pre-push").unlink()
    with pytest.raises(ProjectError, match="gitleaks"):
        projects.update(state, "proj-a", {"push_plan": True})
    hook(plan)
    assert projects.update(state, "proj-a", {"push_plan": True}).push_plan is True
    inside = Project(name="proj-b", title="B", folder=project.folder, wave_plan="wave-plan.md")
    assert "code repository" in plan_push.check(inside)


def test_clone_of_the_code_repository_is_refused(setup):
    project, _, laptop, bare, _ = setup
    hook(laptop)
    twin = Project(name="proj-c", title="C", folder=str(laptop), wave_plan=project.wave_plan)
    assert "clone of the code repository" in plan_push.check(twin)


def test_detached_head_without_an_approval_gives_no_notice(setup):
    project, plan, _, _, state = setup
    git(plan, "checkout", "-q", "--detach")
    for _ in range(6):
        assert run(project, state) == []
    assert events.read(state, "proj-a")[0] == []
