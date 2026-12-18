from pathlib import Path
import hashlib
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from sf_status import events
from sf_status.collect import State, StrandView
from sf_status.page import write_step
from sf_status.page.claude import Result
from sf_status.page.config import PageConfig
from sf_status.page.write import notice_project, run
from sf_status.projects import Project

NOW = datetime(2026, 11, 29, 12, 0, 0, tzinfo=timezone.utc)
SLUG = "0123abcd-0123-0123-0123-0123456789ab"
CFG = PageConfig(slug=SLUG)
PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 20
SHA = hashlib.sha256(PNG).hexdigest()
MIN = timedelta(minutes=1)


@pytest.fixture
def items(tmp_path):
    return [Project(name="proj-a", title="A", folder=str(tmp_path / "repo"))]


def make_state(text="working"):
    s = State()
    s.strands["proj-a/s1"] = StrandView("proj-a", "s1", "running", "2026-11-29T10:00:00Z", "feature/x", text)
    return s


def ok(n):
    return Result({"result": "ok", "written": n}, 0)


def err(reason="boom"):
    return Result({"result": "error", "written": 0, "reason": reason}, 0)


def block(prompt):
    return json.loads(prompt.split("<<<DATEN\n", 1)[1].split("\nDATEN>>>", 1)[0])


def ops_of(call):
    return block(call[1])["ops"]


def notices(state):
    return [e for e in events.read(state, "proj-a")[0] if e["kind"] == "notice"]


def stored(state):
    return json.loads((state / "page" / "state.json").read_text())


def first_write(state, items, fake_claude, s=None):
    fake_claude.queue(ok(2))
    return run(CFG, state, items, s or make_state(), NOW)


def test_off_makes_no_call_and_no_file(state, items, fake_claude):
    assert run(PageConfig(), state, items, make_state(), NOW) == ""
    assert fake_claude.calls == [] and not (state / "page").exists()


def test_export():
    assert write_step is run


def test_first_write_is_full_then_unchanged_hash_is_current(state, items, fake_claude):
    fake_claude.queue(Result({"result": "ok", "written": 2}, 0))
    r1 = run(CFG, state, items, make_state(), NOW)
    assert r1 == "page write: 2 ops (delta)" and len(fake_claude.calls) == 1
    assert {o["path"] for o in ops_of(fake_claude.calls[0])} == {"board/state", "strands/proj-a-s1"}
    assert run(CFG, state, items, make_state(), NOW + MIN) == "page write: current"
    assert len(fake_claude.calls) == 1
    assert stored(state)["written_hash"] and "strands/proj-a-s1" in stored(state)["written"]


def test_changed_content_writes_only_the_delta_with_merge(state, items, fake_claude):
    first_write(state, items, fake_claude)
    fake_claude.queue(ok(2))
    run(CFG, state, items, make_state(text="new text"), NOW + 2 * MIN)
    ops = ops_of(fake_claude.calls[1])
    assert [o["path"] for o in ops] == ["board/state", "strands/proj-a-s1"] and {o["op"] for o in ops} == {"merge"}
    fake_claude.queue(ok(2))
    run(CFG, state, items, make_state(text="third"), NOW + 3 * MIN)
    assert "new text" not in fake_claude.calls[2][1]


def test_heartbeat_after_write_minutes_only_board_state(state, items, fake_claude):
    first_write(state, items, fake_claude)
    assert run(CFG, state, items, make_state(), NOW + 19 * MIN) == "page write: current"
    fake_claude.queue(ok(1))
    assert run(CFG, state, items, make_state(), NOW + 21 * MIN) == "page write: heartbeat"
    assert [o["path"] for o in ops_of(fake_claude.calls[1])] == ["board/state"]
    assert stored(state)["last_write"] == (NOW + 21 * MIN).timestamp()


