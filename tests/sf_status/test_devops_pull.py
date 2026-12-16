import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from sf_status import checks, devops_cli, devops_map, devops_pull, planning, projects
from sf_status.devops_client import DevopsError
from sf_status.devops_settings import OWN_ORG_RANK_MAP, OWN_ORG_STATE_MAP, DevopsSettings

NOW = datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc)


def settings(tmp_path, **kw):
    base = dict(org="kunde-a", project="proj-a", repo="repo-a", auth="pat", credential=tmp_path / "k",
                tenant="", client_id="", owner_id="u-1", customer_reviewer="", language="de",
                tag="FLK-bewerten", interval_minutes=10, pat_expires=None)
    base.update(kw)
    return DevopsSettings(**base)


def wi(i, **fields):
    f = {"System.WorkItemType": "Bug" if i % 2 else "Task", "System.State": "Active", "System.Title": f"Ticket {i}",
         "System.CreatedDate": "2026-12-01T09:00:00Z", "Microsoft.VSTS.Common.Priority": 2,
         "System.IterationPath": "proj-a\\1.4.0"}
    f.update(fields)
    return {"id": i, "fields": f}


def with_parent(item, parent=9):
    rel = {"rel": "System.LinkTypes.Hierarchy-Reverse", "url": f"https://dev.azure.com/kunde-a/_apis/wit/workItems/{parent}"}
    return dict(item, relations=[rel])


class FakeClient:
    def __init__(self, tagged, items, comments=None, iterations=None, fail_on=None, context_fail=(), updates=None):
        self.tagged, self.items, self._comments = tagged, {w["id"]: w for w in items}, comments or {}
        self._iterations = iterations or []
        self.fail_on = fail_on
        self.context_fail = set(context_fail)
        self.calls = []
        self._updates = updates or {}

    def wiql(self, query=None):
        self.calls.append("wiql")
        return list(self.tagged)

    def work_items(self, ids):
        self.calls.append(("work_items", list(ids)))
        if self.fail_on == "work_items":
            raise DevopsError("GET wit/workitems: HTTP 500")
        return [dict(self.items[i]) if i in self.items else None for i in ids]  # errorPolicy=omit: null entries

    def comments(self, wid):
        return self._comments.get(wid, [])

    def updates(self, wid):
        self.calls.append(("updates", wid))
        u = self._updates.get(wid, [])
        if isinstance(u, Exception):
            raise u
        return u

    def iterations(self):
        return self._iterations

    def work_item(self, wid):
        if wid in self.context_fail:
            raise DevopsError("GET wit/workitems: HTTP 500")
        return dict(self.items[wid], relations=[]) if wid in self.items else None


@pytest.fixture
def proj(tmp_path):
    folder = tmp_path / "repo"
    (tmp_path / "plan").mkdir(parents=True)
    state = tmp_path / "state"
    state.mkdir()
    p = projects.Project(name="proj-a", title="A", folder=str(folder), ticket_source="azure-devops",
                         wave_plan=str(tmp_path / "plan" / "wave-plan.md"))
    return p, state, tmp_path / "plan"


def test_first_run_creates_files(tmp_path, proj):
    p, state, pdir = proj
    c = FakeClient([1, 2], [wi(1), wi(2)], iterations=[{"name": "1.4.0", "path": "\\proj-a\\Iteration\\1.4.0"}])
    r = devops_pull.pull(p, settings(tmp_path), c, state, NOW)
    assert r.changed and r.tickets == 2 and r.notes == []
    assert (pdir / "TICKETS.md").exists() and (pdir / "RELEASES.md").exists()
    assert json.loads((state / "devops" / "proj-a.json").read_text()) == {"states": {}}
    assert planning.parse_releases((pdir / "RELEASES.md").read_text()).versions[0].version == "1.4.0"


def test_pull_writes_same_table_checks_accept(tmp_path, proj):
    p, state, pdir = proj
    c = FakeClient([1, 2], [wi(1), wi(2)],
                   comments={1: [{"text": "Aufwand: M Agenten der FLK", "createdDate": "1"}]})
    devops_pull.pull(p, settings(tmp_path), c, state, NOW)
    table = planning.parse_tickets((pdir / "TICKETS.md").read_text())
    assert table.missing == [] and [t.nr for t in table.rows] == ["T-1", "T-2"]
    assert table.rows[0].effort == "M" and table.rows[0].state == "planned"
    found = checks.ticket_findings(table, planning.parse_releases(""), NOW, 24)
    assert not [f for f in found if f.code == "number-invalid"]

