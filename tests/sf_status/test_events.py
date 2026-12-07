import json
import multiprocessing
from datetime import datetime, timezone

import pytest

from sf_status import events


def _report(text="hi", strand="a"):
    return {"kind": "report", "strand": strand, "state": "running", "text": text}


def _worker(args):
    state, n = args
    for i in range(50):
        events.append(state, "p", _report(f"w{n}-{i}", strand=f"s{n}"))


def test_append_and_read_roundtrip(state):
    now = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    stored = events.append(state, "p", _report("café"), now=now)
    assert stored["time"] == "2026-01-02T03:04:05Z" and stored["project"] == "p"
    got, off = events.read(state, "p")
    assert got == [stored] and off == (state / "events" / "p.jsonl").stat().st_size


def test_partial_line_waits(state):
    events.append(state, "p", _report("one"))
    f = state / "events" / "p.jsonl"
    complete = f.stat().st_size
    with open(f, "ab") as fh:
        fh.write(b'{"kind": "rep')
    got, off = events.read(state, "p")
    assert len(got) == 1 and off == complete


def test_corrupt_line_skipped(state):
    events.append(state, "p", _report("one"))
    with open(state / "events" / "p.jsonl", "ab") as fh:
        fh.write(b"not json\n")
    events.append(state, "p", _report("two"))
    got, _ = events.read(state, "p")
    assert [e["text"] for e in got] == ["one", "two"]


def test_parallel_appends_not_torn(state):
    with multiprocessing.Pool(20) as pool:
        pool.map(_worker, [(state, n) for n in range(20)])
    lines = (state / "events" / "p.jsonl").read_bytes().splitlines()
    assert len(lines) == 1000
    for line in lines:
        json.loads(line)


def test_too_long_rejected(state):
    with pytest.raises(ValueError):
        events.append(state, "p", _report("x" * 4000))
    assert not (state / "events" / "p.jsonl").exists()


@pytest.mark.parametrize("bad", ["A b", "../x"])
def test_invalid_ids_rejected(state, bad):
    with pytest.raises(ValueError):
        events.append(state, bad, _report())
    with pytest.raises(ValueError):
        events.append(state, "p", _report(strand=bad))
    with pytest.raises(ValueError):
        events.append(state, "p", {"kind": "task_done", "strand": "a", "id": bad})


def test_invalid_kind_and_missing_field_rejected(state):
    with pytest.raises(ValueError):
        events.append(state, "p", {"kind": "nope", "strand": "a"})
    with pytest.raises(ValueError):
        events.append(state, "p", {"kind": "report", "strand": "a", "state": "running"})


def test_marker_atomic_roundtrip(state):
    assert events.load_marker(state, "wake") == {}
    events.save_marker(state, "wake", {"p": 12})
    assert events.load_marker(state, "wake") == {"p": 12}
    assert not list((state / "markers").glob("*.tmp"))
    (state / "markers" / "wake.json").write_text("garbage")
    assert events.load_marker(state, "wake") == {}


def test_open_questions(state):
    q = {"kind": "question", "strand": "a", "id": "a-1", "question": "q",
         "background": "b", "recommendation": "r"}
    got = [events.append(state, "p", q)]
    assert set(events.open_questions(got)) == {"a-1"}
    got.append(events.append(state, "p", {"kind": "answer", "strand": "a", "question_id": "a-1", "text": "y"}))
    assert events.open_questions(got) == {}


