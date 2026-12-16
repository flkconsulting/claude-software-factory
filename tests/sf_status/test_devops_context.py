import json

import pytest

from sf_status import devops_cli, devops_context, devops_guard, devops_map
from sf_status.devops_client import DevopsError
from sf_status.devops_settings import DevopsSettings


def settings(tmp_path, **kw):
    base = dict(org="kunde-a", project="proj-a", repo="repo-a", auth="azure-cli", credential=tmp_path / "k",
                tenant="", client_id="", owner_id="", customer_reviewer="", language="de",
                tag="FLK-bewerten", interval_minutes=10, pat_expires=None)
    base.update(kw)
    return DevopsSettings(**base)


def rel(kind, wid):
    return {"rel": kind, "url": f"https://dev.azure.com/kunde-a/_apis/wit/workItems/{wid}"}


def item(wid, kind, title, state="Active", desc="", criteria="", relations=()):
    f = {"System.WorkItemType": kind, "System.Title": title, "System.State": state, "System.Description": desc}
    if criteria:
        f["Microsoft.VSTS.Common.AcceptanceCriteria"] = criteria
    return {"id": wid, "rev": 3, "fields": f, "relations": list(relations)}


class FakeClient:
    def __init__(self, items, comments=None):
        self.items, self._comments = items, comments or {}

    def work_item(self, wid):
        return self.items.get(wid)

    def comments(self, wid):
        return self._comments.get(wid, [])


def tree():
    return {
        11: item(11, "Epic", "Epic title", relations=[rel("System.LinkTypes.Hierarchy-Forward", 12)]),
        12: item(12, "Feature", "Feature title", desc="<p>" + "x" * 400 + "</p>",
                 relations=[rel("System.LinkTypes.Hierarchy-Reverse", 11),
                            rel("System.LinkTypes.Hierarchy-Forward", 13),
                            rel("System.LinkTypes.Hierarchy-Forward", 14)]),
        13: item(13, "User Story", "Story title", desc="<div>Do it &amp; more</div>",
                 criteria="<ul><li>works</li></ul>",
                 relations=[rel("System.LinkTypes.Hierarchy-Reverse", 12),
                            rel("System.LinkTypes.Dependency-Reverse", 20)]),
        14: item(14, "User Story", "Sibling story", state="New",
                 relations=[rel("System.LinkTypes.Hierarchy-Reverse", 12)]),
        20: item(20, "User Story", "Other story"),
    }


def comments():
    out = [{"text": f"<p>customer note {i}</p>", "createdDate": f"2026-12-0{i}T09:00:00Z"} for i in range(1, 7)]
    out.append({"text": f"<p>Understanding ... {devops_map.MARKER}</p>", "createdDate": "2026-12-08T09:00:00Z"})
    return out


def test_render_ticket_full(tmp_path):
    text = devops_context.render_ticket(FakeClient(tree(), {13: comments()}), 13, settings(tmp_path))
    lines = text.splitlines()
    assert lines[0] == devops_context.NOTICE
    assert "T-13" in text and "Story title" in text
    assert "Do it & more" in text and "- works" in text
    chain = text.split("## Chain")[1].split("## Siblings")[0]
    assert "#11 Epic" in chain and "#12 Feature" in chain and chain.index("#11") < chain.index("#12")
    assert "x" * 300 in chain and "x" * 301 not in chain
    sib = text.split("## Siblings")[1].split("## Links")[0]
    assert "#14" in sib and "#13" not in sib
    links = text.split("## Links")[1].split("## Comments")[0]
    assert "#20" in links and "predecessor" in links
    com = text.split("## Comments")[1]
    assert com.count("[customer]") + com.count("[assessment]") == 5
    assert com.count("[assessment]") == 1 and "customer note 1" not in com


def test_render_ticket_hidden_parent(tmp_path):
    items = tree()
    del items[12]
    text = devops_context.render_ticket(FakeClient(items), 13, settings(tmp_path))
    chain = text.split("## Chain")[1].split("## Siblings")[0]
    assert "not visible (#12)" in chain and "#11" not in chain


def test_render_ticket_without_criteria_field(tmp_path):
    text = devops_context.render_ticket(FakeClient(tree()), 13, settings(tmp_path, criteria_field=""))
    assert "works" not in text