def test_second_pull_unchanged_and_selection_union(tmp_path, proj):
    p, state, pdir = proj
    s = settings(tmp_path)
    devops_pull.pull(p, s, FakeClient([1], [wi(1), wi(3)]), state, NOW)
    before = (pdir / "TICKETS.md").read_bytes()
    c = FakeClient([], [wi(1), wi(3)])  # T-1 no longer tagged: stays because it is mirrored
    r = devops_pull.pull(p, s, c, state, NOW.replace(hour=11))
    assert not r.changed and (pdir / "TICKETS.md").read_bytes() == before
    assert ("work_items", [1]) in c.calls


def test_pull_failure_keeps_old_file(tmp_path, proj):
    p, state, pdir = proj
    s = settings(tmp_path)
    devops_pull.pull(p, s, FakeClient([1], [wi(1)]), state, NOW)
    before = (pdir / "TICKETS.md").read_bytes()
    rel = (pdir / "RELEASES.md").read_bytes()
    with pytest.raises(DevopsError):
        devops_pull.pull(p, s, FakeClient([1, 2], [wi(1), wi(2)], fail_on="work_items"), state, NOW)
    assert (pdir / "TICKETS.md").read_bytes() == before and (pdir / "RELEASES.md").read_bytes() == rel


def test_releases_mirrored_deliveries_kept(tmp_path, proj):
    p, state, pdir = proj
    (pdir / "RELEASES.md").write_text(
        "# Releases\n\n## Versions\n\n| version | line | state | train | notes |\n| --- | --- | --- | --- | --- |\n"
        "| 1.3.0 | main | released | 2026-11-01 |  |\n\n## Deliveries\n\n| customer | version | planned | done | notes |\n"
        "| --- | --- | --- | --- | --- |\n| customer A | 1.3.0 | 2026-11-02 | 2026-11-03 | ok |\n")
    its = [{"name": "1.3.0", "path": "\\proj-a\\Iteration\\1.3.0", "attributes": {"finishDate": "2026-12-31T00:00:00Z"}},
           {"name": "1.4.0", "path": "\\proj-a\\Iteration\\1.4.0"}]
    devops_pull.pull(p, settings(tmp_path), FakeClient([], [], iterations=its), state, NOW)
    text = (pdir / "RELEASES.md").read_text()
    rel = planning.parse_releases(text)
    assert [(v.version, v.state, v.train) for v in rel.versions] == [
        ("1.3.0", "released", "2026-11-01"), ("1.4.0", "planned", "")]
    assert rel.deliveries[0].customer == "customer A" and rel.deliveries[0].done == "2026-11-03"
    assert text.endswith("| customer A | 1.3.0 | 2026-11-02 | 2026-11-03 | ok |\n")


def test_hand_edit_detected(tmp_path, proj):
    p, state, pdir = proj
    s = settings(tmp_path)
    devops_pull.pull(p, s, FakeClient([1], [wi(1)]), state, NOW)
    path = pdir / "TICKETS.md"
    edited = path.read_text().replace("Ticket 1", "Changed by hand")
    path.write_text(edited)
    c = FakeClient([1], [wi(1)])
    r = devops_pull.pull(p, s, c, state, NOW)
    assert "hand-edit" in r.notes and path.read_text() == edited and c.calls == []
    r = devops_pull.pull(p, s, c, state, NOW, force=True)
    assert "hand-edit" in r.notes and "Ticket 1" in path.read_text() and r.changed
    path.write_text("| nr | since |\n| --- | --- |\n| T-9 | x |\n")  # foreign file without header
    assert "hand-edit" in devops_pull.pull(p, s, c, state, NOW).notes


def _cfg(state, role="main"):
    return SimpleNamespace(role=role, state_dir=state)


