import dataclasses
import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from sf_status import checks, collect, devops_cli, devops_pull, events
from sf_status.devops_client import DevopsError
from sf_status.projects import Project

TODAY = date(2026, 12, 12)
NOW = datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc)


def proj(source="azure-devops", name="proj-a"):
    return Project(name=name, title="Proj A", folder="/home/user/proj-a", ticket_source=source)


def st(expires):
    return SimpleNamespace(pat_expires=expires, org="kunde-a")


def test_expiry_notice_14_days():
    f = lambda d: checks.devops_findings(proj(), st((TODAY + timedelta(days=d)).isoformat()), [], TODAY)  # noqa: E731
    assert [x.code for x in f(14)] == ["devops-access-expiring"]
    assert f(15) == []
    soon, gone = f(14)[0], f(-1)[0]
    assert (soon.level, gone.level) == ("info", "warning")
    assert soon.key != gone.key
    assert checks.devops_findings(proj(), st(None), [], TODAY) == []


def test_hand_edit_notice_once(tmp_path):
    found = {"proj-a": checks.devops_findings(proj(), st(None), ["hand-edit"], TODAY)}
    assert [x.code for x in found["proj-a"]] == ["devops-hand-edit"]
    checks.emit_once(tmp_path, found, NOW)
    checks.emit_once(tmp_path, found, NOW)
    notices = [e for e in events.read(tmp_path, "proj-a")[0] if e.get("kind") == "notice"]
    assert len(notices) == 1


def test_pull_failed_after_three_runs():
    f = lambda n: checks.devops_findings(proj(), st(None), [], TODAY, n)  # noqa: E731
    assert f(1) == [] and f(2) == []
    assert [x.code for x in f(3)] == ["devops-pull-failed"]


def test_manual_project_has_no_devops_findings():
    assert checks.devops_findings(proj("manual"), None, [], TODAY) == []
    assert checks.devops_findings(proj("manual"), st("2020-01-01"), ["hand-edit"], TODAY, 9) == []


def test_findings_carry_no_free_text():
    fs = checks.devops_findings(proj(), st("2020-01-01"), ["hand-edit", "skipped work item without a numeric id"],
                                TODAY, 5)
    assert len(fs) == 3
    for f in fs:
        assert "kunde-a" not in f.title + f.text
        assert "proj-a" in f.title


def test_health_file_counts_failures_and_resets(tmp_path):
    assert devops_pull.load_health(tmp_path, "proj-a") == {"pull_failures": 0, "notes": []}
    devops_pull.update_health(tmp_path, "proj-a", False)
    devops_pull.update_health(tmp_path, "proj-a", False)
    assert devops_pull.load_health(tmp_path, "proj-a")["pull_failures"] == 2
    devops_pull.update_health(tmp_path, "proj-a", True, ["hand-edit"])
    assert devops_pull.load_health(tmp_path, "proj-a") == {"pull_failures": 0, "notes": ["hand-edit"]}
    (tmp_path / "devops" / "proj-a.health.json").write_text("{broken")
    assert devops_pull.load_health(tmp_path, "proj-a")["pull_failures"] == 0


def test_run_scheduled_failure_updates_health(tmp_path):
    class Boom:
        def wiql(self, *a):
            raise DevopsError("down")
    cfg = SimpleNamespace(role="main", state_dir=tmp_path)
    p = Project(name="proj-a", title="Proj A", folder=str(tmp_path / "f"), ticket_source="azure-devops",
                devops={"org": "kunde-a"})
    devops_cli.run_scheduled(cfg, [p], NOW, lambda *a: None, lambda s: Boom())
    # settings of the stub are invalid, so the pull fails before the client: still one failure
    assert devops_pull.load_health(tmp_path, "proj-a")["pull_failures"] == 1


def test_collect_helper_reads_health(tmp_path):
    devops_pull.update_health(tmp_path, "proj-a", True, ["hand-edit"])
    cfg = SimpleNamespace(role="main", state_dir=tmp_path)
    out = collect._devops_findings(cfg, proj(), tmp_path, NOW)
    assert [x.code for x in out] == ["devops-hand-edit"]


