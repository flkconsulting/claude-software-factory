import os

import pytest

from sf_status import devops_cli, devops_map, devops_plan
from sf_status.devops_client import DevopsError
from sf_status.devops_plan import Action, Conflict, Plan, checksum, compute, managed_fields, render
from sf_status.devops_settings import DevopsSettings
from sf_status.devops_text import text_to_html
from sf_status.devops_zerlegung import parse

CRIT = "Microsoft.VSTS.Common.AcceptanceCriteria"
REL = "docs/zerlegung/x.md"


def settings(tmp_path, **kw):
    base = dict(org="kunde-a", project="proj-a", repo="repo-a", auth="azure-cli", credential=tmp_path / "k",
                tenant="", client_id="", owner_id="", customer_reviewer="", language="de",
                tag="FLK-bewerten", interval_minutes=10, pat_expires=None)
    base.update(kw)
    return DevopsSettings(**base)


class FakeClient:
    def __init__(self, items=None, updates=None, comments=None, reject=None):
        self.items, self._updates, self._comments, self.reject = items or {}, updates or {}, comments or {}, reject
        self.calls = []

    def work_item(self, wid):
        self.calls.append(("work_item", wid))
        return self.items.get(wid)

    def updates(self, wid):
        self.calls.append(("updates", wid))
        return self._updates.get(wid, [])

    def comments(self, wid):
        self.calls.append(("comments", wid))
        return self._comments.get(wid, [])

    def create_item(self, type_name, ops, validate_only=False):
        self.calls.append(("create_item", type_name, ops, validate_only))
        if self.reject:
            raise DevopsError(self.reject)
        return {}

    def update_item(self, wid, ops, rev, validate_only=False):
        self.calls.append(("update_item", wid, ops, rev, validate_only))
        if self.reject:
            raise DevopsError(self.reject)
        return {}


NEW = """# Zerlegung: Demo

## Epic: Buchhaltung
Epic text.

### Feature: Export nach DATEV
Feature text.

#### Story: Buchungen exportieren
Bewerten: ja
Akzeptanzkriterien:
- Datei entsteht
"""

OLD = """# Zerlegung: Demo

## Feature: Export nach DATEV  <!-- id: 5012 -->
Neue Beschreibung.

### Story: Buchungen exportieren  <!-- id: 5013 -->
Beschreibung.
"""


def item(wid, title="Export nach DATEV", rev=7, tags="", kids=()):
    rels = [{"rel": "System.LinkTypes.Hierarchy-Forward", "url": f"https://dev.azure.com/kunde-a/_apis/wit/workItems/{k}"}
            for k in kids]
    return {"id": wid, "rev": rev, "fields": {"System.Title": title, "System.Tags": tags}, "relations": rels}


def evidence(rev=7, revs=(6, 7), written=None, ids=(5012,)):
    written = written if written is not None else {"System.Title": "Export nach DATEV",
                                                   "System.Description": text_to_html("Neue Beschreibung.")}
    return {"files": {REL: {str(i): {"rev": rev, "revs": list(revs), "written": dict(written), "parent": None}
                            for i in ids}}}


def one_feature(text=None):
    return parse(text or "# Zerlegung: Demo\n\n## Feature: Export nach DATEV  <!-- id: 5012 -->\nNeu.\n")


def upd(rev, fields=None, by="Kunde A"):
    u = {"rev": rev, "revisedBy": {"id": "u1", "displayName": by}, "revisedDate": "9999-01-01T00:00:00Z"}
    if fields is not None:
        u["fields"] = {**fields, "System.ChangedDate": {"newValue": "2026-12-10T10:00:00Z"}}
    return u


def test_new_tree_creates_top_down(tmp_path):
    c = FakeClient()
    plan = compute(REL, parse(NEW), {"files": {}}, c, settings(tmp_path))
    assert [a.kind for a in plan.actions] == ["create"] * 3
    assert [a.type_name for a in plan.actions] == ["Epic", "Feature", "User Story"]
    epic, feat, story = plan.actions
    assert epic.key == "Epic:Buchhaltung" and epic.parent is None
    assert feat.key == "Epic:Buchhaltung/Feature:Export nach DATEV" and feat.parent == epic.key
    assert story.parent == feat.key
    assert [a.add_tag for a in plan.actions] == [False, False, True]
    assert story.fields[CRIT] == text_to_html("- Datei entsteht")
    assert all(call[3] for call in c.calls if call[0] == "create_item")  # validate_only
    # a child of a new parent is validated without a parent link
    story_call = [call for call in c.calls if call[0] == "create_item"][2]
    assert not any(op["path"] == "/relations/-" for op in story_call[2])