def test_never_set_never_delete_strands(state, items, fake_claude):
    first_write(state, items, fake_claude)
    events.append(state, "proj-a", {"kind": "notice", "strand": "s1", "level": "info", "title": "t", "text": "x"}, NOW)
    fake_claude.queue(ok(3), ok(0))
    run(CFG, state, items, make_state(text="b"), NOW + MIN)
    # plant a stale document that is not a notice and a stale notice
    st = stored(state)
    st["written"]["strands/proj-a-gone"] = {"x": 1}
    st["written"]["notices/20200101-000000-abcdef"] = {"x": 1}
    st["written_hash"] = "other"
    (state / "page" / "state.json").write_text(json.dumps(st))
    fake_claude.queue(ok(2), ok(1))
    run(CFG, state, items, make_state(text="c"), NOW + 2 * MIN)
    for call in fake_claude.calls:
        for o in ops_of(call):
            assert o["op"] in ("merge", "delete")
            assert o["op"] == "merge" or not o["path"].startswith(("strands/", "board/"))
    assert all(o["path"] != "strands/proj-a-gone" for c in fake_claude.calls for o in ops_of(c))


def test_deletes_go_in_their_own_call(state, items, fake_claude):
    first_write(state, items, fake_claude)
    st = stored(state)
    st["written"]["notices/20200101-000000-abcdef"] = {"x": 1}
    (state / "page" / "state.json").write_text(json.dumps(st))
    fake_claude.queue(ok(2), ok(1))
    run(CFG, state, items, make_state(text="b"), NOW + MIN)
    assert len(fake_claude.calls) == 3
    assert {o["op"] for o in ops_of(fake_claude.calls[1])} == {"merge"}
    assert ops_of(fake_claude.calls[2]) == [{"op": "delete", "path": "notices/20200101-000000-abcdef"}]
    assert "notices/20200101-000000-abcdef" not in stored(state)["written"]


def test_partial_success_keeps_written_and_counts_failure(state, items, fake_claude):
    first_write(state, items, fake_claude)
    st = stored(state)
    st["written"]["notices/20200101-000000-abcdef"] = {"x": 1}
    (state / "page" / "state.json").write_text(json.dumps(st))
    fake_claude.queue(ok(2), err("no delete"))
    assert run(CFG, state, items, make_state(text="b"), NOW + MIN).startswith("page write: failed")
    st = stored(state)
    assert st["written"]["strands/proj-a-s1"]["text"] == "b" and "notices/20200101-000000-abcdef" in st["written"]
    assert st["written_hash"] != make_hash_of_current(state, items, "b")
    assert st["write_fail"]["n"] == 1


def make_hash_of_current(state, items, text):
    from sf_status.page.target import build
    return build(state, items, make_state(text=text), NOW + MIN).hash


def test_groups_of_at_most_50_ops(state, items, fake_claude):
    s = make_state()
    for i in range(60):
        s.strands[f"proj-a/x{i:02d}"] = StrandView("proj-a", f"x{i:02d}", "running", "2026-11-29T10:00:00Z")
    fake_claude.queue(ok(50), ok(12))
    assert run(CFG, state, items, s, NOW) == "page write: 62 ops (delta)"
    assert [len(ops_of(c)) for c in fake_claude.calls] == [50, 12]


def test_version_mismatch_retried_once(state, items, fake_claude):
    fake_claude.queue(err("409 version_mismatch"), ok(2))
    assert run(CFG, state, items, make_state(), NOW) == "page write: 2 ops (delta)"
    assert len(fake_claude.calls) == 2
    fake_claude.queue(err("version_mismatch"), err("version_mismatch"), ok(2))
    assert run(CFG, state, items, make_state(text="b"), NOW + MIN).startswith("page write: failed")
    assert len(fake_claude.calls) == 4


def test_ok_with_wrong_count_is_failure(state, items, fake_claude):
    fake_claude.queue(Result({"result": "ok", "written": 0}, 0))
    assert run(CFG, state, items, make_state(), NOW).startswith("page write: failed")
    assert "written_hash" not in stored(state) and stored(state)["write_fail"]["n"] == 1


def test_denied_calls_are_failure_even_when_ok(state, items, fake_claude):
    fake_claude.queue(Result({"result": "ok", "written": 2}, 1))
    assert run(CFG, state, items, make_state(), NOW).startswith("page write: failed")


def test_none_result_is_failure(state, items, fake_claude):
    assert run(CFG, state, items, make_state(), NOW).startswith("page write: failed")
    assert stored(state)["write_fail"] == {"hash": stored(state)["write_fail"]["hash"], "n": 1, "notified": False}