def sp(expires=None):
    return SimpleNamespace(pat_expires=expires, org="kunde-a", auth="service-principal")


def test_cert_expiry_notice():
    f = lambda d: checks.devops_findings(  # noqa: E731
        proj(), sp(), [], TODAY, cert_expires=None if d is None else TODAY + timedelta(days=d))
    soon, gone = f(10), f(-1)
    assert [x.key for x in soon] == ["devops/cert-expiring"] and soon[0].level == "info"
    assert [x.key for x in gone] == ["devops/cert-expired"] and gone[0].level == "warning"
    assert soon[0].code == gone[0].code == "devops-access-expiring"
    assert "certificate" in soon[0].text and "replace the credential file" in soon[0].text
    assert f(30) == [] and f(None) == []
    assert [x.key for x in f(14)] == ["devops/cert-expiring"]
    # a pat project's token notice is unaffected
    both = checks.devops_findings(proj(), st("2020-01-01"), [], TODAY, cert_expires=TODAY + timedelta(days=3))
    assert sorted(x.key for x in both) == ["devops/access-expired", "devops/cert-expiring"]


def test_waiting_notices_per_ticket():
    fs = checks.devops_findings(proj(), st(None), [], TODAY, waiting=("T-12", "T-7"))
    assert [x.key for x in fs] == ["devops/assess-waiting/T-12", "devops/assess-waiting/T-7"]
    f = fs[0]
    assert (f.code, f.level, f.title) == ("devops-assess-waiting", "info", "proj-a: T-12 waits for assessment")
    assert f.text == ("proj-a: T-12 was tagged in Azure DevOps and has no assessment yet. Start an assessment "
                      "strand; it posts the result with sf-status devops comment.")
    assert checks.devops_findings(proj("manual"), None, [], TODAY, waiting=("T-12",)) == []


def test_finding_text():
    fs = checks.devops_findings(proj(), st(None), ["criteria-changed:T-12:Kunde Eins (apply)"], TODAY)
    assert len(fs) == 1
    f = fs[0]
    assert (f.key, f.code, f.level, f.title) == ("devops/criteria-changed/T-12", "devops-criteria-changed", "info",
                                                 "proj-a: T-12 criteria changed")
    assert f.text == ("proj-a: description or acceptance criteria of T-12 were changed by Kunde Eins (apply) after "
                      "the assessment. Reassess when the owner says so (devops comment).")


def test_criteria_check_failed_finding():
    fs = checks.devops_findings(proj(), st(None), ["criteria-check-failed:T-12:DevopsError", "context-failed:T-3:X"], TODAY)
    assert [(f.key, f.code, f.level) for f in fs] == [("devops/criteria-check-failed/T-12",
                                                       "devops-criteria-check-failed", "info")]
    assert "(DevopsError)" in fs[0].text and "run.log" not in fs[0].text


def test_own_org_keine_speicher_hinweise():
    own = SimpleNamespace(pat_expires=None, org="own-a", own_org=True)
    fs = checks.devops_findings(proj(), own, ["hand-edit"], TODAY, pull_failures=3, waiting=("T-12",))
    assert sorted(x.key for x in fs) == ["devops/assess-waiting/T-12", "devops/hand-edit", "devops/pull-failed"]
    for f in fs:
        assert "tagged" not in f.text and "store" not in f.text.lower()
    # customer wording stays as before
    assert "was tagged" in checks.devops_findings(proj(), st(None), [], TODAY, waiting=("T-12",))[0].text


