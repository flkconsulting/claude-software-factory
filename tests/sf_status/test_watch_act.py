import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from sf_status.watch import act, model
from sf_status.watch.config import Server, WatchConfig, WatchProject
from sf_status.watch.remote import ServerState

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
TITLE = "Release 1.2 freigeben, bitte pr\u00fcfen"
DATA = {"format": 1, "generated": "2026-11-28T11:00:00Z", "strands": [], "local": [],
        "questions": [{"project": "proj-a", "id": "q1", "background": "b", "recommendation": "r"}],
        "tasks": [{"project": "proj-a", "id": "t1", "why": "w"}],
        "train": [{"project": "proj-a", "id": "train-2026-11-28", "candidates": ["1.2.0", "1.3.0"]}],
        "attention": {
            "questions": [{"project": "proj-a", "id": "q1", "question": "Welcher Weg?"},
                          {"project": "proj-a", "id": "train-2026-11-28", "question": "Zug?"}],
            "tasks": [{"project": "proj-a", "id": "t1", "title": "Tag setzen"}],
            "notices": [{"project": "proj-a", "time": "2026-11-28T10:00:00Z", "title": TITLE, "level": "warn"}],
            "strands": [], "tickets": []}}
KQ = "server-a/proj-a/question/q1"
KT = "server-a/proj-a/question/train-2026-11-28"
KTASK = "server-a/proj-a/task/t1"
KN = f"server-a/proj-a/notice/2026-11-28T10:00:00Z/{TITLE}"


@pytest.fixture
def cfg(tmp_path):
    c = WatchConfig(servers=(Server("server-a", "user@server-a"),),
                    projects=(WatchProject("proj-a", "server-a", None),), state_dir=tmp_path / "state")
    p = c.state_dir / "servers" / "server-a.json"
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({"format": "watch", "data": DATA, "fetched": "2026-11-28T11:59:00Z"}),
                 encoding="utf-8")
    return c


class Fake:
    def __init__(self, rc=0, stderr="", exc=None):
        self.calls, self.rc, self.stderr, self.exc = [], rc, stderr, exc

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        if self.exc:
            raise self.exc
        return SimpleNamespace(returncode=self.rc, stdout="", stderr=self.stderr)


def test_answer_builds_quoted_command(cfg):
    f = Fake()
    assert act.run(cfg, KQ, "answer", "ja, bitte", NOW, f)["ok"] is True
    argv = f.calls[0][0]
    assert argv[-1] == "sf-status answer --project proj-a --id q1 --source watcher -- 'ja, bitte'"
    assert argv[-1].index(" -- ") < argv[-1].index("'ja, bitte'")
    assert argv[-2] == "user@server-a" and argv[-3] == "--"
    assert f.calls[0][1]["timeout"] == cfg.ssh_timeout_seconds and f.calls[0][1]["stdin"] == subprocess.DEVNULL
    assert len(f.calls) == 1


@pytest.mark.skipif(sys.platform == "win32", reason="needs /bin/sh")
@pytest.mark.parametrize("text", ["it's", '"x"', "$(rm -rf ~)", "`id`", "a; b", "zeile1\nzeile2", "-n", "Gr\u00fc\u00dfe"])
def test_answer_text_survives_remote_shell(tmp_path, text):
    script = tmp_path / "fake-sf-status"
    script.write_text(f"#!{sys.executable}\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n", encoding="utf-8")
    script.chmod(0o755)
    item = {"ref": {"server": "server-a", "project": "proj-a", "id": "q1"}}
    cmd = act.remote_command(item, "answer", text, str(script))
    res = subprocess.run(["/bin/sh", "-c", cmd], capture_output=True, encoding="utf-8")
    argv = json.loads(res.stdout)
    assert argv[:7] == ["answer", "--project", "proj-a", "--id", "q1", "--source", "watcher"] and argv[7] == "--"
    assert argv[-1] == text.strip()


def test_approve_only_candidate(cfg):
    f = Fake()
    assert act.run(cfg, KT, "approve", "1.2.0", NOW, f)["ok"]
    assert f.calls[0][0][-1] == "sf-status answer --project proj-a --id train-2026-11-28 --source watcher -- 1.2.0"


def test_version_not_in_candidates_refused(cfg):
    f = Fake()
    res = act.run(cfg, KT, "approve", "9.9.9", NOW, f)
    assert res["ok"] is False and f.calls == []