def test_create_under_existing_parent_validates_with_link(tmp_path):
    c = FakeClient({4711: item(4711, "Epic")})
    d = parse("# Zerlegung: Demo\nElternteil: #4711\n\n## Feature: Neu\n")
    plan = compute(REL, d, {"files": {}}, c, settings(tmp_path))
    assert plan.actions[0].parent == 4711
    ops = [call for call in c.calls if call[0] == "create_item"][0][2]
    assert any(op["path"] == "/relations/-" for op in ops)


def test_unknown_id_refused(tmp_path):
    c = FakeClient()
    with pytest.raises(ValueError, match="#5012 does not come from a decomposition"):
        compute(REL, one_feature(), {"files": {}}, c, settings(tmp_path))
    assert c.calls == []


def test_criteria_without_field_refused(tmp_path):
    c = FakeClient()
    with pytest.raises(ValueError, match="criteria"):
        compute(REL, parse(NEW), {"files": {}}, c, settings(tmp_path, criteria_field=""))
    assert c.calls == []


def test_partial_type_map_refused_before_network(tmp_path):
    c = FakeClient()
    with pytest.raises(ValueError, match="type_map"):
        compute(REL, parse(NEW), {"files": {}}, c, settings(tmp_path, type_map={"epic": "Epic"}))
    assert c.calls == []


def test_managed_fields_follow_criteria_field(tmp_path):
    assert managed_fields(settings(tmp_path)) == ("System.Title", "System.Description", CRIT)
    assert managed_fields(settings(tmp_path, criteria_field="")) == ("System.Title", "System.Description")


def test_customer_comment_is_no_conflict(tmp_path):
    comment = upd(8, {"System.History": {"newValue": "<div>Frage</div>"}, "System.CommentCount": {"oldValue": 0, "newValue": 1},
                      "System.Rev": {"oldValue": 7, "newValue": 8}})
    c = FakeClient({5012: item(5012, rev=8)}, {5012: [upd(6, {"System.Title": {"newValue": "x"}}), comment]})
    plan = compute(REL, one_feature(), evidence(), c, settings(tmp_path))
    assert plan.conflicts == []
    assert plan.actions[0].fields == {"System.Description": text_to_html("Neu.")}


def test_foreign_field_change_is_conflict(tmp_path):
    edit = upd(8, {"System.Description": {"oldValue": "<p>a</p>", "newValue": "<p>b</p>"}})
    c = FakeClient({5012: item(5012, rev=8)}, {5012: [edit]})
    d = one_feature("# Zerlegung: Demo\n\n## Feature: Neuer Titel  <!-- id: 5012 -->\nNeu.\n")
    plan = compute(REL, d, evidence(), c, settings(tmp_path))
    assert plan.conflicts == [Conflict(5012, "System.Description", "Kunde A", "2026-12-10T10:00:00Z", "<p>a</p>", "<p>b</p>")]
    assert plan.actions[0].fields == {"System.Title": "Neuer Titel"}
    assert plan.actions[0].rev == 8


def test_conflict_only_action_is_dropped(tmp_path):
    edit = upd(8, {"System.Description": {"oldValue": "a", "newValue": "b"}})
    c = FakeClient({5012: item(5012, rev=8)}, {5012: [edit]})
    plan = compute(REL, one_feature(), evidence(), c, settings(tmp_path))
    assert plan.actions == [] and len(plan.conflicts) == 1


def test_conflict_when_file_changes_and_boards_differs(tmp_path):
    edit = upd(8, {"System.Title": {"oldValue": "Export nach DATEV", "newValue": "Von Hand"}}, by="FLK Agent")
    c = FakeClient({5012: item(5012, "Von Hand", rev=8)}, {5012: [edit]})
    d = one_feature("# Zerlegung: Demo\n\n## Feature: Neuer Titel  <!-- id: 5012 -->\nNeue Beschreibung.\n")
    plan = compute(REL, d, evidence(), c, settings(tmp_path))
    assert [(x.field, x.by) for x in plan.conflicts] == [("System.Title", "FLK Agent")]


