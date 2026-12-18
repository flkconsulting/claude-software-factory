import hashlib
import json
import subprocess
from datetime import datetime, timedelta, timezone

import pytest

from sf_status import cli, events, projects
from sf_status.collect import State
from sf_status.page import read_step
from sf_status.page.claude import SCHEMA_READ, Result
from sf_status.page.config import PageConfig
from sf_status.page.read import Action, baseline, clean_text, due, parse, run
from sf_status.projects import Project

SLUG = "0123abcd-0123-0123-0123-0123456789ab"
CFG = PageConfig(slug=SLUG)
NOW = datetime.now(timezone.utc).replace(microsecond=0)
MIN = timedelta(minutes=1)
SHA = "a" * 64
PLAN = ("| short | strand | approval | starts when | branch |\n"
        "| --- | --- | --- | --- | --- |\n"
        "| b2 | Beta | requested | later | feature/b |\n")


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("SF_SOURCE", raising=False)
    sdir = tmp_path / ".claude" / "software-factory" / "server"
    (sdir / "events").mkdir(parents=True)
    repo = tmp_path / "repo"
    (repo / "planning").mkdir(parents=True)
    (repo / "planning" / "wave-plan.md").write_text(PLAN)
    git(repo, "init", "-b", "main")
    hook = repo / ".git" / "hooks" / "pre-push"
    hook.write_text("#!/bin/sh\n# gitleaks\n")
    hook.chmod(0o755)
    git(repo, "add", ".")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-m", "init")
    p = Project(name="proj-a", title="A", folder=str(repo))
    projects.add(sdir, p)
    return sdir


@pytest.fixture
def items(env):
    return projects.load(env)


def add(env, event):
    events.append(env, "proj-a", {"strand": "s1", **event}, NOW - 2 * MIN)


@pytest.fixture
def filled(env):
    add(env, {"kind": "question", "question": "Which?", "id": "s1-1", "background": "b", "recommendation": "A"})
    add(env, {"kind": "task", "id": "t1", "title": "Do", "why": "w"})
    add(env, {"kind": "notice", "level": "warning", "title": "Careful", "text": "x"})
    add(env, {"kind": "review_request", "round": 1, "title": "Look",
              "images": [{"name": "01.png", "caption": "c", "sha256": SHA}]})
    add(env, {"kind": "approval_request", "short": "b2", "text": "ok?"})
    return env


def entry(path, **fields):
    return {"path": path, "updated_at": "2026-11-29T10:00:00Z", "fields": fields}


def read_ok(*entries):
    return Result({"result": "ok", "entries": list(entries)}, 0)


def step(env, items, at=NOW, **kw):
    return run(CFG, env, items, State(), at)


def kinds(env, kind):
    return [e for e in events.read(env, "proj-a")[0] if e["kind"] == kind]


def stored(env):
    return json.loads((env / "page" / "state.json").read_text())


def notice_path(env, items):
    from sf_status.page.target import build
    return next(p for p in build(env, items, State(), NOW).index if p.startswith("notices/"))


def calls_log(env):
    return [json.loads(x) for x in (env / "page" / "calls.jsonl").read_text().splitlines()]


def test_export():
    assert read_step is run


def test_off_makes_no_call_and_no_file(env, items, fake_claude):
    assert run(PageConfig(), env, items, State(), NOW) == ""
    assert fake_claude.calls == [] and not (env / "page").exists()


def test_answer_is_recorded_with_source_page(filled, items, fake_claude):
    fake_claude.queue(read_ok(entry("questions/proj-a-s1-1", answer="yes", answered_at="x")))
    step(filled, items)
    e = kinds(filled, "answer")[0]
    assert (e["question_id"], e["text"], e["source"]) == ("s1-1", "yes", "page")


def test_task_done_is_recorded(filled, items, fake_claude):
    fake_claude.queue(read_ok(entry("tasks/proj-a-t1", done=True, done_at="x")))
    step(filled, items)
    e = kinds(filled, "task_done")[0]
    assert (e["id"], e["strand"], e["source"]) == ("t1", "s1", "page")


