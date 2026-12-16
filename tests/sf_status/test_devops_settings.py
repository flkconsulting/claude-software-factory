import json
from datetime import date
from types import SimpleNamespace

import pytest

from sf_status import checks, devops_cli, devops_settings


@pytest.fixture
def cred(tmp_path):
    f = tmp_path / "home" / "secrets" / "kunde-a.key"
    f.parent.mkdir(parents=True)
    f.write_text("x")
    f.chmod(0o600)
    return f


def good(cred, **kw):
    return {"org": "kunde-a", "project": "proj-a", "repo": "proj-a", "owner_id": "u-1",
            "credential": str(cred), "tenant": "t-1", "client_id": "c-1", **kw}


def test_parse_defaults(cred, tmp_path):
    s = devops_settings.parse(good(cred), tmp_path / "home")
    assert (s.auth, s.tag, s.interval_minutes, s.pat_expires) == ("service-principal", "FLK-bewerten", 10, None)
    assert s.rank_map == devops_settings.DEFAULT_RANK_MAP and s.state_map == devops_settings.DEFAULT_STATE_MAP
    assert s.source_label == "Kunde A, Boards"


@pytest.mark.parametrize("missing", ["org", "repo", "owner_id", "credential"])
def test_missing_field_named(cred, tmp_path, missing):
    d = good(cred)
    del d[missing]
    with pytest.raises(ValueError, match=missing):
        devops_settings.parse(d, tmp_path / "home")


def test_credential_mode_must_be_600(cred, tmp_path):
    cred.chmod(0o644)
    with pytest.raises(ValueError, match="600"):
        devops_settings.parse(good(cred), tmp_path / "home")


def test_credential_inside_project_folder_refused(tmp_path):
    folder = tmp_path / "proj-a"
    folder.mkdir()
    f = folder / "key"
    f.write_text("x")
    f.chmod(0o600)
    with pytest.raises(ValueError, match="outside"):
        devops_settings.parse(good(f), tmp_path / "home", folder=folder)


def test_credential_tilde_expands_against_home(cred, tmp_path):
    s = devops_settings.parse(good(cred, credential="~/secrets/kunde-a.key"), tmp_path / "home")
    assert s.credential == cred


def test_pat_needs_expiry_max_90_days(cred, tmp_path):
    home, today = tmp_path / "home", date(2026, 12, 12)
    with pytest.raises(ValueError, match="pat_expires"):
        devops_settings.parse(good(cred, auth="pat"), home, today=today)
    with pytest.raises(ValueError, match="pat_expires"):
        devops_settings.parse(good(cred, auth="pat", pat_expires="2027-03-13"), home, today=today)
    assert devops_settings.parse(good(cred, auth="pat", pat_expires="2027-03-12"), home, today=today).auth == "pat"


def test_bad_auth_and_interval(cred, tmp_path):
    with pytest.raises(ValueError, match="auth"):
        devops_settings.parse(good(cred, auth="basic"), tmp_path / "home")
    with pytest.raises(ValueError, match="interval_minutes"):
        devops_settings.parse(good(cred, interval_minutes=0), tmp_path / "home")


def test_effort_xl_valid():
    assert "XL" in checks.EFFORTS
    assert "S, M, L or XL" in checks.TEXTS["effort-unknown"]


def test_require_main(capsys):
    devops_cli.require_main(SimpleNamespace(role="main"))
    for role in ("local", "workbench"):
        with pytest.raises(SystemExit) as e:
            devops_cli.require_main(SimpleNamespace(role=role))
        assert e.value.code == 2
    assert "main server" in capsys.readouterr().err


def test_parse_copies_default_maps(cred, tmp_path):
    s = devops_settings.parse(good(cred), tmp_path / "home")
    assert s.rank_map is not devops_settings.DEFAULT_RANK_MAP
    assert s.rank_map["bug"] is not devops_settings.DEFAULT_RANK_MAP["bug"]
    assert s.state_map is not devops_settings.DEFAULT_STATE_MAP
    s.rank_map["bug"]["1"] = "x"
    s.state_map["New"] = "x"
    assert devops_settings.DEFAULT_RANK_MAP["bug"]["1"] == "critical"
    assert devops_settings.DEFAULT_STATE_MAP["New"] == "new"


