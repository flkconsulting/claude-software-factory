import subprocess
from datetime import datetime, timedelta, timezone

import pytest

from sf_status import approvals, cli, events, plan_edit, projects
from sf_status.config import ServerConfig
from sf_status.projects import Project

PLAN = ("| short | strand | approval | starts when | branch |\n"
        "| --- | --- | --- | --- | --- |\n"
        "| a | Alpha | no | later | feature/a |\n"
        "| b | Beta | requested | later | feature/b |\n"
        "| c | Gamma | yes (human, 2026-11-01, cli) | now | feature/c |\n")
NOW = datetime(2026, 12, 1, 23, 30, tzinfo=timezone.utc)


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


@pytest.fixture
def project_repo(tmp_path):
    repo = tmp_path / "repo"
    (repo / "planning").mkdir(parents=True)
    (repo / "planning" / "wave-plan.md").write_text(PLAN)
    git(repo, "init", "-b", "main")
    hook = repo / ".git" / "hooks" / "pre-push"
    hook.write_text("#!/bin/sh\n# gitleaks\n")
    hook.chmod(0o755)
    git(repo, "add", ".")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-m", "init")
    return Project(name="proj-a", title="A", folder=str(repo), supervisor=True), repo


@pytest.fixture
def state(tmp_path):
    d = tmp_path / "state"
    d.mkdir()
    start_file(d, "a")
    return d


def start_file(state, short, text="# Start file\n\n**Model:** sonnet\n"):
    f = state / "start" / "proj-a" / f"{short}.md"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text)
    return f


def plan(repo):
    return (repo / "planning" / "wave-plan.md")


def evs(state, kind=None):
    return [e for e in events.read(state, "proj-a")[0] if kind in (None, e["kind"])]


def test_grant_writes_cell_commits_and_records(project_repo, state):
    project, repo = project_repo
    before = int(git(repo, "rev-list", "--count", "HEAD"))
    assert approvals.grant(state, project, "a", "human", "watcher", NOW) is None
    assert "| yes (human, 2026-12-01, watcher) |" in plan(repo).read_text()
    assert int(git(repo, "rev-list", "--count", "HEAD")) == before + 1
    assert git(repo, "show", "--name-only", "--format=%s", "HEAD").split() == [
        "chore(planning):", "approve", "a", "planning/wave-plan.md"]
    [e] = evs(state, "approval")
    assert (e["short"], e["decision"], e["by"], e["source"]) == ("a", "approved", "human", "watcher")


def test_grant_already_approved_ignored(project_repo, state):
    project, repo = project_repo
    assert approvals.grant(state, project, "c", "human", "cli", NOW) == "already approved"
    assert plan(repo).read_text() == PLAN and evs(state) == []


def test_grant_unknown_row_is_error(project_repo, state):
    project, _ = project_repo
    assert approvals.grant(state, project, "zz", "human", "cli", NOW).startswith("error: no wave plan row")


def test_grant_dirty_plan_refused(project_repo, state):
    project, repo = project_repo
    plan(repo).write_text(PLAN + "\nnote\n")
    assert approvals.grant(state, project, "a", "human", "cli", NOW) == "error: wave plan has local changes"
    assert plan(repo).read_text() == PLAN + "\nnote\n" and evs(state) == []


def test_grant_commit_fails_restores_file(project_repo, state, monkeypatch):
    project, repo = project_repo
    monkeypatch.setattr(plan_edit.effects, "git_commit_path", lambda *a: False)
    assert approvals.grant(state, project, "a", "human", "cli", NOW) == "error: commit failed"
    assert plan(repo).read_text() == PLAN and evs(state) == []
    monkeypatch.undo()
    assert approvals.grant(state, project, "a", "human", "cli", NOW) is None


