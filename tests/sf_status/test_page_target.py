import json
from datetime import datetime, timedelta, timezone

import pytest

from sf_status import collect, events
from sf_status.collect import State, StrandView
from sf_status.page.target import MACHINES, PAGE_FIELDS, build, delta, hash_of, machine_trigger, ops
from sf_status.projects import Project

NOW = datetime(2026, 11, 29, 12, 0, 0, tzinfo=timezone.utc)
PLAN = ("| short | strand | approval | starts when | branch |\n"
        "| --- | --- | --- | --- | --- |\n"
        "| b2 | Beta | requested | later | feature/b |\n")
SHA = "a" * 64


@pytest.fixture
def items(tmp_path):
    repo = tmp_path / "repo"
    (repo / "planning").mkdir(parents=True)
    (repo / "planning" / "wave-plan.md").write_text(PLAN)
    return [Project(name="proj-a", title="A", folder=str(repo))]


def add(state, event, ago=timedelta(0)):
    events.append(state, "proj-a", {"strand": "s1", **event}, NOW - ago)


def make_state(usd=1.0, text="working"):
    s = State()
    s.strands["proj-a/s1"] = StrandView("proj-a", "s1", "running", "2026-11-29T10:00:00Z", "feature/x", text,
                                        usd=usd, waiting_for="human, heavy-run")
    s.usage = {"by_model": {"claude-opus-x": {"usd": usd}}}
    s.runs = [{"start": "2026-11-29T09:00:00Z", "end": "2026-11-29T09:05:00Z", "result": "ok"}]
    return s


@pytest.fixture
def filled(state, items):
    add(state, {"kind": "question", "strand": "s1", "id": "s1-1", "question": "Which?", "background": "b",
                "recommendation": "A"}, timedelta(hours=3))
    add(state, {"kind": "task", "strand": "s1", "id": "t1", "title": "Do", "why": "w"}, timedelta(hours=3))
    add(state, {"kind": "notice", "strand": "s1", "level": "warning", "title": "Careful", "text": "x"},
        timedelta(hours=2))
    add(state, {"kind": "review_request", "strand": "s1", "round": 1, "title": "Look",
                "images": [{"name": "01.png", "caption": "c", "sha256": SHA}]}, timedelta(hours=1))
    add(state, {"kind": "approval_request", "strand": "s1", "short": "b2", "text": "ok?"}, timedelta(hours=1))
    return state


def test_hash_ignores_timestamps_and_cost(filled, items):
    a = build(filled, items, make_state(usd=1.0), NOW)
    b = build(filled, items, make_state(usd=2.5), NOW + timedelta(minutes=7))
    assert a.hash == b.hash and a.volatile != b.volatile


def test_hash_changes_with_content(filled, items):
    a = build(filled, items, make_state(), NOW)
    b = build(filled, items, make_state(text="new report text"), NOW)
    assert a.hash != b.hash
    assert a.hash == hash_of(a.docs)


def test_paths_follow_the_schema(filled, items):
    t = build(filled, items, make_state(), NOW)
    assert {"board/state", "strands/proj-a-s1", "questions/proj-a-s1-1", "tasks/proj-a-t1", "reviews/proj-a-s1",
            "approvals/proj-a-b2"} <= set(t.docs)
    assert any(p.startswith("notices/20261129-") for p in t.docs)
    assert t.docs["strands/proj-a-s1"]["waiting_for"] == ["human", "heavy-run"]
    assert "usd" not in t.docs["strands/proj-a-s1"] and t.volatile["strands/proj-a-s1"] == {"usd": 1.0}
    assert t.docs["approvals/proj-a-b2"] == {"project": "proj-a", "short": "b2", "strand": "s1", "text": "ok?",
                                             "open": True, "since": "2026-11-29T11:00:00Z", "ready": False,
                                             "supervised": False}


def test_closed_item_written_open_false(filled, items):
    add(filled, {"kind": "answer", "question_id": "s1-1", "text": "A"}, timedelta(hours=2))
    t = build(filled, items, make_state(), NOW)
    assert t.docs["questions/proj-a-s1-1"]["open"] is False
    add(filled, {"kind": "question", "strand": "s1", "id": "old", "question": "q", "background": "b",
                 "recommendation": "r"}, timedelta(hours=40))
    add(filled, {"kind": "answer", "question_id": "old", "text": "A"}, timedelta(hours=30))
    add(filled, {"kind": "task_done", "id": "t1"}, timedelta(hours=1))
    t = build(filled, items, make_state(), NOW)
    assert "questions/proj-a-old" not in t.docs
    assert t.docs["tasks/proj-a-t1"]["open"] is False