def _setup(tmp_path, monkeypatch, proj, source="azure-devops", role="main"):
    p, state, pdir = proj
    p.ticket_source = source
    projects._save(state, [p])
    monkeypatch.setattr(devops_cli, "_load_server", lambda: _cfg(state, role))
    monkeypatch.setattr(devops_cli, "_settings_of", lambda project: settings(tmp_path))
    return state, pdir


def args(**kw):
    return SimpleNamespace(**kw)


def test_manual_project_untouched(tmp_path, monkeypatch, proj, capsys):
    state, pdir = _setup(tmp_path, monkeypatch, proj, source="manual")
    (pdir / "TICKETS.md").write_text("| nr |\n")
    monkeypatch.setattr(devops_cli, "_client_for", lambda s: pytest.fail("no client"))
    assert devops_cli.run(args(devops_command="pull", project="proj-a", force=False)) == 2
    assert (pdir / "TICKETS.md").read_text() == "| nr |\n"


def test_cli_exit_codes(tmp_path, monkeypatch, proj, capsys):
    state, pdir = _setup(tmp_path, monkeypatch, proj)
    good = FakeClient([1], [wi(1)])
    monkeypatch.setattr(devops_cli, "_client_for", lambda s: good)
    assert devops_cli.run(args(devops_command="pull", project="proj-a", force=False)) == 0
    assert "pulled 1 tickets" in capsys.readouterr().out
    monkeypatch.setattr(devops_cli, "_client_for", lambda s: FakeClient([1], [wi(1)], fail_on="work_items"))
    assert devops_cli.run(args(devops_command="pull", project="proj-a", force=False)) == 1
    t = pdir / "TICKETS.md"
    t.write_text(t.read_text() + "| T-7 | x |\n")
    assert devops_cli.run(args(devops_command="pull", project="proj-a", force=False)) == 3
    monkeypatch.setattr(devops_cli, "_settings_of", lambda p: (_ for _ in ()).throw(ValueError("devops.org is required")))
    assert devops_cli.run(args(devops_command="pull", project="proj-a", force=True)) == 2
    assert "devops.org" in capsys.readouterr().err


def test_pull_refused_on_non_main(tmp_path, monkeypatch, proj):
    _setup(tmp_path, monkeypatch, proj, role="workbench")
    with pytest.raises(SystemExit) as e:
        devops_cli.run(args(devops_command="pull", project="proj-a", force=False))
    assert e.value.code == 2


def test_factory_state_set_only_allowed(tmp_path, monkeypatch, proj, capsys):
    state, pdir = _setup(tmp_path, monkeypatch, proj)
    monkeypatch.setattr(devops_cli, "_client_for", lambda s: pytest.fail("no client"))
    assert devops_cli.run(args(devops_command="state", nr="T-1", state="shipped", project="proj-a")) == 0
    assert json.loads((state / "devops" / "proj-a.json").read_text()) == {"states": {"T-1": "shipped"}}
    assert devops_cli.run(args(devops_command="state", nr="T-1", state="planned", project="proj-a")) == 2
    assert devops_cli.run(args(devops_command="state", nr="X", state="shipped", project="proj-a")) == 2
    assert devops_pull.load_factory_states(state, "proj-a") == {"T-1": "shipped"}
    # the state wins when mirroring
    devops_pull.pull(proj[0], settings(tmp_path), FakeClient([1], [wi(1)]), state, NOW)
    assert planning.parse_tickets((pdir / "TICKETS.md").read_text()).rows[0].state == "shipped"


def test_scheduled_pull_interval(tmp_path, monkeypatch, proj):
    state, pdir = _setup(tmp_path, monkeypatch, proj)
    p = proj[0]
    logs, made = [], []
    factory = lambda s: made.append(1) or FakeClient([1], [wi(1)])  # noqa: E731
    devops_cli.run_scheduled(_cfg(state), [p], NOW, lambda sd, line: logs.append(line), factory)
    devops_cli.run_scheduled(_cfg(state), [p], NOW, lambda sd, line: logs.append(line), factory)
    assert len(made) == 1 and any("changed" in x for x in logs)
    devops_cli.run_scheduled(_cfg(state, "workbench"), [p], NOW.replace(year=2030), lambda *a: None, factory)
    assert len(made) == 1