def test_three_failures_notice_once_then_pause(state, items, fake_claude):
    for i in range(3):
        run(CFG, state, items, make_state(), NOW + i * 3 * MIN)
    assert [n["title"] for n in notices(state)] == ["Seite nicht beschreibbar"]
    n = notices(state)[0]
    assert n["level"] == "warning" and n["strand"] == "server" and len(n["text"]) <= 300
    assert run(CFG, state, items, make_state(), NOW + 10 * MIN) == "page write: pause" and len(fake_claude.calls) == 3
    run(CFG, state, items, make_state(), NOW + 37 * MIN)  # pause over: one more try, no second notice
    assert len(fake_claude.calls) == 4 and len(notices(state)) == 1


def test_failing_page_gets_one_try_per_pause(state, items, fake_claude):
    for i in range(3):
        run(CFG, state, items, make_state(), NOW + i * 3 * MIN)
    assert len(fake_claude.calls) == 3
    for minute in range(7, 68, 5):  # over an hour of watcher runs, all failing
        run(CFG, state, items, make_state(), NOW + minute * MIN)
    assert len(fake_claude.calls) == 5  # one try at +37 and one at +67, nothing in between
    assert len(notices(state)) == 1


def test_success_clears_failure_series(state, items, fake_claude):
    for i in range(3):
        run(CFG, state, items, make_state(), NOW + i * 3 * MIN)
    fake_claude.queue(ok(3))  # board/state, strand and the failure notice
    run(CFG, state, items, make_state(), NOW + 40 * MIN)
    st = stored(state)
    assert "write_fail" not in st and "pause_until" not in st


def test_new_hash_resets_the_failure_count(state, items, fake_claude):
    run(CFG, state, items, make_state(text="a"), NOW)
    run(CFG, state, items, make_state(text="a"), NOW + MIN)
    assert stored(state)["write_fail"]["n"] == 2
    run(CFG, state, items, make_state(text="b"), NOW + 2 * MIN)
    assert stored(state)["write_fail"]["n"] == 1 and notices(state) == []


def test_no_project_no_notice_target(state, fake_claude):
    for i in range(3):
        run(CFG, state, [], make_state(), NOW + i * MIN)
    lines = [json.loads(x) for x in (state / "page" / "calls.jsonl").read_text().splitlines()]
    assert any(x["mode"] == "notice" and "Seite nicht beschreibbar" in x["reason"] for x in lines)


def test_notice_project_choice():
    a, b = Project(name="b", title="", folder="/x"), Project(name="a", title="", folder="/x")
    c = Project(name="c", title="", folder="/x", supervisor=True)
    assert notice_project([b, a]) == "a" and notice_project([b, a, c]) == "c" and notice_project([]) is None


def add_review(state, folder_png=PNG, name="01.png", sha=SHA):
    from sf_status import review
    d = review.round_dir(state, "proj-a", "s1", 1)
    d.mkdir(parents=True)
    (d / name).write_bytes(folder_png)
    events.append(state, "proj-a", {"kind": "review_request", "strand": "s1", "round": 1, "title": "Look",
                                    "images": [{"name": name, "caption": "c", "sha256": sha}]}, NOW)


def test_upload_phase_stores_ids_and_review_doc_carries_them(state, items, fake_claude):
    add_review(state)
    fake_claude.queue(Result({"result": "ok", "uploaded": [{"sha256": SHA, "opaque_id": "asset-1"}]}, 0), ok(3))
    run(CFG, state, items, make_state(), NOW)
    assert [c[0] for c in fake_claude.calls] == ["upload", "write"]
    assert block(fake_claude.calls[0][1])["files"][0]["sha256"] == SHA
    staged = block(fake_claude.calls[0][1])["files"][0]["path"]
    assert fake_claude.read_files[0] == (staged,) and not staged.startswith(str(state))
    assert fake_claude.cwds[0] == Path(staged).parent and not Path(staged).exists()
    assert hashlib.sha256(fake_claude.contents[0][staged]).hexdigest() == SHA
    assert fake_claude.read_files[1] == ()  # the write run may read no file
    assert stored(state)["assets"] == {SHA: "asset-1"}
    review_op = next(o for o in ops_of(fake_claude.calls[1]) if o["path"] == "reviews/proj-a-s1")
    assert review_op["data"]["images"][0]["asset_id"] == "asset-1"
    run(CFG, state, items, make_state(text="b"), NOW + MIN)  # known asset: no second upload
    assert [c[0] for c in fake_claude.calls].count("upload") == 1


