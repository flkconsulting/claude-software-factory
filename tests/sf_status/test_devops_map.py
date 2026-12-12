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