def test_no_conflict_when_file_does_not_change_field(tmp_path):
    # acceptance case of 0.19.0: Boards title changed by hand, file unchanged
    edit = upd(8, {"System.Title": {"oldValue": "Export nach DATEV", "newValue": "Von Hand"}}, by="FLK Agent")
    c = FakeClient({5012: item(5012, "Von Hand", rev=8)}, {5012: [edit]})
    d = one_feature("# Zerlegung: Demo\n\n## Feature: Export nach DATEV  <!-- id: 5012 -->\nNeue Beschreibung.\n")
    plan = compute(REL, d, evidence(), c, settings(tmp_path))
    assert plan.conflicts == [] and plan.actions == []
    assert "no changes" in render(plan)


def test_no_conflict_when_boards_value_equals_file(tmp_path):
    edit = upd(8, {"System.Title": {"oldValue": "Export nach DATEV", "newValue": "Neuer Titel"}})
    c = FakeClient({5012: item(5012, "Neuer Titel", rev=8)}, {5012: [edit]})
    d = one_feature("# Zerlegung: Demo\n\n## Feature: Neuer Titel  <!-- id: 5012 -->\nNeue Beschreibung.\n")
    plan = compute(REL, d, evidence(), c, settings(tmp_path))
    assert plan.conflicts == [] and plan.actions == []


def test_render_shows_titles_not_keys(tmp_path):
    d = parse("# Zerlegung: Demo\n\n## Feature: Abnahme Export\n\n### Story: Datei pruefen\n")
    out = render(compute(REL, d, {"files": {}}, FakeClient(), settings(tmp_path)))
    assert "Feature: Abnahme Export" in out and "under Abnahme Export" in out
    assert "Feature:Abnahme Export" not in out


def test_plan_checksum_stable_across_runs(tmp_path):
    runs = [checksum(compute(REL, parse(NEW), {"files": {}}, FakeClient(), settings(tmp_path))) for _ in range(2)]
    assert runs[0] == runs[1]


def test_tag_compare_ignores_case(tmp_path):
    c = FakeClient({5012: item(5012, tags="flk-BEWERTEN")})
    d = one_feature("# Zerlegung: Demo\n\n## Feature: Export nach DATEV  <!-- id: 5012 -->\nNeue Beschreibung.\nBewerten: ja\n")
    assert compute(REL, d, evidence(), c, settings(tmp_path)).actions == []
    act = Action("update", "k", 5012, "Feature", {}, None, True, 7, False)
    assert devops_plan.ops_for(act, settings(tmp_path), c.items[5012]) == [
        {"op": "add", "path": "/fields/System.Tags", "value": "flk-BEWERTEN"}]


def test_work_item_fetched_once_per_updated_entry(tmp_path):
    c = FakeClient({5012: item(5012)})
    plan = compute(REL, one_feature(), evidence(), c, settings(tmp_path))
    assert len(plan.actions) == 1
    assert [x for x in c.calls if x == ("work_item", 5012)] == [("work_item", 5012)]


def test_own_apply_revision_is_no_conflict(tmp_path):
    own = upd(8, {"System.Title": {"oldValue": "a", "newValue": "b"}}, by="FLK Agent")
    c = FakeClient({5012: item(5012, rev=8)}, {5012: [own]})
    plan = compute(REL, one_feature(), evidence(rev=7, revs=(6, 7, 8)), c, settings(tmp_path))
    assert plan.conflicts == []


def test_unchanged_text_makes_no_action(tmp_path):
    c = FakeClient({5012: item(5012)})
    d = one_feature("# Zerlegung: Demo\n\n## Feature: Export nach DATEV  <!-- id: 5012 -->\nNeue Beschreibung.\n")
    assert compute(REL, d, evidence(), c, settings(tmp_path)).actions == []


def test_reassess_flag(tmp_path):
    marked = [{"text": f"<p>Understanding {devops_map.MARKER}</p>", "createdDate": "2026-12-08T09:00:00Z"}]
    c = FakeClient({5012: item(5012)}, comments={5012: marked})
    plan = compute(REL, one_feature(), evidence(), c, settings(tmp_path))
    assert plan.actions[0].reassess is True
    assert "assessed – reassessment needed" in render(plan)
    c2 = FakeClient({5012: item(5012)})
    assert compute(REL, one_feature(), evidence(), c2, settings(tmp_path)).actions[0].reassess is False


