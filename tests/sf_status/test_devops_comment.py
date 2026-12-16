from types import SimpleNamespace

import pytest

from sf_status import devops_cli, projects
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

    def add_comment(self, wid, html):
        self.calls.append((wid, html))
        return 1


def settings(tmp_path, language="de"):
    return DevopsSettings(org="kunde-a", project="proj-a", repo="repo-a", auth="pat", credential=tmp_path / "k",
                          tenant="", client_id="", owner_id="u-1", customer_reviewer="", language=language,
                          tag="FLK-bewerten", interval_minutes=10, pat_expires=None)


@pytest.fixture
def env(tmp_path, monkeypatch):
    folder = tmp_path / "repo"
    (tmp_path / "plan").mkdir(parents=True)
    (tmp_path / "plan" / "TICKETS.md").write_text(TICKETS, encoding="utf-8")
    state = tmp_path / "state"
    state.mkdir()
    p = projects.Project(name="proj-a", title="A", folder=str(folder), ticket_source="azure-devops",
                         wave_plan=str(tmp_path / "plan" / "wave-plan.md"))
    projects._save(state, [p])
    client = FakeClient()
    monkeypatch.setattr(devops_cli, "_load_server", lambda: SimpleNamespace(role="main", state_dir=state))
    monkeypatch.setattr(devops_cli, "_settings_of", lambda project: settings(tmp_path))
    monkeypatch.setattr(devops_cli, "_client_for", lambda s: client)
    f = tmp_path / "bewertung.md"
    f.write_text(GOOD, encoding="utf-8")
    return client, f


def run(nr, f):
    return devops_cli.run(SimpleNamespace(devops_command="comment", nr=nr, file=str(f), project="proj-a"))


def test_comment_posts_new_comment_with_origin_line(env):
    client, f = env
    assert run("T-5", f) == 0
    assert len(client.calls) == 1 and client.calls[0][0] == 5
    assert "Agenten der FLK" in client.calls[0][1]
    assert f.read_text(encoding="utf-8") == GOOD


def test_rejected_comment_sends_nothing(env, capsys):
    client, f = env
    f.write_text(GOOD.replace("Keine.", "Das dauert 3 h, siehe D-12."), encoding="utf-8")
    assert run("T-5", f) == 1
    assert client.calls == []
    assert "internal" in capsys.readouterr().err


def test_bad_structure_sends_nothing(env):
    client, f = env
    f.write_text(GOOD.replace("Aufwand: S", "Aufwand: XXL"), encoding="utf-8")
    assert run("T-5", f) == 1 and client.calls == []


@pytest.mark.parametrize("nr", ["T-abc", "T-99", "5"])
def test_unknown_ticket_number(env, nr):
    client, f = env
    assert run(nr, f) == 2
    assert client.calls == []


def test_missing_file_is_usage_error(env, tmp_path):
    client, _ = env
    assert run("T-5", tmp_path / "nope.md") == 2 and client.calls == []
