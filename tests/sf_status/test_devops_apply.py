import io
import json

import pytest

from sf_status import devops_apply, devops_cli, devops_plan, devops_zerlegung
from sf_status.devops_apply import ApplyError, apply
from sf_status.devops_client import DevopsError, RevisionConflict
from sf_status.devops_text import text_to_html
from sf_status.devops_zerlegung import load_evidence, parse
from test_devops_plan import REL, evidence, item, settings, upd

NEW = """# Zerlegung: Demo

## Epic: Buchhaltung
Epic text.

### Feature: Export nach DATEV
Feature text.

#### Story: Buchungen exportieren
Bewerten: ja
"""


class Fake:
    def __init__(self, items=None, updates=None, comments=None, fail_create_at=None, conflicts=()):
        self.items, self._updates, self._comments = items or {}, updates or {}, comments or {}
        self.fail_create_at, self.conflicts = fail_create_at, list(conflicts)
        self.calls, self.next_id, self.created = [], 100, 0

    def work_item(self, wid):
        return self.items.get(wid)

    def updates(self, wid):
        return self._updates.get(wid, [])

    def comments(self, wid):
        return self._comments.get(wid, [])

    def create_item(self, type_name, ops, validate_only=False):
        if validate_only:
            return {}
        self.created += 1
        if self.created == self.fail_create_at:
            raise DevopsError("POST wit/workitems failed (HTTP 500)")
        self.next_id += 1
        self.calls.append(("create", type_name, ops))
        return {"id": self.next_id, "rev": 1}

    def update_item(self, wid, ops, rev, validate_only=False):
        if validate_only:
            return {}
        self.calls.append(("update", wid, ops, rev))
        if self.conflicts:
            self.conflicts.pop(0)()
            raise RevisionConflict("PATCH failed (HTTP 412)")
        return {"id": wid, "rev": (rev or 0) + 1}


def setup(tmp_path, text=NEW):
    f = tmp_path / REL
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text, encoding="utf-8")
    return f


def checksum_of(tmp_path, client, st, text=None):
    d = parse((tmp_path / REL).read_text(encoding="utf-8"))
    return devops_plan.checksum(devops_plan.compute(REL, d, load_evidence(tmp_path), client, st))


def yes(_q):
    return True


def test_no_tty_writes_nothing(tmp_path, monkeypatch, capsys):
    setup(tmp_path)
    (tmp_path / ".factory").mkdir()
    called = []
    monkeypatch.setattr(devops_cli, "context_client", lambda s: called.append(s))
    args = type("A", (), {"file": REL, "plan": "x", "overwrite": [], "folder": str(tmp_path)})()
    assert devops_cli.apply_command(args, stdin=io.StringIO(""), stdout=io.StringIO()) == 2
    assert "apply needs your own terminal; run it there yourself" in capsys.readouterr().err
    assert called == []


def test_checksum_mismatch_writes_nothing(tmp_path):
    setup(tmp_path)
    c = Fake()
    with pytest.raises(ApplyError, match="plan changed since it was shown"):
        apply(tmp_path, REL, "deadbeef0000", c, settings(tmp_path), set(), yes)
    assert c.calls == []


def test_service_principal_refused(tmp_path):
    setup(tmp_path)
    c = Fake()
    with pytest.raises(ApplyError):
        apply(tmp_path, REL, "x", c, settings(tmp_path, auth="service-principal"), set(), yes)
    assert c.calls == []


def test_internals_in_field_stop_before_write(tmp_path):
    setup(tmp_path, NEW.replace("Epic text.", "Aufwand 3,5 PT"))
    st, c = settings(tmp_path), Fake()
    with pytest.raises(ApplyError, match="nothing was written"):
        apply(tmp_path, REL, checksum_of(tmp_path, c, st), c, st, set(), yes)
    assert c.calls == []


def test_creates_top_down_and_writes_ids_at_once(tmp_path):
    f = setup(tmp_path)
    st, c = settings(tmp_path), Fake(fail_create_at=3)
    with pytest.raises(DevopsError):
        apply(tmp_path, REL, checksum_of(tmp_path, c, st), c, st, set(), yes)
    text = f.read_text(encoding="utf-8")
    assert "<!-- id: 101 -->" in text and "<!-- id: 102 -->" in text and "103" not in text
    assert set(load_evidence(tmp_path)["files"][REL]) == {"101", "102"}
    rec = load_evidence(tmp_path)["files"][REL]["102"]
    assert rec["rev"] == 1 and rec["revs"] == [1] and rec["written"]["System.Title"] == "Export nach DATEV"
    # child got the real parent id
    assert {"op": "add", "path": "/relations/-", "value": {
        "rel": "System.LinkTypes.Hierarchy-Reverse",
        "url": "https://dev.azure.com/kunde-a/_apis/wit/workItems/101"}} in c.calls[1][2]