def test_upload_ignores_unrequested_hashes_and_bad_png(state, items, fake_claude):
    add_review(state)
    fake_claude.queue(Result({"result": "ok", "uploaded": [{"sha256": SHA, "opaque_id": "a1"},
                                                           {"sha256": "f" * 64, "opaque_id": "evil"}]}, 0), ok(3))
    run(CFG, state, items, make_state(), NOW)
    assert stored(state)["assets"] == {SHA: "a1"}


def test_upload_skips_non_png(state, items, fake_claude):
    add_review(state, folder_png=b"not a png")
    fake_claude.queue(ok(3))
    run(CFG, state, items, make_state(), NOW)
    assert [c[0] for c in fake_claude.calls] == ["write"]
    assert "skipped" in (state / "page" / "calls.jsonl").read_text()


def test_upload_failure_does_not_block_the_delta(state, items, fake_claude):
    add_review(state)
    fake_claude.queue(err(), ok(3))
    assert run(CFG, state, items, make_state(), NOW) == "page write: 3 ops (delta)"
    assert "assets" not in stored(state) or stored(state)["assets"] == {}


def test_dry_run_calls_nothing(state, items, fake_claude):
    r = run(CFG, state, items, make_state(), NOW, dry_run=True)
    assert r == "would write: 2 ops (full)" and fake_claude.calls == [] and not (state / "page").exists()


def test_new_slug_drops_the_state_of_the_old_page(state, items, fake_claude):
    first_write(state, items, fake_claude)
    st = stored(state)
    assert st["slug"] == SLUG
    st.update({"assets": {SHA: "old-asset"}, "seen": {"k": "done"}, "write_fail": {"hash": "h", "n": 2},
               "pause_until": 0, "read_fail": {"n": 2}, "read_pause_until": 0})
    (state / "page" / "state.json").write_text(json.dumps(st))
    other = PageConfig(slug="fedc3210-0123-0123-0123-0123456789ab")
    fake_claude.queue(ok(2))
    r = run(other, state, items, make_state(), NOW + MIN)  # same content, new page: full write, not "current"
    assert r == "page write: 2 ops (delta)"
    assert {o["path"] for o in ops_of(fake_claude.calls[1])} == {"board/state", "strands/proj-a-s1"}
    st = stored(state)
    assert st["slug"] == other.slug and st["seen"] == {"k": "done"} and st.get("assets", {}) == {}
    assert not {"write_fail", "read_fail", "read_pause_until"} & set(st)


def test_one_call_touches_at_most_three_collections(state, items, fake_claude):
    for kind in ({"kind": "question", "id": "s1-1", "question": "Q", "background": "b", "recommendation": "r"},
                 {"kind": "task", "id": "t1", "title": "T", "why": "w"},
                 {"kind": "notice", "level": "warning", "title": "N", "text": "x"},
                 {"kind": "review_request", "round": 1, "title": "R",
                  "images": [{"name": "01.png", "caption": "c", "sha256": SHA}]}):
        events.append(state, "proj-a", {"strand": "s1", **kind}, NOW - MIN)
    fake_claude.queue(ok(3), ok(3))
    assert run(CFG, state, items, make_state(), NOW) == "page write: 6 ops (delta)"
    cols = [block(c[1])["collections"] for c in fake_claude.calls]
    assert cols == [["board", "notices", "questions"], ["reviews", "strands", "tasks"]]
    assert all({o["path"].split("/")[0] for o in ops_of(c)} == set(block(c[1])["collections"])
               for c in fake_claude.calls)


def test_write_prompt_lists_every_page_of_a_collection():
    from sf_status.page.claude import PROMPTS
    text = (PROMPTS / "write.txt").read_text(encoding="utf-8")
    assert "limit 1000" in text and "nextCursor" in text