def test_reject_needs_open_request_and_wakes(project_repo, state):
    from sf_status import wake
    project, repo = project_repo
    with pytest.raises(ValueError):  # never requested: an error, not "not open"
        approvals.reject(state, project, "a", "no", "human", "cli", NOW)
    approvals.request(state, project, "a", "because", "s1", NOW)
    assert approvals.reject(state, project, "a", "too early", "human", "page", NOW) is None
    assert plan(repo).read_text() == PLAN
    [e] = evs(state, "approval")
    assert (e["decision"], e["text"], e["source"]) == ("rejected", "too early", "page")
    assert [a["short"] for a in approvals.open_approvals(project, evs(state), state)] == ["b"]
    cfg = ServerConfig(enabled=True, state_dir=state, usage_report=False)
    assert "rejected:a" in wake.collect_triggers(cfg, [project], state, NOW)
    approvals.request(state, project, "a", "again", "s1", NOW)  # a new request opens it again
    assert [a["short"] for a in approvals.open_approvals(project, evs(state), state)] == ["a", "b"]


def test_request_checks_row(project_repo, state):
    project, _ = project_repo
    with pytest.raises(ValueError):
        approvals.request(state, project, "zz", "w", "s1", NOW)
    with pytest.raises(ValueError):
        approvals.request(state, project, "c", "w", "s1", NOW)
    with pytest.raises(ValueError):
        approvals.request(state, project, "-a", "w", "s1", NOW)


def test_open_approvals_from_cell_and_event(project_repo, state):
    project, _ = project_repo
    assert approvals.open_approvals(project, evs(state), state) == [
        {"project": "proj-a", "short": "b", "strand": "", "why": "", "since": "", "start_file": "missing"}]
    approvals.request(state, project, "a", "needed for the release", "s1", NOW)
    got = approvals.open_approvals(project, evs(state), state)
    assert got[0] == {"project": "proj-a", "short": "a", "strand": "s1", "why": "needed for the release",
                      "since": "2026-12-01T23:30:00Z", "start_file": ""}
    assert [g["short"] for g in got] == ["a", "b"]
    approvals.grant(state, project, "a", "human", "cli", NOW)
    assert [g["short"] for g in approvals.open_approvals(project, evs(state), state)] == ["b"]


@pytest.fixture
def env(project_repo, state, monkeypatch):
    project, repo = project_repo
    projects.add(state, Project(name="proj-a", title="A", folder=str(repo)))
    monkeypatch.setattr(cli, "_config", lambda: ServerConfig(enabled=True, state_dir=state, usage_report=False))
    monkeypatch.delenv("SF_SOURCE", raising=False)
    monkeypatch.delenv("SF_STRAND", raising=False)
    return project, repo, state


def test_cli_decide_flow(env, capsys):
    project, repo, state = env
    assert cli.main(["approval", "request", "--project", "proj-a", "--strand", "s1", "--short", "a", "why"]) == 0
    assert cli.main(["approval", "decide", "--project", "proj-a", "--short", "a", "--decision", "approved",
                     "--source", "watcher"]) == 0
    assert "yes (human, " in plan(repo).read_text()
    assert cli.main(["approval", "decide", "--project", "proj-a", "--short", "a", "--decision", "approved"]) == 1
    [i] = evs(state, "ignored")
    assert i["target"] == "approval:a" and i["reason"] == "already approved"


def test_cli_decide_refusals(env, monkeypatch):
    base = ["approval", "decide", "--project", "proj-a", "--short", "a"]
    assert cli.main([*base, "--decision", "rejected"]) == 2  # text needed
    assert cli.main([*base, "--decision", "rejected", "x" * 3001]) == 2
    assert cli.main([*base, "--decision", "approved", "--by", "x|y"]) == 2
    monkeypatch.setenv("SF_SOURCE", "supervisor")
    assert cli.main([*base, "--decision", "approved"]) == 2
    assert cli.main(["approval", "request", "--project", "proj-a", "--strand", "s1", "--short", "a", "w"]) == 0
    monkeypatch.delenv("SF_SOURCE")
    assert cli.main([*base, "--decision", "rejected", "--by", "Person A.", "'; rm -rf $(x) `y`"]) == 0
    assert cli.main([*base, "--decision", "rejected", "again"]) == 1  # no longer open


