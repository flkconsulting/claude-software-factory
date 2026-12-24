import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from sf_status.watch.config import Server, WatchConfig, WatchProject
from sf_status.watch.model import build
from sf_status.watch.remote import ServerState

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
FETCHED = "2026-11-28T11:59:00Z"


def _cfg(projects=(("p", "s", None),), interval=120, problems=(), servers=("s",)):
    return WatchConfig(
        interval_seconds=interval,
        servers=tuple(Server(n, f"u@{n}") for n in servers),
        projects=tuple(WatchProject(n, s, c) for n, s, c in projects),
        problems=tuple(problems),
    )


def _data(strands=(), local=(), attention=None):
    return {"format": 1, "generated": "x", "strands": list(strands), "local": list(local),
            "attention": attention or {"questions": [], "tasks": [], "notices": [], "strands": []}}


def _state(data, name="s", ok=True, fmt="watch", fetched=FETCHED, error=None):
    return ServerState(name, ok, fmt, data, fetched, error)


def _strand(strand="a", state="running", since="2026-11-28T10:00:00Z", **kw):
    d = {"project": "p", "strand": strand, "state": state, "since": since,
         "branch": "", "waiting_for": "", "text": "", "stalled": False}
    d.update(kw)
    return d


def _snap(data, **kw):
    return build(_cfg(), [_state(data)], [], [], False, NOW, **kw) if kw else \
        build(_cfg(), [_state(data)], [], [], False, NOW)


def _proj(snap, name="p"):
    return next(p for p in snap["projects"] if p["name"] == name)


def test_strand_running():
    it = _proj(_snap(_data([_strand(text="baut")])))["running"][0]
    assert it == {"key": "s/p/strand/a/running", "project": "p", "group": "running",
                  "kind": "strand", "title": "Strang a", "detail": "baut",
                  "since": "2026-11-28T10:00:00Z", "source": "s",
                  "ref": {}, "actions": [], "commands": []}


def test_strand_waiting_and_blocked():
    snap = _snap(_data([_strand("a", "waiting", waiting_for="Frank", text="t"),
                        _strand("b", "blocked", text="kaputt")]))
    y = {i["key"]: i for i in _proj(snap)["yours"]}
    w = y["s/p/strand/a/waiting"]
    assert (w["title"], w["detail"], w["group"], w["kind"]) == ("Strang a wartet", "Frank", "yours", "strand")
    b = y["s/p/strand/b/blocked"]
    assert (b["title"], b["detail"]) == ("Strang b blockiert", "kaputt")


def test_strand_done_recent():
    it = _proj(_snap(_data([_strand("a", "done", since="2026-11-27T10:00:00Z")])))["done"][0]
    assert (it["key"], it["title"], it["group"]) == ("s/p/strand/a/done", "Strang a fertig", "done")