def test_dropped_out_question_is_deleted_and_retried(state, items, fake_claude):
    first_write(state, items, fake_claude)
    st = stored(state)
    st["written"]["questions/proj-a-old"] = {"id": "old", "open": True}
    st["written"]["notices/20200101-000000-abcdef"] = {"x": 1}
    (state / "page" / "state.json").write_text(json.dumps(st))
    fake_claude.queue(ok(2), err("no delete"))  # merges pass, the delete call fails: partial success
    assert run(CFG, state, items, make_state(text="b"), NOW + MIN).startswith("page write: failed")
    assert {"op": "delete", "path": "questions/proj-a-old"} in ops_of(fake_claude.calls[2])
    assert all(o["op"] == "delete" for o in ops_of(fake_claude.calls[2]))
    assert "questions/proj-a-old" in stored(state)["written"]  # kept, so the next run deletes it again
    fake_claude.queue(ok(1), ok(2))  # board/state again (the hash was not stored), then the deletes
    assert run(CFG, state, items, make_state(text="b"), NOW + 2 * MIN) == "page write: 3 ops (delta)"
    assert {"op": "delete", "path": "questions/proj-a-old"} in ops_of(fake_claude.calls[4])
    assert "questions/proj-a-old" not in stored(state)["written"]


def test_write_prompt_has_the_no_op_rule():
    from sf_status.page.claude import PROMPTS
    text = (PROMPTS / "write.txt").read_text(encoding="utf-8")
    assert "no op is left" in text
    assert "do not call" in text and "written 0" in text


def test_delete_group_of_stale_paths_finishes_with_written_zero(state, items, fake_claude):
    first_write(state, items, fake_claude)
    st = stored(state)
    st["written"]["notices/20200101-000000-abcdef"] = {"x": 1}
    st["written"]["questions/proj-a-old"] = {"id": "old", "open": False}
    (state / "page" / "state.json").write_text(json.dumps(st))
    fake_claude.queue(ok(2), ok(0))  # merges, then the model finds nothing left to delete
    assert run(CFG, state, items, make_state(text="b"), NOW + MIN) == "page write: 4 ops (delta)"
    assert all(o["op"] == "delete" for o in ops_of(fake_claude.calls[2]))
    after = stored(state)
    assert "notices/20200101-000000-abcdef" not in after["written"]
    assert "questions/proj-a-old" not in after["written"]
    assert "write_fail" not in after and "pause_until" not in after


def with_machines(mem):
    s = make_state()
    s.machines = {"v": 1, "time": "t", "hosts": [{"name": "server-a", "mem_used_gb": mem, "strands": []}]}
    return s


def test_machine_change_throttled(state, items, fake_claude):
    fake_claude.queue(ok(3))
    run(CFG, state, items, with_machines(10.0), NOW)
    assert len(fake_claude.calls) == 1
    assert run(CFG, state, items, with_machines(20.0), NOW + 3 * MIN) == "page write: current"
    assert len(fake_claude.calls) == 1
    fake_claude.queue(ok(2))
    assert run(CFG, state, items, with_machines(30.0), NOW + 6 * MIN) == "page write: heartbeat"
    assert [o["path"] for o in ops_of(fake_claude.calls[1])] == ["board/machines", "board/state"]
    assert stored(state)["machine_write"] == (NOW + 6 * MIN).timestamp()


def test_machine_change_inside_next_window_is_current(state, items, fake_claude):
    fake_claude.queue(ok(3))
    run(CFG, state, items, with_machines(10.0), NOW)
    fake_claude.queue(ok(2))
    run(CFG, state, items, with_machines(30.0), NOW + timedelta(seconds=360))
    assert run(CFG, state, items, with_machines(40.0), NOW + timedelta(seconds=400)) == "page write: current"
    assert len(fake_claude.calls) == 2


def test_without_machines_no_extra_write(state, items, fake_claude):
    first_write(state, items, fake_claude)
    assert run(CFG, state, items, make_state(), NOW + 7 * MIN) == "page write: current"
    assert len(fake_claude.calls) == 1 and stored(state)["machine_trigger"] == ""