def test_reject_unknown_or_never_requested_is_error_without_ignored(env):
    _, _, state = env
    base = ["approval", "decide", "--project", "proj-a", "--decision", "rejected"]
    assert cli.main([*base, "--short", "zz", "no"]) == 1  # not in the plan
    assert cli.main([*base, "--short", "a", "no"]) == 1  # in the plan, never requested
    assert [e for e in evs(state) if e["kind"] != "project_added"] == []


def test_reject_already_decided_is_ignored(env):
    _, _, state = env
    base = ["approval", "decide", "--project", "proj-a", "--decision", "rejected"]
    assert cli.main([*base, "--short", "b", "first"]) == 0  # requested by the cell
    assert cli.main([*base, "--short", "b", "second"]) == 1
    assert [i["target"] for i in evs(state, "ignored")] == ["approval:b"]


def test_cli_reject_text_limited_in_bytes(env):
    base = ["approval", "decide", "--project", "proj-a", "--short", "a", "--decision", "rejected"]
    assert cli.main([*base, "\u00fc" * 1501]) == 2  # 3002 bytes


CHAT = ["approval", "decide", "--project", "proj-a", "--short", "a", "--source", "chat"]


def test_cli_chat_approval_keeps_the_quote(env):
    project, repo, state = env
    assert cli.main([*CHAT, "--decision", "approved", 'row a: "yes", start | now\nplease']) == 0
    cell = next(r for r in plan(repo).read_text().splitlines() if r.startswith("| a |")).split("|")[3].strip()
    assert cell.startswith("yes (human, ") and cell.endswith(', chat) - "row a: \'yes\', start / now please"')
    [e] = evs(state, "approval")
    assert e["source"] == "chat" and e["text"] == 'row a: "yes", start | now\nplease'
    [row] = [r for r in approvals._rows(project)[1] if r.short == "a"]
    assert row.approved and row.starts_when == "later"


def test_cli_chat_approval_shortens_a_long_quote_in_the_plan_only(env):
    _, repo, state = env
    assert cli.main([*CHAT, "--decision", "approved", "w" * 500]) == 0
    assert "w" * 200 + '\u2026"' in plan(repo).read_text() and "w" * 201 not in plan(repo).read_text()
    assert evs(state, "approval")[0]["text"] == "w" * 500


@pytest.mark.parametrize("quote", [[], [" \n "]])
def test_cli_chat_approval_needs_a_quote(env, capsys, quote):
    _, repo, state = env
    assert cli.main([*CHAT, "--decision", "approved", *quote]) == 2
    assert "quote" in capsys.readouterr().err
    assert plan(repo).read_text() == PLAN and evs(state, "approval") == []


def test_cli_chat_decision_refused_inside_a_strand(env, monkeypatch, capsys):
    _, repo, state = env
    monkeypatch.setenv("SF_STRAND", "s1")
    assert cli.main([*CHAT, "--decision", "approved", "yes"]) == 2
    assert "strand" in capsys.readouterr().err
    assert plan(repo).read_text() == PLAN and evs(state, "approval") == []


def test_cli_chat_rejection(env):
    project, _, state = env
    approvals.request(state, project, "a", "w", "s1", NOW)
    assert cli.main([*CHAT, "--decision", "rejected", "not now"]) == 0
    [e] = evs(state, "approval")
    assert (e["decision"], e["source"], e["text"]) == ("rejected", "chat", "not now")


def test_chat_is_a_channel_of_approvals_only(env, capsys):
    assert cli.main(["answer", "--project", "proj-a", "--id", "s1-1", "--source", "chat", "x"]) == 2
    assert "invalid choice" in capsys.readouterr().err


# ---- start file before the approval, outcome after it ----

def test_request_needs_a_start_file_with_model(project_repo, state):
    project, _ = project_repo
    f = start_file(state, "a", "**Model:** <haiku|sonnet|opus>\n")  # the unfilled template
    with pytest.raises(ValueError, match="no line"):
        approvals.request(state, project, "a", "w", "s1", NOW)
    f.unlink()
    with pytest.raises(ValueError, match="does not exist; write it first"):
        approvals.request(state, project, "a", "w", "s1", NOW)
    assert evs(state) == []
    start_file(state, "a", "**Model:** sonnet (screenshots only)\n")
    approvals.request(state, project, "a", "w", "s1", NOW)


