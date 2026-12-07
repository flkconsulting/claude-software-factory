import subprocess

import pytest

from sf_status import plan_edit
from sf_status.projects import Project

PLAN = ("| short | strand | approval |\n| --- | --- | --- |\n| a | Alpha | no |\n")


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


@pytest.fixture
def world(tmp_path):
    repo = tmp_path / "repo"
    (repo / "planning").mkdir(parents=True)
    plan = repo / "planning" / "wave-plan.md"
    plan.write_text(PLAN)
    git(repo, "init", "-b", "main")
    git(repo, "add", ".")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-m", "init")
    return Project(name="proj-a", title="A", folder=str(repo)), repo, plan


def test_write_and_commit_ok(world):
    project, repo, plan = world
    assert plan_edit.write_and_commit(project, PLAN.replace("no", "yes"), PLAN.encode(), "chore: x") is None
    assert "yes" in plan.read_text() and git(repo, "status", "--porcelain") == ""
    assert git(repo, "log", "-1", "--format=%s").strip() == "chore: x"


def test_dirty_plan_refused_untouched(world):
    project, repo, plan = world
    plan.write_text(PLAN + "\n")
    assert plan_edit.write_and_commit(project, "x", PLAN.encode(), "m") == "wave plan has local changes"
    assert plan.read_text() == PLAN + "\n"


def test_not_a_repo_cannot_be_checked(tmp_path):
    (tmp_path / "planning").mkdir()
    (tmp_path / "planning" / "wave-plan.md").write_text(PLAN)
    project = Project(name="proj-a", title="A", folder=str(tmp_path))
    assert plan_edit.write_and_commit(project, "x", PLAN.encode(), "m") == "wave plan state cannot be checked"


def test_commit_failure_restores(world, monkeypatch):
    project, _, plan = world
    monkeypatch.setattr(plan_edit.effects, "git_commit_path", lambda *a: False)
    assert plan_edit.write_and_commit(project, "changed\n", PLAN.encode(), "m") == "commit failed"
    assert plan.read_text() == PLAN


def test_plan_in_own_repo(tmp_path):
    """Absolute wave_plan in a separate planning repo: the commit lands there, the project repo stays untouched."""
    proj = tmp_path / "proj-a"
    proj.mkdir()
    git(proj, "init", "-b", "main")
    git(proj, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "--allow-empty", "-m", "init")
    plan_repo = tmp_path / "proj-a-planning"
    plan_repo.mkdir()
    plan = plan_repo / "wave-plan.md"
    plan.write_text(PLAN)
    git(plan_repo, "init", "-b", "main")
    git(plan_repo, "add", ".")
    git(plan_repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-m", "init")
    project = Project(name="proj-a", title="A", folder=str(proj), wave_plan=str(plan))
    assert plan_edit.check_clean(project) is None
    plan.write_text(PLAN + "\n")  # dirty in the planning repo
    assert plan_edit.check_clean(project) == "wave plan has local changes"
    plan.write_text(PLAN)
    assert plan_edit.write_and_commit(project, PLAN.replace("no", "yes"), PLAN.encode(), "chore: x") is None
    assert git(plan_repo, "log", "-1", "--format=%s").strip() == "chore: x"
    assert git(plan_repo, "status", "--porcelain") == ""
    assert git(proj, "log", "--format=%s").strip() == "init"
    assert git(proj, "status", "--porcelain") == ""