def test_half_tickets_and_bad_ids_do_not_break_pull(tmp_path, proj):
    p, state, pdir = proj
    half = {"id": 5, "fields": {"System.State": "Weird", "System.IterationPath": "Kunde\\Sprint 4"}}
    c = FakeClient([1, 5], [wi(1), half])
    orig = c.work_items
    c.work_items = lambda ids: orig(ids) + [{"fields": {}}, {"id": "abc", "fields": {}}]
    r = devops_pull.pull(p, settings(tmp_path), c, state, NOW)
    rows = {t.nr: t for t in planning.parse_tickets((pdir / "TICKETS.md").read_text()).rows}
    assert set(rows) == {"T-1", "T-5"} and r.tickets == 2
    t = rows["T-5"]
    assert (t.summary, t.rank, t.state, t.version, t.kind) == ("", "normal", "new", "", "feature")
    assert rows["T-1"].summary == "Ticket 1"
    assert len([n for n in r.notes if "without a numeric id" in n]) == 2


def test_forced_pull_over_manual_file_ignores_old_t_numbers(tmp_path, proj):
    p, state, pdir = proj
    (pdir / "TICKETS.md").write_text("| nr | since |\n| --- | --- |\n| T-3 | old manual |\n")  # no mirror header
    c = FakeClient([1], [wi(1), wi(3)])
    devops_pull.pull(p, settings(tmp_path), c, state, NOW, force=True)
    assert ("work_items", [1]) in c.calls
    assert "T-3" not in (pdir / "TICKETS.md").read_text()


def test_deleted_mirrored_item_is_skipped_not_fatal(tmp_path, proj):
    p, state, pdir = proj
    s = settings(tmp_path)
    devops_pull.pull(p, s, FakeClient([1, 2], [wi(1), wi(2)]), state, NOW)
    r = devops_pull.pull(p, s, FakeClient([1], [wi(1)]), state, NOW.replace(hour=11))  # item 2 gone in Boards
    assert r.tickets == 1 and "T-2" not in (pdir / "TICKETS.md").read_text()


# --- own-org (SF-1, SF-3, SF-6, SF-8) ---
def own(tmp_path, **kw):
    return settings(tmp_path, mode="own-org", tag="", source_label="Team A",
                    state_map=dict(OWN_ORG_STATE_MAP), rank_map=OWN_ORG_RANK_MAP, **kw)


def own_wi(i, state="New", **fields):
    f = {"System.WorkItemType": "User Story", "System.State": state, "System.Title": f"Ticket {i}",
         "System.CreatedDate": "2026-12-01T09:00:00Z", "Microsoft.VSTS.Common.Priority": 2,
         "System.IterationPath": "proj-a\\V4"}
    f.update(fields)
    return {"id": i, "fields": f}


def test_own_org_item_ohne_tag_im_spiegel(tmp_path, proj):
    p, state, pdir = proj
    r = devops_pull.pull(p, own(tmp_path), FakeClient([5], [own_wi(5, "Assessed", **{"System.Tags": ""})]), state, NOW)
    rows = planning.parse_tickets((pdir / "TICKETS.md").read_text()).rows
    assert r.tickets == 1 and [(t.nr, t.state, t.version, t.source) for t in rows] == [
        ("T-5", "assessed", "V4", "Team A")]


def test_own_org_liest_keinen_speicher(tmp_path, proj):
    p, state, pdir = proj
    (state / "devops").mkdir()
    store = state / "devops" / "proj-a.json"
    store.write_text(json.dumps({"states": {"T-5": "shipped"}}))
    before = store.read_bytes()
    devops_pull.pull(p, own(tmp_path), FakeClient([5], [own_wi(5, "In Progress")]), state, NOW)
    rows = planning.parse_tickets((pdir / "TICKETS.md").read_text()).rows
    assert rows[0].state == "in-progress" and store.read_bytes() == before


def test_own_org_schreibt_keinen_speicher(tmp_path, proj):
    p, state, _ = proj
    devops_pull.pull(p, own(tmp_path), FakeClient([5], [own_wi(5)]), state, NOW)
    assert not (state / "devops" / "proj-a.json").exists()