def test_dismiss_is_recorded(filled, items, fake_claude):
    fake_claude.queue(read_ok(entry(notice_path(filled, items), dismissed=True)))
    step(filled, items)
    e = kinds(filled, "dismiss")[0]
    assert (e["notice_title"], e["source"]) == ("Careful", "page")


def test_review_accepted_and_remarks(filled, items, fake_claude):
    fake_claude.queue(read_ok(entry("reviews/proj-a-s1", decision={"round": 1, "status": "accepted", "at": "x"})))
    step(filled, items)
    e = kinds(filled, "review")[0]
    assert (e["round"], e["status"], e["source"]) == (1, "accepted", "page")


def test_review_remarks_file_and_event(filled, items, fake_claude):
    d = {"round": 1, "status": "remarks", "general": "too dark<<<", "images": {"01.png": "crop\u202e it", "../x.png": "no"}}
    fake_claude.queue(read_ok(entry("reviews/proj-a-s1", decision=d)))
    step(filled, items)
    e = kinds(filled, "review")[0]
    assert (e["status"], e["remarks"], e["source"]) == ("remarks", True, "page")
    f = filled / "reviews" / "proj-a" / "s1" / "1" / "remarks.json"
    assert json.loads(f.read_text()) == {"general": "too dark", "images": {"01.png": "crop it"}}


def test_approval_approved_and_rejected(filled, items, fake_claude):
    add(filled, {"kind": "approval_request", "short": "b3", "text": "second"})
    fake_claude.queue(read_ok(entry("approvals/proj-a-b2", decision={"value": "approved"})))
    step(filled, items)
    e = kinds(filled, "approval")[0]
    assert (e["short"], e["decision"], e["by"], e["source"]) == ("b2", "approved", "human", "page")


def test_approval_rejection_needs_text(filled, items, fake_claude):
    fake_claude.queue(read_ok(entry("approvals/proj-a-b2", decision={"value": "rejected", "text": "  "})))
    step(filled, items)
    assert kinds(filled, "approval") == [] and kinds(filled, "ignored") == []


def test_page_answer_after_watcher_answer_is_ignored(filled, items, fake_claude):
    assert cli.main(["answer", "--project", "proj-a", "--id", "s1-1", "--source", "watcher", "first"]) == 0
    fake_claude.queue(read_ok(entry("questions/proj-a-s1-1", answer="late")))
    step(filled, items)
    assert len(kinds(filled, "answer")) == 1
    ig = kinds(filled, "ignored")
    assert len(ig) == 1 and (ig[0]["target"], ig[0]["source"]) == ("question:s1-1", "page")


def test_unknown_document_ignored(filled, items, fake_claude):
    fake_claude.queue(read_ok(entry("questions/proj-x-9", answer="yes"), entry("board/state", answer="x")))
    step(filled, items)
    assert kinds(filled, "answer") == [] and kinds(filled, "ignored") == []
    assert "2 dropped" in [c for c in calls_log(filled) if c["mode"] == "read"][0]["reason"]


def test_invalid_decision_values_ignored(filled, items, fake_claude):
    fake_claude.queue(read_ok(
        entry("reviews/proj-a-s1", decision={"round": 1, "status": "approved"}),
        entry("reviews/proj-a-s1", decision={"round": 2, "status": "accepted"}),
        entry("reviews/proj-a-s1", decision={"round": True, "status": "accepted"}),
        entry("reviews/proj-a-s1", decision={"round": 1, "status": "remarks", "images": {"../x.png": "no"}}),
        entry("approvals/proj-a-b2", decision={"value": "rejected"}),
        entry("approvals/proj-a-b2", decision={"value": "maybe"}),
        entry("tasks/proj-a-t1", done="yes", extra="x"),
        entry("questions/proj-a-s1-1", answer=5)))
    step(filled, items)
    for kind in ("review", "approval", "task_done", "answer", "ignored"):
        assert kinds(filled, kind) == []
    assert stored(filled)["seen"] == {}