def test_title_change_alone_does_not_reassess(tmp_path):
    marked = [{"text": f"<p>x {devops_map.MARKER}</p>", "createdDate": "2026-12-08T09:00:00Z"}]
    c = FakeClient({5012: item(5012)}, comments={5012: marked})
    d = one_feature("# Zerlegung: Demo\n\n## Feature: Anderer Titel  <!-- id: 5012 -->\nNeue Beschreibung.\n")
    assert compute(REL, d, evidence(), c, settings(tmp_path)).actions[0].reassess is False


def test_gone_listed(tmp_path):
    c = FakeClient({5012: item(5012)})
    plan = compute(REL, one_feature(), evidence(ids=(5012, 5099)), c, settings(tmp_path))
    assert plan.gone == [5099]
    assert "#5099" in render(plan)


def test_duplicate_warning(tmp_path):
    c = FakeClient({4711: item(4711, "Epic", kids=(60,)), 60: item(60, "Neu")})
    d = parse("# Zerlegung: Demo\nElternteil: #4711\n\n## Feature: Neu\n")
    plan = compute(REL, d, {"files": {}}, c, settings(tmp_path))
    assert plan.warnings == ['possible duplicate: "Neu" under #4711 is #60']
    assert len(plan.actions) == 1


def test_validate_only_rejection_stops(tmp_path):
    c = FakeClient(reject="HTTP 400 on POST workitems")
    with pytest.raises(ValueError, match="Epic:Buchhaltung.*HTTP 400"):
        compute(REL, parse(NEW), {"files": {}}, c, settings(tmp_path))
    assert len([x for x in c.calls if x[0] == "create_item"]) == 1


def test_tag_added_to_existing_item_keeps_other_tags(tmp_path):
    c = FakeClient({5012: item(5012, tags="a; b")})
    d = one_feature("# Zerlegung: Demo\n\n## Feature: Export nach DATEV  <!-- id: 5012 -->\nNeue Beschreibung.\nBewerten: ja\n")
    plan = compute(REL, d, evidence(), c, settings(tmp_path))
    assert plan.actions[0].add_tag is True and plan.actions[0].fields == {}
    ops = devops_plan.ops_for(plan.actions[0], settings(tmp_path), c.items[5012])
    assert ops == [{"op": "add", "path": "/fields/System.Tags", "value": "a; b; FLK-bewerten"}]


def _act(title="T", rev=1):
    return Action("create", "Epic:T", None, "Epic", {"System.Title": title}, None, False, rev, False)


def test_checksum_stable_and_sensitive():
    base = Plan([_act()], [Conflict(1, "System.Title", "a", "t1", "o", "n")])
    same = Plan([_act()], [Conflict(1, "System.Title", "a", "t1", "o", "n")])
    assert checksum(base) == checksum(same) and len(checksum(base)) == 12
    assert checksum(Plan([_act("Other")], base.conflicts)) != checksum(base)
    assert checksum(Plan([_act(rev=99)], [Conflict(1, "System.Title", "a", "t2", "o", "n")])) == checksum(base)
    assert render(base).splitlines()[-1] == f"plan checksum: {checksum(base)}"


def _repo(tmp_path, text=NEW):
    import json
    (tmp_path / ".factory").mkdir(exist_ok=True)
    (tmp_path / ".factory" / "devops.json").write_text(json.dumps(
        {"org": "kunde-a", "project": "proj-a", "repo": "repo-a", "owner_id": "u-1"}))
    (tmp_path / "docs").mkdir(exist_ok=True)
    (tmp_path / "docs" / "x.md").write_text(text)


def _args(tmp_path, file="docs/x.md"):
    return type("A", (), dict(devops_command="plan", file=file, folder=str(tmp_path)))()