def test_closed_approval_and_review(filled, items):
    add(filled, {"kind": "approval", "short": "b2", "decision": "rejected"}, timedelta(minutes=5))
    add(filled, {"kind": "review", "round": 1, "status": "accepted", "strand": "s1"}, timedelta(minutes=5))
    t = build(filled, items, make_state(), NOW)
    assert t.docs["reviews/proj-a-s1"]["open"] is False
    assert t.docs["approvals/proj-a-b2"]["open"] is False
    t = build(filled, items, make_state(), NOW + timedelta(hours=25))
    assert "reviews/proj-a-s1" not in t.docs


def test_new_round_replaces_old_document(filled, items):
    add(filled, {"kind": "review", "round": 1, "status": "remarks", "strand": "s1"}, timedelta(minutes=30))
    add(filled, {"kind": "review_request", "strand": "s1", "round": 2, "title": "Again",
                 "images": [{"name": "02.png", "caption": "d", "sha256": "b" * 64}]}, timedelta(minutes=10))
    (filled / "page").mkdir()
    (filled / "page" / "state.json").write_text(json.dumps({"assets": {"b" * 64: "asset-1"}}))
    doc = build(filled, items, make_state(), NOW).docs["reviews/proj-a-s1"]
    assert doc["round"] == 2 and doc["open"] is True and doc["title"] == "Again"
    assert doc["images"] == [{"name": "02.png", "caption": "d", "asset_id": "asset-1"}]


def test_unknown_asset_is_empty(filled, items):
    assert build(filled, items, make_state(), NOW).docs["reviews/proj-a-s1"]["images"][0]["asset_id"] == ""


def test_done_strand_older_than_a_day_omitted(filled, items):
    s = make_state()
    s.strands["proj-a/old"] = StrandView("proj-a", "old", "done", "2026-11-28T10:00:00Z")
    s.strands["proj-a/new"] = StrandView("proj-a", "new", "done", "2026-11-29T10:00:00Z")
    t = build(filled, items, s, NOW)
    assert "strands/proj-a-old" not in t.docs and "strands/proj-a-new" in t.docs


def test_board_tomorrow_note_quota(filled, items):
    add(filled, {"kind": "tomorrow", "strand": "s1", "lines": ["a", "b"]}, timedelta(hours=2))
    add(filled, {"kind": "note", "strand": "s1", "text": "hello"}, timedelta(hours=1))
    add(filled, {"kind": "note", "strand": "s1", "text": "private", "to": "supervisor"}, timedelta(minutes=1))
    t = build(filled, items, make_state(), NOW)
    assert t.docs["board/tomorrow"]["lines"] == ["a", "b"]
    assert t.docs["board/state"]["note"] == "hello" and t.docs["board/state"]["quota"] == ""
    assert "board/tomorrow" not in build(filled, items, make_state(), NOW + timedelta(hours=19)).docs
    assert t.volatile["board/state"]["cost"] == {"usd_today": 1.0, "opus_usd": 1.0}


def test_delta_never_deletes_strands_or_board(filled, items):
    new = build(filled, items, make_state(), NOW)
    written = {**new.docs, "strands/proj-a-gone": {"x": 1}, "board/old": {"x": 1},
               "notices/20261128-120000-abc123": {"title": "t"}}
    to_set, to_delete = delta(new, written, False)
    assert to_delete == ["notices/20261128-120000-abc123"]
    assert list(to_set) == ["board/state"]


def test_delta_sends_changed_and_new_documents(filled, items):
    old = build(filled, items, make_state(), NOW)
    new = build(filled, items, make_state(text="changed"), NOW)
    to_set, _ = delta(new, old.docs, False)
    assert set(to_set) == {"board/state", "strands/proj-a-s1"}
    assert to_set["strands/proj-a-s1"]["usd"] == 1.0
    assert set(delta(new, None, False)[0]) == set(new.docs)