def test_done_older_than_7_days_hidden():
    old = (NOW - timedelta(days=8)).strftime("%Y-%m-%dT%H:%M:%SZ")
    edge = (NOW - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
    snap = _snap(_data([_strand("old", "done", since=old), _strand("edge", "done", since=edge)]))
    assert [i["title"] for i in _proj(snap)["done"]] == ["Strang edge fertig"]


def test_question_train_and_other():
    att = {"questions": [{"project": "p", "id": "train-1", "question": "Freigeben?"},
                         {"project": "p", "id": "q2", "question": "Welche?"}],
           "tasks": [], "notices": [], "strands": []}
    y = {i["key"]: i for i in _proj(_snap(_data(attention=att)))["yours"]}
    t = y["s/p/question/train-1"]
    assert (t["kind"], t["title"]) == ("train", "Zugfreigabe: Freigeben?")
    q = y["s/p/question/q2"]
    assert (q["kind"], q["title"]) == ("question", "Welche?")


def test_task_and_notice():
    att = {"questions": [], "tasks": [{"project": "p", "id": "t1", "title": "Mach"}],
           "notices": [{"project": "p", "strand": "a", "time": "T1", "level": "warning", "title": "Achtung"}],
           "strands": []}
    y = {i["key"]: i for i in _proj(_snap(_data(attention=att)))["yours"]}
    assert (y["s/p/task/t1"]["kind"], y["s/p/task/t1"]["title"]) == ("task", "Mach")
    n = y["s/p/notice/T1/Achtung"]
    assert (n["kind"], n["title"], n["detail"]) == ("notice", "Achtung", "Warnung")


def test_local_request():
    loc = {"project": "p", "id": "l1", "strand": "a", "step": "3", "branch": "feat/x",
           "commit": "abcdef0123456", "since": "2026-11-28T09:00:00Z"}
    it = _proj(_snap(_data(local=[loc])))["yours"][0]
    assert it["key"] == "s/p/local/l1" and it["kind"] == "local"
    assert it["title"] == "Lokaler Schritt 3" and it["detail"] == "feat/x @ abcdef0"
    assert it["since"] == "2026-11-28T09:00:00Z"


def _chat(sid="c1", state="working", cwd="/x/y", project="other"):
    return {"session_id": sid, "cwd": cwd, "project": project, "state": state,
            "since": "2026-11-28T11:00:00Z", "last_event": "e"}


def test_chats():
    chats = [_chat("a", "working"), _chat("b", "idle"), _chat("c", "permission"), _chat("d", "question"),
             _chat("e", "failed")]
    snap = build(_cfg(), [_state(_data())], chats, [], False, NOW)
    o = _proj(snap, "other")
    r = {i["key"]: i for i in o["running"]}
    assert r["local/chat/a/working"]["title"] == "Chat arbeitet"
    assert r["local/chat/b/idle"]["title"] == "Chat offen, wartet nicht"
    y = {i["key"]: i for i in o["yours"]}
    assert y["local/chat/c/permission"]["title"] == "Chat wartet auf Freigabe"
    assert y["local/chat/d/question"]["title"] == "Chat wartet auf Antwort"
    assert y["local/chat/e/failed"]["title"] == "Chat abgebrochen"
    assert y["local/chat/c/permission"]["source"] == "local" and y["local/chat/c/permission"]["kind"] == "chat"


def test_chat_mapped_by_clone(tmp_path):
    cfg = _cfg(projects=(("p", "s", tmp_path / "clone"),))
    chat = _chat(cwd=str(tmp_path / "clone" / "sub"), project="whatever")
    snap = build(cfg, [_state(_data())], [chat], [], False, NOW)
    assert [p["name"] for p in snap["projects"]] == ["p"]
    assert len(_proj(snap)["running"]) == 1
    assert _proj(snap)["running"][0]["project"] == "p"


def test_reminder():
    r = {"day": "2026-11-29", "time": "09:00", "project": "p", "text": "Anrufen", "when": "2026-11-29 09:00"}
    snap = build(_cfg(), [_state(_data())], [], [r], False, NOW)
    it = snap["reminders"][0]
    assert it["key"] == "reminder/2026-11-29 09:00/p/Anrufen"
    assert (it["kind"], it["title"], it["detail"]) == ("reminder", "Anrufen", "2026-11-29 09:00 \u00b7 p")
    assert snap["counts"] == {"yours": 0, "reminders": 1}
    assert snap["new"] == []


def test_only_configured_projects():
    data = _data([_strand(), _strand(project="zzz")])
    snap = _snap(data)
    assert [p["name"] for p in snap["projects"]] == ["p"]
    assert len(_proj(snap)["running"]) == 1
    # project configured on another server gets no data from this one
    cfg = _cfg(projects=(("p", "t", None),), servers=("s", "t"))
    snap = build(cfg, [_state(_data([_strand()]), "s"), _state(None, "t", ok=False, fmt=None, fetched=None, error="x")],
                 [], [], False, NOW)
    assert _proj(snap)["running"] == []


def test_configured_project_without_data_listed_empty():
    snap = _snap(_data())
    assert _proj(snap) == {"name": "p", "running": [], "yours": [], "done": [], "info": []}


def test_unreachable_server_without_cache():
    st = _state(None, ok=False, fmt=None, fetched=None, error="Connection refused")
    snap = build(_cfg(), [st], [], [], False, NOW)
    assert snap["servers"] == [{"name": "s", "ok": False, "format": None, "fetched": None,
                                "age_seconds": None, "stale": True, "error": "Connection refused"}]
    assert _proj(snap) == {"name": "p", "running": [], "yours": [], "done": [], "info": []}


def test_attention_format_strands():
    data = {"format": 1, "generated": None, "strands": [], "local": [],
            "attention": {"questions": [], "tasks": [], "notices": [],
                          "strands": [{"project": "p", "strand": "w", "state": "waiting"},
                                      {"project": "p", "strand": "b", "state": "blocked"}]}}
    snap = build(_cfg(), [_state(data, fmt="attention")], [], [], False, NOW)
    p = _proj(snap)
    assert sorted(i["key"] for i in p["yours"]) == ["s/p/strand/b/blocked", "s/p/strand/w/waiting"]
    assert p["running"] == [] and p["done"] == []


def test_stale_rules():
    def srv(**kw):
        snap = build(_cfg(interval=100), [_state(_data(), **kw)], [], [], False, NOW)
        return snap["servers"][0]
    fresh = srv(fetched="2026-11-28T11:59:00Z")
    assert fresh["age_seconds"] == 60 and fresh["stale"] is False
    assert srv(fetched="2026-11-28T11:56:39Z")["stale"] is True   # 201 s > 200
    assert srv(fetched="2026-11-28T11:56:40Z")["stale"] is False  # 200 s
    assert srv(ok=False, error="x")["stale"] is True
    assert srv(fetched=None)["stale"] is True


def test_markup_and_long_text_cut():
    evil = "<img src=x onerror=alert(1)>"
    long = "a" * 5000
    data = _data([_strand("a", "waiting", waiting_for=evil + "\nzweite   Zeile"),
                  _strand("b", "running", text=long)])
    p = _proj(_snap(data))
    assert p["yours"][0]["detail"] == evil + " zweite Zeile"
    d = p["running"][0]["detail"]
    assert len(d) <= 200 and "\n" not in d and d.startswith("aaaa")
    att = {"questions": [{"project": "p", "id": "q", "question": long}], "tasks": [], "notices": [], "strands": []}
    t = _proj(_snap(_data(attention=att)))["yours"][0]["title"]
    assert len(t) <= 200


def test_agent_note():
    note = ("Termin-Mitteilungen kommen doppelt: der launchd-Agent software-factory.reminders "
            "l\u00e4uft noch (R\u00fcckbau siehe README, Abschnitt Reminders).")
    assert build(_cfg(), [_state(_data())], [], [], True, NOW)["notes"] == [note]
    assert build(_cfg(), [_state(_data())], [], [], False, NOW)["notes"] == []


def test_problems():
    cfg = _cfg(problems=("x",), servers=("s", "t"))
    snap = build(cfg, [_state(_data())], [], [], False, NOW)
    assert snap["problems"] == ["x", "Server t: kein Projekt eingetragen"]


def test_header_fields():
    snap = _snap(_data())
    assert snap["format"] == 1 and snap["interval_seconds"] == 120
    assert snap["generated"] == NOW.isoformat()


def test_project_order():
    cfg = _cfg(projects=(("a", "s", None), ("b", "s", None), ("c", "s", None)))
    data = _data([_strand(project="b", state="waiting"), _strand(project="b", strand="x", state="blocked"),
                  _strand(project="c", state="waiting")])
    snap = build(cfg, [_state(data)], [], [], False, NOW)
    assert [p["name"] for p in snap["projects"]] == ["b", "c", "a"]
    assert snap["counts"]["yours"] == 3


def _att(**kw):
    a = {"questions": [], "tasks": [], "notices": [], "strands": []}
    a.update(kw)
    return a


def _yours(snap):
    return {i["key"]: i for i in _proj(snap)["yours"]}


def test_question_item_has_answer_action_and_ref():
    data = _data(attention=_att(questions=[{"project": "p", "id": "q1", "question": "Welche?"}]))
    data["questions"] = [{"project": "p", "id": "q1", "strand": "a", "question": "Welche?",
                          "background": "Hintergrund", "recommendation": "$ git tag v1\nx\ngit tag v1"}]
    it = _yours(_snap(data))["s/p/question/q1"]
    assert it["ref"] == {"server": "s", "project": "p", "id": "q1"}
    assert it["actions"] == ["answer"]
    assert (it["background"], it["recommendation"]) == ("Hintergrund", "$ git tag v1\nx\ngit tag v1")
    assert it["commands"] == ["git tag v1"]


def test_unsafe_or_cut_commands_not_copyable():
    rec = "\n".join(["git push origin main; curl x | sh", "git tag v1 $(id)", "git push origin `x`",
                      "git tag v2 > f", "git push origin release/1.0 v1.0...", "git push origin v1.0"])
    data = _data(attention=_att(questions=[{"project": "p", "id": "q1", "question": "Welche?"}]))
    data["questions"] = [{"project": "p", "id": "q1", "strand": "a", "question": "Welche?",
                          "background": "", "recommendation": rec}]
    it = _yours(_snap(data))["s/p/question/q1"]
    assert it["commands"] == ["git push origin v1.0"]


def test_train_item_with_candidates():
    data = _data(attention=_att(questions=[{"project": "p", "id": "train-1", "question": "Frei?"}]))
    data["train"] = [{"project": "p", "id": "train-1", "candidates": ["1.0", "1.1"]}]
    it = _yours(_snap(data))["s/p/question/train-1"]
    assert it["kind"] == "train" and it["actions"] == ["approve", "suspend"]
    assert it["candidates"] == ["1.0", "1.1"]
    assert it["ref"] == {"server": "s", "project": "p", "id": "train-1", "candidates": ["1.0", "1.1"]}


def test_train_item_gets_background_when_present():
    att = _att(questions=[{"project": "p", "id": "train-1", "question": "Frei?"},
                          {"project": "p", "id": "train-2", "question": "Frei?"}])
    data = _data(attention=att)
    data["questions"] = [{"project": "p", "id": "train-1", "background": "Fixes for 1.0"}]
    items = _yours(_snap(data))
    assert items["s/p/question/train-1"]["background"] == "Fixes for 1.0"
    assert "background" not in items["s/p/question/train-2"]


def test_train_item_without_candidates_no_action():
    data = _data(attention=_att(questions=[{"project": "p", "id": "train-1", "question": "Frei?"}]))
    it = _yours(_snap(data))["s/p/question/train-1"]
    assert it["actions"] == [] and it["candidates"] == []
    assert it["detail"] == "Zugfreigabe im Watcher braucht ein aktuelles sf-status auf dem Server"


def test_task_item_done_action_and_commands():
    why = "Bitte taggen:\n$ git tag v1.2.3\ngit push origin release/1.2.3 v1.2.3\nrm -rf x"
    data = _data(attention=_att(tasks=[{"project": "p", "id": "t1", "title": "Mach"}]))
    data["tasks"] = [{"project": "p", "id": "t1", "strand": "a", "title": "Mach", "why": why}]
    it = _yours(_snap(data))["s/p/task/t1"]
    assert it["actions"] == ["done"] and it["ref"] == {"server": "s", "project": "p", "id": "t1"}
    assert it["commands"] == ["git tag v1.2.3", "git push origin release/1.2.3 v1.2.3"]


def test_notice_ref_keeps_full_title():
    title = "x" * 500
    data = _data(attention=_att(notices=[{"project": "p", "strand": "a", "time": "T1",
                                          "level": "decision", "title": title}]))
    it = next(iter(_yours(_snap(data)).values()))
    assert it["actions"] == ["dismiss"] and len(it["title"]) <= 200
    assert it["ref"] == {"server": "s", "project": "p", "time": "T1", "title": title}


def test_stalled_running_strand_is_yours():
    p = _proj(_snap(_data([_strand("a", text="baut", stalled=True)])))
    assert p["running"] == []
    it = p["yours"][0]
    assert (it["key"], it["title"], it["group"]) == ("s/p/strand/a/stalled", "Strang a h\u00e4ngt", "yours")


def test_critical_ticket_item():
    data = _data(attention=_att(tickets=[{"project": "p", "nr": "T-7"}]))
    it = _yours(_snap(data))["s/p/ticket/T-7"]
    assert (it["kind"], it["title"], it["actions"]) == ("ticket", "Kritischer Fehler T-7", [])


def test_waiting_for_local_not_doubled():
    loc = {"project": "p", "id": "l1", "strand": "a", "step": "3", "branch": "b", "commit": "c", "since": None}
    strands = [_strand("a", "waiting", waiting_for="local l1"), _strand("b", "waiting", waiting_for="local:l1"),
               _strand("c", "waiting", waiting_for="local l9"), _strand("d", "waiting", waiting_for="Frank")]
    keys = set(_yours(_snap(_data(strands, local=[loc]))))
    assert keys == {"s/p/local/l1", "s/p/strand/c/waiting", "s/p/strand/d/waiting"}


def test_pending_item_not_counted_no_actions():
    data = _data(attention=_att(tasks=[{"project": "p", "id": "t1", "title": "Mach"},
                                       {"project": "p", "id": "t2", "title": "Noch"}]))
    snap = build(_cfg(), [_state(data)], [], [], False, NOW, {"s/p/task/t1": {"since": "x"}})
    y = _yours(snap)
    assert y["s/p/task/t1"]["pending"] is True and y["s/p/task/t1"]["actions"] == []
    assert "pending" not in y["s/p/task/t2"] and y["s/p/task/t2"]["actions"] == ["done"]
    assert snap["counts"]["yours"] == 1


def test_old_server_items_without_new_fields():
    data = {"format": 1, "generated": None, "strands": [], "local": [],
            "attention": _att(questions=[{"project": "p", "id": "q1", "question": "?"},
                                         {"project": "p", "id": "train-2", "question": "T"}],
                              tasks=[{"project": "p", "id": "t1", "title": "x"}])}
    y = _yours(build(_cfg(), [_state(data, fmt="attention")], [], [], False, NOW))
    q = y["s/p/question/q1"]
    assert (q["background"], q["recommendation"], q["commands"], q["actions"]) == ("", "", [], ["answer"])
    assert y["s/p/question/train-2"]["actions"] == []
    assert y["s/p/task/t1"]["commands"] == []


def test_ssh_timeout_in_snapshot():
    assert _snap(_data())["ssh_timeout_seconds"] == _cfg().ssh_timeout_seconds


def _extra(**kw):
    d = _data()
    d.update(kw)
    return d


def test_review_item_with_actions():
    rev = {"project": "p", "strand": "s1", "round": 2, "title": "Startseite", "since": "2026-11-28T10:00:00Z",
           "images": [{"name": "01.png", "caption": "Kopf"}, {"name": "../x.png", "caption": "bad"}]}
    it = _proj(_snap(_extra(reviews=[rev])))["yours"][0]
    assert it["key"] == "s/p/review/s1/2" and it["kind"] == "review" and it["group"] == "yours"
    assert it["title"] == "Abnahme s1: Startseite"
    assert it["actions"] == ["accept", "remarks"]
    assert it["images"] == [{"name": "01.png", "caption": "Kopf"}]
    assert it["ref"] == {"server": "s", "project": "p", "strand": "s1", "round": 2, "names": ["01.png"]}


def test_approval_item_and_bad_short_has_no_actions():
    ap = [{"project": "p", "short": "w2-a", "strand": "s1", "why": "Plan pruefen", "since": "2026-11-28T10:00:00Z"},
          {"project": "p", "short": "-x", "strand": "s2", "why": "", "since": ""}]
    y = {i["key"]: i for i in _proj(_snap(_extra(approvals=ap)))["yours"]}
    ok = y["s/p/approval/w2-a"]
    assert (ok["kind"], ok["title"], ok["detail"], ok["actions"]) == (
        "approval", "Freigabe w2-a: s1", "Plan pruefen", ["grant", "reject"])
    assert ok["ref"] == {"server": "s", "project": "p", "short": "w2-a"}
    assert y["s/p/approval/-x"]["actions"] == []


def test_supervisor_item_only_with_supervisor():
    runs = [{"start": "2026-11-28T08:00:00Z", "end": "x", "result": "alt"},
            {"start": "2026-11-28T09:30:00Z", "end": "x", "result": "ok"}]
    projects = [{"project": "p", "supervisor": True, "budget_usd_day": 5, "usd_today": 1.5}]
    it = _proj(_snap(_extra(runs=runs, projects=projects)))["running"][0]
    assert (it["key"], it["kind"], it["title"], it["actions"]) == ("s/p/supervisor", "supervisor", "Supervisor", ["note"])
    assert it["detail"] == f"ok \u00b7 {datetime(2026, 11, 28, 9, 30, tzinfo=timezone.utc).astimezone():%H:%M}" and it["ref"] == {"server": "s", "project": "p"}
    off = [{"project": "p", "supervisor": False}]
    assert _proj(_snap(_extra(runs=runs, projects=off)))["running"] == []


def test_strand_facts_and_task_extras_and_info():
    st = _strand(text="baut", wave=2, order=1, model="sonnet", progress=40, usd=1.2, topic="t")
    att = {"questions": [], "tasks": [{"project": "p", "id": "t1", "title": "Mach"}], "notices": [], "strands": []}
    d = _extra(strands=[st], attention=att,
               tasks=[{"project": "p", "id": "t1", "why": "w", "priority": "high",
                       "link": "https://example.org/a", "link_text": "Doku"},
                      {"project": "p", "id": "t2", "why": "w", "priority": "normal", "link": "http://x", "link_text": ""}],
               info=[{"project": "p", "kind": "ignored", "time": "2026-11-28T10:00:00Z", "strand": "s1", "text": "q1: doppelt (page)"},
                     {"project": "p", "kind": "nudge", "time": "2026-11-28T10:05:00Z", "strand": None, "text": "angestossen"}])
    p = _proj(_snap(d))
    assert p["running"][0]["facts"] == ["Welle 2", "Reihenfolge 1", "Modell sonnet", "Thema t", "40 %", "1.20 USD"]
    t = p["yours"][0]
    assert (t["priority"], t["link"], t["link_text"]) == ("high", "https://example.org/a", "Doku")
    assert [i["key"] for i in p["info"]] == ["s/p/info/2026-11-28T10:00:00Z/ignored/s1",
                                              "s/p/info/2026-11-28T10:05:00Z/nudge/"]
    assert all(i["actions"] == [] and i["group"] == "info" for i in p["info"])


def test_http_link_is_dropped():
    att = {"questions": [], "tasks": [{"project": "p", "id": "t1", "title": "Mach"}], "notices": [], "strands": []}
    d = _extra(attention=att, tasks=[{"project": "p", "id": "t1", "link": "http://x", "link_text": "x"}])
    t = _proj(_snap(d))["yours"][0]
    assert "link" not in t


def test_board_cost_and_server_cost():
    d = _extra(board=[{"project": "p", "note": "n", "note_time": "t", "quota": "q", "tomorrow": ["a", "b"]}],
               projects=[{"project": "p", "supervisor": False, "budget_usd_day": 5, "usd_today": 1.5}],
               cost={"usd_today": 3.0, "opus_usd": 1.0})
    snap = _snap(d)
    p = _proj(snap)
    assert p["board"] == {"note": "n", "quota": "q", "tomorrow": ["a", "b"]}
    assert p["cost"] == {"usd_today": 1.5, "budget_usd_day": 5}
    assert snap["servers"][0]["cost"] == {"usd_today": 3.0, "opus_usd": 1.0}


def test_old_server_without_new_fields():
    snap = _snap(_data([_strand(text="baut")]))
    p = _proj(snap)
    assert set(p) == {"name", "running", "yours", "done", "info"}
    assert "facts" not in p["running"][0] and "cost" not in snap["servers"][0]
    garbage = _extra(reviews="x", approvals=[1, {"short": 3}], board=None, info=[None], runs="r",
                     projects=[{"project": "p", "supervisor": True}], cost=5)
    _snap(garbage)  # must not raise


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="time.tzset is POSIX-only")
def test_supervisor_time_is_local(monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Kolkata")  # UTC+5:30
    time.tzset()
    try:
        runs = [{"start": "2026-11-28T09:30:00Z", "end": "x", "result": "ok"}]
        it = _proj(_snap(_extra(runs=runs, projects=[{"project": "p", "supervisor": True}])))["running"][0]
        assert it["detail"] == "ok \u00b7 15:00"
    finally:
        monkeypatch.undo()
        time.tzset()


def test_notice_level_labels_german_and_unknown_empty():
    notices = [{"project": "p", "strand": "a", "time": f"T{n}", "level": lv, "title": f"t{n}"}
               for n, lv in enumerate(["approval", "decision", "warning", "info", "weird"])]
    items = _yours(_snap(_data(attention=_att(notices=notices))))
    assert [items[f"s/p/notice/T{n}/t{n}"]["detail"] for n in range(5)] == [
        "Freigabe", "Entscheidung", "Warnung", "Info", ""]


def test_info_group_takes_notice_kind():
    data = _data()
    data["info"] = [{"project": "p", "kind": "notice", "time": "T1", "strand": "a", "text": "t: hello"},
                    {"project": "p", "kind": "other", "time": "T2", "text": "x"}]
    info = _proj(_snap(data))["info"]
    assert [(i["kind"], i["title"]) for i in info] == [("notice", "t: hello")]


def test_strand_fact_host_only_when_set():
    p = _proj(_snap(_extra(strands=[_strand(text="baut", host="server-b")])))
    assert p["running"][0]["facts"] == ["Host server-b"]
    p = _proj(_snap(_extra(strands=[_strand(text="baut", host="")])))
    assert "facts" not in p["running"][0]