def test_machines_none_deletes_written_board_machines_once(state, items, fake_claude):
    fake_claude.queue(ok(3))
    run(CFG, state, items, with_machines(10.0), NOW)
    assert "board/machines" in stored(state)["written"]
    n = len(fake_claude.calls)
    fake_claude.queue(ok(1))
    fake_claude.queue(ok(1))
    run(CFG, state, items, make_state(), NOW + MIN)
    assert {"op": "delete", "path": "board/machines"} in [o for c in fake_claude.calls[n:] for o in ops_of(c)]
    assert "board/machines" not in stored(state)["written"]
    n = len(fake_claude.calls)
    run(CFG, state, items, make_state(), NOW + 2 * MIN)
    assert all(o.get("path") != "board/machines" for c in fake_claude.calls[n:] for o in ops_of(c))


def test_machines_none_and_absent_no_op(state, items, fake_claude):
    fake_claude.queue(ok(2))
    run(CFG, state, items, make_state(), NOW)
    assert all(o.get("path") != "board/machines" for c in fake_claude.calls for o in ops_of(c))


def test_write_run_saves_plan_usage(state, items, fake_claude):
    fake_claude.queue(Result({"result": "ok", "written": 2}, 0, {"seven_day_pct": 36.0}))
    run(CFG, state, items, make_state(), NOW)
    assert json.loads((state / "page" / "subscription.json").read_text())["seven_day_pct"] == 36.0


# ---- what was really sent (16.12.: a question document got the fields of its strand, reported as "ok") ----

def add_question(state):
    events.append(state, "proj-a", {"kind": "question", "strand": "s1", "id": "s1-3", "question": "Accept?",
                                    "background": "b", "recommendation": "r"}, NOW - MIN)


class Copying:
    """fake_claude that reports what it "sent": `change(ops)` alters the copy like a model that miscopies."""

    def __init__(self, fake, *changes):
        self.fake, self.changes, self.sent = fake, list(changes), []
        self.listed, self.answer = {}, None

    def __call__(self, prompt, *, mode, **kw):
        data = block(prompt)
        sent = json.loads(json.dumps(data.get("ops") or data.get("files")))
        if self.changes:
            self.changes.pop(0)(sent)
        self.sent.append((mode, sent, data, kw))
        n = len(data.get("ops") or data.get("files"))
        return Result(self.answer or {"result": "ok", "written": n}, 0, None, sent, self.listed)


def swap_question(sent):
    by = {o["path"]: o for o in sent}
    by["questions/proj-a-s1-3"]["data"] = by["strands/proj-a-s1"]["data"]


@pytest.fixture
def copying(monkeypatch):
    def make(*changes):
        fake = Copying(None, *changes)
        monkeypatch.setattr("sf_status.page.claude.invoke", fake)
        return fake
    return make


def test_swapped_document_is_sent_again_whole(state, items, copying):
    add_question(state)
    fake = copying(swap_question)
    assert run(CFG, state, items, make_state(), NOW).startswith("page write: 3 ops")
    assert len(fake.sent) == 2
    [again] = fake.sent[1][1]
    assert again["path"] == "questions/proj-a-s1-3" and again["data"]["question"] == "Accept?"
    assert again["data"]["open"] is True
    assert "written differently" in (state / "page" / "calls.jsonl").read_text()


def test_lasting_mismatch_skips_only_that_document(state, items, copying):
    add_question(state)

    def broken(sent):
        for o in sent:
            if o["path"].startswith("questions/"):
                o["data"]["question"] = "Other?"
    fake = copying(*[broken] * 30)
    assert run(CFG, state, items, make_state(), NOW).startswith("page write:")
    st = stored(state)
    assert "questions/proj-a-s1-3" not in st["written"] and "strands/proj-a-s1" in st["written"]
    n = len(fake.sent)
    assert run(CFG, state, items, make_state(), NOW + 3 * MIN) == "page write: current" and len(fake.sent) == n
    for i in (1, 2):  # again after each pause, one notice at the third time
        run(CFG, state, items, make_state(), NOW + i * 31 * MIN)
    assert [e["title"] for e in notices(state)] == ["Eintrag auf der Seite fehlerhaft"]
    fake.changes.clear()
    run(CFG, state, items, make_state(), NOW + 100 * MIN)
    assert "questions/proj-a-s1-3" in stored(state)["written"] and stored(state)["miscopied"] == {}