def test_train_rows_need_no_start_file_before_the_approval(project_repo, state):
    project, repo = project_repo
    plan(repo).write_text(PLAN + "| zug-1-0 | Train | requested | now | release/1.0 |\n")
    assert {a["short"]: a["start_file"] for a in approvals.open_approvals(project, [], state)} == {
        "b": "missing", "zug-1-0": ""}


def outcome(project, state, now=NOW, on=True):
    return approvals.outcome(state, project, evs(state), evs(state, "approval")[-1], now, on)


def test_outcome_names_the_reason_until_the_strand_starts(project_repo, state):
    project, _ = project_repo
    approvals.grant(state, project, "a", "human", "page", NOW)
    assert outcome(project, state) == {"result": "waiting", "reason": "condition", "detail": "later"}
    (state / "start" / "proj-a" / "a.md").unlink()
    assert outcome(project, state)["reason"] == "start-file"
    events.append(state, "proj-a", {"kind": "question", "strand": "supervisor", "id": "supervisor-1",
                                    "question": "Row a: which tickets?", "background": "b", "recommendation": "r"}, NOW)
    assert (outcome(project, state)["reason"], outcome(project, state)["detail"]) == ("question", "supervisor-1")
    events.append(state, "proj-a", {"kind": "start", "strand": "a", "topic": "t", "text": "x"}, NOW)
    assert outcome(project, state)["result"] == "started"


def test_outcome_wait_marks_triggers_and_pause(project_repo, state):
    project, _ = project_repo
    approvals.grant(state, project, "a", "human", "page", NOW)
    events.save_json(state / "supervisor" / "triggers.json", {"open": [{"id": "approved:a"}], "parked": []})
    assert outcome(project, state)["reason"] == "woken"
    events.save_json(state / "markers" / "slots.json", {"proj-a/a": True})
    assert outcome(project, state)["reason"] == "slot"
    events.save_json(state / "supervisor" / "triggers.json", {"open": [], "parked": [{"id": "approved:a"}]})
    assert outcome(project, state)["reason"] == "parked"
    (state / "supervisor" / "pause").write_text("")
    assert outcome(project, state)["reason"] == "supervisor-paused"
    project.supervisor = False
    assert outcome(project, state)["reason"] == "supervisor-off"


def test_outcome_rejected(project_repo, state):
    project, _ = project_repo
    approvals.reject(state, project, "b", "no", "human", "page", NOW)
    assert outcome(project, state)["result"] == "rejected"


def test_old_start_of_the_same_short_is_not_started(project_repo, state):
    project, _ = project_repo
    events.append(state, "proj-a", {"kind": "start", "strand": "a", "topic": "t", "text": "x"}, NOW - timedelta(days=5))
    approvals.grant(state, project, "a", "human", "page", NOW)
    assert outcome(project, state)["result"] == "waiting"
    events.append(state, "proj-a", {"kind": "report", "strand": "a", "state": "running", "text": "x"}, NOW)
    assert outcome(project, state)["result"] == "started"


def test_outcome_checked_supervisor_off_and_reopened_trigger(project_repo, state):
    project, repo = project_repo
    plan(repo).write_text(PLAN.replace("| no | later |", "| requested | now |"))
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-am", "x")
    approvals.grant(state, project, "a", "human", "page", NOW)
    assert outcome(project, state)["reason"] == "woken"
    assert outcome(project, state, NOW + timedelta(minutes=11))["reason"] == "checked"
    assert outcome(project, state, on=False)["reason"] == "supervisor-off"
    both = [{"id": "approved:a"}]
    events.save_json(state / "supervisor" / "triggers.json", {"open": both, "parked": both})
    assert outcome(project, state)["reason"] == "woken"