def upd_file(tmp_path, desc="Neue Beschreibung."):
    return setup(tmp_path, f"# Zerlegung: Demo\n\n## Feature: Export nach DATEV  <!-- id: 5012 -->\n{desc}\n")


def ev(**kw):
    e = evidence(written={"System.Title": "Export nach DATEV", "System.Description": text_to_html("Alt.")}, **kw)
    return e


def test_rev_conflict_retry_once_then_success(tmp_path):
    upd_file(tmp_path)
    devops_zerlegung.save_evidence(tmp_path, ev())
    comment = upd(8, {"System.History": {"newValue": "x"}, "System.CommentCount": {"oldValue": 0, "newValue": 1}})
    c = Fake(items={5012: item(5012, rev=7)}, updates={5012: []})
    st = settings(tmp_path)

    def customer_comments():  # happens between the plan and the write
        c.items[5012] = item(5012, rev=8)
        c._updates[5012] = [comment]
    c.conflicts = [customer_comments]
    res = apply(tmp_path, REL, checksum_of(tmp_path, c, st), c, st, set(), yes)
    assert res.updated == [5012] and res.skipped == []
    assert [x[3] for x in c.calls if x[0] == "update"] == [7, 8]
    assert load_evidence(tmp_path)["files"][REL]["5012"]["rev"] == 9


def test_rev_conflict_with_field_change_skipped(tmp_path):
    upd_file(tmp_path)
    devops_zerlegung.save_evidence(tmp_path, ev())
    c = Fake(items={5012: item(5012, rev=7)}, updates={5012: []})
    st = settings(tmp_path)

    def customer_edits():
        c.items[5012] = item(5012, rev=8)
        c._updates[5012] = [upd(8, {"System.Description": {"oldValue": "Alt.", "newValue": "Kunde"}})]
    c.conflicts = [customer_edits]
    res = apply(tmp_path, REL, checksum_of(tmp_path, c, st), c, st, set(), yes)
    assert res.updated == [] and len(res.skipped) == 1
    assert len([x for x in c.calls if x[0] == "update"]) == 1


def test_overwrite_asks_again(tmp_path):
    upd_file(tmp_path)
    devops_zerlegung.save_evidence(tmp_path, ev())
    c = Fake(items={5012: item(5012, rev=8)}, updates={5012: [
        upd(8, {"System.Description": {"oldValue": "Alt.", "newValue": "Kunde"}})]})
    st = settings(tmp_path)
    sum_ = checksum_of(tmp_path, c, st)
    asked = []
    res = apply(tmp_path, REL, sum_, c, st, {(5012, "System.Description")}, lambda q: asked.append(q) or True)
    assert len(asked) == 2 and res.updated == [5012]
    ops = [x for x in c.calls if x[0] == "update"][0][2]
    assert {"op": "add", "path": "/fields/System.Description", "value": text_to_html("Neue Beschreibung.")} in ops


def test_declined_writes_nothing(tmp_path):
    setup(tmp_path)
    c, st = Fake(), settings(tmp_path)
    res = apply(tmp_path, REL, checksum_of(tmp_path, c, st), c, st, set(), lambda q: False)
    assert res.created == [] and c.calls == []


def test_tag_only_added(tmp_path):
    setup(tmp_path, "# Zerlegung: Demo\n\n## Feature: Export nach DATEV  <!-- id: 5012 -->\nBewerten: ja\n")
    devops_zerlegung.save_evidence(tmp_path, evidence(written={"System.Title": "Export nach DATEV"}))
    c = Fake(items={5012: item(5012, rev=7, tags="alpha; beta")}, updates={5012: []})
    st = settings(tmp_path)
    apply(tmp_path, REL, checksum_of(tmp_path, c, st), c, st, set(), yes)
    ops = [x for x in c.calls if x[0] == "update"][0][2]
    assert ops == [{"op": "add", "path": "/fields/System.Tags", "value": "alpha; beta; FLK-bewerten"}]


def test_evidence_non_object_is_error(tmp_path):
    (tmp_path / ".factory").mkdir()
    (tmp_path / devops_zerlegung.EVIDENCE).write_text("[1]", encoding="utf-8")
    with pytest.raises(ValueError):
        devops_zerlegung.load_evidence(tmp_path)
    (tmp_path / devops_zerlegung.EVIDENCE).write_text("5", encoding="utf-8")
    with pytest.raises(ValueError):
        devops_zerlegung.load_evidence(tmp_path)


