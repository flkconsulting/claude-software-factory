import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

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