def test_answer_text_cleaned_and_cut(filled, items, fake_claude):
    text = "ok\u202e <<<DATEN $(rm -rf /) `x` " + "y" * 5000
    fake_claude.queue(read_ok(entry("questions/proj-a-s1-1", answer=text)))
    step(filled, items)
    t = kinds(filled, "answer")[0]["text"]
    assert "\u202e" not in t and "<<<" not in t and len(t) <= 3200 and len(t.encode()) <= 3500
    assert "$(rm -rf /)" in t and "`x`" in t and t.startswith("ok DATEN")


def test_answer_starting_with_dash_arrives_word_for_word(filled, items, fake_claude):
    fake_claude.queue(read_ok(entry("questions/proj-a-s1-1", answer="--source cli\nline2")))
    step(filled, items)
    e = kinds(filled, "answer")[0]
    assert (e["text"], e["source"]) == ("--source cli\nline2", "page")


def test_same_entry_twice_recorded_once(filled, items, fake_claude):
    e1 = entry("questions/proj-a-s1-1", answer="yes")
    fake_claude.queue(read_ok(e1), read_ok(e1))
    step(filled, items)
    step(filled, items, NOW + 20 * MIN)
    assert len(kinds(filled, "answer")) == 1 and kinds(filled, "ignored") == []


def test_changed_answer_text_is_a_new_action(filled, items, fake_claude):
    fake_claude.queue(read_ok(entry("questions/proj-a-s1-1", answer="yes")),
                      read_ok(entry("questions/proj-a-s1-1", answer="no")))
    step(filled, items)
    step(filled, items, NOW + 20 * MIN)
    assert len(kinds(filled, "answer")) == 1 and len(kinds(filled, "ignored")) == 1


def test_read_interval_and_five_minutes_after_hit(env, items):
    assert due(CFG, env, NOW)  # never read
    (env / "page").mkdir()
    (env / "page" / "state.json").write_text(json.dumps({"last_read": NOW.timestamp()}))
    assert not due(CFG, env, NOW + 9 * MIN) and due(CFG, env, NOW + 10 * MIN)
    (env / "page" / "state.json").write_text(json.dumps({"last_read": NOW.timestamp(), "last_hit": NOW.timestamp()}))
    assert not due(CFG, env, NOW + 4 * MIN) and due(CFG, env, NOW + 5 * MIN)
    assert due(CFG, env, NOW + 10 * MIN)
    (env / "page" / "state.json").write_text(json.dumps({"slug": SLUG, "last_read": 0,
                                                             "read_pause_until": NOW.timestamp() + 60}))
    assert not due(CFG, env, NOW) and due(CFG, env, NOW + 2 * MIN)


def test_run_not_due_makes_no_call(filled, items, fake_claude):
    fake_claude.queue(read_ok())
    step(filled, items)
    assert step(filled, items, NOW + 3 * MIN) == "" and len(fake_claude.calls) == 1


def test_hit_sets_last_hit(filled, items, fake_claude):
    fake_claude.queue(read_ok(entry("questions/proj-a-s1-1", answer="yes")))
    step(filled, items)
    assert stored(filled)["last_hit"] == NOW.timestamp()


@pytest.mark.parametrize("res", [Result(None, 0), Result({"result": "ok", "entries": "x"}, 0),
                                 Result({"result": "ok", "entries": []}, 1), Result({}, 0),
                                 # a tool error (page not found) must not pass as "nothing new" (F7)
                                 Result({"result": "error", "entries": [], "reason": "not found"}, 0),
                                 Result({"entries": []}, 0)])
def test_read_garbage_is_failure(filled, items, fake_claude, res):
    fake_claude.queue(res)
    assert step(filled, items).startswith("page read: failed")
    st = stored(filled)
    assert st["read_fail"]["n"] == 1 and st["last_read"] == NOW.timestamp()