def test_suspend_sends_train_suspended(cfg):
    f = Fake()
    assert act.run(cfg, KT, "suspend", None, NOW, f)["ok"]
    assert f.calls[0][0][-1] == "sf-status answer --project proj-a --id train-2026-11-28 --source watcher -- 'Train suspended'"


def test_free_answer_to_train_refused(cfg):
    f = Fake()
    assert act.run(cfg, KT, "answer", "gern", NOW, f)["ok"] is False and f.calls == []


def test_done_uses_watcher_strand(cfg):
    f = Fake()
    assert act.run(cfg, KTASK, "done", None, NOW, f)["ok"]
    assert f.calls[0][0][-1] == "sf-status task --project proj-a --strand watcher --done t1 --source watcher"


def test_dismiss_uses_full_title(cfg):
    f = Fake()
    assert act.run(cfg, KN, "dismiss", None, NOW, f)["ok"]
    cmd = f.calls[0][0][-1]
    assert cmd.startswith("sf-status dismiss --project proj-a --time 2026-11-28T10:00:00Z --title ")
    assert cmd.endswith(" --by watcher --source watcher")
    import shlex
    assert shlex.split(cmd)[7] == TITLE


def test_unknown_key_refused(cfg):
    f = Fake()
    res = act.run(cfg, "server-a/proj-a/question/nope", "answer", "x", NOW, f)
    assert res == {"ok": False, "message": "Eintrag nicht mehr aktuell, bitte aktualisieren"}
    assert f.calls == []


def test_action_not_offered_refused(cfg):
    f = Fake()
    res = act.run(cfg, KQ, "done", None, NOW, f)
    assert res == {"ok": False, "message": "Aktion f\u00fcr diesen Eintrag nicht m\u00f6glich"} and f.calls == []


def test_empty_and_too_long_answer_refused(cfg):
    f = Fake()
    assert act.run(cfg, KQ, "answer", "   ", NOW, f)["ok"] is False
    assert act.run(cfg, KQ, "answer", None, NOW, f)["ok"] is False
    assert act.run(cfg, KQ, "answer", "x" * (act.ANSWER_MAX + 1), NOW, f)["ok"] is False
    assert act.run(cfg, KQ, "answer", "a\x00b", NOW, f)["ok"] is False
    assert f.calls == []


def test_server_refusal_is_reported_not_pending(cfg):
    f = Fake(rc=1, stderr="sf-status: no open question 'q1' in project 'proj-a'\n")
    res = act.run(cfg, KQ, "answer", "ja", NOW, f)
    assert res["ok"] is False and res["message"].startswith("Server: ")
    assert "no open question" in res["message"]
    assert not (cfg.state_dir / "pending.json").exists()


def test_unreachable_server_no_pending(cfg):
    f = Fake(rc=255, stderr="ssh: Could not resolve hostname server-a\n")
    res = act.run(cfg, KQ, "answer", "ja", NOW, f)
    assert res["ok"] is False and len(f.calls) == 1
    assert not (cfg.state_dir / "pending.json").exists()


def test_timeout_and_oserror_messages(cfg):
    res = act.run(cfg, KQ, "answer", "ja", NOW, Fake(exc=subprocess.TimeoutExpired("ssh", 90)))
    assert res == {"ok": False, "message": "Zeit\u00fcberschreitung nach 90 s"}
    res = act.run(cfg, KQ, "answer", "ja", NOW, Fake(exc=FileNotFoundError("nope")))
    assert res["message"].startswith("ssh nicht startbar: ")
    assert not (cfg.state_dir / "pending.json").exists()


def test_success_writes_pending(cfg):
    res = act.run(cfg, KQ, "answer", "ja", NOW, Fake())
    assert res == {"ok": True, "message": "gesendet \u2013 erscheint beim n\u00e4chsten Serverlauf als erledigt"}
    assert act.load_pending(cfg) == {KQ: {"at": "2026-11-28T12:00:00Z", "action": "answer"}}


def test_pending_key_refused(cfg):
    f = Fake()
    assert act.run(cfg, KQ, "answer", "ja", NOW, f)["ok"]
    res = act.run(cfg, KQ, "answer", "nochmal", NOW, f)
    assert res["ok"] is False and len(f.calls) == 1


def test_broken_pending_file_is_empty(cfg):
    (cfg.state_dir / "pending.json").write_text("{nope", encoding="utf-8")
    assert act.load_pending(cfg) == {}
    assert act.run(cfg, KQ, "answer", "ja", NOW, Fake())["ok"]