def test_own_org_unbekannter_zustand_hinweis_einmal(tmp_path, proj):
    p, state, pdir = proj
    r = devops_pull.pull(p, own(tmp_path), FakeClient([5, 6], [own_wi(5, "Active"), own_wi(6)]), state, NOW)
    assert r.notes == ["T-5: Zustand Active unbekannt"]
    assert planning.parse_tickets((pdir / "TICKETS.md").read_text()).rows[0].state == "new"


def test_customer_ohne_unknown_state_hinweis(tmp_path, proj):
    p, state, _ = proj
    r = devops_pull.pull(p, settings(tmp_path, state_map={}), FakeClient([1], [wi(1)]), state, NOW)
    assert r.notes == []


def test_spiegel_nach_plandir(tmp_path):
    folder = tmp_path / "repo2"
    (tmp_path / "plan").mkdir(parents=True)
    state = tmp_path / "state"
    state.mkdir()
    p = projects.Project(name="proj-a", title="A", folder=str(folder), ticket_source="azure-devops",
                         wave_plan=str(tmp_path / "plan" / "wave-plan.md"))
    (tmp_path / "plan" / "RELEASES.md").write_text(
        "# Releases\n\n## Versions\n\n| version | line | state | train | notes |\n| --- | --- | --- | --- | --- |\n"
        "| 1.3.0 | main | released | 2026-11-01 |  |\n\n## Deliveries\n\n| customer | version | planned | done | notes |\n"
        "| --- | --- | --- | --- | --- |\n| customer A | 1.3.0 | 2026-11-02 | 2026-11-03 | ok |\n")
    its = [{"name": "1.3.0", "path": "\\proj-a\\Iteration\\1.3.0"}]
    devops_pull.pull(p, own(tmp_path), FakeClient([5], [own_wi(5)], iterations=its), state, NOW)
    assert (tmp_path / "plan" / "TICKETS.md").exists() and not (folder / "planning").exists()
    rel = planning.parse_releases((tmp_path / "plan" / "RELEASES.md").read_text())
    assert rel.versions[0].state == "released" and rel.deliveries[0].customer == "customer A"


def test_own_org_handaenderung_exit_3(tmp_path, proj):
    p, state, pdir = proj
    s = own(tmp_path)
    devops_pull.pull(p, s, FakeClient([5], [own_wi(5)]), state, NOW)
    path = pdir / "TICKETS.md"
    edited = path.read_text() + "| T-99 | 2026-12-02 | bug | high | | new | | Hand | von Hand |\n"
    path.write_text(edited)
    c = FakeClient([5], [own_wi(5)])
    r = devops_pull.pull(p, s, c, state, NOW)
    assert "hand-edit" in r.notes and path.read_text() == edited and c.calls == []


def test_own_org_force_ueberschreibt(tmp_path, proj):
    p, state, pdir = proj
    s = own(tmp_path)
    devops_pull.pull(p, s, FakeClient([5], [own_wi(5)]), state, NOW)
    path = pdir / "TICKETS.md"
    path.write_text(path.read_text() + "| T-99 | 2026-12-02 | bug | high | | new | | Hand | von Hand |\n")
    r = devops_pull.pull(p, s, FakeClient([5], [own_wi(5)]), state, NOW, force=True)
    assert "hand-edit" in r.notes and r.changed and "T-99" not in path.read_text()


def test_customer_pull_bytegleich(tmp_path, proj):
    """Same input as test_pull_writes_same_table_checks_accept; mode customer is the default."""
    p, state, pdir = proj
    c = FakeClient([1, 2], [wi(1), wi(2)],
                   comments={1: [{"text": "Aufwand: M Agenten der FLK", "createdDate": "1"}]})
    devops_pull.pull(p, settings(tmp_path), c, state, NOW)
    rows = [devops_map.to_ticket(i, None, settings(tmp_path)) for i in
            [{**wi(1), "comments": c.comments(1)}, {**wi(2), "comments": []}]]
    expected = devops_map.render_tickets(rows, "2026-12-12T10:00:00Z")
    assert (pdir / "TICKETS.md").read_text() == expected
    assert json.loads((state / "devops" / "proj-a.json").read_text()) == {"states": {}}