@pytest.mark.parametrize("missing", ["tenant", "client_id"])
def test_service_principal_needs_tenant_and_client_id(cred, tmp_path, missing):
    d = good(cred)
    d[missing] = ""
    with pytest.raises(ValueError, match=missing):
        devops_settings.parse(d, tmp_path / "home")
    del d[missing]
    with pytest.raises(ValueError, match=missing):
        devops_settings.parse(d, tmp_path / "home")


def test_pat_needs_no_tenant(cred, tmp_path):
    d = good(cred, auth="pat", pat_expires="2026-12-20")
    del d["tenant"], d["client_id"]
    assert devops_settings.parse(d, tmp_path / "home", today=date(2026, 12, 12)).tenant == ""


def test_mode_standard_customer(cred, tmp_path):
    s = devops_settings.parse(good(cred), tmp_path / "home")
    assert s.mode == "customer" and not s.own_org
    assert s.rank_map == devops_settings.DEFAULT_RANK_MAP and s.state_map == devops_settings.DEFAULT_STATE_MAP
    assert s.tag == "FLK-bewerten" and s.source_label == "Kunde A, Boards"


def test_mode_own_org_standards(cred, tmp_path):
    s = devops_settings.parse(good(cred, mode="own-org"), tmp_path / "home")
    assert s.mode == "own-org" and s.own_org
    assert len(s.state_map) == 8
    assert s.state_map["In Progress"] == "in-progress" and s.state_map["In Train"] == "in-train"
    assert s.rank_map["feature"]["4"] == "low"
    assert s.rank_map["bug"] == {"1": "critical", "2": "high", "3": "normal"}
    assert s.customer_reviewer == ""


def test_mode_own_org_explicit_maps_win(cred, tmp_path):
    s = devops_settings.parse(good(cred, mode="own-org", state_map={"New": "new"}), tmp_path / "home")
    assert s.state_map == {"New": "new"}


def test_mode_unbekannt_fehler(cred, tmp_path):
    with pytest.raises(ValueError, match="mode"):
        devops_settings.parse(good(cred, mode="fremd"), tmp_path / "home")


def test_own_org_vorlage_parst(cred, tmp_path):
    import json
    from pathlib import Path
    tpl = Path(__file__).resolve().parents[2] / "templates" / "server" / "devops-project-own-org.json"
    d = json.loads(tpl.read_text())
    d["credential"] = str(cred)
    s = devops_settings.parse(d, tmp_path / "home")
    assert s.own_org and s.auth == "service-principal"


def test_parse_azure_cli_needs_no_credential(tmp_path):
    s = devops_settings.parse({"org": "kunde-a", "project": "proj-a", "repo": "proj-a", "auth": "azure-cli",
                               "owner_id": "u-1"}, tmp_path)
    assert s.auth == "azure-cli" and s.type_map["story"] == "User Story"
    assert s.criteria_field == "Microsoft.VSTS.Common.AcceptanceCriteria"


def _repo_file(folder, data):
    (folder / ".factory").mkdir(parents=True, exist_ok=True)
    (folder / ".factory" / "devops.json").write_text(json.dumps(data), encoding="utf-8")


def test_load_repo_reads_file_and_defaults_repo(tmp_path):
    _repo_file(tmp_path, {"org": "kunde-a", "project": "proj-a", "owner_id": "u-1"})
    s = devops_settings.load_repo(tmp_path)
    assert s.auth == "azure-cli" and s.repo == "proj-a"


def test_load_repo_rejects_other_auth(tmp_path):
    _repo_file(tmp_path, {"org": "kunde-a", "project": "proj-a", "owner_id": "u-1", "auth": "pat"})
    with pytest.raises(ValueError, match="azure-cli"):
        devops_settings.load_repo(tmp_path)


def test_load_repo_missing_file(tmp_path):
    with pytest.raises(ValueError, match=r"\.factory/devops\.json"):
        devops_settings.load_repo(tmp_path)


def _project(tmp_path, wave_plan, **kw):
    from sf_status import projects
    return projects.Project(name="proj-a", title="A", folder=str(tmp_path / "repo"), ticket_source="azure-devops",
                            wave_plan=wave_plan, **kw)


