from datetime import datetime, timedelta, timezone
from pathlib import Path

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
                  "since": "2026-11-28T10:00:00Z", "source": "s"}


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
    assert (n["kind"], n["title"], n["detail"]) == ("notice", "Achtung", "warning")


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
    chats = [_chat("a", "working"), _chat("b", "idle"), _chat("c", "permission"), _chat("d", "question")]
    snap = build(_cfg(), [_state(_data())], chats, [], False, NOW)
    o = _proj(snap, "other")
    r = {i["key"]: i for i in o["running"]}
    assert r["local/chat/a/working"]["title"] == "Chat arbeitet"
    assert r["local/chat/b/idle"]["title"] == "Chat offen, wartet nicht"
    y = {i["key"]: i for i in o["yours"]}
    assert y["local/chat/c/permission"]["title"] == "Chat wartet auf Freigabe"
    assert y["local/chat/d/question"]["title"] == "Chat wartet auf Antwort"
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
    assert _proj(snap) == {"name": "p", "running": [], "yours": [], "done": []}


def test_unreachable_server_without_cache():
    st = _state(None, ok=False, fmt=None, fetched=None, error="Connection refused")
    snap = build(_cfg(), [st], [], [], False, NOW)
    assert snap["servers"] == [{"name": "s", "ok": False, "format": None, "fetched": None,
                                "age_seconds": None, "stale": True, "error": "Connection refused"}]
    assert _proj(snap) == {"name": "p", "running": [], "yours": [], "done": []}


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