def test_heartbeat_only_board_state(filled, items):
    new = build(filled, items, make_state(), NOW)
    to_set, to_delete = delta(new, {}, True)
    assert list(to_set) == ["board/state"] and to_delete == []
    assert to_set["board/state"]["updated"] == "2026-11-29T12:00:00Z"


def test_ops_never_carry_page_fields_and_open_only_when_changed(filled, items):
    new = build(filled, items, make_state(), NOW)
    written = {p: {**d, "answer": "x", "done": True} for p, d in new.docs.items()}
    written["questions/proj-a-s1-1"]["open"] = False
    to_set = {p: {**d, "answer": "y", "decision": {}} for p, d in new.docs.items()}
    result = ops(to_set, ["notices/a", "strands/x", "questions/q"], written)
    for o in result:
        assert not set(o.get("data", {})) & PAGE_FIELDS
    by = {o["path"]: o for o in result}
    assert "open" in by["questions/proj-a-s1-1"]["data"]
    assert "open" not in by["tasks/proj-a-t1"]["data"]
    assert [o for o in result if o["op"] == "delete"] == [{"op": "delete", "path": "notices/a"},
                                                          {"op": "delete", "path": "questions/q"}]
    assert all(o["op"] == "merge" for o in result if o["op"] != "delete")
    new_doc = ops({"tasks/proj-a-t1": new.docs["tasks/proj-a-t1"]}, [], {})
    assert new_doc[0]["data"]["open"] is True


def test_index_maps_every_page_writable_path(filled, items):
    t = build(filled, items, make_state(), NOW)
    assert t.index["questions/proj-a-s1-1"] == ("question", "proj-a", "s1-1", {"since": "2026-11-29T09:00:00Z"})
    assert t.index["tasks/proj-a-t1"] == ("task", "proj-a", "t1", {"strand": "s1", "since": "2026-11-29T09:00:00Z"})
    assert t.index["reviews/proj-a-s1"] == ("review", "proj-a", "s1", {"round": 1})
    assert t.index["approvals/proj-a-b2"] == ("approval", "proj-a", "b2", {"since": "2026-11-29T11:00:00Z"})
    path = next(p for p in t.docs if p.startswith("notices/"))
    assert t.index[path][0] == "notice" and t.index[path][3] == {"title": "Careful"}
    writable = {p for p in t.docs if p.split("/")[0] in ("questions", "tasks", "notices", "reviews", "approvals")}
    assert writable == set(t.index)


def test_no_secret_or_path_fields(filled, items):
    t = build(filled, items, make_state(), NOW)
    blob = json.dumps([t.docs, t.volatile])
    assert str(filled) not in blob and "/home/" not in blob


def test_since_is_the_latest_request_time(filled, items):
    t = build(filled, items, make_state(), NOW)
    assert t.docs["questions/proj-a-s1-1"]["since"] == "2026-11-29T09:00:00Z"
    assert t.docs["tasks/proj-a-t1"]["since"] == "2026-11-29T09:00:00Z"
    assert t.docs["approvals/proj-a-b2"]["since"] == "2026-11-29T11:00:00Z"
    # re-asked question, re-opened task, re-requested approval: since moves to the new request
    add(filled, {"kind": "answer", "question_id": "s1-1", "text": "A"}, timedelta(minutes=50))
    add(filled, {"kind": "question", "strand": "s1", "id": "s1-1", "question": "Which now?",
                "background": "b", "recommendation": "A"}, timedelta(minutes=30))
    add(filled, {"kind": "task_done", "id": "t1"}, timedelta(minutes=50))
    add(filled, {"kind": "task", "strand": "s1", "id": "t1", "title": "Do again", "why": "w"}, timedelta(minutes=30))
    add(filled, {"kind": "approval", "short": "b2", "decision": "rejected", "by": "human", "text": "tests"},
        timedelta(minutes=50))
    add(filled, {"kind": "approval_request", "strand": "s1", "short": "b2", "text": "again"}, timedelta(minutes=30))
    t = build(filled, items, make_state(), NOW)
    for path in ("questions/proj-a-s1-1", "tasks/proj-a-t1", "approvals/proj-a-b2"):
        assert t.docs[path]["since"] == "2026-11-29T11:30:00Z" and t.docs[path]["open"] is True, path
        assert t.index[path][3]["since"] == "2026-11-29T11:30:00Z"
    assert "since" not in PAGE_FIELDS


