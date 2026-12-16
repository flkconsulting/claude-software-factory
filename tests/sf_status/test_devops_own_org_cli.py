import json
from types import SimpleNamespace

import pytest

from sf_status import devops_cli, projects
from sf_status.devops_client import DevopsError
from sf_status.devops_settings import DevopsSettings

GOOD = """## Verst\u00e4ndnis
Text.

## L\u00f6sungsweg
Weg.

## Risiken
Keine.

## Aufwand
Aufwand: S
"""
TICKETS = ("| nr | title | state | rank | effort | since |\n| --- | --- | --- | --- | --- | --- |\n"
           "| T-5 | Eins | planned | normal | S | 2026-12-01 |\n")


class FakeClient:
    def __init__(self):
        self.calls = []
        self.fail = None

    def create_own_item(self, kind, title, source):
        self.calls.append(("create", kind, title, source))
        if self.fail:
            raise self.fail
        return 4711

    def set_state(self, item_id, state):
        self.calls.append(("state", item_id, state))

    def add_comment(self, wid, html):
        self.calls.append(("comment", wid, html))
        return 1


def make_settings(tmp_path, mode):
    return DevopsSettings(org="own-a", project="proj-a", repo="repo-a", auth="pat", credential=tmp_path / "k",
                          tenant="", client_id="", owner_id="u-1", customer_reviewer="", language="de",
                          tag="FLK-bewerten", interval_minutes=10, pat_expires=None, mode=mode)


def setup(tmp_path, monkeypatch, mode="own-org", role="main"):
    folder = tmp_path / "repo"
    (tmp_path / "plan").mkdir(parents=True)
    (tmp_path / "plan" / "TICKETS.md").write_text(TICKETS, encoding="utf-8")
    state = tmp_path / "state"
    state.mkdir()
    projects._save(state, [projects.Project(name="proj-a", title="A", folder=str(folder), ticket_source="azure-devops",
                         wave_plan=str(tmp_path / "plan" / "wave-plan.md"))])
    client = FakeClient()
    monkeypatch.setattr(devops_cli, "_load_server", lambda: SimpleNamespace(role=role, state_dir=state))
    monkeypatch.setattr(devops_cli, "_settings_of", lambda project: make_settings(tmp_path, mode))
    monkeypatch.setattr(devops_cli, "_client_for", lambda s: client)
    return client, state


def create(kind="bug", title="Titel", source=None):
    return devops_cli.run(SimpleNamespace(devops_command="create", project="proj-a", kind=kind, title=title,
                                          source=source))


def state_cmd(nr, st):
    return devops_cli.run(SimpleNamespace(devops_command="state", project="proj-a", nr=nr, state=st))


def test_create_gibt_nummer_aus(tmp_path, monkeypatch, capsys):
    client, _ = setup(tmp_path, monkeypatch)
    assert create(source="Kunde") == 0
    assert capsys.readouterr().out == "T-4711\n"
    assert client.calls == [("create", "bug", "Titel", "Kunde")]


def test_create_customer_exit_2(tmp_path, monkeypatch, capsys):
    client, _ = setup(tmp_path, monkeypatch, mode="customer")
    assert create() == 2
    assert "own-org" in capsys.readouterr().err
    assert client.calls == []


def test_create_ohne_main_exit_2(tmp_path, monkeypatch):
    client, _ = setup(tmp_path, monkeypatch, role="sub")
    with pytest.raises(SystemExit) as e:
        create()
    assert e.value.code == 2 and client.calls == []


def test_create_netzfehler_exit_1(tmp_path, monkeypatch):
    client, _ = setup(tmp_path, monkeypatch)
    client.fail = DevopsError("POST wit/workitems: Anlegen unklar, Board pr\u00fcfen")
    assert create() == 1


def test_state_own_org_patcht_board(tmp_path, monkeypatch, capsys):
    client, state = setup(tmp_path, monkeypatch)
    assert state_cmd("T-5", "in-train") == 0
    assert client.calls == [("state", 5, "In Train")]
    assert state_cmd("T-5", "in-progress") == 0
    assert client.calls[-1] == ("state", 5, "In Progress")
    assert not (state / "devops").exists()


def test_state_planned_exit_2_ohne_netz(tmp_path, monkeypatch):
    client, state = setup(tmp_path, monkeypatch)
    def boom(s):
        raise AssertionError("network client must not be built")
    monkeypatch.setattr(devops_cli, "_client_for", boom)
    assert state_cmd("T-5", "planned") == 2
    assert state_cmd("T-5", "shipped") == 2
    assert client.calls == [] and not (state / "devops").exists()