def test_comment_is_truncated(tmp_path):
    long = [{"text": "<p>" + "y" * 900 + "</p>", "createdDate": "2026-12-01T00:00:00Z"}]
    text = devops_context.render_ticket(FakeClient(tree(), {13: long}), 13, settings(tmp_path))
    assert "y" * 500 in text and "y" * 501 not in text


def test_multiline_customer_text_makes_no_heading(tmp_path):
    items = tree()
    items[12]["fields"]["System.Description"] = "a\n# Big\nb"
    note = [{"text": "x\n## Y", "createdDate": "2026-12-01T00:00:00Z"}]
    text = devops_context.render_ticket(FakeClient(items, {13: note}), 13, settings(tmp_path))
    fixed = ("# T-13", "## Description", "## Acceptance criteria", "## Chain", "## Siblings", "## Links", "## Comments")
    heads = [ln for ln in text.splitlines() if ln.lstrip().startswith("#")]
    assert all(ln.startswith(fixed) for ln in heads)
    chain = text.split("## Chain")[1].split("## Siblings")[0]
    assert "a # Big b" in chain
    assert "x ## Y" in text.split("## Comments")[1]


def test_quoted_marker_is_customer(tmp_path):
    quoted = {"text": f"<p>They wrote {devops_map.MARKER} in passing.</p><p>Thanks</p>",
              "createdDate": "2026-12-01T00:00:00Z"}
    real = {"text": devops_guard.render_comment("## Understanding\nThe scope is clear.", "en"),
            "createdDate": "2026-12-02T00:00:00Z"}
    text = devops_context.render_ticket(FakeClient(tree(), {13: [quoted, real]}), 13, settings(tmp_path))
    rows = text.split("## Comments")[1].strip().splitlines()
    assert len(rows) == 2
    assert rows[0].startswith("- [customer]") and rows[1].startswith("- [assessment]")


def test_render_epic_tree(tmp_path):
    items = tree()
    items[12]["relations"].append(rel("System.LinkTypes.Hierarchy-Forward", 99))  # hidden story
    text = devops_context.render_epic(FakeClient(items), 11, settings(tmp_path))
    assert text.splitlines()[0] == devops_context.NOTICE
    assert "#11 Epic" in text and "#12 Feature" in text and "#13 User Story" in text
    assert "not visible (#99)" in text and "Active" in text


def test_render_ticket_missing_ticket_raises(tmp_path):
    with pytest.raises(DevopsError):
        devops_context.render_ticket(FakeClient({}), 13, settings(tmp_path))


def test_last_assessment():
    assert devops_map.last_assessment(comments()) == "2026-12-08T09:00:00Z"
    assert devops_map.last_assessment([{"text": "x", "createdDate": "1"}]) is None


def _repo(tmp_path):
    (tmp_path / ".factory").mkdir()
    (tmp_path / ".factory" / "devops.json").write_text(json.dumps(
        {"org": "kunde-a", "project": "proj-a", "repo": "repo-a", "owner_id": "u-1"}))


def test_cli_context_runs_without_server_config(tmp_path, monkeypatch, capsys):
    _repo(tmp_path)
    monkeypatch.setattr(devops_cli, "_load_server", lambda: pytest.fail("server config must not be read"))
    monkeypatch.setattr(devops_cli, "context_client", lambda s: FakeClient(tree(), {13: comments()}))
    args = type("A", (), dict(devops_command="context", nr="T-13", epic=None, folder=str(tmp_path)))()
    assert devops_cli.run(args) == 0
    assert "Story title" in capsys.readouterr().out
    args = type("A", (), dict(devops_command="context", nr=None, epic=11, folder=str(tmp_path)))()
    assert devops_cli.run(args) == 0
    assert "#12 Feature" in capsys.readouterr().out


def test_cli_context_exit_codes(tmp_path, monkeypatch, capsys):
    args = type("A", (), dict(devops_command="context", nr="T-13", epic=None, folder=str(tmp_path)))()
    assert devops_cli.run(args) == 2  # no settings file
    _repo(tmp_path)

    class Failing:
        def work_item(self, wid):
            raise DevopsError("GET wit/workitems: HTTP 500")

    monkeypatch.setattr(devops_cli, "context_client", lambda s: Failing())
    assert devops_cli.run(args) == 1
    bad = type("A", (), dict(devops_command="context", nr="13", epic=None, folder=str(tmp_path)))()
    assert devops_cli.run(bad) == 2
    none = type("A", (), dict(devops_command="context", nr=None, epic=None, folder=str(tmp_path)))()
    assert devops_cli.run(none) == 2