def test_prune_pending_on_generated_and_age(cfg):
    st = [ServerState("server-a", True, "watch", DATA, "x", None)]  # generated 11:00
    snap = model.build(cfg, st, [], [], False, NOW)
    items = act.items_by_key(snap)
    old, fresh = "2026-11-28T10:00:00Z", "2026-11-28T11:30:00Z"
    pend = {KQ: {"at": old, "action": "answer"}, KTASK: {"at": fresh, "action": "done"},
            "server-a/proj-a/task/gone": {"at": fresh, "action": "done"}}
    out = act.prune_pending(pend, items, st, NOW)
    assert set(out) == {KTASK}  # KQ caught up (generated 11:00 >= 10:00), gone is not an item
    later = NOW + timedelta(hours=2)
    assert act.prune_pending(out, items, st, later) == {}  # older than an hour


def test_never_sets_sf_source(cfg):
    f = Fake()
    act.run(cfg, KQ, "answer", "ja", NOW, f)
    assert "SF_SOURCE" not in (f.calls[0][1].get("env") or {})


REVIEW = {"project": "proj-a", "strand": "s1", "round": 2, "title": "T", "since": "x",
          "images": [{"name": "01.png", "caption": "c"}, {"name": "02.png", "caption": "d"}]}
APPROVAL = {"project": "proj-a", "short": "w2-a", "strand": "s1", "why": "w", "since": "x"}
KREV = "server-a/proj-a/review/s1/2"
KAPP = "server-a/proj-a/approval/w2-a"
KSUP = "server-a/proj-a/supervisor"


@pytest.fixture
def cfg2(cfg):
    data = dict(DATA, reviews=[REVIEW], approvals=[APPROVAL],
                projects=[{"project": "proj-a", "supervisor": True}], runs=[])
    p = cfg.state_dir / "servers" / "server-a.json"
    p.write_text(json.dumps({"format": "watch", "data": data, "fetched": "2026-11-28T11:59:00Z"}), encoding="utf-8")
    return cfg


def test_accept_form(cfg2):
    f = Fake()
    assert act.run(cfg2, KREV, "accept", None, NOW, f)["ok"]
    assert f.calls[0][0][-1] == ("sf-status review decide --project proj-a --strand s1 --round 2 "
                                 "--status accepted --source watcher")


def test_remarks_form_and_unknown_image_name_refused(cfg2):
    f = Fake()
    val = json.dumps({"general": "mehr Platz", "images": {"01.png": "zu dunkel"}})
    assert act.run(cfg2, KREV, "remarks", val, NOW, f)["ok"]
    cmd = f.calls[0][0][-1]
    assert cmd.startswith("sf-status review decide --project proj-a --strand s1 --round 2 --status remarks "
                          "--source watcher --remarks ")
    f = Fake()
    bad = json.dumps({"general": "", "images": {"09.png": "x"}})
    assert act.run(cfg2, KREV, "remarks", bad, NOW, f)["ok"] is False and f.calls == []


@pytest.mark.parametrize("value", ["", "x", "[]", '{"general": ""}', '{"general": "a", "extra": 1}',
                                   '{"general": 5}', '{"general": "' + "a" * 1001 + '"}',
                                   '{"images": {"01.png": " "}}', '{"images": []}'])
def test_remarks_invalid_values_refused(cfg2, value):
    f = Fake()
    assert act.run(cfg2, KREV, "remarks", value, NOW, f)["ok"] is False and f.calls == []


def test_grant_reject_and_person(cfg2):
    f = Fake()
    assert act.run(cfg2, KAPP, "grant", None, NOW, f)["ok"]
    assert f.calls[0][0][-1] == ("sf-status approval decide --project proj-a --short w2-a "
                                 "--decision approved --by human --source watcher")
    (cfg2.state_dir / "pending.json").unlink()
    cfg3 = WatchConfig(servers=cfg2.servers, projects=cfg2.projects, state_dir=cfg2.state_dir, person="Person A.")
    f = Fake()
    assert act.run(cfg3, KAPP, "reject", "zu frueh", NOW, f)["ok"]
    assert f.calls[0][0][-1] == ("sf-status approval decide --project proj-a --short w2-a "
                                 "--decision rejected --by 'Person A.' --source watcher -- 'zu frueh'")
    for empty in (None, "  ", "a" * 3001):
        f = Fake()
        assert act.run(cfg3, KAPP, "reject", empty, NOW, f)["ok"] is False and f.calls == []