def test_pull_writes_context_files(tmp_path, proj):
    p, state, pdir = proj
    s = settings(tmp_path)
    c = FakeClient([1, 2], [wi(1), wi(2)])
    devops_pull.pull(p, s, c, state, NOW)
    f = state / "devops" / "proj-a" / "context" / "T-1.md"
    assert f.exists() and "Ticket 1" in f.read_text()
    assert (state / "devops" / "proj-a" / "context" / "T-2.md").exists()
    stamp = f.stat().st_mtime_ns
    devops_pull.pull(p, s, c, state, NOW.replace(hour=11))
    assert f.stat().st_mtime_ns == stamp  # unchanged content: not rewritten


def test_pull_context_failure_is_note(tmp_path, proj):
    p, state, pdir = proj
    c = FakeClient([1, 2], [wi(1), with_parent(wi(2))], context_fail={9})
    r = devops_pull.pull(p, settings(tmp_path), c, state, NOW)
    assert "context-failed:T-2:DevopsError" in r.notes and not [n for n in r.notes if n.startswith("context-failed:T-1")]
    assert r.tickets == 2 and (pdir / "TICKETS.md").exists()
    assert (state / "devops" / "proj-a" / "context" / "T-1.md").exists()
    assert not (state / "devops" / "proj-a" / "context" / "T-2.md").exists()


def test_pull_context_shares_parent_and_comments(tmp_path, proj):
    p, state, pdir = proj
    url = lambda n: f"https://dev.azure.com/kunde-a/_apis/wit/workItems/{n}"
    up = {"rel": "System.LinkTypes.Hierarchy-Reverse", "url": url(9)}
    items = {1: dict(wi(1), relations=[up]), 2: dict(wi(2), relations=[up]),
             9: dict(wi(9), relations=[{"rel": "System.LinkTypes.Hierarchy-Forward", "url": url(n)} for n in (1, 2)])}
    c = FakeClient([1, 2], list(items.values()))
    c.items = items
    seen = []
    c.work_item = lambda wid: seen.append(wid) or dict(items[wid]) if wid in items else None
    fetched = []
    c.comments = lambda wid: fetched.append(wid) or []
    r = devops_pull.pull(p, settings(tmp_path), c, state, NOW)
    assert r.notes == []
    assert seen == [9]  # tickets seeded from the batch (they carry relations); the shared parent is read once
    assert sorted(fetched) == [1, 2]  # only the pull's own comment fetch, none from the context


def test_pull_context_covers_chain_siblings_links(tmp_path, proj):
    p, state, pdir = proj
    url = lambda n: f"https://dev.azure.com/kunde-a/_apis/wit/workItems/{n}"
    items = {
        1: dict(wi(1), relations=[{"rel": "System.LinkTypes.Hierarchy-Reverse", "url": url(9)},
                                  {"rel": "System.LinkTypes.Related", "url": url(20)}]),
        3: wi(3),
        9: dict(wi(9, **{"System.WorkItemType": "Feature"}),
                relations=[{"rel": "System.LinkTypes.Hierarchy-Forward", "url": url(n)} for n in (1, 3)]),
        20: wi(20),
    }
    c = FakeClient([1], [items[1]])
    c.work_item = lambda wid: dict(items[wid]) if wid in items else None
    r = devops_pull.pull(p, settings(tmp_path), c, state, NOW)
    assert r.notes == []
    text = (state / "devops" / "proj-a" / "context" / "T-1.md").read_text()
    chain = text.split("## Chain")[1].split("## Siblings")[0]
    sib = text.split("## Siblings")[1].split("## Links")[0]
    links = text.split("## Links")[1].split("## Comments")[0]
    assert "#9 Feature" in chain and "#3 " in sib and "#1 " not in sib
    assert "related" in links and "#20 " in links


def test_pull_context_stops_after_auth_failure(tmp_path, proj):
    p, state, pdir = proj
    c = FakeClient([1, 2, 3], [with_parent(wi(n)) for n in (1, 2, 3)])
    calls = []

    def boom(wid):
        calls.append(wid)
        raise DevopsError("GET wit/workitems: HTTP 401", status=401)

    c.work_item = boom
    r = devops_pull.pull(p, settings(tmp_path), c, state, NOW)
    assert r.notes == ["context-failed:T-1:DevopsError"] and calls == [9]
    assert (pdir / "TICKETS.md").exists()


ASSESSED = [{"text": "Aufwand: M Agenten der FLK", "createdDate": "2026-12-10T10:00:00.5Z"}]


