import io
import json
import sys

import pytest

from sf_status import cli, effects, events, launch, projects


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("SF_SOURCE", raising=False)
    sdir = tmp_path / ".claude" / "software-factory" / "server"
    (sdir / "events").mkdir(parents=True)
    repo = tmp_path / "repo"
    (repo / ".git" / "hooks").mkdir(parents=True)
    hook = repo / ".git" / "hooks" / "pre-push"
    hook.write_text("gitleaks\n")
    hook.chmod(0o755)
    projects.add(sdir, projects.Project(name="p", title="P", folder=str(repo)))
    return sdir


def _q(nr="1", strand="a"):
    return ["question", "--project", "p", "--strand", strand, "--nr", nr,
            "--background", "bg", "--recommendation", "rec", "What now?"]


def test_question_prints_id(env, capsys):
    assert cli.main(_q()) == 0
    assert capsys.readouterr().out.strip() == "a-1"
    got, _ = events.read(env, "p")
    assert got[1]["id"] == "a-1" and got[1]["question"] == "What now?"


def test_answer_unknown_question_exit_1(env):
    assert cli.main(["answer", "--project", "p", "--id", "a-9", "yes"]) == 1


def test_answer_train_question_refused_for_supervisor(env, monkeypatch, capsys):
    events.append(env, "p", {"kind": "question", "strand": "supervisor", "id": "train-2026-12-01",
                             "question": "q", "background": "b", "recommendation": "r"})
    monkeypatch.setenv("SF_SOURCE", "supervisor")
    assert cli.main(["answer", "--project", "p", "--id", "train-2026-12-01", "2.1.0"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("sf-status:") and err.count("\n") == 1
    assert [e["kind"] for e in events.read(env, "p")[0]] == ["project_added", "question"]
    monkeypatch.delenv("SF_SOURCE")
    assert cli.main(["answer", "--project", "p", "--id", "train-2026-12-01", "2.1.0"]) == 0


def test_answer_other_question_still_allowed_for_supervisor(env, monkeypatch):
    cli.main(_q())
    monkeypatch.setenv("SF_SOURCE", "supervisor")
    assert cli.main(["answer", "--project", "p", "--id", "a-1", "yes"]) == 0


def test_answer_twice_exit_1(env):
    cli.main(_q())
    assert cli.main(["answer", "--project", "p", "--id", "a-1", "yes"]) == 0
    assert cli.main(["answer", "--project", "p", "--id", "a-1", "again"]) == 1
    got, _ = events.read(env, "p")
    assert [e["kind"] for e in got] == ["project_added", "question", "answer", "ignored"]


def test_report_state_validated(env):
    assert cli.main(["report", "--project", "p", "--strand", "a", "--state", "sleeping", "x"]) == 2
    assert cli.main(["report", "--project", "p", "--strand", "a", "--state", "running",
                     "--progress", "50", "x"]) == 0


def test_text_with_newlines_stored_verbatim(env):
    text = "line one\nline \"two\"\n\ttab \u00e4"
    assert cli.main(["notice", "--project", "p", "--strand", "a", "--level", "info",
                     "--title", "t", text]) == 0
    got, _ = events.read(env, "p")
    assert got[1]["text"] == text


def test_unregistered_project_exit_1(env):
    (env / "projects.json").unlink()
    assert cli.main(["start", "--project", "p", "--strand", "a", "--topic", "t", "x"]) == 1


def test_supervisor_strand_reserved(env, monkeypatch):
    args = ["report", "--project", "p", "--strand", "supervisor", "--state", "running", "x"]
    assert cli.main(args) == 2
    monkeypatch.setenv("SF_SOURCE", "supervisor")
    assert cli.main(args) == 0


def test_task_and_done(env):
    assert cli.main(["task", "--project", "p", "--strand", "a", "--id", "t1", "--why", "w", "Title"]) == 0
    assert cli.main(["task", "--project", "p", "--strand", "a", "--done", "t1"]) == 0
    got, _ = events.read(env, "p")
    assert [e["kind"] for e in got] == ["project_added", "task", "task_done"]


def test_strand_required(env):
    assert cli.main(["report", "--project", "p", "--state", "running", "x"]) == 2


def test_cli_without_home_exits_1(env, monkeypatch, capsys):
    def boom():
        raise RuntimeError("no home")
    monkeypatch.setattr(cli.Path, "home", staticmethod(boom))
    for argv in (["wake", "fast-forward"],
                 ["report", "--project", "p", "--strand", "a", "--state", "working", "hi"]):
        assert cli.main(argv) == 1
        assert capsys.readouterr().err.startswith("sf-status:")


def test_emit_rejects_server_strand(env, capsys):
    argv = ["report", "--project", "p", "--strand", "server", "--state", "working", "hi"]
    assert cli.main(argv) == 2
    assert "'server' is reserved" in capsys.readouterr().err


COMMIT = "abc1234"
HEAD = COMMIT + "0" * 33


def _lreq(strand="a", commit=COMMIT, step="build", branch="feature/x"):
    return ["local", "request", "--project", "p", "--strand", strand, "--step", step,
            "--branch", branch, "--commit", commit]


@pytest.fixture
def remote(monkeypatch):
    monkeypatch.setattr(effects, "git_remote_head", lambda folder, branch: HEAD)


def _kinds(env):
    got, _ = events.read(env, "p")
    return [e["kind"] for e in got]


def test_local_request_prints_id_and_writes_event(env, remote, capsys):
    assert cli.main(_lreq()) == 0
    assert capsys.readouterr().out.strip() == "a-l1"
    got, _ = events.read(env, "p")
    ev = [e for e in got if e["kind"] == "local_request"][0]
    assert (ev["step"], ev["branch"], ev["commit"]) == ("build", "feature/x", COMMIT)


@pytest.mark.parametrize("head", ["f" * 40, None])
def test_local_request_refuses_commit_not_on_remote(env, monkeypatch, capsys, head):
    monkeypatch.setattr(effects, "git_remote_head", lambda folder, branch: head)
    assert cli.main(_lreq()) == 1
    assert "feature/x" in capsys.readouterr().err
    assert "local_request" not in _kinds(env)


def test_local_request_second_open_refused(env, remote):
    assert cli.main(_lreq()) == 0
    assert cli.main(_lreq()) == 1
    assert _kinds(env).count("local_request") == 1


def test_local_request_after_failed_gets_l2(env, remote, capsys):
    cli.main(_lreq())
    assert cli.main(["local", "result", "--project", "p", "--id", "a-l1",
                     "--state", "failed", "boom"]) == 0
    capsys.readouterr()
    assert cli.main(_lreq()) == 0
    assert capsys.readouterr().out.strip() == "a-l2"


def test_local_request_rejects_reserved_strand(env, remote):
    assert cli.main(_lreq(strand="server")) == 2


def test_local_request_bad_commit_exit_2(env, remote, capsys):
    assert cli.main(_lreq(commit="x;y")) == 2
    assert "sf-status:" in capsys.readouterr().err


def test_local_pending_lists_open_oldest_first(env, remote, capsys):
    assert cli.main(["local", "pending", "--project", "p"]) == 0
    assert capsys.readouterr().out == ""
    cli.main(_lreq(strand="a"))
    cli.main(_lreq(strand="b", step="test"))
    cli.main(_lreq(strand="c"))
    cli.main(["local", "result", "--project", "p", "--id", "c-l1", "--state", "ok", "x"])
    capsys.readouterr()
    assert cli.main(["local", "pending", "--project", "p"]) == 0
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [r["id"] for r in rows] == ["a-l1", "b-l1"]
    assert rows[1]["strand"] == "b" and rows[1]["step"] == "test"
    assert {"branch", "commit", "time"} <= set(rows[0])


def test_local_pending_unregistered_exit_1(env):
    assert cli.main(["local", "pending", "--project", "nope"]) == 1


def test_local_result_unknown_id_exit_1(env):
    assert cli.main(["local", "result", "--project", "p", "--id", "a-l9",
                     "--state", "ok", "x"]) == 1


def test_local_result_twice_exit_1(env, remote):
    cli.main(_lreq())
    argv = ["local", "result", "--project", "p", "--id", "a-l1", "--state", "ok", "x"]
    assert cli.main(argv) == 0
    assert cli.main(argv) == 1
    assert _kinds(env).count("local_result") == 1


def test_local_result_ok_writes_strand_of_request(env, remote):
    cli.main(_lreq())
    assert cli.main(["local", "result", "--project", "p", "--id", "a-l1",
                     "--state", "ok", "all green"]) == 0
    got, _ = events.read(env, "p")
    ev = [e for e in got if e["kind"] == "local_result"][0]
    assert (ev["strand"], ev["request_id"], ev["state"], ev["text"]) == ("a", "a-l1", "ok", "all green")


def test_local_result_text_from_stdin(env, remote, monkeypatch):
    cli.main(_lreq())
    monkeypatch.setattr(sys, "stdin", io.StringIO("Build 42 ok\n"))
    assert cli.main(["local", "result", "--project", "p", "--id", "a-l1",
                     "--state", "ok", "-"]) == 0
    got, _ = events.read(env, "p")
    assert [e for e in got if e["kind"] == "local_result"][0]["text"] == "Build 42 ok"


def test_local_result_bad_state_exit_2(env):
    assert cli.main(["local", "result", "--project", "p", "--id", "a-l1",
                     "--state", "maybe", "x"]) == 2


def test_deliver_text_from_stdin(env, monkeypatch):
    seen = {}
    monkeypatch.setattr(launch, "deliver", lambda cfg, project, strand, text, wait_s=20, host=None: seen.update(text=text) or 0)
    monkeypatch.setattr(sys, "stdin", io.StringIO("Local step x ok: a; $(b) 'c'\n"))
    assert cli.main(["deliver", "--project", "p", "--strand", "a", "-"]) == 0
    assert seen["text"] == "Local step x ok: a; $(b) 'c'"
    assert cli.main(["deliver", "--project", "p", "--strand", "a", "plain"]) == 0
    assert seen["text"] == "plain"


def _notice(strand, title, when, env):
    from datetime import datetime
    events.append(env, "p", {"kind": "notice", "strand": strand, "level": "warning", "title": title,
                             "text": "x"}, datetime.fromisoformat(when))


def _recent_time():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def _shown(env):
    from sf_status import collect
    from datetime import datetime, timezone
    evs, _ = events.read(env, "p")
    return collect.shown_notices(evs, collect.cutoff_iso(datetime.now(timezone.utc).timestamp()))


def test_dismiss_by_time(env, capsys):
    t = _recent_time()
    _notice("a", "first", t, env)
    assert cli.main(["dismiss", "--project", "p", "--time", t[:19] + "Z"]) == 0
    assert capsys.readouterr().out.strip() == f"{t[:19]}Z first"
    assert _shown(env) == []
    got, _ = events.read(env, "p")
    assert [e["kind"] for e in got] == ["project_added", "notice", "dismiss"]
    assert cli.main(["dismiss", "--project", "p", "--time", t[:19] + "Z"]) == 1  # nothing left


def test_dismiss_by_time_ambiguous_needs_title(env, capsys):
    t = _recent_time()
    _notice("a", "one", t, env)
    _notice("b", "two", t, env)
    z = t[:19] + "Z"
    assert cli.main(["dismiss", "--project", "p", "--time", z]) == 2
    assert "add --title" in capsys.readouterr().err
    assert len(_shown(env)) == 2
    assert cli.main(["dismiss", "--project", "p", "--time", z, "--title", "two"]) == 0
    assert [n["title"] for n in _shown(env)] == ["one"]


def test_dismiss_two_notices_of_the_same_second_and_title(env):
    t = _recent_time()
    _notice("a", "one", t, env)
    _notice("b", "one", t, env)
    assert cli.main(["dismiss", "--project", "p", "--time", t[:19] + "Z", "--title", "one"]) == 0
    assert _shown(env) == []


def test_dismiss_by_strand_and_all(env):
    _notice("a", "one", _recent_time(), env)
    _notice("a", "two", _recent_time(), env)
    _notice("b", "three", _recent_time(), env)
    assert cli.main(["dismiss", "--project", "p", "--strand", "a"]) == 0
    assert [n["title"] for n in _shown(env)] == ["three"]
    assert cli.main(["dismiss", "--project", "p", "--strand", "a"]) == 1
    assert cli.main(["dismiss", "--project", "p", "--all"]) == 0
    assert _shown(env) == []
    assert cli.main(["dismiss", "--project", "p", "--all"]) == 1


def test_dismiss_records_who(env, monkeypatch):
    _notice("a", "one", _recent_time(), env)
    _notice("a", "two", _recent_time(), env)
    monkeypatch.setenv("SF_SOURCE", "supervisor")
    assert cli.main(["dismiss", "--project", "p", "--time", _shown(env)[0]["time"],
                     "--title", "one", "--by", "frank"]) == 0
    assert cli.main(["dismiss", "--project", "p", "--all"]) == 0
    got, _ = events.read(env, "p")
    assert [e.get("by") for e in got if e["kind"] == "dismiss"] == ["frank", "supervisor"]


def test_dismiss_nothing_matched_and_bad_args(env, capsys):
    assert cli.main(["dismiss", "--project", "p", "--time", "2020-01-01T00:00:00Z"]) == 1
    assert cli.main(["dismiss", "--project", "p", "--all", "--strand", "a"]) == 2
    assert cli.main(["dismiss", "--project", "p"]) == 2
    assert cli.main(["dismiss", "--project", "p", "--all", "--title", "t"]) == 2


def _attention(env, data):
    (env / "attention.json").write_text(json.dumps(data))


def test_attention_prints_digest(env, capsys):
    data = {"questions": [{"project": "p", "id": "a-1", "question": "Q"}], "tasks": [],
            "notices": [{"project": "q", "strand": "s", "time": "t", "level": "warning", "title": "W"}],
            "strands": []}
    _attention(env, data)
    assert cli.main(["attention"]) == 0
    assert json.loads(capsys.readouterr().out) == data


def test_attention_filters_by_project(env, capsys):
    _attention(env, {"questions": [], "tasks": [],
                     "notices": [{"project": "p", "title": "A"}, {"project": "q", "title": "B"}],
                     "strands": [{"project": "q", "strand": "s", "state": "waiting"}]})
    assert cli.main(["attention", "--project", "p"]) == 0
    assert json.loads(capsys.readouterr().out) == {"questions": [], "tasks": [],
                                                   "notices": [{"project": "p", "title": "A"}], "strands": []}


def test_attention_without_file_exit_1(env, capsys):
    assert cli.main(["attention"]) == 1
    assert "attention.json" in capsys.readouterr().err


def _releases(env, state="testing", line="release/2.0"):
    from pathlib import Path
    folder = Path(projects.load(env)[0].folder) / "planning"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "RELEASES.md").write_text(
        f"## Versions\n\n| version | line | state |\n| --- | --- | --- |\n| 2.0.0 | {line} | {state} |\n",
        encoding="utf-8")


def _backport(*extra):
    return cli.main(["backport", "--project", "p", "--version", "2.0.0", *extra])


def test_backport_exit_codes_and_output(env, monkeypatch, capsys):
    _releases(env)
    monkeypatch.setattr(effects, "git_cherry", lambda *a: ["abc123"])
    assert _backport() == 1
    out = capsys.readouterr().out.strip().splitlines()
    assert [json.loads(x) for x in out] == [{"version": "2.0.0", "line": "release/2.0", "commit": "abc123"}]
    monkeypatch.setattr(effects, "git_cherry", lambda *a: [])
    assert _backport() == 0
    assert capsys.readouterr().out == ""
    assert cli.main(["backport", "--project", "p", "--version", "9.9.9"]) == 2
    assert capsys.readouterr().err.startswith("sf-status: ")
    monkeypatch.setattr(effects, "git_cherry", lambda *a: None)
    assert _backport() == 2
    err = capsys.readouterr().err
    assert err.startswith("sf-status: ") and err.count("\n") == 1


def test_backport_ignores_state(env, monkeypatch, capsys):
    _releases(env, state="released")
    monkeypatch.setattr(effects, "git_cherry", lambda *a: ["abc123"])
    assert _backport() == 1


def test_backport_no_releases_file_exit_2(env, capsys):
    assert _backport() == 2
    assert capsys.readouterr().err.startswith("sf-status: ")


def _tickets_files(env, tickets, releases=None):
    from pathlib import Path
    folder = Path(projects.load(env)[0].folder) / "planning"
    folder.mkdir(parents=True, exist_ok=True)
    if tickets is not None:
        (folder / "TICKETS.md").write_text(
            "| nr | since | kind | rank | state | version | summary |\n| --- | --- | --- | --- | --- | --- | --- |\n"
            + tickets, encoding="utf-8")
    if releases is not None:
        (folder / "RELEASES.md").write_text(
            "## Versions\n\n| version | line | state | train |\n| --- | --- | --- | --- |\n" + releases,
            encoding="utf-8")


ROWS = ("| T-1 | 2026-01-01 | bug | high | new | 2.1.0 | a \"q\" |\n"
        "| T-2 | 2026-01-01 | bug | high | new | 2.2.0 | b |\n")
VERS = "| 2.1.0 | main | planned | 2026-12-01 |\n| 2.2.0 | main | planned | 2026-12-15 |\n"


def test_tickets_prints_json_lines(env, capsys):
    _tickets_files(env, ROWS)
    assert cli.main(["tickets"]) == 0
    out = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    assert [o["nr"] for o in out] == ["T-1", "T-2"]
    assert out[0]["project"] == "p" and out[0]["summary"] == 'a "q"' and out[0]["version"] == "2.1.0"
    assert cli.main(["tickets", "--project", "p"]) == 0
    assert len(capsys.readouterr().out.splitlines()) == 2


def test_tickets_train_filter(env, capsys):
    _tickets_files(env, ROWS, VERS)
    assert cli.main(["tickets", "--train", "2026-12-15"]) == 0
    assert [json.loads(x)["nr"] for x in capsys.readouterr().out.splitlines()] == ["T-2"]
    assert cli.main(["tickets", "--train", "2027-01-01"]) == 0
    assert capsys.readouterr().out == ""


def test_tickets_bad_date_exit_2(env, capsys):
    _tickets_files(env, ROWS, VERS)
    assert cli.main(["tickets", "--train", "12/15/2026"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("sf-status: ") and err.count("\n") == 1


def test_tickets_unknown_project_exit_1(env, capsys):
    assert cli.main(["tickets", "--project", "nope"]) == 1
    assert capsys.readouterr().err.startswith("sf-status: ")


def test_tickets_no_file_prints_nothing(env, capsys):
    assert cli.main(["tickets"]) == 0
    assert cli.main(["tickets", "--project", "p"]) == 0
    assert capsys.readouterr().out == ""


def _train_env(env, tmp_path, monkeypatch):
    folder = tmp_path / "repo"
    (folder / "planning").mkdir(parents=True, exist_ok=True)
    (folder / "planning" / "RELEASES.md").write_text(
        "## Versions\n\n| version | line | state |\n| --- | --- | --- |\n"
        "| 2.1.0 | feature/v2.0 | planned |\n| 3.0.0 | feature/v3.0 | planned |\n")
    old = projects.load(env)[0]
    projects.remove(env, "p")
    projects.add(env, projects.Project(name="p", title="P", folder=old.folder, supervisor=True,
                                               approval_quote="ok"))
    projects.update(env, "p", {"train": True})
    monkeypatch.setenv("SF_SOURCE", "supervisor")


def _tq(text="Release 2.1.0 or 3.0.0?", date="2026-12-01"):
    return ["train", "question", "--project", "p", "--date", date, "--background", "bg",
            "--recommendation", "2.1.0", text]


def test_train_question_ids_and_marker(env, tmp_path, monkeypatch, capsys):
    _train_env(env, tmp_path, monkeypatch)
    assert cli.main(_tq()) == 0
    assert capsys.readouterr().out.strip() == "train-2026-12-01"
    assert cli.main(_tq()) == 0
    assert capsys.readouterr().out.strip() == "train-2026-12-01-2"
    assert cli.main(_tq(date="2026-12-08")) == 0
    from sf_status import train
    q = train.load_marker(env)["p"]["questions"]
    assert q["train-2026-12-01"] == {"state": "open", "candidates": ["2.1.0", "3.0.0"]}
    ev = [e for e in events.read(env, "p")[0] if e["kind"] == "question"][0]
    assert ev["strand"] == "supervisor" and ev["id"] == "train-2026-12-01"


def test_train_question_must_name_every_candidate(env, tmp_path, monkeypatch, capsys):
    _train_env(env, tmp_path, monkeypatch)
    assert cli.main(_tq("Release 2.1.0 now?")) == 2
    assert "3.0.0" in capsys.readouterr().err
    assert not [e for e in events.read(env, "p")[0] if e["kind"] == "question"]


def test_train_question_needs_supervisor_source(env, tmp_path, monkeypatch):
    _train_env(env, tmp_path, monkeypatch)
    monkeypatch.delenv("SF_SOURCE")
    assert cli.main(_tq()) == 2
    assert not [e for e in events.read(env, "p")[0] if e["kind"] == "question"]


def test_train_question_refuses_bad_date_train_off_no_candidates(env, tmp_path, monkeypatch):
    _train_env(env, tmp_path, monkeypatch)
    assert cli.main(_tq(date="2026-13-45")) == 2
    projects.update(env, "p", {"train": False})
    assert cli.main(_tq()) == 1
    projects.update(env, "p", {"train": True})
    (tmp_path / "repo" / "planning" / "RELEASES.md").write_text(
        "## Versions\n\n| version | line | state |\n| - | - | - |\n")
    assert cli.main(_tq()) == 1


def test_start_order(env):
    assert cli.main(["start", "--project", "p", "--strand", "a", "--topic", "t", "--order", "2", "x"]) == 0
    assert cli.main(["start", "--project", "p", "--strand", "b", "--topic", "t", "x"]) == 0
    evs = [e for e in events.read(env, "p")[0] if e["kind"] == "start"]
    assert evs[0]["order"] == 2 and "order" not in evs[1]
    assert cli.main(["start", "--project", "p", "--strand", "c", "--topic", "t", "--order", "0", "x"]) == 2


# ---- Task 3: small commands, sources, first action wins ----------------------

def _t3_evs(env):
    return events.read(env, "p")[0]


def test_second_answer_ignored(env, capsys):
    cli.main(_q())
    assert cli.main(["answer", "--project", "p", "--id", "a-1", "first"]) == 0
    capsys.readouterr()
    assert cli.main(["answer", "--project", "p", "--id", "a-1", "--source", "page", "second"]) == 1
    err = capsys.readouterr().err
    assert err.startswith("sf-status:") and err.count("\n") == 1
    got = _t3_evs(env)
    last = got[-1]
    assert last["kind"] == "ignored" and last["target"] == "question:a-1" and last["source"] == "page"
    assert last["reason"] == "already answered" and last["strand"] == "server"
    assert [e["kind"] for e in got].count("answer") == 1


def test_answer_unknown_question_no_ignored(env):
    assert cli.main(["answer", "--project", "p", "--id", "a-9", "yes"]) == 1
    assert "ignored" not in _kinds(env)


def test_answer_source_stored_only_when_not_cli(env):
    cli.main(_q())
    assert cli.main(["answer", "--project", "p", "--id", "a-1", "--source", "watcher", "yes"]) == 0
    assert _t3_evs(env)[-1]["source"] == "watcher"
    cli.main(_q(nr="2"))
    assert cli.main(["answer", "--project", "p", "--id", "a-2", "--source", "cli", "yes"]) == 0
    assert "source" not in _t3_evs(env)[-1]


def test_source_invalid_refused(env):
    assert cli.main(["answer", "--project", "p", "--id", "a-1", "--source", "web", "x"]) == 2


def test_task_done_twice_ignored(env):
    cli.main(["task", "--project", "p", "--strand", "a", "--id", "t1", "--why", "w", "Title"])
    assert cli.main(["task", "--project", "p", "--strand", "a", "--done", "t1", "--source", "watcher"]) == 0
    assert _t3_evs(env)[-1]["source"] == "watcher"
    assert cli.main(["task", "--project", "p", "--strand", "a", "--done", "t1", "--source", "page"]) == 1
    last = _t3_evs(env)[-1]
    assert (last["kind"], last["target"], last["reason"], last["source"]) == (
        "ignored", "task:t1", "already done", "page")


def test_supervisor_task_can_be_done_by_human(env, monkeypatch):
    monkeypatch.setenv("SF_SOURCE", "supervisor")
    assert cli.main(["task", "--project", "p", "--strand", "supervisor", "--id", "t1", "--why", "w", "Title"]) == 0
    monkeypatch.delenv("SF_SOURCE")
    assert cli.main(["task", "--project", "p", "--strand", "supervisor", "--done", "t1", "--source", "page"]) == 0
    last = _t3_evs(env)[-1]
    assert (last["kind"], last["strand"], last["id"], last["source"]) == ("task_done", "supervisor", "t1", "page")


def test_supervisor_strand_still_reserved_for_unknown_task_done(env):
    assert cli.main(["task", "--project", "p", "--strand", "supervisor", "--done", "nope"]) == 2


def test_task_done_unknown_id_still_accepted(env):
    assert cli.main(["task", "--project", "p", "--strand", "a", "--done", "nope"]) == 0
    assert _t3_evs(env)[-1]["kind"] == "task_done"


def test_task_priority_and_link(env):
    assert cli.main(["task", "--project", "p", "--strand", "a", "--id", "t1", "--why", "w",
                     "--priority", "high", "--link", "https://example.org/a", "--link-text", "Open", "Title"]) == 0
    e = _t3_evs(env)[-1]
    assert (e["priority"], e["link"], e["link_text"]) == ("high", "https://example.org/a", "Open")
    assert cli.main(["task", "--project", "p", "--strand", "a", "--id", "t2", "--why", "w",
                     "--link", "http://example.org", "Title"]) == 2
    assert cli.main(["task", "--project", "p", "--strand", "a", "--id", "t3", "--why", "w",
                     "--priority", "urgent", "Title"]) == 2


def _mk_notice(env, strand="a"):
    cli.main(["notice", "--project", "p", "--strand", strand, "--level", "info", "--title", "t", "x"])
    return [e for e in _t3_evs(env) if e["kind"] == "notice"][-1]


def test_dismiss_twice_ignored(env):
    n = _mk_notice(env)
    args = ["dismiss", "--project", "p", "--time", n["time"], "--title", "t"]
    assert cli.main(args + ["--source", "watcher"]) == 0
    assert _t3_evs(env)[-1]["source"] == "watcher"
    assert cli.main(args + ["--source", "page"]) == 1
    last = _t3_evs(env)[-1]
    assert (last["kind"], last["target"], last["reason"], last["source"]) == (
        "ignored", f"notice:{n['time']}", "already dismissed", "page")


def test_dismiss_unknown_time_no_ignored(env):
    assert cli.main(["dismiss", "--project", "p", "--time", "2020-01-01T00:00:00Z"]) == 1
    assert "ignored" not in _kinds(env)


def test_ignored_helper_appends_and_returns_1(env, capsys):
    args = cli.build_parser().parse_args(["dismiss", "--project", "p", "--all"])
    assert cli._ignored(args, "review:s1:2", "page", "already decided") == 1
    e = _t3_evs(env)[-1]
    assert (e["kind"], e["strand"], e["target"], e["source"], e["reason"]) == (
        "ignored", "server", "review:s1:2", "page", "already decided")
    assert capsys.readouterr().err.startswith("sf-status:")


def test_note_board_only(env, capsys):
    assert cli.main(["note", "--project", "p", "--strand", "watcher", "Remember it"]) == 0
    e = _t3_evs(env)[-1]
    assert e["kind"] == "note" and e["text"] == "Remember it" and "to" not in e and "id" not in e


def test_note_to_supervisor_prints_id_and_wakes(env, capsys, monkeypatch):
    import re
    from datetime import datetime, timezone
    from sf_status import wake
    from sf_status.config import ServerConfig
    fixed = effects.now()  # ids are per second; a second boundary between the two notes broke the -2 check
    monkeypatch.setattr(effects, "now", lambda: fixed)
    repo = env.parents[2] / "repo-q"
    (repo / ".git" / "hooks").mkdir(parents=True)
    hook = repo / ".git" / "hooks" / "pre-push"
    hook.write_text("gitleaks\n")
    hook.chmod(0o755)
    projects.add(env, projects.Project(name="q", title="Q", folder=str(repo), supervisor=True,
                                         approval_quote="ok"))
    argv = ["note", "--project", "q", "--strand", "watcher", "--to", "supervisor", "Please look"]
    assert cli.main(argv) == 0
    out1 = capsys.readouterr().out.strip()
    assert re.fullmatch(r"n\d{14}", out1)
    assert cli.main(argv) == 0
    out2 = capsys.readouterr().out.strip()
    assert out2 == out1 + "-2"
    got = events.read(env, "q")[0]
    assert [e["id"] for e in got if e["kind"] == "note"] == [out1, out2]
    cfg = ServerConfig(enabled=True, state_dir=env, usage_report=False)
    q = [p for p in projects.load(env) if p.name == "q"]
    trig = wake.collect_triggers(cfg, q, env, datetime.now(timezone.utc))
    assert f"note:{out1}" in trig and f"note:{out2}" in trig


def test_note_to_supervisor_refused_without_supervisor(env, capsys):
    assert cli.main(["note", "--project", "p", "--strand", "watcher", "--to", "supervisor", "x"]) == 1
    assert capsys.readouterr().err.startswith("sf-status:")
    assert "note" not in _kinds(env)


def test_quota_set_and_clear(env):
    assert cli.main(["quota", "--project", "p", "--strand", "watcher", "70 percent left"]) == 0
    assert _t3_evs(env)[-1]["text"] == "70 percent left"
    assert cli.main(["quota", "--project", "p", "--strand", "watcher", "--clear"]) == 0
    e = _t3_evs(env)[-1]
    assert e["kind"] == "quota" and e["text"] == ""
    assert cli.main(["quota", "--project", "p", "--strand", "watcher"]) == 2
    assert cli.main(["quota", "--project", "p", "--strand", "watcher", "--clear", "x"]) == 2


def test_tomorrow_lines(env):
    assert cli.main(["tomorrow", "--project", "p", "--strand", "watcher", "one", "two"]) == 0
    assert _t3_evs(env)[-1]["lines"] == ["one", "two"]
    assert cli.main(["tomorrow", "--project", "p", "--strand", "watcher", *["x"] * 7]) == 2
    assert cli.main(["tomorrow", "--project", "p", "--strand", "watcher"]) == 2


def _t3_fu(extra=()):
    return ["follow-up", "--project", "p", "--strand", "s1", "--id", "fu-1", "--on", "done",
            "--who", "supervisor", "step-a", *extra]


def test_follow_up_refused_without_nudge(env, capsys):
    assert cli.main(_t3_fu()) == 1
    assert "follow-ups need server.nudge true" in capsys.readouterr().err
    assert "follow_up" not in _kinds(env)


def test_follow_up_with_nudge_and_duplicate(env, tmp_path):
    import json as _json
    (tmp_path / ".claude" / "software-factory.json").write_text(_json.dumps({"server": {"nudge": True}}))
    assert cli.main(_t3_fu()) == 0
    e = _t3_evs(env)[-1]
    assert (e["kind"], e["id"], e["on"], e["who"], e["step"], e["strand"]) == (
        "follow_up", "fu-1", "done", "supervisor", "step-a", "s1")
    assert cli.main(_t3_fu()) == 1
    assert _kinds(env).count("follow_up") == 1


def test_follow_up_step_is_free_text(env, tmp_path, capsys):
    import json as _json
    (tmp_path / ".claude" / "software-factory.json").write_text(_json.dumps({"server": {"nudge": True}}))
    step = "check the deploy on server-a"
    assert cli.main(["follow-up", "--project", "p", "--strand", "s1", "--id", "fu-1", "--on", "done",
                     "--who", "human", step]) == 0
    assert _t3_evs(env)[-1]["step"] == step
    for bad in ("x" * 201, "a\nb", "  "):
        assert cli.main(["follow-up", "--project", "p", "--strand", "s1", "--id", "fu-2", "--on", "done",
                         "--who", "human", bad]) == 2


def test_local_result_is_passed_on_to_the_strands_workbench(env, remote, monkeypatch):
    from sf_status import launch
    got = []
    monkeypatch.setattr(launch, "mirror_local_result", lambda *a: got.append(a[2:]))
    cli.main(_lreq())
    assert cli.main(["local", "result", "--project", "p", "--id", "a-l1", "--state", "ok", "fine"]) == 0
    assert got == [("a", "a-l1", "ok", "fine")]


def test_machines_cmd_missing_file(env, capsys):
    assert cli.main(["maschinen"]) == 1
    assert "no machines.json yet (strand_view off or no run)" in capsys.readouterr().err


def test_machines_cmd_text_and_json(env, capsys):
    data = {"v": 1, "time": "2026-11-22T11:58:00Z", "subscription": None,
            "hosts": [{"name": "server-a", "role": "main", "mem_total_gb": 16.0, "mem_used_gb": 9.4,
                       "cpu_pct": 38, "other_gb": 9.4, "strands": []}]}
    (env / "machines.json").write_text(json.dumps(data), encoding="utf-8")
    assert cli.main(["maschinen"]) == 0
    assert capsys.readouterr().out.startswith("server-a  RAM 9.4/16 GB")
    assert cli.main(["maschinen", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == data