def test_dropped_out_items_are_deleted(filled, items):
    """Questions, tasks, approvals and reviews that left the target (24 h after closing, or gone) are deleted:
    the read run takes closed documents too (F6), so the page must not keep them for ever."""
    new = build(filled, items, make_state(), NOW)
    gone = {"questions/proj-a-old": {"id": "old", "open": True}, "approvals/proj-a-c9": {"short": "c9", "open": False},
            "tasks/proj-a-t9": {"id": "t9", "open": False}, "reviews/proj-a-s9": {"strand": "s9", "open": False}}
    written = {**new.docs, **gone, "strands/proj-a-gone": {"x": 1}, "notices/20200101-000000-abcdef": {"title": "t"}}
    to_set, to_delete = delta(new, written, False)
    assert to_delete == sorted([*gone, "notices/20200101-000000-abcdef"])
    assert list(to_set) == ["board/state"]
    deletes = [o["path"] for o in ops(to_set, to_delete, written) if o["op"] == "delete"]
    assert deletes == to_delete


def test_closed_item_stays_until_it_drops_out(filled, items):
    add(filled, {"kind": "answer", "question_id": "s1-1", "text": "A"}, timedelta(minutes=50))
    t = build(filled, items, make_state(), NOW)
    assert t.docs["questions/proj-a-s1-1"]["open"] is False and "questions/proj-a-s1-1" in t.index
    assert delta(t, dict(t.docs), False)[1] == []
    later = build(filled, items, make_state(), NOW + timedelta(hours=25))
    assert "questions/proj-a-s1-1" in delta(later, dict(t.docs), False)[1]



def test_strand_doc_has_host(filled, items):
    s = make_state()
    s.strands["proj-a/s1"].host, s.strands["proj-a/s1"].unreachable = "server-b", True
    doc = build(filled, items, s, NOW).docs["strands/proj-a-s1"]
    assert doc["host"] == "server-b" and doc["unreachable"] is True
    local = build(filled, items, make_state(), NOW).docs["strands/proj-a-s1"]
    assert local["host"] == "" and local["unreachable"] is False


def test_board_state_has_hosts(filled, items):
    s = make_state()
    row = {"name": "server-b", "role": "workbench", "free_gb": 4.0, "total_gb": 16.0, "reserved_gb": 5.0,
           "min_free_gb": 8, "brake": "low", "strands": 2, "slots": 3, "max_strands": 4}
    s.hosts = [row]
    t = build(filled, items, s, NOW)
    assert t.docs["board/state"]["hosts"] == [{"name": "server-b", "role": "workbench", "brake": "low",
                                               "strands": 2, "min_free_gb": 8, "slots": 3, "max_strands": 4}]
    assert t.volatile["board/state"]["hosts"] == [row]
    s.hosts = [{**row, "free_gb": 6.5}]  # memory alone does not change the hash
    assert build(filled, items, s, NOW).hash == t.hash
    assert build(filled, items, make_state(), NOW).docs["board/state"]["hosts"] == []


def test_board_state_carries_helpers_without_changing_hash(filled, items):
    s = make_state()
    s.strands["proj-a/s1"] = StrandView("proj-a", "s1", "running", "2026-11-29T10:00:00Z", helpers=2)
    s.strands["proj-a/s2"] = StrandView("proj-a", "s2", "running", "2026-11-29T10:00:00Z")
    t = build(filled, items, s, NOW)
    assert t.volatile["board/state"]["helpers"] == {"proj-a-s1": 2}
    assert "helpers" not in t.docs["strands/proj-a-s1"]
    s.strands["proj-a/s2"].helpers = None  # unknown (no strand file) is written as null, not left out as 0
    assert build(filled, items, s, NOW).volatile["board/state"]["helpers"] == {"proj-a-s1": 2, "proj-a-s2": None}
    s.strands["proj-a/s2"].helpers = 0
    s.strands["proj-a/s1"].helpers = 5  # a changed count alone causes no extra write
    assert build(filled, items, s, NOW).hash == t.hash


