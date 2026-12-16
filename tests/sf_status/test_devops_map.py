import pytest

from sf_status import devops_map
from sf_status.devops_map import rank_for, state_for, to_ticket, version_from_iteration
from sf_status.devops_settings import DEFAULT_RANK_MAP, DevopsSettings
from sf_status.planning import Releases, Version


def settings(tmp_path, **kw):
    base = dict(org="kunde-a", project="proj-a", repo="repo-a", auth="pat", credential=tmp_path / "k",
                tenant="", client_id="", owner_id="u-1", customer_reviewer="", language="de",
                tag="FLK-bewerten", interval_minutes=10, pat_expires=None)
    base.update(kw)
    return DevopsSettings(**base)


@pytest.mark.parametrize("kind,prio,rank", [
    ("bug", 1, "critical"), ("bug", 2, "high"), ("bug", 3, "normal"), ("bug", 4, "normal"),
    ("feature", 1, "high"), ("feature", 2, "high"), ("feature", 3, "normal"), ("feature", 4, "low"),
    ("bug", None, "normal"), ("feature", 9, "normal"), ("bug", "x", "normal")])
def test_rank_table(tmp_path, kind, prio, rank):
    assert rank_for(kind, prio, settings(tmp_path)) == rank


def test_rank_map_override(tmp_path):
    s = settings(tmp_path, rank_map={"bug": {"4": "high"}, "feature": {}})
    assert rank_for("bug", 4, s) == "high" and rank_for("bug", 1, s) == "normal" and rank_for("feature", 1, s) == "normal"
    assert DEFAULT_RANK_MAP["bug"]["4"] == "normal"


@pytest.mark.parametrize("boards,factory,assessed,iteration,expected", [
    ("New", None, False, False, "new"),
    ("New", None, True, False, "assessed"),
    ("Active", None, True, False, "assessed"),
    ("Active", None, True, True, "planned"),
    ("Active", None, False, True, "planned"),
    ("Active", None, False, False, "new"),
    ("Active", "in-progress", True, True, "in-progress"),
    ("Resolved", None, True, True, "in-train"),
    ("Closed", None, True, True, "shipped"),
    ("Removed", None, False, False, "rejected"),
    ("Active", "in-train", False, False, "in-train"),
    ("Closed", "in-progress", True, True, "in-progress"),
    ("Done?", None, True, True, "new"),
    ("New", "planned", False, False, "new")])
def test_state_table(tmp_path, boards, factory, assessed, iteration, expected):
    assert state_for(boards, factory, assessed, iteration, settings(tmp_path)) == expected


def test_state_map_override(tmp_path):
    s = settings(tmp_path, state_map={"Done": "shipped"})
    assert state_for("Done", None, False, False, s) == "shipped" and state_for("Closed", None, False, False, s) == "new"


def test_version_from_iteration():
    assert version_from_iteration("Kunde\\Releases\\1.4.0") == "1.4.0"
    assert version_from_iteration("Sprint 4") == ""
    assert version_from_iteration("proj-a\\1.4.0-test.1") == ""
    assert version_from_iteration("") == ""


def item(**fields):
    base = {"System.WorkItemType": "Bug", "System.State": "Active", "System.Title": "Fix | it\nnow",
            "System.CreatedDate": "2026-12-01T09:00:00Z", "Microsoft.VSTS.Common.Priority": 1,
            "System.IterationPath": "proj-a\\1.4.0"}
    base.update(fields)
    return {"id": 42, "fields": base}


def test_effort_from_last_assessment_comment(tmp_path):
    s = settings(tmp_path)
    cs = [{"text": "<p>Verstaendnis ... <b>Aufwand:</b> S</p><p>Agenten der FLK</p>", "createdDate": "2026-12-02"},
          {"text": "Kunde: bitte schnell Aufwand: L", "createdDate": "2026-12-03"},
          {"text": "Effort: XL (Agenten der FLK)", "createdDate": "2026-12-04"}]
    t = to_ticket({**item(), "comments": cs}, None, s)
    assert t.effort == "XL" and t.state == "planned"
    t2 = to_ticket({**item(), "comments": cs[:1]}, None, s)
    assert t2.effort == "S"
    t3 = to_ticket({**item(), "comments": cs[1:2]}, None, s)
    assert t3.effort == ""
    assert to_ticket(item(), None, s).effort == ""