def test_settings_of_merges_repo_file(cred, tmp_path):
    folder = tmp_path / "repo"
    folder.mkdir()
    _repo_file(folder, {"org": "kunde-a", "project": "proj-a", "repo": "proj-a", "auth": "azure-cli",
                        "owner_id": "u-1", "type_map": {"epic": "Epic", "feature": "Feature", "story": "Story"}})
    p = _project(tmp_path, "planning/wave-plan.md", devops=good(cred, auth="pat", pat_expires="2999-01-01"))
    import unittest.mock as m
    with m.patch("sf_status.devops_settings.date") as d:
        d.today.return_value = date(2999, 1, 1)
        d.fromisoformat = date.fromisoformat
        s = devops_cli._settings_of(p)
    assert s.auth == "pat" and s.type_map["story"] == "Story"


def test_check_layout_refuses_planning_in_repo(tmp_path):
    assert "absolute path outside the repository" in devops_cli.check_layout(_project(tmp_path, "planning/wave-plan.md"))
    assert devops_cli.check_layout(_project(tmp_path, str(tmp_path / "state" / "wave-plan.md"))) is None


@pytest.mark.parametrize("field", ["System.Title", "System.State", "System.History", "Microsoft.VSTS.Common.Priority",
                                   "Custom.", "Custom.a-b", "custom.x", "Custom.x/y"])
def test_criteria_field_must_be_acceptance_criteria_or_custom(cred, tmp_path, field):
    with pytest.raises(ValueError, match="criteria_field"):
        devops_settings.parse(good(cred, criteria_field=field), tmp_path / "home")


@pytest.mark.parametrize("field", ["Microsoft.VSTS.Common.AcceptanceCriteria", "Custom.Kriterien_2", ""])
def test_criteria_field_allowed_values(cred, tmp_path, field):
    assert devops_settings.parse(good(cred, criteria_field=field), tmp_path / "home").criteria_field == field


@pytest.mark.parametrize("tm", [{"epik": "Epic"}, {"epic": ""}, {"epic": "  "}, {"story": 3}, {"epic": "Epic", "bug": "Bug"}])
def test_type_map_keys_validated(cred, tmp_path, tm):
    with pytest.raises(ValueError, match="devops.type_map"):
        devops_settings.parse(good(cred, type_map=tm), tmp_path / "home")


def test_type_map_partial_valid(cred, tmp_path):
    assert devops_settings.parse(good(cred, type_map={"story": "Story"}), tmp_path / "home").type_map == {
        "epic": "Epic", "feature": "Feature", "story": "Story"}


def test_partial_type_map_plans_without_keyerror(cred, tmp_path):
    from sf_status.devops_plan import compute
    from sf_status.devops_zerlegung import parse as parse_decomp
    import sys
    sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent))
    from test_devops_plan import FakeClient, NEW, REL
    s = devops_settings.parse(good(cred, type_map={"story": "Story"}), tmp_path / "home")
    plan = compute(REL, parse_decomp(NEW), {"files": {}}, FakeClient(), s)
    assert {a.type_name for a in plan.actions if a.kind == "create"} <= {"Epic", "Feature", "Story"}


def test_read_repo_data_missing_vs_broken(tmp_path):
    with pytest.raises(ValueError, match="missing"):
        devops_settings.read_repo_data(tmp_path)
    assert devops_settings.read_repo_data(tmp_path, missing_ok=True) == {}
    (tmp_path / ".factory").mkdir()
    (tmp_path / ".factory" / "devops.json").write_text("{nope", encoding="utf-8")
    for kw in ({}, {"missing_ok": True}):
        with pytest.raises(ValueError, match="not valid JSON") as e:
            devops_settings.read_repo_data(tmp_path, **kw)
        assert "missing" not in str(e.value)


def test_read_repo_data_defaults_repo(tmp_path):
    _repo_file(tmp_path, {"org": "kunde-a", "project": "proj-a"})
    assert devops_settings.read_repo_data(tmp_path)["repo"] == "proj-a"


def test_repo_file_read_once(cred, tmp_path, monkeypatch):
    folder = tmp_path / "repo"
    folder.mkdir()
    _repo_file(folder, {"org": "kunde-a", "project": "proj-a", "owner_id": "u-1", "auth": "azure-cli"})
    reads = []
    orig = devops_settings.Path.read_text
    monkeypatch.setattr(devops_settings.Path, "read_text",
                        lambda self, *a, **k: (reads.append(self), orig(self, *a, **k))[1])
    devops_cli._settings_of(_project(tmp_path, "planning/wave-plan.md", devops={}))
    assert len(reads) == 1
    reads.clear()
    devops_settings.load_repo(folder)
    assert len(reads) == 1