def upd(rev, who, when, field="System.Description", by="u-2"):
    # real shape: revisedDate is the supersede time (9999 for the newest); the change time is ChangedDate
    return {"rev": rev, "revisedBy": {"id": by, "displayName": who}, "revisedDate": "9999-01-01T00:00:00Z",
            "fields": {field: {"oldValue": "a", "newValue": "b"},
                       "System.ChangedDate": {"oldValue": "2026-01-01T00:00:00Z", "newValue": when}}}


def _pull_notes(tmp_path, proj, updates, comments=None, evidence=None):
    p, state, _ = proj
    if evidence is not None:
        f = tmp_path / "repo" / ".factory"
        f.mkdir(parents=True)
        (f / "devops-zerlegung.json").write_text(evidence)
    c = FakeClient([1], [wi(1)], comments={1: ASSESSED if comments is None else comments}, updates={1: updates})
    return devops_pull.pull(p, settings(tmp_path), c, state, NOW).notes, c


def test_criteria_changed_by_customer_notes(tmp_path, proj):
    notes, _ = _pull_notes(tmp_path, proj, [upd(3, "Kunde Eins", "2026-12-11T08:00:00Z")])
    assert notes == ["criteria-changed:T-1:Kunde Eins"]


def test_customer_comment_update_no_note(tmp_path, proj):
    notes, _ = _pull_notes(tmp_path, proj, [upd(3, "Kunde Eins", "2026-12-11T08:00:00Z", field="System.History")])
    assert notes == []


def test_owner_hand_edit_no_note(tmp_path, proj):
    notes, _ = _pull_notes(tmp_path, proj, [upd(3, "Owner", "2026-12-11T08:00:00Z", by="u-1")])
    assert notes == []


def test_owner_apply_rev_notes(tmp_path, proj):
    ev = json.dumps({"files": {"z.md": {"1": {"rev": 3, "revs": [3], "written": {}}}}})
    notes, _ = _pull_notes(tmp_path, proj, [upd(3, "Owner", "2026-12-11T08:00:00Z", by="u-1")], evidence=ev)
    assert notes == ["criteria-changed:T-1:Owner (apply)"]


def test_broken_evidence_does_not_break_pull(tmp_path, proj):
    notes, _ = _pull_notes(tmp_path, proj, [upd(3, "Kunde Eins", "2026-12-11T08:00:00Z")], evidence="{nope")
    assert notes == ["criteria-changed:T-1:Kunde Eins"]


def test_change_before_assessment_no_note(tmp_path, proj):
    notes, _ = _pull_notes(tmp_path, proj, [upd(3, "Kunde Eins", "2026-12-10T09:59:59Z")])
    assert notes == []


def test_new_assessment_clears(tmp_path, proj):
    later = ASSESSED + [{"text": "Aufwand: S Agenten der FLK", "createdDate": "2026-12-12T09:00:00Z"}]
    notes, _ = _pull_notes(tmp_path, proj, [upd(3, "Kunde Eins", "2026-12-11T08:00:00Z")], comments=later)
    assert notes == []


def test_unassessed_ticket_not_checked(tmp_path, proj):
    notes, c = _pull_notes(tmp_path, proj, [upd(3, "Kunde Eins", "2026-12-11T08:00:00Z")], comments=[])
    assert notes == [] and not [x for x in c.calls if x[0] == "updates"]


def test_updates_failure_does_not_abort(tmp_path, proj):
    notes, _ = _pull_notes(tmp_path, proj, DevopsError("GET updates: HTTP 500"))
    assert notes == ["criteria-check-failed:T-1:DevopsError"]


def test_newest_update_9999_before_assessment_no_note(tmp_path, proj):
    notes, _ = _pull_notes(tmp_path, proj, [upd(3, "Kunde Eins", "2026-12-09T08:00:00Z")])
    assert notes == []


def test_changed_date_after_assessment_notes(tmp_path, proj):
    notes, _ = _pull_notes(tmp_path, proj, [upd(2, "Kunde Eins", "2026-12-09T08:00:00Z"),
                                            upd(3, "Kunde Zwei", "2026-12-10T10:00:01Z")])
    assert notes == ["criteria-changed:T-1:Kunde Zwei"]