def test_to_ticket_columns(tmp_path):
    t = to_ticket(item(**{"System.Title": "x" * 200}), "shipped", settings(tmp_path))
    assert (t.nr, t.since, t.kind, t.rank, t.version, t.state, t.source) == (
        "T-42", "2026-12-01", "bug", "critical", "1.4.0", "shipped", "Kunde A, Boards")
    assert len(t.summary) == 80
    t2 = to_ticket(item(), None, settings(tmp_path, source_label="Kunde B"))
    assert t2.summary == "Fix / it now" and t2.source == "Kunde B"
    assert to_ticket(item(**{"System.WorkItemType": "User Story"}), None, settings(tmp_path)).kind == "feature"


def test_render_tickets_header_and_hash(tmp_path):
    rows = [to_ticket(item(), None, settings(tmp_path))]
    text = devops_map.render_tickets(rows, "2026-12-12T10:00:00Z")
    assert text.startswith("<!-- mirrored from Azure DevOps, do not edit; hash:")
    assert devops_map.inspect_file(text)[0] == "ok"
    assert devops_map.inspect_file(text.replace("T-42", "T-43"))[0] == "edited"
    assert devops_map.inspect_file("| nr |\n")[0] == "foreign"
    other = devops_map.render_tickets(rows, "2030-01-01T00:00:00Z")
    assert devops_map.inspect_file(other)[1] == devops_map.inspect_file(text)[1]


def test_render_versions_keeps_existing():
    existing = Releases(versions=[Version("1.3.0", "main", "released", "2026-11-01", "n"),
                                  Version("1.4.0", "release/1.4", "testing", "", "")])
    its = [{"name": "proj-a", "path": "\\proj-a\\Iteration"},
           {"name": "1.4.0", "path": "\\proj-a\\Iteration\\1.4.0", "attributes": {"finishDate": "2026-12-20T00:00:00Z"}},
           {"name": "1.5.0", "path": "\\proj-a\\Iteration\\1.5.0"}, {"name": "Sprint 1", "path": "\\proj-a\\Iteration\\Sprint 1"}]
    out = devops_map.render_versions(its, existing)
    assert out.startswith("## Versions") and "Sprint" not in out
    assert "| 1.3.0 | main | released | 2026-11-01 | n |" in out
    assert "| 1.4.0 | release/1.4 | testing | 2026-12-20 |  |" in out
    assert "| 1.5.0 | main | planned |  |  |" in out
    assert "Deliveries" not in out


# --- own-org (SF-7) ---

def own(tmp_path, **kw):
    from sf_status.devops_settings import OWN_ORG_RANK_MAP, OWN_ORG_STATE_MAP
    kw.setdefault("rank_map", {k: dict(v) for k, v in OWN_ORG_RANK_MAP.items()})
    kw.setdefault("state_map", dict(OWN_ORG_STATE_MAP))
    return settings(tmp_path, mode="own-org", source_label="Team A", **kw)


def own_item(wid, kind, prio, state, iteration, title="Titel", **extra):
    f = {"System.WorkItemType": kind, "Microsoft.VSTS.Common.Priority": prio, "System.State": state,
         "System.IterationPath": iteration, "System.Title": title, "System.CreatedDate": "2026-12-01T10:00:00Z"}
    f.update(extra)
    return {"id": wid, "fields": f}


@pytest.mark.parametrize("item,expected", [
    (own_item(11, "Bug", 1, "In Train", "proj-a\\3.0.3"), ("T-11", "bug", "critical", "in-train", "3.0.3")),
    (own_item(12, "User Story", 4, "Planned", "proj-a\\V4"), ("T-12", "feature", "low", "planned", "V4")),
    (own_item(13, "User Story", 2, "Shipped", "proj-a\\3.1"), ("T-13", "feature", "high", "shipped", "3.1")),
    (own_item(14, "Bug", 3, "New", ""), ("T-14", "bug", "normal", "new", "")),
    (own_item(15, "Bug", 2, "In Progress", "proj-a\\Sprint 4"), ("T-15", "bug", "high", "in-progress", "")),
])
def test_own_org_mapping(tmp_path, item, expected):
    t = to_ticket(item, "shipped", own(tmp_path))  # factory_state is ignored
    assert (t.nr, t.kind, t.rank, t.state, t.version) == expected