def write_target_build():
    from sf_status.page import target
    return target.build


def test_miscopied_document_is_deleted_when_it_leaves_the_target(state, items, copying, monkeypatch):
    add_question(state)

    def broken(sent):
        for o in sent:
            if o["path"].startswith("questions/") and "data" in o:
                o["data"]["question"] = "Other?"
    fake = copying(*[broken] * 30)
    run(CFG, state, items, make_state(), NOW)
    real = write_target_build()

    def without(*a):
        t = real(*a)
        docs = {p: d for p, d in t.docs.items() if not p.startswith("questions/")}
        return replace(t, docs=docs, hash="other")
    monkeypatch.setattr("sf_status.page.target.build", without)
    run(CFG, state, items, make_state(), NOW + 3 * MIN)
    assert [o["path"] for s in fake.sent for o in s[1] if o["op"] == "delete"] == ["questions/proj-a-s1-3"]


def test_swapped_quotes_are_no_mismatch():
    from sf_status.page.write import _same
    assert _same("\u201eb\u201c \u2013 c", '"b" - c') and not _same("b", "c") and not _same(True, 1)


def test_board_copy_errors_do_not_fail_and_open_repeat_is_fine(state, items, copying):
    add_question(state)

    def board(sent):
        next(o for o in sent if o["path"] == "board/state")["data"]["runs"] = [1]
    fake = copying(board)
    assert run(CFG, state, items, make_state(), NOW).startswith("page write: 3 ops")
    assert len(fake.sent) == 1


QP = "questions/proj-a-s1-3"


def invent(path, **fields):
    def change(sent):
        for o in sent:
            if o["path"] == path:
                o["data"].update(fields)
                return
        sent.append({"op": "merge", "path": path, "data": fields})
    return change


def confirm(state, path):
    st = stored(state)
    st["tainted"][path]["confirmed"] = True
    (state / "page" / "state.json").write_text(json.dumps(st))


def test_invented_answer_is_quarantined_and_removed_after_confirmation(state, items, copying):
    add_question(state)
    fake = copying(invent(QP, answer="yes"))
    run(CFG, state, items, make_state(), NOW)
    assert stored(state)["tainted"][QP]["fields"] == {"answer": "yes"}
    n = len(fake.sent)
    run(CFG, state, items, make_state(), NOW + 3 * MIN)
    assert len(fake.sent) == n  # not before a read run has seen it unchanged
    confirm(state, QP)
    fake.listed = {QP: {"open": True, "answer": "yes"}}
    run(CFG, state, items, make_state(), NOW + 6 * MIN)
    assert fake.sent[n][1] == [{"op": "merge", "path": QP, "data": {"answer": {"__delete__": True}}}]
    assert stored(state)["tainted"] == {} and notices(state) == []


def test_invented_document_nobody_ordered_is_deleted(state, items, copying):
    path = "approvals/proj-a-zz"
    fake = copying(invent(path, decision={"value": "approved"}))
    run(CFG, state, items, make_state(), NOW)
    confirm(state, path)
    n = len(fake.sent)
    run(CFG, state, items, make_state(), NOW + 3 * MIN)
    assert fake.sent[n][1] == [{"op": "delete", "path": path}] and stored(state)["tainted"] == {}


def test_removal_that_did_not_happen_keeps_the_quarantine(state, items, copying):
    add_question(state)
    fake = copying(invent(QP, answer="yes"), lambda sent: sent.clear())
    run(CFG, state, items, make_state(), NOW)
    confirm(state, QP)
    fake.listed = {QP: {"answer": "yes"}}
    run(CFG, state, items, make_state(), NOW + 3 * MIN)
    assert QP in stored(state)["tainted"]


def test_repeating_the_humans_answer_is_no_invention(state, items, copying):
    add_question(state)
    fake = copying(invent(QP, answer="My answer"))
    fake.listed = {QP: {"open": True, "answer": "My answer"}}
    run(CFG, state, items, make_state(), NOW)
    assert stored(state)["tainted"] == {} and not [o for s in fake.sent for o in s[1] if o["op"] == "delete"]