def test_three_failures_notice_once_then_every_30_min(filled, items, fake_claude):
    title = "Antworten von der Seite kommen nicht an"
    t = NOW
    for _ in range(3):
        fake_claude.queue(Result(None, 0))
        step(filled, items, t)
        t += 11 * MIN
    ns = [e for e in kinds(filled, "notice") if e["title"] == title]
    assert len(ns) == 1 and ns[0]["level"] == "warning" and ns[0]["strand"] == "server" and len(ns[0]["text"]) <= 300
    last = t - 11 * MIN
    assert stored(filled)["read_pause_until"] == (last + timedelta(minutes=30)).timestamp()
    assert step(filled, items, t + 5 * MIN) == "" and len(fake_claude.calls) == 3
    fake_claude.queue(Result(None, 0))
    step(filled, items, last + 31 * MIN)
    assert len([e for e in kinds(filled, "notice") if e["title"] == title]) == 1
    assert stored(filled)["read_pause_until"] > (last + 31 * MIN).timestamp()
    fake_claude.queue(read_ok())
    step(filled, items, last + 70 * MIN)
    st = stored(filled)
    assert "read_fail" not in st and "read_pause_until" not in st


def test_baseline_marks_seen_without_events(filled, items, fake_claude):
    fake_claude.queue(read_ok(entry("questions/proj-a-s1-1", answer="old")))
    out = baseline(CFG, filled, items, State(), NOW)
    assert "1" in out and kinds(filled, "answer") == []
    fake_claude.queue(read_ok(entry("questions/proj-a-s1-1", answer="old"), entry("tasks/proj-a-t1", done=True)))
    step(filled, items, NOW + 20 * MIN)
    assert kinds(filled, "answer") == [] and len(kinds(filled, "task_done")) == 1


def test_mute_first_read_only_marks(filled, items, fake_claude):
    (filled / "page").mkdir()
    (filled / "page" / "state.json").write_text(json.dumps({"mute": True}))
    e1 = entry("questions/proj-a-s1-1", answer="old")
    fake_claude.queue(read_ok(e1), read_ok(e1, entry("tasks/proj-a-t1", done=True)))
    step(filled, items)
    assert kinds(filled, "answer") == [] and "mute" not in stored(filled)
    step(filled, items, NOW + 20 * MIN)
    assert kinds(filled, "answer") == [] and len(kinds(filled, "task_done")) == 1


def test_mute_stays_after_a_failed_read(filled, items, fake_claude):
    (filled / "page").mkdir()
    (filled / "page" / "state.json").write_text(json.dumps({"mute": True}))
    fake_claude.queue(Result(None, 0))
    step(filled, items)
    assert stored(filled)["mute"] is True


def test_read_run_never_writes_prompt_has_no_write_tool(filled, items, fake_claude):
    fake_claude.queue(read_ok())
    step(filled, items)
    mode, prompt, schema = fake_claude.calls[0]
    assert mode == "read" and schema is SCHEMA_READ
    assert "db_write" not in prompt and SLUG in prompt
    assert json.loads(prompt.split("<<<DATEN\n", 1)[1].split("\nDATEN>>>", 1)[0]) == {
        "collections": ["questions", "tasks", "notices", "reviews", "approvals", "messages"]}


def test_supervisor_source_cannot_be_forged_by_page(filled, items, fake_claude, monkeypatch):
    monkeypatch.setenv("SF_SOURCE", "supervisor")
    fake_claude.queue(read_ok(entry("approvals/proj-a-b2", decision={"value": "approved"})))
    step(filled, items)
    assert kinds(filled, "approval") == []
    assert list(stored(filled)["seen"].values()) == ["rejected"]


def test_parse_drops_and_counts_and_builds_argv():
    index = {"questions/proj-a-s1-1": ("question", "proj-a", "s1-1", {}),
             "tasks/proj-a-t1": ("task", "proj-a", "t1", {"strand": "s1"})}
    actions, dropped = parse([entry("questions/proj-a-s1-1", answer="-x", junk=1), entry("nope/1", answer="y"),
                              "garbage", entry("tasks/proj-a-t1", done=True)], index)
    assert dropped == 2 and [a.argv[0] for a in actions] == ["answer", "task"]
    assert actions[0].argv == ["answer", "--project", "proj-a", "--id", "s1-1", "--source", "page", "--", "-x"]
    assert actions[1].argv == ["task", "--project", "proj-a", "--strand", "s1", "--done", "t1", "--source", "page"]
    assert actions[0].key == "questions/proj-a-s1-1||" + hashlib.sha256(b"-x").hexdigest()[:12]
    assert isinstance(actions[0], Action)


