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