def test_invention_in_a_failed_run_is_quarantined_too(state, items, copying):
    add_question(state)
    fake = copying(invent(QP, answer="yes"))
    fake.answer = {"result": "error", "written": 0, "reason": "cut off"}
    assert run(CFG, state, items, make_state(), NOW).startswith("page write: failed")
    assert QP in stored(state)["tainted"]


def test_files_mode_passes_paths_only(state, items, monkeypatch):
    add_question(state)
    seen = {}

    def invoke(prompt, *, mode, read_files=(), cwd=None, **kw):
        files = block(prompt)["files"]
        seen.update({f["path"]: json.loads(Path(f["file_path"]).read_text(encoding="utf-8")) for f in files})
        assert mode == "write_files" and set(read_files) == {f["file_path"] for f in files}
        assert "Accept?" not in prompt and Path(cwd).is_dir()
        seen["cwd"] = cwd
        return Result({"result": "ok", "written": len(files)}, 0, None, files)
    monkeypatch.setattr("sf_status.page.claude.invoke", invoke)
    assert run(PageConfig(slug=SLUG, write_via="files"), state, items, make_state(), NOW).startswith("page write: 3 ops")
    assert seen["questions/proj-a-s1-3"]["question"] == "Accept?" and not Path(seen["cwd"]).exists()


def test_files_mode_detects_mixed_up_paths(state, items, copying):
    def mixed(sent):
        sent[0]["file_path"], sent[1]["file_path"] = sent[1]["file_path"], sent[0]["file_path"]
    copying(mixed, mixed)
    r = run(PageConfig(slug=SLUG, write_via="files"), state, items, make_state(), NOW)
    assert r.startswith("page write: failed (files were written to other documents")


def test_parse_writes_takes_only_successful_calls():
    from sf_status.page.claude import ARTIFACT, parse_writes

    def use(i, ops):
        return json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": i, "name": ARTIFACT + "db_write", "input": {"ops": ops}}]}})

    def result(i, bad):
        return json.dumps({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": i, "is_error": bad, "content": "x"}]}})
    a, b = [{"op": "merge", "path": "tasks/a", "data": {}}], [{"op": "merge", "path": "tasks/b", "data": {}}]
    out = "\n".join([use("1", a), result("1", True), use("2", json.dumps(b)), result("2", False), "junk"])
    assert parse_writes(out) == (b, {}) and parse_writes(None) == ([], {})
    assert parse_writes(use("3", a)) == (a, {})  # cut off without an answer: it may have written


def test_parse_writes_reads_the_listed_documents():
    from sf_status.page.claude import ARTIFACT, parse_writes
    text = '{"notice":"x","count":1}\n<untrusted-document-1>\n{"id":"a","data":{"answer":"hi"},"version":3}\n</untrusted-document-1>'
    out = "\n".join([
        json.dumps({"message": {"content": [{"type": "tool_use", "id": "1", "name": ARTIFACT + "db_list",
                                             "input": {"collection": "tasks"}}]}}),
        json.dumps({"message": {"content": [{"type": "tool_result", "tool_use_id": "1",
                                             "content": [{"type": "text", "text": text}]}]}})])
    assert parse_writes(out) == ([], {"tasks/a": {"answer": "hi"}})


def test_failed_upload_is_tried_again_without_another_change(state, items, fake_claude):
    add_review(state)
    fake_claude.queue(Result({"result": "error", "reason": "x"}, 0), ok(3))
    run(CFG, state, items, make_state(), NOW)
    n = len(fake_claude.calls)
    assert run(CFG, state, items, make_state(), NOW + 3 * MIN) == "page write: current" and len(fake_claude.calls) == n
    fake_claude.queue(Result({"result": "ok", "uploaded": [{"sha256": SHA, "opaque_id": "asset-1"}]}, 0), ok(2))
    run(CFG, state, items, make_state(), NOW + 16 * MIN)
    assert stored(state)["assets"] == {SHA: "asset-1"}
    assert any(o["path"] == "reviews/proj-a-s1" for o in ops_of(fake_claude.calls[-1]))