def _overwrite_setup(tmp_path, assessed):
    upd_file(tmp_path)
    devops_zerlegung.save_evidence(tmp_path, ev())
    comments = {5012: [{"text": "Agenten der FLK", "createdDate": "2026-12-01T10:00:00Z"}]} if assessed else {}
    c = Fake(items={5012: item(5012, rev=8)}, comments=comments, updates={5012: [
        upd(8, {"System.Description": {"oldValue": "Alt.", "newValue": "Kunde"}})]})
    st = settings(tmp_path)
    return apply(tmp_path, REL, checksum_of(tmp_path, c, st), c, st, {(5012, "System.Description")}, yes)


def test_overwrite_reassess_only_when_assessed(tmp_path):
    assert _overwrite_setup(tmp_path, False).reassess == []
    (tmp_path / "b").mkdir()
    assert _overwrite_setup(tmp_path / "b", True).reassess == [5012]


class _Tty(io.StringIO):
    def isatty(self):
        return True


def _cli_args(tmp_path, command="apply"):
    return type("A", (), dict(devops_command=command, file="docs/x.md", folder=str(tmp_path), plan="x",
                              overwrite=[]))()


def _repo(tmp_path):
    (tmp_path / ".factory").mkdir(exist_ok=True)
    (tmp_path / ".factory" / "devops.json").write_text(json.dumps(
        {"org": "kunde-a", "project": "proj-a", "repo": "repo-a", "owner_id": "u-1"}))
    (tmp_path / "docs").mkdir(exist_ok=True)
    (tmp_path / "docs" / "x.md").write_text(NEW)


def test_cli_non_object_evidence_is_exit_2(tmp_path, monkeypatch, capsys):
    _repo(tmp_path)
    (tmp_path / devops_zerlegung.EVIDENCE).write_text("[1]")
    monkeypatch.setattr(devops_cli, "context_client", lambda s: pytest.fail("no client"))
    assert devops_cli.apply_command(_cli_args(tmp_path), stdin=_Tty(), stdout=_Tty()) == 2
    assert "not valid JSON" in capsys.readouterr().err
    assert devops_cli.run(_cli_args(tmp_path, "plan")) == 2
    assert "not valid JSON" in capsys.readouterr().err


def test_run_dispatches_apply_without_server_config(tmp_path, monkeypatch, capsys):
    _repo(tmp_path)
    monkeypatch.setattr(devops_cli, "_load_server", lambda: pytest.fail("server config must not be read"))
    monkeypatch.setattr("sys.stdin", io.StringIO())  # never a terminal, not even with pytest -s
    monkeypatch.setattr("sys.stdout", io.StringIO())
    assert devops_cli.run(_cli_args(tmp_path)) == 2
    assert "own terminal" in capsys.readouterr().err


class Tty(io.StringIO):
    def __init__(self, text="", tty=True):
        super().__init__(text)
        self.tty = tty
        self.reads = 0

    def isatty(self):
        return self.tty

    def readline(self, *a):
        self.reads += 1
        return super().readline(*a)


def test_confirm_ja_on_terminal():
    out = Tty(tty=True)
    assert devops_apply.confirm(Tty("ja\n"), out, "Q? ") is True
    assert out.getvalue() == "Q? "


@pytest.mark.parametrize("answer", ["nein\n", "\n", "JA\n", "j\n", ""])
def test_confirm_other_answer_is_false(answer):
    assert devops_apply.confirm(Tty(answer), Tty(), "Q? ") is False


@pytest.mark.parametrize("stdin_tty,stdout_tty", [(False, True), (True, False), (False, False)])
def test_confirm_without_terminal_does_not_read(stdin_tty, stdout_tty):
    stdin, stdout = Tty("ja\n", stdin_tty), Tty(tty=stdout_tty)
    assert devops_apply.confirm(stdin, stdout, "Q? ") is False
    assert stdin.reads == 0 and stdout.getvalue() == ""


def test_create_with_missing_parent_key_raises_and_writes_no_orphan(tmp_path, monkeypatch):
    setup(tmp_path)
    st, c = settings(tmp_path), Fake()
    real = devops_plan.compute

    def child_first(*a, **kw):
        plan = real(*a, **kw)
        plan.actions.reverse()
        return plan
    monkeypatch.setattr(devops_plan, "compute", child_first)
    with pytest.raises(ApplyError, match="parent was not created"):
        apply(tmp_path, REL, checksum_of(tmp_path, c, st), c, st, set(), yes)
    assert c.calls == []