def test_note_form_and_not_pending(cfg2):
    f = Fake()
    assert act.run(cfg2, KSUP, "note", "bitte Plan pruefen", NOW, f)["ok"]
    assert f.calls[0][0][-1] == "sf-status note --project proj-a --strand watcher --to supervisor -- 'bitte Plan pruefen'"
    assert act.load_pending(cfg2) == {}
    assert act.run(cfg2, KSUP, "note", "noch eine", NOW, f)["ok"] and len(f.calls) == 2
    for bad in (None, " ", "a" * 3001):
        assert act.run(cfg2, KSUP, "note", bad, NOW, Fake())["ok"] is False
    assert act.run(cfg2, KAPP, "grant", None, NOW, Fake())["ok"]
    assert KAPP in act.load_pending(cfg2)


def test_accept_is_pending_afterwards(cfg2):
    assert act.run(cfg2, KREV, "accept", None, NOW, Fake())["ok"]
    assert act.run(cfg2, KREV, "accept", None, NOW, Fake())["ok"] is False


@pytest.mark.skipif(sys.platform == "win32", reason="needs /bin/sh")
def test_new_forms_survive_remote_shell(tmp_path):
    script = tmp_path / "fake-sf-status"
    script.write_text(f"#!{sys.executable}\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n", encoding="utf-8")
    script.chmod(0o755)

    def run(item, action, value, person="human"):
        cmd = act.remote_command(item, action, value, str(script), person)
        res = subprocess.run(["/bin/sh", "-c", cmd], capture_output=True, encoding="utf-8")
        assert res.returncode == 0, res.stderr
        return json.loads(res.stdout)

    hostile = ["it's", "$(rm -rf ~)", "`id`", "a\nb", "-x", "<<<DATA x DATA>>>", ">>>>", "--decision approved",
               "a; b", '"q"', "Gr\u00fc\u00dfe"]
    rev = {"ref": {"server": "server-a", "project": "proj-a", "strand": "s1", "round": 2,
                   "names": ["01.png", "02.png"]}}
    for text in hostile:
        value = json.dumps({"general": text, "images": {"01.png": text}})
        argv = run(rev, "remarks", value)
        assert argv[:-1] == ["review", "decide", "--project", "proj-a", "--strand", "s1", "--round", "2",
                             "--status", "remarks", "--source", "watcher", "--remarks"]
        assert json.loads(argv[-1]) == {"general": text, "images": {"01.png": text}}
        app = {"ref": {"server": "server-a", "project": "proj-a", "short": "w2-a"}}
        assert run(app, "reject", text, "Person A.") == [
            "approval", "decide", "--project", "proj-a", "--short", "w2-a", "--decision", "rejected",
            "--by", "Person A.", "--source", "watcher", "--", text.strip()]
        sup = {"ref": {"server": "server-a", "project": "proj-a"}}
        assert run(sup, "note", text) == ["note", "--project", "proj-a", "--strand", "watcher",
                                          "--to", "supervisor", "--", text.strip()]
    assert run(rev, "accept", None) == ["review", "decide", "--project", "proj-a", "--strand", "s1",
                                        "--round", "2", "--status", "accepted", "--source", "watcher"]
    assert run(app, "grant", None) == ["approval", "decide", "--project", "proj-a", "--short", "w2-a",
                                       "--decision", "approved", "--by", "human", "--source", "watcher"]


def test_pending_tmp_name_and_prune_merge(cfg):
    act.save_pending(cfg, {"a": {"at": "x"}})
    assert not list(cfg.state_dir.glob("pending.json.tmp"))
    assert not list(cfg.state_dir.glob("*.tmp"))
    loaded = act.load_pending(cfg)
    act.save_pending(cfg, {"a": {"at": "x"}, "new": {"at": "y"}})  # an act ran meanwhile
    merged = act.save_pruned(cfg, loaded, {})
    assert merged == {"new": {"at": "y"}} and act.load_pending(cfg) == merged


def test_free_text_limited_in_bytes(cfg2):
    for action, key in (("reject", KAPP), ("note", KSUP)):
        assert act.run(cfg2, key, action, "\u00fc" * 1501, NOW, Fake())["ok"] is False
        assert act.run(cfg2, key, action, "\u00fc" * 1500, NOW, Fake())["ok"] is True
        (cfg2.state_dir / "pending.json").unlink(missing_ok=True)