def test_state_customer_unveraendert_lokaler_speicher(tmp_path, monkeypatch):
    client, state = setup(tmp_path, monkeypatch, mode="customer")
    assert state_cmd("T-5", "in-progress") == 0
    assert client.calls == []
    assert (state / "devops").exists()


def test_comment_own_org_mit_d_nummer_geht_durch(tmp_path, monkeypatch):
    client, _ = setup(tmp_path, monkeypatch)
    f = tmp_path / "b.md"
    f.write_text(GOOD.replace("Keine.", "siehe D-12"), encoding="utf-8")
    assert devops_cli.run(SimpleNamespace(devops_command="comment", nr="T-5", file=str(f), project="proj-a")) == 0
    assert client.calls[0][:2] == ("comment", 5)


def test_comment_customer_blockt_d_nummer(tmp_path, monkeypatch):
    client, _ = setup(tmp_path, monkeypatch, mode="customer")
    f = tmp_path / "b.md"
    f.write_text(GOOD.replace("Keine.", "siehe D-12"), encoding="utf-8")
    assert devops_cli.run(SimpleNamespace(devops_command="comment", nr="T-5", file=str(f), project="proj-a")) == 1
    assert client.calls == []


def test_state_customer_ohne_gueltige_einstellungen_lokaler_speicher(tmp_path, monkeypatch):
    client, state = setup(tmp_path, monkeypatch, mode="customer")
    def bad(project):
        raise ValueError("devops.org missing")
    monkeypatch.setattr(devops_cli, "_settings_of", bad)
    assert state_cmd("T-5", "in-progress") == 0
    assert client.calls == [] and (state / "devops").exists()


def test_state_own_org_nr_ungueltig_exit_2(tmp_path, monkeypatch):
    client, state = setup(tmp_path, monkeypatch)
    assert state_cmd("5", "in-train") == 2
    assert state_cmd("T-x", "in-train") == 2
    assert client.calls == [] and not (state / "devops").exists()


def test_state_own_org_ungueltige_einstellungen_exit_2(tmp_path, monkeypatch, capsys):
    client, state = setup(tmp_path, monkeypatch)
    def bad(project):
        raise ValueError("devops credential file mode must be 600")
    monkeypatch.setattr(devops_cli, "_settings_of", bad)
    monkeypatch.setattr(devops_cli, "_find_mirror_project",
                        lambda cfg, name: SimpleNamespace(name=name, devops={"mode": "own-org"}))
    assert state_cmd("T-5", "in-progress") == 2
    assert "credential" in capsys.readouterr().err
    assert client.calls == [] and not (state / "devops").exists()


def _mode_project(tmp_path, repo_mode, register_mode):
    folder = tmp_path / "repo"
    (folder / ".factory").mkdir(parents=True)
    data = {"org": "own-a", "project": "proj-a", "repo": "repo-a", "owner_id": "u-1"}
    if repo_mode:
        data["mode"] = repo_mode
    (folder / ".factory" / "devops.json").write_text(json.dumps(data), encoding="utf-8")
    register = {"auth": "azure-cli", **({"mode": register_mode} if register_mode else {})}
    return projects.Project(name="proj-a", title="A", folder=str(folder), ticket_source="azure-devops",
                            devops=register)


@pytest.mark.parametrize("repo_mode,register_mode", [("own-org", "customer"), ("customer", "own-org")])
def test_settings_of_mode_conflict(tmp_path, repo_mode, register_mode):
    with pytest.raises(ValueError, match="devops.mode differs"):
        devops_cli._settings_of(_mode_project(tmp_path, repo_mode, register_mode))


@pytest.mark.parametrize("repo_mode,register_mode,expected", [
    (None, "own-org", "own-org"), ("own-org", "own-org", "own-org"),
    ("customer", "customer", "customer"), (None, None, "customer")])
def test_settings_of_mode_sources(tmp_path, repo_mode, register_mode, expected):
    assert devops_cli._settings_of(_mode_project(tmp_path, repo_mode, register_mode)).mode == expected


def test_settings_of_repo_own_org_needs_register_mode(tmp_path):
    # a checked-in file alone must not switch a customer project to own-org (filter and reviewer off)
    with pytest.raises(ValueError, match="project register"):
        devops_cli._settings_of(_mode_project(tmp_path, "own-org", None))