def _write_tickets(tmp_path, states, mirrored=True):
    from sf_status import devops_map, planning
    p = Project(name="proj-a", title="Proj A", folder=str(tmp_path / "f"), ticket_source="azure-devops")
    pdir = planning.planning_dir(p)
    pdir.mkdir(parents=True)
    rows = [planning.Ticket(nr=f"T-{n}", state=s, summary="Secret customer words") for n, s in states]
    text = devops_map.render_tickets(rows, "2026-12-12T10:00:00Z")
    if not mirrored:
        text = text.split("\n\n", 1)[1]
    (pdir / "TICKETS.md").write_text(text, encoding="utf-8")
    return p


def test_collect_waiting_only_new_tickets(tmp_path):
    p = _write_tickets(tmp_path, [(3, "new"), (4, "assessed"), (5, "planned"), (6, "new")])
    cfg = SimpleNamespace(role="main", state_dir=tmp_path)
    out = collect._devops_findings(cfg, p, tmp_path, NOW)
    assert [x.key for x in out] == ["devops/assess-waiting/T-3", "devops/assess-waiting/T-6"]
    assert all("Secret" not in x.title + x.text for x in out)


def test_collect_unmirrored_or_edited_file_has_no_waiting(tmp_path):
    p = _write_tickets(tmp_path, [(3, "new")], mirrored=False)
    cfg = SimpleNamespace(role="main", state_dir=tmp_path)
    assert collect._devops_findings(cfg, p, tmp_path, NOW) == []
    from sf_status import planning
    q = _write_tickets(tmp_path / "x", [(3, "new")])
    path = planning.planning_dir(q) / "TICKETS.md"
    path.write_text(path.read_text().replace("Secret", "Edited"), encoding="utf-8")
    assert collect._devops_findings(cfg, q, tmp_path, NOW) == []


def test_collect_passes_cert_only_for_service_principal(tmp_path, monkeypatch):
    from sf_status import devops_auth
    seen = []
    monkeypatch.setattr(devops_auth, "cert_expires", lambda path: seen.append(path) or TODAY + timedelta(days=2))
    sett = SimpleNamespace(pat_expires=None, org="kunde-a", auth="service-principal", credential=tmp_path / "c.pem")
    monkeypatch.setattr(devops_cli, "_settings_of", lambda project: sett)
    cfg = SimpleNamespace(role="main", state_dir=tmp_path)
    assert [x.key for x in collect._devops_findings(cfg, proj(), tmp_path, NOW)] == ["devops/cert-expiring"]
    sett.auth = "pat"
    assert collect._devops_findings(cfg, proj(), tmp_path, NOW) == []
    assert seen == [tmp_path / "c.pem"]


def test_waiting_tickets_skip_malformed_numbers(tmp_path, monkeypatch):
    from sf_status import devops_map, planning
    p = _write_tickets(tmp_path, [(3, "new")])
    rows = [SimpleNamespace(nr=n, state="new") for n in ("T-3", "T-4x", "X-9", "T-", "../T-5", "T-7")]
    monkeypatch.setattr(planning, "parse_tickets", lambda text: SimpleNamespace(rows=rows))
    assert collect._waiting_tickets(p, devops_map, planning) == ("T-3", "T-7")


@pytest.mark.parametrize("role,noticed", [("local", True), ("main", False), ("workbench", False)])
def test_missing_role_is_noticed(cfg, tmp_path, role, noticed):
    """Without role main the mirror never runs; the board must say so once."""
    folder = tmp_path / "f"
    folder.mkdir()
    cfg = dataclasses.replace(cfg, role=role, state_dir=tmp_path / "state")
    for _ in range(2):
        collect.collect(cfg, [dataclasses.replace(proj(), folder=str(folder))], NOW.timestamp())
    titles = [e["title"] for e in events.read(cfg.state_dir, "proj-a")[0] if e["kind"] == "notice"]
    assert titles.count("proj-a: tickets are not mirrored") == (1 if noticed else 0)


def test_project_with_tickets_by_hand_has_no_role_notice():
    assert checks.role_findings(proj("manual"), "local") == []
    (f,) = checks.role_findings(proj(), "local")
    assert f.level == "warning" and '"role": "main"' in f.text and '"role": "workbench"' in f.text