def test_cli_plan_runs_without_server_config(tmp_path, monkeypatch, capsys):
    _repo(tmp_path)
    monkeypatch.setattr(devops_cli, "_load_server", lambda: pytest.fail("server config must not be read"))
    monkeypatch.setattr(devops_cli, "context_client", lambda s: FakeClient())
    assert devops_cli.run(_args(tmp_path)) == 0
    out = capsys.readouterr().out
    assert "Epic: Buchhaltung" in out and out.splitlines()[-1].startswith("plan checksum: ")
    assert devops_cli.run(_args(tmp_path, str(tmp_path / "docs" / "x.md"))) == 0


def test_cli_plan_exit_codes(tmp_path, monkeypatch, capsys):
    assert devops_cli.run(_args(tmp_path)) == 2  # no settings
    _repo(tmp_path)
    assert devops_cli.run(_args(tmp_path, "docs/missing.md")) == 2
    assert devops_cli.run(_args(tmp_path, "/etc/hosts")) == 2  # outside the repository
    (tmp_path / "docs" / "bad.md").write_text("no heading\n")
    assert devops_cli.run(_args(tmp_path, "docs/bad.md")) == 2

    class Down(FakeClient):
        def work_item(self, wid):
            raise DevopsError("GET wit/workitems: HTTP 503")

    monkeypatch.setattr(devops_cli, "context_client", lambda s: Down())
    _repo(tmp_path, "# Zerlegung: D\n\n## Feature: F  <!-- id: 9 -->\n")
    import json
    (tmp_path / ".factory" / "devops-zerlegung.json").write_text(json.dumps(
        {"files": {"docs/x.md": {"9": {"rev": 1, "revs": [1], "written": {}, "parent": None}}}}))
    assert devops_cli.run(_args(tmp_path)) == 1


def test_invisible_item_warns_without_history_call(tmp_path):
    class NoHistory(FakeClient):
        def updates(self, wid):
            raise DevopsError("GET updates: HTTP 404")

    c = NoHistory()
    plan = compute(REL, one_feature(), evidence(), c, settings(tmp_path))
    assert plan.warnings == ["not visible (#5012)"] and plan.actions == [] and plan.conflicts == []
    assert "not visible (#5012)" in render(plan)


def test_cli_plan_evidence_errors_are_told_apart(tmp_path, monkeypatch, capsys):
    _repo(tmp_path)
    ev = tmp_path / ".factory" / "devops-zerlegung.json"
    ev.write_text("{not json")
    assert devops_cli.run(_args(tmp_path)) == 2
    assert "not valid JSON" in capsys.readouterr().err
    if os.geteuid() == 0:
        pytest.skip("root can still read a file with mode 0")
    ev.chmod(0)  # unreadable: OSError, not a JSON problem
    assert devops_cli.run(_args(tmp_path)) == 2
    err = capsys.readouterr().err
    ev.chmod(0o644)
    assert "cannot read" in err and "not valid JSON" not in err


def test_update_dry_run_has_no_parent_link(tmp_path):
    c = FakeClient({5012: item(5012)})
    ev = evidence(written={"System.Title": "Export nach DATEV", "System.Description": text_to_html("Alt.")})
    ev["files"][REL]["5012"]["parent"] = 4711
    plan = compute(REL, one_feature(), ev, c, settings(tmp_path))
    assert plan.actions[0].kind == "update" and plan.actions[0].parent == 4711
    ops = [call for call in c.calls if call[0] == "update_item"][0][2]
    assert ops and not any(op["path"] == "/relations/-" for op in ops)


def test_render_starts_with_notice(tmp_path):
    from sf_status import devops_context
    assert render(Plan()).startswith(devops_context.NOTICE + "\n")
    plan = compute(REL, parse(NEW), {"files": {}}, FakeClient(), settings(tmp_path))
    assert render(plan).startswith(devops_context.NOTICE + "\n")


def test_shared_work_item_cache_across_duplicate_check_and_update(tmp_path):
    c = FakeClient({4711: item(4711, "Epic", kids=(5012,)), 5012: item(5012)})
    d = parse("# Zerlegung: Demo\nElternteil: #4711\n\n## Feature: Neu\n\n"
              "## Feature: Export nach DATEV  <!-- id: 5012 -->\nNeu.\n")
    plan = compute(REL, d, evidence(), c, settings(tmp_path))
    assert sorted(a.kind for a in plan.actions) == ["create", "update"]
    fetched = [x[1] for x in c.calls if x[0] == "work_item"]
    assert sorted(fetched) == [4711, 5012]