def test_append_accepts_4000_bytes_rejects_4001(state):
    def line_size(text):
        return len((json.dumps({**_report(text), "time": "2026-01-02T03:04:05Z", "project": "p"},
                               sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8"))

    n = 4000 - line_size("")
    assert line_size("x" * n) == 4000
    events.append(state, "p", _report("x" * n))
    assert (state / "events" / "p.jsonl").stat().st_size == 4000
    with pytest.raises(ValueError):
        events.append(state, "p", _report("x" * (n + 1)))


def _local_request(strand="a", id="a-l1", **kw):
    return {"kind": "local_request", "strand": strand, "id": id, "step": "extension-install",
            "branch": "feature/x", "commit": "abc1234", **kw}


def test_local_request_roundtrip(state):
    stored = events.append(state, "p", _local_request())
    got, _ = events.read(state, "p")
    assert got == [stored]
    assert (got[0]["id"], got[0]["step"], got[0]["branch"], got[0]["commit"]) == (
        "a-l1", "extension-install", "feature/x", "abc1234")


@pytest.mark.parametrize("field,value", [
    ("branch", "-x"), ("branch", "a;b"), ("branch", "a b"),
    ("commit", "XYZ"), ("commit", "abc"), ("commit", "a" * 41),
    ("step", "Bad Step"), ("branch", "feature/x\n"), ("commit", "abc1234\n"),
    ("step", "extension-install\n"),
])
def test_local_request_rejects_hostile_values(state, field, value):
    with pytest.raises(ValueError):
        events.append(state, "p", _local_request(**{field: value}))
    assert not (state / "events" / "p.jsonl").exists()


def test_local_result_state_must_be_ok_or_failed(state):
    def res(**kw):
        return {"kind": "local_result", "strand": "a", "request_id": "a-l1", "state": "ok", "text": "t", **kw}
    with pytest.raises(ValueError):
        events.append(state, "p", res(state="maybe"))
    with pytest.raises(ValueError):
        events.append(state, "p", res(request_id="A l1"))
    events.append(state, "p", res())
    events.append(state, "p", res(state="failed"))


def test_open_local_and_next_id(state):
    events.append(state, "p", _local_request("a", "a-l1"))
    events.append(state, "p", {"kind": "local_result", "strand": "a", "request_id": "a-l1",
                               "state": "ok", "text": "fine"})
    events.append(state, "p", _local_request("a", "a-l2"))
    events.append(state, "p", _local_request("b", "b-l1"))
    evs, _ = events.read(state, "p")
    got = events.open_local(evs)
    assert list(got) == ["a-l2", "b-l1"]
    assert got["a-l2"]["kind"] == "local_request"
    assert events.next_local_id(evs, "a") == "a-l3"
    assert events.next_local_id(evs, "c") == "c-l1"


def test_valid_id_rejects_trailing_newline():
    assert events.valid_id("a") and not events.valid_id("a\n")


def test_open_local_ignores_malformed_result(state):
    events.append(state, "p", _local_request("a", "a-l1"))
    with open(events.events_file(state, "p"), "a", encoding="utf-8") as f:
        f.write('{"kind": "local_result", "request_id": ["x"], "time": "2026-01-01T00:00:00Z"}\n')
        f.write('{"kind": "answer", "question_id": {"a": 1}, "time": "2026-01-01T00:00:00Z"}\n')
    evs, _ = events.read(state, "p")
    assert list(events.open_local(evs)) == ["a-l1"]
    assert events.open_questions(evs) == {}


def test_dismiss_event_validated(state):
    ok = {"kind": "dismiss", "strand": "a", "notice_time": "2026-11-22T10:00:00Z", "notice_title": "t"}
    assert events.append(state, "p", ok)["kind"] == "dismiss"
    with pytest.raises(ValueError):
        events.append(state, "p", {"kind": "dismiss", "strand": "a", "notice_time": "x"})
    with pytest.raises(ValueError):
        events.append(state, "p", {**ok, "notice_title": ""})
    with pytest.raises(ValueError):
        events.append(state, "p", {**ok, "extra": "x"})
    assert events.append(state, "p", {**ok, "by": "frank"})["by"] == "frank"
    with pytest.raises(ValueError):
        events.append(state, "p", {**ok, "by": ""})


IMG = {"name": "01.png", "caption": "start page", "sha256": "a" * 64}


def test_review_request_needs_valid_images(state):
    events.append(state, "p", {"kind": "review_request", "strand": "s1", "round": 1, "title": "UI", "images": [IMG]})
    bad_images = ([], [IMG] * 13, [{**IMG, "name": "../x.png"}], [{**IMG, "name": "13.png"}],
                  [{**IMG, "sha256": "zz"}], [{**IMG, "caption": "x" * 121}], [{"name": "01.png"}], "01.png")
    for bad in bad_images:
        with pytest.raises(ValueError):
            events.append(state, "p", {"kind": "review_request", "strand": "s1", "round": 2, "title": "UI",
                                       "images": bad})
    for bad_round in (0, "1", True):
        with pytest.raises(ValueError):
            events.append(state, "p", {"kind": "review_request", "strand": "s1", "round": bad_round,
                                       "title": "UI", "images": [IMG]})


def test_review_status_and_round(state):
    events.append(state, "p", {"kind": "review", "strand": "s1", "round": 1, "status": "remarks",
                               "remarks": True, "source": "watcher"})
    for bad in ({"status": "later"}, {"round": 0}, {"remarks": "yes"}):
        with pytest.raises(ValueError):
            events.append(state, "p", {"kind": "review", "strand": "s1", "round": 1, "status": "accepted", **bad})


@pytest.mark.parametrize("kind, extra", [
    ("answer", {"question_id": "s1-1", "text": "x"}),
    ("task_done", {"id": "t1"}),
    ("dismiss", {"notice_time": "t", "notice_title": "n"}),
    ("review", {"round": 1, "status": "accepted"}),
    ("approval", {"short": "A1", "decision": "approved"}),
    ("ignored", {"target": "t", "reason": "r"}),
])
def test_source_must_be_known(state, kind, extra):
    for good in events.SOURCES:
        events.append(state, "p", {"kind": kind, "strand": "s1", **extra, "source": good})
    with pytest.raises(ValueError):
        events.append(state, "p", {"kind": kind, "strand": "s1", **extra, "source": "mail"})


def test_report_source_unchanged(state):
    events.append(state, "p", {**_report(), "source": "report-file"})


def test_task_link_must_be_https(state):
    base = {"kind": "task", "strand": "s1", "id": "t1", "title": "x", "why": "y"}
    events.append(state, "p", {**base, "link": "https://example.test/a?b=1", "link_text": "open", "priority": "high"})
    for bad in ("file:///etc/passwd", "http://example.test", "https://a b", "https://x/" + "a" * 500):
        with pytest.raises(ValueError):
            events.append(state, "p", {**base, "link": bad})
    with pytest.raises(ValueError):
        events.append(state, "p", {**base, "priority": "urgent"})


def test_tomorrow_at_most_six_lines(state):
    events.append(state, "p", {"kind": "tomorrow", "strand": "supervisor", "lines": ["a"] * 6})
    for bad in (["a"] * 7, ["x" * 201], "text", [1]):
        with pytest.raises(ValueError):
            events.append(state, "p", {"kind": "tomorrow", "strand": "supervisor", "lines": bad})


def test_approval_short_and_decision(state):
    events.append(state, "p", {"kind": "approval_request", "strand": "supervisor", "short": "A1", "text": "go?"})
    events.append(state, "p", {"kind": "approval", "strand": "supervisor", "short": "A1", "decision": "rejected",
                               "text": "later", "by": "human"})
    for bad in ("-rf", "", "a b", "x" * 41):
        with pytest.raises(ValueError):
            events.append(state, "p", {"kind": "approval_request", "strand": "supervisor", "short": bad,
                                       "text": "go?"})
    with pytest.raises(ValueError):
        events.append(state, "p", {"kind": "approval", "strand": "supervisor", "short": "A1", "decision": "maybe"})


def test_follow_up_and_nudge_and_misc_kinds(state):
    events.append(state, "p", {"kind": "follow_up", "strand": "s1", "id": "f1", "on": "done", "step": "s1-l1",
                               "who": "supervisor"})
    events.append(state, "p", {"kind": "follow_up_due", "strand": "s1", "follow_up_id": "f1"})
    events.append(state, "p", {"kind": "nudge", "strand": "s1", "case": "hung", "text": "x", "delivered": False})
    events.append(state, "p", {"kind": "undelivered", "strand": "s1", "seq": 3})
    events.append(state, "p", {"kind": "note", "strand": "supervisor", "text": "hi", "to": "supervisor", "id": "n1"})
    events.append(state, "p", {"kind": "quota", "strand": "server", "text": ""})
    events.append(state, "p", {"kind": "start", "strand": "s1", "topic": "t", "text": "x", "order": 2,
                               "model": "sonnet"})
    for bad in ({"kind": "follow_up", "id": "f1", "on": "later", "step": "s1-l1", "who": "human"},
                {"kind": "follow_up", "id": "f1", "on": "done", "step": "s1-l1", "who": "nobody"},
                {"kind": "follow_up", "id": "F 1", "on": "done", "step": "s1-l1", "who": "human"},
                {"kind": "follow_up_due", "follow_up_id": "../x"},
                {"kind": "nudge", "case": "tired", "text": "x"},
                {"kind": "nudge", "case": "hung", "text": "x", "delivered": "no"},
                {"kind": "undelivered", "seq": 0},
                {"kind": "note", "text": "hi", "to": "human"},
                {"kind": "note", "text": "hi", "id": "N 1"},
                {"kind": "quota", "text": None},
                {"kind": "start", "topic": "t", "text": "x", "order": 0}):
        with pytest.raises(ValueError):
            events.append(state, "p", {"strand": "s1", **bad})


def test_existing_kinds_unchanged(state):
    events.append(state, "p", {"kind": "answer", "strand": "s1", "question_id": "s1-1", "text": "x"})
    events.append(state, "p", {"kind": "task", "strand": "s1", "id": "t1", "title": "x", "why": "y"})
    with pytest.raises(ValueError):
        events.append(state, "p", {"kind": "answer", "strand": "s1", "question_id": "s1-1", "text": "x",
                                   "extra": 1})


def test_follow_up_step_free_text_bounded(state):
    events.append(state, "p", {"kind": "follow_up", "strand": "s1", "id": "f1", "on": "done", "who": "human",
                               "step": "check the deploy on server-a"})
    for bad in ("", "a\nb", "x" * 201, 5):
        with pytest.raises(ValueError):
            events.append(state, "p", {"kind": "follow_up", "strand": "s1", "id": "f2", "on": "done",
                                       "who": "human", "step": bad})


def test_append_picked_keeps_time_adds_host(state):
    ev = {**_report("remote"), "time": "2026-01-02T03:04:05Z", "project": "p"}
    now = datetime(2026, 1, 2, 4, 0, 0, tzinfo=timezone.utc)
    stored = events.append_picked(state, "p", ev, "server-b", now)
    assert stored["time"] == "2026-01-02T03:04:05Z"
    assert stored["host"] == "server-b" and stored["picked_at"] == "2026-01-02T04:00:00Z"
    got, _ = events.read(state, "p")
    assert got == [stored]


def test_append_picked_validates(state):
    now = datetime(2026, 1, 2, 4, 0, 0, tzinfo=timezone.utc)
    ev = {**_report("x"), "time": "2026-01-02T03:04:05Z", "project": "p"}
    with pytest.raises(ValueError):
        events.append_picked(state, "p", {**ev, "kind": "nope"}, "server-b", now)
    with pytest.raises(ValueError):
        events.append_picked(state, "p", ev, "Bad Host", now)
    with pytest.raises(ValueError):
        events.append_picked(state, "p", {**ev, "time": "yesterday"}, "server-b", now)
    assert not (state / "events" / "p.jsonl").exists()


def test_host_field_validated(state):
    with pytest.raises(ValueError):
        events.append(state, "p", {**_report(), "host": "Bad Host"})
    with pytest.raises(ValueError):
        events.append(state, "p", {**_report(), "picked_at": "later"})
    stored = events.append(state, "p", {**_report(), "host": "server-b"})
    assert stored["host"] == "server-b"
    events.append(state, "p", {"kind": "start", "strand": "a", "topic": "t", "text": "x", "host": "server-b"})
    events.append(state, "p", {"kind": "delivered", "strand": "a", "seq": 1, "host": "server-b"})


def test_event_hash_ignores_host_and_picked_at():
    ev = {**_report("é"), "time": "2026-01-02T03:04:05Z", "project": "p"}
    h = events.event_hash(ev)
    assert len(h) == 12
    assert events.event_hash({**ev, "host": "server-b", "picked_at": "2026-01-02T04:00:00Z"}) == h
    assert events.event_hash({**ev, "text": "other"}) != h