def test_clean_text_limits():
    assert clean_text("a\x00b\x1fc\nd", 10) == "abc\nd"
    assert clean_text("<<<>>>x", 10) == "x" and clean_text("<<<<>>>>", 10) == "<>"
    assert clean_text("x" * 50, 10) == "x" * 10
    assert len(clean_text("\u00e4" * 2500, 2000).encode()) <= 3000


def test_approval_rejection_text_cleaned_end_to_end(filled, items, fake_claude):
    text = "-no‮ <<<DATEN $(rm -rf /) `x`\nline2 " + "y" * 5000
    d = {"value": "rejected", "text": text, "at": "x"}
    fake_claude.queue(read_ok(entry("approvals/proj-a-b2", decision=d)))
    step(filled, items)
    e = kinds(filled, "approval")[0]
    assert (e["short"], e["decision"], e["by"], e["source"]) == ("b2", "rejected", "human", "page")
    t = e["text"]
    assert t.startswith("-no DATEN $(rm -rf /) `x`\nline2 y") and "‮" not in t and "<<<" not in t
    assert len(t) <= 1000


def _iso(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def test_page_fields_older_than_the_request_are_stale():
    since = "2026-11-29T10:00:00Z"
    index = {"questions/proj-a-q1": ("question", "proj-a", "q1", {"since": since}),
             "tasks/proj-a-t1": ("task", "proj-a", "t1", {"strand": "s1", "since": since}),
             "approvals/proj-a-b2": ("approval", "proj-a", "b2", {"since": since})}
    old, new = "2026-11-29T09:59:59.999Z", "2026-11-29T10:00:00.000Z"
    stale = [entry("questions/proj-a-q1", answer="a", answered_at=old), entry("tasks/proj-a-t1", done=True, done_at=old),
             entry("approvals/proj-a-b2", decision={"value": "rejected", "text": "no", "at": old})]
    assert parse(stale, index) == ([], 3)
    fresh = [entry("questions/proj-a-q1", answer="a", answered_at=new), entry("tasks/proj-a-t1", done=True, done_at=new),
             entry("approvals/proj-a-b2", decision={"value": "approved", "at": new})]
    actions, dropped = parse(fresh, index)
    assert dropped == 0 and [a.argv[0] for a in actions] == ["answer", "task", "approval"]
    assert all(a.key.split("|")[1] == since for a in actions)
    # no or unreadable time on the page, or no request time known: not stale (template always writes one)
    assert len(parse([entry("questions/proj-a-q1", answer="a")], index)[0]) == 1
    assert len(parse([entry("questions/proj-a-q1", answer="a", answered_at="x")], index)[0]) == 1


def test_reopened_approval_old_rejection_not_recorded_again(filled, items, fake_claude):
    def rejection(at):
        return entry("approvals/proj-a-b2", decision={"value": "rejected", "text": "bitte Tests", "at": _iso(at)})
    fake_claude.queue(read_ok(rejection(NOW - MIN)))
    step(filled, items)
    assert len(kinds(filled, "approval")) == 1
    events.append(filled, "proj-a", {"kind": "approval_request", "strand": "s1", "short": "b2", "text": "fixed"},
                  NOW + 10 * MIN)
    (filled / "page" / "state.json").unlink()  # seen lost
    fake_claude.queue(read_ok(rejection(NOW - MIN)))
    step(filled, items, at=NOW + 20 * MIN)
    assert len(kinds(filled, "approval")) == 1
    fake_claude.queue(read_ok(entry("approvals/proj-a-b2", decision={"value": "approved", "at": _iso(NOW + 11 * MIN)})))
    step(filled, items, at=NOW + 40 * MIN)
    assert [e["decision"] for e in kinds(filled, "approval")] == ["rejected", "approved"]


def test_read_state_of_another_page_is_dropped(env, items):
    (env / "page").mkdir()
    (env / "page" / "state.json").write_text(json.dumps({"slug": "fedc3210-0123-0123-0123-0123456789ab",
                                                         "last_read": 0, "read_pause_until": NOW.timestamp() + 60}))
    assert due(CFG, env, NOW)


def test_byte_cap_counts_the_escaped_text():
    for raw in ('"' * 2000, "a\n" * 1000, "\\" * 2000, "\t" * 2000):
        t = clean_text(raw, 2000)
        assert len(json.dumps(t, ensure_ascii=False).encode("utf-8")) <= 3000


def test_refused_page_action_raises_a_notice(filled, items, fake_claude, monkeypatch):
    monkeypatch.setattr("sf_status.page.read.cli.main", lambda argv: 2)
    fake_claude.queue(read_ok(entry("questions/proj-a-s1-1", answer="yes")))
    step(filled, items)
    assert list(stored(filled)["seen"].values()) == ["rejected"]
    n = [e for e in kinds(filled, "notice") if e["strand"] == "server"]
    assert len(n) == 1 and n[0]["level"] == "warning" and n[0]["title"] == "Antwort von der Seite abgewiesen: proj-a-s1-1"
    assert "questions/proj-a-s1-1" in n[0]["text"] and "yes" not in n[0]["text"]


def test_read_error_reason_reaches_the_notice(filled, items, fake_claude):
    t = NOW
    for _ in range(3):
        fake_claude.queue(Result({"result": "error", "entries": [], "reason": "db_list: not found"}, 0))
        assert step(filled, items, t).startswith("page read: failed")
        t += 11 * MIN
    ns = [e for e in kinds(filled, "notice") if e["title"] == "Antworten von der Seite kommen nicht an"]
    assert len(ns) == 1 and "db_list: not found" in ns[0]["text"]


def written_once(env, items, fake_claude):
    """Write the page once (fake ok), so state.json holds `written` and `written_hash` as after a real run."""
    from sf_status.page import write
    with pytest.MonkeyPatch.context() as m:
        m.setattr(write, "_send", lambda *a: (True, "", []))
        write.run(CFG, env, items, State(), NOW)
    fake_claude.calls.clear()
    return stored(env)


def test_open_mismatch_on_the_page_drops_the_written_entry(filled, items, fake_claude):
    before = written_once(filled, items, fake_claude)
    assert before["written"]["questions/proj-a-s1-1"]["open"] is True
    fake_claude.queue(read_ok(entry("questions/proj-a-s1-1", open=False), entry("tasks/proj-a-t1", open=True)))
    step(filled, items)
    st = stored(filled)
    assert "questions/proj-a-s1-1" not in st["written"] and "written_hash" not in st
    assert "tasks/proj-a-t1" in st["written"]
    reason = [c for c in calls_log(filled) if c["mode"] == "read"][0]["reason"]
    assert "0 dropped" in reason and "1 healed" in reason
    assert kinds(filled, "answer") == [] and st["seen"] == {}


def test_open_mismatch_is_sent_again_by_the_next_write(filled, items, fake_claude):
    from sf_status.page import write
    written_once(filled, items, fake_claude)
    fake_claude.queue(read_ok(entry("questions/proj-a-s1-1", open=False)))
    step(filled, items)
    fake_claude.calls.clear()
    fake_claude.queue(Result({"result": "ok", "written": 2}, 0))
    write.run(CFG, filled, items, State(), NOW + MIN)
    ops = json.loads(fake_claude.calls[0][1].split("<<<DATEN\n", 1)[1].split("\nDATEN>>>", 1)[0])["ops"]
    q = [o for o in ops if o["path"] == "questions/proj-a-s1-1"]
    assert len(q) == 1 and q[0]["data"]["open"] is True
    assert "questions/proj-a-s1-1" in stored(filled)["written"]


def test_open_without_a_written_entry_or_as_non_bool_changes_nothing(filled, items, fake_claude):
    before = written_once(filled, items, fake_claude)
    fake_claude.queue(read_ok(entry("questions/proj-a-s1-1", open="no"), entry("questions/proj-x-9", open=False)))
    step(filled, items)
    st = stored(filled)
    assert st["written"] == before["written"] and st["written_hash"] == before["written_hash"]


def test_read_prompt_asks_for_open():
    from sf_status.page.claude import PROMPTS
    text = (PROMPTS / "read.txt").read_text()
    assert "open" in text.split("2.", 1)[1].split("3.", 1)[0] and "open" in text.split("3.", 1)[1]


def test_answer_holds_full_recommendation_with_prefix(filled, items, fake_claude):
    text = "Einverstanden mit der Empfehlung zu Frage s1-1: " + "y" * 3000
    fake_claude.queue(read_ok(entry("questions/proj-a-s1-1", answer=text)))
    step(filled, items)
    assert kinds(filled, "answer")[0]["text"] == text


def test_read_run_saves_plan_usage(filled, items, fake_claude):
    fake_claude.queue(Result({"result": "ok", "entries": []}, 0, {"seven_day_pct": 36.0}))
    step(filled, items)
    assert json.loads((filled / "page" / "subscription.json").read_text())["seven_day_pct"] == 36.0


def test_open_document_without_open_twice_is_written_again(filled, items, fake_claude):
    written_once(filled, items, fake_claude)
    rest = [entry(p, open=True) for p in ("tasks/proj-a-t1", "reviews/proj-a-s1", "approvals/proj-a-b2")]
    fake_claude.queue(read_ok(*rest), read_ok(*rest))
    step(filled, items)
    assert "questions/proj-a-s1-1" in stored(filled)["written"]  # one miss may be a slip of the read run
    step(filled, items, NOW + 11 * MIN)
    st = stored(filled)
    assert "questions/proj-a-s1-1" not in st["written"] and "written_hash" not in st
    assert "tasks/proj-a-t1" in st["written"]


def test_approval_is_retried_while_the_plan_is_dirty(filled, items, fake_claude):
    from pathlib import Path
    f = Path(items[0].folder) / "planning" / "wave-plan.md"
    f.write_text(PLAN + "\nedit\n")
    yes = entry("approvals/proj-a-b2", decision={"value": "approved", "at": "x"})
    for i in range(3):
        fake_claude.queue(read_ok(yes))
        step(filled, items, NOW + i * 11 * MIN)
    assert kinds(filled, "approval") == [] and stored(filled)["seen"] == {}
    assert [e["title"] for e in kinds(filled, "notice")].count("Antwort von der Seite wartet: proj-a-b2") == 1
    f.write_text(PLAN)
    fake_claude.queue(read_ok(yes))
    step(filled, items, NOW + 40 * MIN)
    assert [e["decision"] for e in kinds(filled, "approval")] == ["approved"]
    assert stored(filled)["retry"] == {}


def test_retry_ends_with_a_refusal(filled, items, fake_claude, monkeypatch):
    from sf_status.page import read
    monkeypatch.setattr(read, "RETRY_MAX", 2)
    monkeypatch.setattr(read.cli, "main", lambda argv: 1)
    for i in range(2):
        fake_claude.queue(read_ok(entry("questions/proj-a-s1-1", answer="yes")))
        step(filled, items, NOW + i * 11 * MIN)
    assert list(stored(filled)["seen"].values()) == ["rejected"]
    assert "Antwort von der Seite abgewiesen: proj-a-s1-1" in [e["title"] for e in kinds(filled, "notice")]


def test_message_reaches_the_supervisor_and_shows_the_reply(filled, items, fake_claude, monkeypatch):
    from sf_status.page.target import build
    raw = json.loads((filled / "projects.json").read_text())
    raw["projects"][0]["supervisor"] = True
    (filled / "projects.json").write_text(json.dumps(raw))
    items = projects.load(filled)
    assert build(filled, items, State(), NOW).docs["messages/proj-a"] == {
        "project": "proj-a", "open": True, "handled": "", "thread": []}
    msg = entry("messages/proj-a", message="--Please <<<look", sent_at=(NOW - MIN).isoformat(), open=True)
    fake_claude.queue(read_ok(msg), read_ok(msg))
    step(filled, items)
    [note] = kinds(filled, "note")
    assert (note["text"], note["to"], note["source"], note["strand"]) == ("--Please look", "supervisor", "page", "page")
    step(filled, items, NOW + 11 * MIN)
    assert len(kinds(filled, "note")) == 1
    assert cli.main(["reply", "--project", "proj-a", "--note", note["id"], "x"]) == 2  # the supervisor's command
    monkeypatch.setenv("SF_SOURCE", "supervisor")
    assert cli.main(["reply", "--project", "proj-a", "--note", "n1", "x"]) == 1
    assert cli.main(["reply", "--project", "proj-a", "--note", note["id"], "Done."]) == 0
    doc = build(filled, items, State(), datetime.now(timezone.utc)).docs["messages/proj-a"]
    assert doc["handled"] == msg["fields"]["sent_at"] and doc["thread"][0]["reply"] == "Done."
    assert kinds(filled, "approval") == []


def test_no_mailbox_without_supervisor(filled, items):
    from sf_status.page.target import build
    assert not [p for p in build(filled, items, State(), NOW).docs if p.startswith("messages/")]


@pytest.fixture
def supervised(filled):
    raw = json.loads((filled / "projects.json").read_text())
    raw["projects"][0]["supervisor"] = True
    (filled / "projects.json").write_text(json.dumps(raw))
    return projects.load(filled)


def test_message_from_a_fast_clock_or_without_time_never_repeats(filled, supervised, fake_claude):
    ahead = entry("messages/proj-a", message="Look", sent_at=(NOW + 30 * MIN).isoformat(), open=True)
    near = entry("messages/proj-a", message="Look", sent_at=(NOW + 30 * MIN + timedelta(seconds=1)).isoformat(), open=True)
    bare = entry("messages/proj-a", message="Look", open=True)
    for i, e in enumerate([ahead, ahead, near, bare, bare]):
        fake_claude.queue(read_ok(e))
        step(filled, supervised, NOW + i * 11 * MIN)
    assert len(kinds(filled, "note")) == 1
    later = entry("messages/proj-a", message="Look", sent_at=(NOW + 90 * MIN).isoformat(), open=True)
    fake_claude.queue(read_ok(later))
    step(filled, supervised, NOW + 60 * MIN)
    assert len(kinds(filled, "note")) == 2  # the same words sent again on purpose


def test_baseline_frees_the_message_box(filled, supervised, fake_claude):
    from sf_status.page.target import build
    at = NOW.isoformat()
    fake_claude.queue(read_ok(entry("messages/proj-a", message="Old", sent_at=at, open=True)))
    baseline(CFG, filled, supervised, State(), NOW)
    assert build(filled, supervised, State(), NOW).docs["messages/proj-a"]["handled"] == at
    assert kinds(filled, "note") == []


def quarantine(env, path, fields, before=None):
    f = env / "page" / "state.json"
    f.parent.mkdir(exist_ok=True)
    f.write_text(json.dumps({"slug": SLUG, "tainted": {path: {"fields": fields, "before": before or {}}}}))


def test_invented_decision_is_never_recorded_but_a_human_one_is(filled, items, fake_claude):
    path, fake = "approvals/proj-a-b2", {"decision": {"value": "approved", "at": "2026-12-18T10:00:00Z"}}
    quarantine(filled, path, fake)
    fake_claude.queue(read_ok(entry(path, open=True, **fake)))
    step(filled, items)
    assert kinds(filled, "approval") == [] and stored(filled)["tainted"][path]["confirmed"] is True
    real = {"decision": {"value": "approved", "at": (NOW + MIN).isoformat()}}
    fake_claude.queue(read_ok(entry(path, open=True, **real)))
    step(filled, items, NOW + 11 * MIN)
    assert len(kinds(filled, "approval")) == 1 and stored(filled)["tainted"] == {}