def test_assessment_time_is_datetime_max(tmp_path, proj):
    two = [{"text": "Aufwand: M Agenten der FLK", "createdDate": "2026-12-10T10:00:00.5Z"},
           {"text": "Aufwand: M Agenten der FLK", "createdDate": "2026-12-10T10:00:00Z"}]
    notes, _ = _pull_notes(tmp_path, proj, [upd(3, "Kunde Eins", "2026-12-10T10:00:00.2Z")], comments=two)
    assert notes == []


def _ctx(state, n):
    return state / "devops" / "proj-a" / "context" / f"T-{n}.md"


def test_context_file_removed_when_ticket_leaves_mirror(tmp_path, proj):
    p, state, pdir = proj
    s = settings(tmp_path)
    devops_pull.pull(p, s, FakeClient([1, 2], [wi(1), wi(2)]), state, NOW)
    (_ctx(state, 1).parent / "notes.md").write_text("mine")
    (_ctx(state, 1).parent / "T-x.md").write_text("mine")
    assert _ctx(state, 2).exists()
    # Without TICKETS.md the second pull has no known rows to merge in; otherwise T-2 would stay selected.
    (pdir / "TICKETS.md").unlink()
    devops_pull.pull(p, s, FakeClient([1], [wi(1), wi(2)]), state, NOW)
    assert _ctx(state, 1).exists() and not _ctx(state, 2).exists()
    assert (_ctx(state, 1).parent / "notes.md").exists() and (_ctx(state, 1).parent / "T-x.md").exists()


def test_failure_notes_name_exception_type(tmp_path, proj):
    p, state, _ = proj
    c = FakeClient([1], [with_parent(wi(1))], context_fail={9})
    assert devops_pull.pull(p, settings(tmp_path), c, state, NOW).notes == ["context-failed:T-1:DevopsError"]


def test_auth_failure_stops_by_status(tmp_path, proj):
    p, state, _ = proj
    c = FakeClient([1, 2], [with_parent(wi(1)), with_parent(wi(2))])
    calls = []

    def boom(wid):
        calls.append(wid)
        raise DevopsError("call failed", status=401)

    c.work_item = boom
    r = devops_pull.pull(p, settings(tmp_path), c, state, NOW)
    assert calls == [9] and r.notes == ["context-failed:T-1:DevopsError"]


def test_cache_seed_includes_items_without_relations(tmp_path, proj):
    p, state, _ = proj
    c = FakeClient([1], [wi(1)])
    seen = []
    c.work_item = lambda wid: seen.append(wid) or None
    r = devops_pull.pull(p, settings(tmp_path), c, state, NOW)
    assert seen == [] and r.notes == [] and _ctx(state, 1).exists()


def _changed(when):
    return wi(1, **{"System.ChangedDate": when} if when is not None else {})


def _updates_called(tmp_path, proj, item):
    p, state, _ = proj
    c = FakeClient([1], [item], comments={1: ASSESSED}, updates={1: [upd(3, "Kunde Eins", "2026-12-11T08:00:00Z")]})
    r = devops_pull.pull(p, settings(tmp_path), c, state, NOW)
    return ("updates", 1) in c.calls, r.notes


def test_updates_skipped_when_unchanged_since_assessment(tmp_path, proj):
    for when in ("2026-12-10T09:00:00Z", "2026-12-10T10:00:00.5Z", "2026-12-10T10:00:00.5+0000"):
        called, notes = _updates_called(tmp_path, proj, _changed(when))
        assert not called and notes == [], when
    called, notes = _updates_called(tmp_path, proj, _changed("2026-12-10T10:00:01Z"))
    assert called and notes == ["criteria-changed:T-1:Kunde Eins"]
    for when in (None, "garbage"):
        called, _ = _updates_called(tmp_path, proj, _changed(when))
        assert called, when


def test_latest_qualifying_update_wins(tmp_path, proj):
    notes, _ = _pull_notes(tmp_path, proj, [upd(2, "Kunde Eins", "2026-12-11T08:00:00Z"),
                                            upd(3, "Kunde Zwei", "2026-12-11T09:00:00Z", by="u-3")])
    assert notes == ["criteria-changed:T-1:Kunde Zwei"]