def test_own_org_fields(tmp_path):
    t = to_ticket(own_item(1, "Bug", 1, "New", "", **{"Custom.Aufwand": "M", "Custom.Quelle": "Kunde X"}),
                  None, own(tmp_path))
    assert (t.effort, t.source) == ("M", "Kunde X")
    t = to_ticket(own_item(2, "Bug", 1, "New", ""), None, own(tmp_path))
    assert (t.effort, t.source) == ("", "Team A")
    t = to_ticket(own_item(3, "Bug", 1, "New", "", **{"Custom.Aufwand": "XXL"}), None, own(tmp_path))
    assert t.effort == ""


def test_own_org_title_not_shortened(tmp_path):
    t = to_ticket(own_item(1, "Bug", 1, "New", "", title="x" * 200), None, own(tmp_path))
    assert t.summary == "x" * 200


def test_unbekannter_zustand_hinweis(tmp_path):
    s = own(tmp_path)
    item = own_item(21, "Bug", 1, "Active", "")
    assert devops_map.unknown_state(item, s) == "T-21: Zustand Active unbekannt"
    assert to_ticket(item, None, s).state == "new"
    assert devops_map.unknown_state(own_item(22, "Bug", 1, "New", ""), s) is None
    assert devops_map.unknown_state(item, settings(tmp_path)) is None


def test_customer_unveraendert(tmp_path):
    s = settings(tmp_path)
    item = own_item(5, "Bug", 1, "New", "proj-a\\3.1", title="y" * 100, **{"Custom.Aufwand": "M"})
    t = to_ticket(item, None, s)
    assert t.version == "" and t.effort == "" and t.source == "Kunde A, Boards" and len(t.summary) == 80
    assert version_from_iteration("proj-a\\V4") == "" and version_from_iteration("proj-a\\3.1") == ""


def test_is_assessment_requires_marker_in_last_line():
    marker = devops_map.MARKER
    assert not devops_map.is_assessment({"text": f"<p>x</p><p>{marker}</p><p>more</p>"})
    quoted = f"<blockquote><p>{marker}</p></blockquote><p>my own text</p>"
    assert not devops_map.is_assessment({"text": quoted})
    assert devops_map.is_assessment({"text": f"<p>x</p><p><em>Written by the agents of FLK ({marker}).</em></p>"})
    assert not devops_map.is_assessment({"text": ""}) and not devops_map.is_assessment({})


def test_is_assessment_accepts_render_comment_output():
    from sf_status import devops_guard
    for lang in ("de", "en"):
        html = f"<h3>Understanding</h3><p>Text</p><p><em>{devops_guard.ORIGIN[lang]}</em></p>"
        assert devops_map.is_assessment({"text": html})


def test_last_assessment_uses_datetimes():
    m = devops_map.MARKER
    cs = [{"text": f"x {m}", "createdDate": "2026-12-01T10:00:00.5Z"},
          {"text": f"x {m}", "createdDate": "2026-12-01T10:00:00.25Z"},
          {"text": f"x {m}", "createdDate": "2026-12-01T10:30:00+01:00"}]
    assert devops_map.last_assessment(cs) == "2026-12-01T10:00:00.5Z"
    assert devops_map.last_assessment(cs[:2]) == "2026-12-01T10:00:00.5Z"
    assert devops_map.last_assessment([]) is None


def test_parse_time_offset_without_colon():
    assert devops_map.parse_time("2026-12-01T10:00:00+0100") == devops_map.parse_time("2026-12-01T10:00:00+01:00")
    assert devops_map.parse_time("2026-12-01T10:00:00+0100") is not None
    assert devops_map.parse_time("nonsense") is None


def test_change_time_fallbacks():
    assert devops_map.change_time({"revisedDate": "2026-12-03T08:00:00Z"}) == "2026-12-03T08:00:00Z"
    assert devops_map.change_time({"revisedDate": "9999-01-01T00:00:00Z"}) == ""


def test_last_assessment_unparseable_date_still_exists():
    assert devops_map.last_assessment([{"text": f"x {devops_map.MARKER}", "createdDate": "garbage"}]) == "garbage"


def test_assessment_orders_by_datetime():
    m = devops_map.MARKER
    cs = [{"text": f"Effort: S {m}", "createdDate": "2026-12-01T10:00:00.5Z"},
          {"text": f"Effort: L {m}", "createdDate": "2026-12-01T10:00:00.25Z"},
          {"text": f"Effort: M {m}", "createdDate": "2026-12-01T11:00:00+02:00"}]
    # newest instant is .5Z (10:00:00.5); the +02:00 one is 09:00Z, the string sort would pick it
    assert devops_map.assessment(cs) == (True, "S")