def machines(mem=10.0, rss=2.0, state="running", tool="Bash", lane="ab", last="t1", ctx=10, cost=1.0, cpu=5,
             helpers=1, strands=1):
    rows = [{"project": "proj-a", "strand": f"strang-{i}", "state": state, "activity": {"tool": tool},
             "rss_gb": rss, "lane": lane, "last": last, "context_pct": ctx, "cost_usd": cost, "cpu_pct": cpu,
             "helpers": [{"type": "x"}] * helpers} for i in range(strands)]
    return {"v": 1, "time": "t", "subscription": {"five_hour_pct": ctx},
            "hosts": [{"name": "server-a", "mem_used_gb": mem, "cpu_pct": cpu, "strands": rows}]}


def test_trigger_ignores_lane_times_and_costs():
    a = machines()
    b = machines(lane="zz", last="t2", ctx=50, cost=9.0, cpu=80)
    assert machine_trigger(a) == machine_trigger(b) != ""
    assert machine_trigger(None) == ""


def test_trigger_changes_on_strand_start_state_and_half_gb():
    base = machine_trigger(machines())
    assert machine_trigger(machines(strands=2)) != base
    assert machine_trigger(machines(state="idle")) != base
    assert machine_trigger(machines(tool="Edit")) != base
    assert machine_trigger(machines(helpers=2)) != base
    assert machine_trigger(machines(mem=10.6)) != base
    assert machine_trigger(machines(rss=2.6)) != base
    assert machine_trigger(machines(mem=10.2, rss=2.1)) == base


def test_machines_not_in_main_hash(filled, items):
    s = make_state()
    s.machines = machines()
    a = build(filled, items, s, NOW)
    s.machines = machines(mem=30.0, state="idle", strands=3)
    b = build(filled, items, s, NOW)
    assert a.hash == b.hash and a.docs[MACHINES] == {"v": 1}
    assert a.volatile[MACHINES] != b.volatile[MACHINES] and a.trigger != b.trigger
    assert MACHINES not in build(filled, items, make_state(), NOW).docs


def test_heartbeat_writes_machines(filled, items):
    s = make_state()
    s.machines = machines()
    new = build(filled, items, s, NOW)
    to_set, _ = delta(new, dict(new.docs), True)
    assert set(to_set) == {"board/state", MACHINES} and to_set[MACHINES]["hosts"]
    assert set(delta(new, dict(new.docs), False)[0]) == {"board/state", MACHINES}


def test_page_question_limits_raised(state, items):
    add(state, {"kind": "question", "id": "s1-2", "question": "q" * 1000, "background": "b" * 1000,
                "recommendation": "r" * 1000})
    d = build(state, items, make_state(), NOW).docs["questions/proj-a-s1-2"]
    assert (len(d["question"]), len(d["background"]), len(d["recommendation"])) == (1000, 1000, 1000)


def test_page_question_long_text_cut_at_3000():
    from sf_status import render
    text = "\n".join(["x" * 1000] * 4)
    out = render._long(text, render.QUESTION_LINE_MAX, render.QUESTION_LONG_MAX)
    assert len(out) == 3000 and out.endswith("...")
    assert len(render._long(text)) == 803  # 4 lines of 200 + 3 newlines; default limits (watcher, strand tiles) unchanged


def test_waiting_approval_stays_until_the_strand_starts(filled, items, tmp_path):
    (tmp_path / "repo" / "planning" / "wave-plan.md").write_text(PLAN.replace("requested", "yes (human, 2026-11-29, page)"))
    add(filled, {"kind": "approval", "strand": "server", "short": "b2", "decision": "approved"}, timedelta(minutes=5))
    late = NOW + timedelta(days=2)
    doc = build(filled, items, make_state(), late).docs["approvals/proj-a-b2"]
    assert doc["open"] is False and doc["result"] == "waiting" and doc["reason"] and "ready" not in doc
    assert "approvals/proj-a-b2" not in build(filled, items, make_state(), NOW + timedelta(days=8)).docs
    add(filled, {"kind": "start", "strand": "b2", "topic": "t", "text": "x"}, timedelta(minutes=1))
    assert build(filled, items, make_state(), NOW).docs["approvals/proj-a-b2"]["result"] == "started"
    assert "approvals/proj-a-b2" not in build(filled, items, make_state(), late).docs
