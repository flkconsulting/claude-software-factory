import json
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from sf_status import cli, events, projects
from sf_status.projects import Project, ProjectError


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("SF_SOURCE", raising=False)
    sdir = tmp_path / ".claude" / "software-factory" / "server"
    sdir.mkdir(parents=True)
    return sdir


def make_repo(path: Path, hook: bool = True) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    if hook:
        h = path / ".git" / "hooks" / "pre-push"
        h.write_text("#!/bin/sh\ngitleaks protect --staged\n")
        h.chmod(0o755)
    return path


def proj(folder: Path, name="alpha", **kw) -> Project:
    return Project(name=name, title="Alpha", folder=str(folder), **kw)


def add_args(folder, name="alpha", *extra):
    return ["project", "add", name, "--title", "Alpha", "--folder", str(folder), *extra]


def test_add_requires_git_repo(env, tmp_path, capsys):
    (tmp_path / "plain").mkdir()
    assert cli.main(add_args(tmp_path / "plain")) == 1
    assert "git" in capsys.readouterr().err
    assert projects.load(env) == []


def test_add_requires_gitleaks_hook(env, tmp_path, capsys):
    repo = make_repo(tmp_path / "r", hook=False)
    assert cli.main(add_args(repo)) == 1
    assert "templates/git-hooks/pre-push" in capsys.readouterr().err
    (repo / ".git" / "hooks" / "pre-push").write_text("#!/bin/sh\necho hi\n")
    (repo / ".git" / "hooks" / "pre-push").chmod(0o755)
    assert cli.main(add_args(repo)) == 1


def test_hook_via_hookspath_and_executable(tmp_path):
    repo = make_repo(tmp_path / "r", hook=False)
    hooks = repo / "myhooks"
    hooks.mkdir()
    subprocess.run(["git", "-C", str(repo), "config", "core.hooksPath", "myhooks"], check=True)
    assert not projects.has_gitleaks_pre_push(repo)
    (hooks / "pre-push").write_text("gitleaks\n")
    assert not projects.has_gitleaks_pre_push(repo)  # not executable
    (hooks / "pre-push").chmod(0o755)
    assert projects.has_gitleaks_pre_push(repo)


def test_chained_hook_needs_executable_gitleaks_part(tmp_path):
    repo = make_repo(tmp_path / "r", hook=False)
    hooks = repo / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    (hooks / "pre-push").write_text("#!/bin/sh\n# sf-status devops hook; runs pre-push.gitleaks\n")
    (hooks / "pre-push").chmod(0o755)
    assert not projects.has_gitleaks_pre_push(repo)  # chain target missing
    (hooks / "pre-push.gitleaks").write_text("#!/bin/sh\ngitleaks git\n")
    assert not projects.has_gitleaks_pre_push(repo)  # not executable
    (hooks / "pre-push.gitleaks").chmod(0o755)
    assert projects.has_gitleaks_pre_push(repo)
    (hooks / "pre-push.gitleaks").write_text("#!/bin/sh\necho nothing\n")
    assert not projects.has_gitleaks_pre_push(repo)  # no scan inside


def test_add_rejects_duplicate_and_bad_name(env, tmp_path):
    repo = make_repo(tmp_path / "r")
    assert cli.main(add_args(repo)) == 0
    assert cli.main(add_args(repo, "beta")) == 1  # folder already registered
    repo2 = make_repo(tmp_path / "r2")
    assert cli.main(add_args(repo2)) == 1  # name taken
    assert cli.main(add_args(repo2, "Bad_Name")) == 1
    assert cli.main(add_args(repo2, "-x")) in (1, 2)
    assert [p.name for p in projects.load(env)] == ["alpha"]


def test_add_writes_event_and_fields(env, tmp_path, capsys):
    repo = make_repo(tmp_path / "r")
    assert cli.main(add_args(repo, "alpha", "--never-touch", "a,b", "--wave-plan", "x/y.md")) == 0
    p = projects.load(env)[0]
    assert p.never_touch == ["a", "b"] and p.wave_plan == "x/y.md" and p.main_branch == "main"
    assert p.supervisor is False and p.approval_quote is None
    got, _ = events.read(env, "alpha")
    assert got[0]["kind"] == "project_added"
    assert cli.main(["project", "list"]) == 0
    assert "alpha" in capsys.readouterr().out


def test_supervisor_yes_requires_quote(env, tmp_path):
    repo = make_repo(tmp_path / "r")
    assert cli.main(add_args(repo, "alpha", "--supervisor", "yes")) == 1
    assert projects.load(env) == []
    assert cli.main(add_args(repo, "alpha", "--supervisor", "yes", "--approval-quote", "ok go")) == 0
    p = projects.load(env)[0]
    assert p.supervisor is True and p.approval_quote == "ok go"


def test_remove_unknown_exit_1(env):
    assert cli.main(["project", "remove", "nope"]) == 1


def test_remove_registered(env, tmp_path):
    repo = make_repo(tmp_path / "r")
    cli.main(add_args(repo))
    assert cli.main(["project", "remove", "alpha"]) == 0
    assert projects.load(env) == []
    got, _ = events.read(env, "alpha")
    assert [e["kind"] for e in got] == ["project_added", "project_removed"]


def test_project_for_path(tmp_path):
    a = proj(tmp_path / "app")
    b = proj(tmp_path / "other", name="beta")
    ps = [a, b]
    assert projects.project_for_path(ps, tmp_path / "app") == "alpha"
    assert projects.project_for_path(ps, tmp_path / "app" / "sub" / "x") == "alpha"
    assert projects.project_for_path(ps, tmp_path / "app-a") == "alpha"
    assert projects.project_for_path(ps, tmp_path / "apple") is None
    assert projects.project_for_path(ps, tmp_path / "elsewhere") is None


def test_events_require_registered_project(env, tmp_path):
    (env / "events").mkdir()
    start = ["start", "--project", "p", "--strand", "a", "--topic", "t", "x"]
    assert cli.main(start) == 1
    assert cli.main(["answer", "--project", "p", "--id", "a-1", "x"]) == 1
    projects.add(env, proj(make_repo(tmp_path / "r"), name="p"))
    assert cli.main(start) == 0


def test_corrupt_projects_json_is_empty(env):
    (env / "projects.json").write_text("{not json")
    assert projects.load(env) == []
    log = (env / "run.log").read_text()
    assert log.count("\n") == 1 and "projects.json" in log
    (env / "projects.json").write_text(json.dumps({"projects": [{"name": 1}]}))
    assert projects.load(env) == []


def _register(env, tmp_path, name="p"):
    projects.add(env, proj(make_repo(tmp_path / f"r-{name}"), name=name))


def test_human_can_answer_supervisor_question(env, tmp_path, monkeypatch):
    _register(env, tmp_path)
    monkeypatch.setenv("SF_SOURCE", "supervisor")
    q = ["question", "--project", "p", "--strand", "supervisor", "--nr", "1",
         "--background", "b", "--recommendation", "r", "Q?"]
    assert cli.main(q) == 0
    monkeypatch.delenv("SF_SOURCE")
    assert cli.main(["answer", "--project", "p", "--id", "supervisor-1", "yes"]) == 0
    got, _ = events.read(env, "p")
    assert got[-1]["kind"] == "answer" and got[-1]["strand"] == "supervisor"


def test_duplicate_question_id_exit_1(env, tmp_path, capsys):
    _register(env, tmp_path)
    q = ["question", "--project", "p", "--strand", "a", "--nr", "1",
         "--background", "b", "--recommendation", "r", "Q?"]
    assert cli.main(q) == 0
    assert cli.main(q) == 1
    assert "a-1" in capsys.readouterr().err
    cli.main(["answer", "--project", "p", "--id", "a-1", "ok"])
    assert cli.main(q) == 1  # still asked before, even though answered
    got, _ = events.read(env, "p")
    assert [e["kind"] for e in got] == ["project_added", "question", "answer"]


def test_load_marker_ignores_bad_values(state):
    (state / "markers").mkdir()
    (state / "markers" / "wake.json").write_text(
        json.dumps({"a": 5, "b": -1, "c": True, "d": "7", "e": 1.5, "f": 0}))
    assert events.load_marker(state, "wake") == {"a": 5, "f": 0}


def test_non_utf8_projects_json_is_empty(env):
    (env / "projects.json").write_bytes(b"\xff\xfe\x00\x80binary")
    assert projects.load(env) == []
    assert "projects.json" in (env / "run.log").read_text()


@pytest.mark.parametrize("name", ["rows", "seen"])
def test_add_refuses_reserved_names(env, tmp_path, name, capsys):
    repo = make_repo(tmp_path / "r")
    assert cli.main(add_args(repo, name)) == 1
    assert "reserved" in capsys.readouterr().err
    assert projects.load(env) == []


def _write_registry(env, entries):
    (env / "projects.json").write_text(json.dumps({"projects": entries}))


def test_load_rejects_string_supervisor(env):
    _write_registry(env, [{"name": "a", "title": "A", "folder": "/x", "supervisor": "false"}])
    assert projects.load(env) == []
    assert "supervisor" in (env / "run.log").read_text()


def test_load_rejects_duplicate_names(env):
    _write_registry(env, [{"name": "a", "title": "A", "folder": "/x"},
                           {"name": "a", "title": "A", "folder": "/y"}])
    assert projects.load(env) == []
    assert "duplicate project name a" in (env / "run.log").read_text()


def _invalid_registry(env):
    f = env / "projects.json"
    f.write_text(json.dumps({"projects": [
        {"name": "one", "title": "One", "folder": "/x/one"},
        {"name": "two", "title": "Two", "folder": "/x/two", "supervisor": "false"}]}), encoding="utf-8")
    return f, f.read_bytes()


def test_project_add_refuses_invalid_registry(env, tmp_path, capsys):
    f, before = _invalid_registry(env)
    repo = make_repo(tmp_path / "newp")
    assert cli.main(add_args(repo, "newp")) == 1
    assert "sf-status: projects.json unreadable" in capsys.readouterr().err
    assert f.read_bytes() == before


def test_project_list_refuses_invalid_registry(env, capsys):
    _invalid_registry(env)
    assert cli.main(["project", "list"]) == 1
    cap = capsys.readouterr()
    assert "sf-status: projects.json unreadable" in cap.err and cap.out == ""


def test_project_remove_refuses_invalid_registry(env, capsys):
    f, before = _invalid_registry(env)
    assert cli.main(["project", "remove", "one"]) == 1
    assert "sf-status: projects.json unreadable" in capsys.readouterr().err
    assert f.read_bytes() == before


def test_project_list_missing_file_is_empty_ok(env, capsys):
    assert cli.main(["project", "list"]) == 0
    assert capsys.readouterr().out == ""


# ---- train settings -----------------------------------------------------------

TRAIN_ARGS = ["--supervisor", "yes", "--approval-quote", "q", "--train", "on", "--train-day", "tue",
              "--train-time", "18:00", "--train-tz", "Europe/Berlin", "--train-skip", "2026-12-29"]


def _train_project(env, tmp_path, *extra):
    repo = make_repo(tmp_path / "alpha")
    assert cli.main(add_args(repo, "alpha", "--supervisor", "yes", "--approval-quote", "q", *extra)) == 0
    return repo


def test_train_defaults_and_old_registry_loads(env):
    _write_registry(env, [{"name": "a", "title": "A", "folder": "/x"}])
    (p,) = projects.load_strict(env)
    assert p.train is False and p.train_day == "tue" and p.train_time == "18:00"
    assert p.train_tz == "Europe/Berlin" and p.train_skip == []


def test_add_with_train(env, tmp_path, capsys):
    repo = make_repo(tmp_path / "alpha")
    assert cli.main(add_args(repo, "alpha", *TRAIN_ARGS)) == 0
    (p,) = projects.load_strict(env)
    assert p.train is True and p.train_skip == ["2026-12-29"]
    capsys.readouterr()
    assert cli.main(["project", "list"]) == 0
    assert capsys.readouterr().out.rstrip("\n").endswith("supervisor=yes\ttrain=tue 18:00 Europe/Berlin")


def test_list_unchanged_without_train(env, tmp_path, capsys):
    repo = make_repo(tmp_path / "alpha")
    assert cli.main(add_args(repo, "alpha")) == 0
    capsys.readouterr()
    assert cli.main(["project", "list"]) == 0
    assert capsys.readouterr().out == f"alpha\tAlpha\t{repo.resolve()}\tsupervisor=no\n"


@pytest.mark.parametrize("opt,value", [
    ("--train-day", "tuesday"), ("--train-time", "18:60"), ("--train-time", "24:00"),
    ("--train-time", "18.00"), ("--train-tz", "Mars/Base"), ("--train-tz", "../etc/passwd"),
    ("--train-skip", "2026-13-01"), ("--train-skip", "20261201"), ("--train-skip", "2026-12-1")])
def test_train_values_rejected(env, tmp_path, capsys, opt, value):
    repo = make_repo(tmp_path / "alpha")
    assert cli.main(add_args(repo, "alpha", "--supervisor", "yes", "--approval-quote", "q", opt, value)) == 1
    assert capsys.readouterr().err.startswith("sf-status:")
    assert projects.load(env) == []


@pytest.mark.parametrize("opt,value", [("--train-day", "tuesday"), ("--train-time", "18:60"),
                                       ("--train-tz", "Mars/Base"), ("--train-skip", "2026-13-01")])
def test_set_rejects_bad_values_registry_unchanged(env, tmp_path, capsys, opt, value):
    _train_project(env, tmp_path)
    before = (env / "projects.json").read_bytes()
    assert cli.main(["project", "set", "--project", "alpha", opt, value]) == 1
    assert capsys.readouterr().err.startswith("sf-status:")
    assert (env / "projects.json").read_bytes() == before


def test_train_on_requires_supervisor(env, tmp_path, capsys):
    repo = make_repo(tmp_path / "alpha")
    assert cli.main(add_args(repo, "alpha", "--train", "on")) == 1
    assert "supervisor" in capsys.readouterr().err
    assert projects.load(env) == []


def test_set_changes_only_named_fields(env, tmp_path):
    repo = make_repo(tmp_path / "alpha")
    assert cli.main(add_args(repo, "alpha", *TRAIN_ARGS)) == 0
    assert cli.main(["project", "set", "--project", "alpha", "--train-time", "17:30"]) == 0
    (p,) = projects.load_strict(env)
    assert (p.train, p.train_day, p.train_time, p.train_tz, p.train_skip) == (
        True, "tue", "17:30", "Europe/Berlin", ["2026-12-29"])
    assert cli.main(["project", "set", "--project", "alpha", "--train", "off"]) == 0
    (p,) = projects.load_strict(env)
    assert (p.train, p.train_time, p.train_skip) == (False, "17:30", ["2026-12-29"])


def test_set_unknown_project_exit_1(env, capsys):
    assert cli.main(["project", "set", "--project", "nope", "--train", "off"]) == 1
    assert capsys.readouterr().err.startswith("sf-status:")


def test_set_without_option_exit_2(env, tmp_path, capsys):
    _train_project(env, tmp_path)
    assert cli.main(["project", "set", "--project", "alpha"]) == 2
    assert capsys.readouterr().err.startswith("sf-status:")


def test_set_skip_empty_clears(env, tmp_path):
    repo = make_repo(tmp_path / "alpha")
    assert cli.main(add_args(repo, "alpha", *TRAIN_ARGS)) == 0
    assert cli.main(["project", "set", "--project", "alpha", "--train-skip", ""]) == 0
    assert projects.load_strict(env)[0].train_skip == []


def test_from_dict_rejects_wrong_types(env):
    for key, bad in (("train", "yes"), ("train_day", 1), ("train_skip", "2026-12-29"), ("train_skip", [1])):
        _write_registry(env, [{"name": "a", "title": "A", "folder": "/x", key: bad}])
        assert projects.load(env) == []
        assert key in (env / "run.log").read_text()
        (env / "run.log").unlink()


def _add(env, tmp_path, name, *extra):
    return cli.main(add_args(make_repo(tmp_path / name), name, *extra))


def test_new_fields_default_and_old_registry_loads(env):
    (env / "projects.json").write_text(json.dumps({"projects": [{"name": "alpha", "title": "A", "folder": "/x"}]}))
    (p,) = projects.load(env)
    assert (p.docker_prefix, p.ports, p.budget_usd_day) == ("", "", None)


def test_add_with_settings_and_list(env, tmp_path, capsys):
    assert _add(env, tmp_path, "proj-a", "--docker-prefix", "pa", "--ports", "9100-9199",
                "--budget-usd-day", "12.5") == 0
    (p,) = projects.load(env)
    assert (p.docker_prefix, p.ports, p.budget_usd_day) == ("pa", "9100-9199", 12.5)
    capsys.readouterr()
    assert cli.main(["project", "list"]) == 0
    assert capsys.readouterr().out.rstrip("\n").endswith("docker=pa\tports=9100-9199\tbudget=12.5")


def test_list_unchanged_without_settings(env, tmp_path, capsys):
    assert _add(env, tmp_path, "proj-a") == 0
    capsys.readouterr()
    assert cli.main(["project", "list"]) == 0
    out = capsys.readouterr().out
    assert "docker=" not in out and "ports=" not in out and "budget=" not in out


def test_ports_overlap_refused(env, tmp_path, capsys):
    assert _add(env, tmp_path, "proj-a", "--ports", "9100-9199") == 0
    capsys.readouterr()
    assert _add(env, tmp_path, "proj-b", "--ports", "9150-9250") == 1
    assert "proj-a" in capsys.readouterr().err
    assert _add(env, tmp_path, "proj-c", "--ports", "9200-9299") == 0


def test_docker_prefix_collision_refused(env, tmp_path, capsys):
    assert _add(env, tmp_path, "proj-a", "--docker-prefix", "pa") == 0
    capsys.readouterr()
    assert _add(env, tmp_path, "proj-b", "--docker-prefix", "pa-web") == 1
    assert "proj-a" in capsys.readouterr().err
    assert _add(env, tmp_path, "proj-c", "--docker-prefix", "Bad_Prefix") == 1
    assert _add(env, tmp_path, "proj-d", "--docker-prefix", "pab") == 0


@pytest.mark.parametrize("text", ["9100", "9100-", "a-b", "1023-2000", "9200-9100", "9000-65536", "-5-10"])
def test_parse_ports_rejects(text):
    with pytest.raises(ProjectError):
        projects.parse_ports(text)


def test_parse_ports_ok():
    assert projects.parse_ports("9100-9199") == (9100, 9199)
    assert projects.parse_ports("1024-1024") == (1024, 1024)


@pytest.mark.parametrize("value", ["0", "-3", "nan", "inf"])
def test_budget_must_be_positive_and_finite(env, tmp_path, capsys, value):
    assert _add(env, tmp_path, "proj-a", "--budget-usd-day", value) == 1
    assert projects.load(env) == []


def test_set_clear_budget(env, tmp_path, capsys):
    assert _add(env, tmp_path, "proj-a", "--budget-usd-day", "5") == 0
    capsys.readouterr()
    assert cli.main(["project", "set", "--project", "proj-a", "--clear-budget"]) == 0
    (p,) = projects.load(env)
    assert p.budget_usd_day is None
    assert cli.main(["project", "list"]) == 0
    assert "budget=" not in capsys.readouterr().out
    assert cli.main(["project", "set", "--project", "proj-a", "--clear-budget"]) == 0  # no-op
    assert projects.load(env)[0].budget_usd_day is None


def test_set_clear_budget_excludes_budget_option(env, tmp_path, capsys):
    assert _add(env, tmp_path, "proj-a", "--budget-usd-day", "5") == 0
    assert cli.main(["project", "set", "--project", "proj-a", "--clear-budget", "--budget-usd-day", "3"]) == 2
    assert projects.load(env)[0].budget_usd_day == 5.0


def test_set_changes_settings_and_rechecks_others(env, tmp_path, capsys):
    assert _add(env, tmp_path, "proj-a", "--ports", "9100-9199", "--docker-prefix", "pa") == 0
    assert _add(env, tmp_path, "proj-b", "--ports", "9200-9299") == 0
    capsys.readouterr()
    assert cli.main(["project", "set", "--project", "proj-b", "--ports", "9150-9250"]) == 1
    assert "proj-a" in capsys.readouterr().err
    assert cli.main(["project", "set", "--project", "proj-b", "--docker-prefix", "pa-x"]) == 1
    assert cli.main(["project", "set", "--project", "proj-b", "--docker-prefix", "pb", "--budget-usd-day", "5"]) == 0
    b = next(p for p in projects.load(env) if p.name == "proj-b")
    assert (b.docker_prefix, b.ports, b.budget_usd_day) == ("pb", "9200-9299", 5.0)
    # a project may keep its own values (not compared with itself)
    assert cli.main(["project", "set", "--project", "proj-a", "--ports", "9100-9199"]) == 0


def test_folder_root_needs_company_level(env, tmp_path, capsys):
    root = tmp_path / "root"
    with pytest.raises(ProjectError):
        projects.check_folder_root(root, root)
    with pytest.raises(ProjectError):
        projects.check_folder_root(tmp_path / "elsewhere" / "x", root)
    projects.check_folder_root(root / "firma-a" / "x", root)
    projects.check_folder_root(root / "firma-a", root)
    capsys.readouterr()
    assert cli.main(add_args(make_repo(root / "flat"), "proj-a", "--folder-root", str(root))) == 0
    assert cli.main(add_args(make_repo(tmp_path / "outside"), "proj-b", "--folder-root", str(root))) == 1
    assert "root" in capsys.readouterr().err
    assert [p.name for p in projects.load(env)] == ["proj-a"]
    assert "\"folder_root\"" not in (env / "projects.json").read_text()


def test_strand_for_path(tmp_path):
    ps = [proj(tmp_path / "app", name="proj-a"), proj(tmp_path / "other", name="proj-b")]
    assert projects.strand_for_path(ps, tmp_path / "app-s1" / "src") == ("proj-a", "s1")
    assert projects.strand_for_path(ps, tmp_path / "app-s1") == ("proj-a", "s1")
    assert projects.strand_for_path(ps, tmp_path / "other-s2") == ("proj-b", "s2")
    assert projects.strand_for_path(ps, tmp_path / "app") is None
    assert projects.strand_for_path(ps, tmp_path / "app" / "sub") is None
    assert projects.strand_for_path(ps, tmp_path / "app-S_1") is None
    assert projects.strand_for_path(ps, tmp_path / "elsewhere-s1") is None


def _devops_file(tmp_path, mode=0o600):
    f = tmp_path / "secrets" / "kunde-a.key"
    f.parent.mkdir(exist_ok=True)
    f.write_text("x")
    f.chmod(mode)
    return f


def _devops(tmp_path, **kw):
    return {"org": "kunde-a", "project": "proj-a", "repo": "proj-a", "owner_id": "u-1",
            "credential": str(_devops_file(tmp_path)), "tenant": "t-1", "client_id": "c-1", **kw}


def test_default_source_is_manual(env):
    p = projects._from_dict({"name": "proj-a", "title": "A", "folder": "/home/user/proj-a"})
    assert (p.ticket_source, p.devops) == ("manual", {})
    (env / "projects.json").write_text(json.dumps({"projects": [{"name": "proj-a", "title": "A", "folder": "/x"}]}))
    assert projects.load(env)[0].ticket_source == "manual"


def test_invalid_source_refused():
    with pytest.raises(ValueError, match="ticket_source"):
        projects._from_dict({"name": "proj-a", "title": "A", "folder": "/home/user/proj-a", "ticket_source": "jira"})


def test_devops_requires_settings(env, tmp_path):
    repo = make_repo(tmp_path / "proj-a")
    with pytest.raises(ProjectError, match="devops"):
        projects.add(env, proj(repo, ticket_source="azure-devops"))
    bad = _devops(tmp_path)
    del bad["org"]
    with pytest.raises(ProjectError, match="org"):
        projects.add(env, proj(repo, ticket_source="azure-devops", devops=bad))
    loose = _devops(tmp_path)
    Path(loose["credential"]).chmod(0o644)
    with pytest.raises(ProjectError, match="600"):
        projects.add(env, proj(repo, ticket_source="azure-devops", devops=loose))
    inside = repo / "key"
    inside.write_text("x")
    inside.chmod(0o600)
    with pytest.raises(ProjectError, match="outside"):
        projects.add(env, proj(repo, ticket_source="azure-devops", devops=_devops(tmp_path, credential=str(inside))))
    projects.add(env, proj(repo, ticket_source="azure-devops", devops=_devops(tmp_path)))
    assert projects.load_strict(env)[0].ticket_source == "azure-devops"


def test_manual_with_devops_dict_not_validated(env, tmp_path):
    repo = make_repo(tmp_path / "proj-a")
    projects.add(env, proj(repo, devops={"junk": 1}))


def test_project_set_ticket_source_and_devops_file(env, tmp_path, capsys):
    assert cli.main(add_args(make_repo(tmp_path / "proj-a"), "proj-a")) == 0
    cfg = tmp_path / "devops.json"
    cfg.write_text(json.dumps(_devops(tmp_path)))
    assert cli.main(["project", "set", "--project", "proj-a", "--ticket-source", "azure-devops"]) == 1
    assert "devops" in capsys.readouterr().err
    assert cli.main(["project", "set", "--project", "proj-a", "--ticket-source", "azure-devops",
                     "--devops-json", str(cfg)]) == 0
    (p,) = projects.load_strict(env)
    assert p.ticket_source == "azure-devops" and p.devops["org"] == "kunde-a"
    assert cli.main(["project", "set", "--project", "proj-a", "--ticket-source", "manual"]) == 0
    assert projects.load_strict(env)[0].ticket_source == "manual"
    assert cli.main(["project", "set", "--project", "proj-a", "--devops-json", str(tmp_path / "none.json")]) == 1


def test_set_wave_plan_changes_register(env, tmp_path, capsys):
    repo = make_repo(tmp_path / "proj-a")
    assert cli.main(["project", "add", "proj-a", "--title", "Proj A", "--folder", str(repo)]) == 0
    before = projects.load_strict(env)[0]
    capsys.readouterr()
    assert cli.main(["project", "set", "--project", "proj-a", "--wave-plan", "/abs/plan/wave-plan.md"]) == 0
    (p,) = projects.load_strict(env)
    assert p.wave_plan == "/abs/plan/wave-plan.md"
    assert replace(p, wave_plan=before.wave_plan) == before
    capsys.readouterr()
    assert cli.main(["project", "list"]) == 0
    assert "proj-a" in capsys.readouterr().out


@pytest.mark.parametrize("value", ["", "   "])
def test_set_wave_plan_empty_refused(env, tmp_path, capsys, value):
    repo = make_repo(tmp_path / "proj-a")
    assert cli.main(["project", "add", "proj-a", "--title", "Proj A", "--folder", str(repo)]) == 0
    before = (env / "projects.json").read_bytes()
    assert cli.main(["project", "set", "--project", "proj-a", "--wave-plan", value]) == 1
    assert "wave plan must not be empty" in capsys.readouterr().err
    assert (env / "projects.json").read_bytes() == before


def test_set_without_options_names_wave_plan(env, tmp_path, capsys):
    repo = make_repo(tmp_path / "proj-a")
    assert cli.main(["project", "add", "proj-a", "--title", "Proj A", "--folder", str(repo)]) == 0
    capsys.readouterr()
    assert cli.main(["project", "set", "--project", "proj-a"]) == 2
    assert "--wave-plan" in capsys.readouterr().err


# ---- warning: checked-in hooks folder in a customer devops project ----------

def _outside_hooks(repo: Path, pre_push: str | None = "#!/bin/sh\ngitleaks protect --staged\n") -> Path:
    d = repo / "myhooks"
    d.mkdir()
    if pre_push is not None:
        (d / "pre-push").write_text(pre_push)
        (d / "pre-push").chmod(0o755)
    subprocess.run(["git", "-C", str(repo), "config", "core.hooksPath", "myhooks"], check=True)
    return d


def _dproj(repo: Path, source="azure-devops", **devops) -> Project:
    return proj(repo, ticket_source=source, devops=devops)


def test_hooks_warning_for_customer_with_outside_hooks(tmp_path):
    repo = make_repo(tmp_path / "proj-a", hook=False)
    d = _outside_hooks(repo)
    for devops in ({}, {"mode": "customer"}):
        (msg,) = projects.hooks_warnings(_dproj(repo, **devops))
        assert str(d) in msg and "core.hooksPath" in msg and "devops hook pre-push" in msg


def test_hooks_warning_silent_cases(tmp_path):
    repo = make_repo(tmp_path / "proj-a", hook=False)
    _outside_hooks(repo)
    assert projects.hooks_warnings(_dproj(repo, mode="own-org")) == []
    assert projects.hooks_warnings(_dproj(repo, source="manual")) == []
    (repo / "myhooks" / "pre-push").write_text("#!/bin/sh\nsf-status devops hook pre-push\n")
    assert projects.hooks_warnings(_dproj(repo)) == []
    repo2 = make_repo(tmp_path / "proj-b")  # hooks in .git/hooks
    assert projects.hooks_warnings(_dproj(repo2)) == []


def test_hooks_warning_unreadable_pre_push_warns(tmp_path):
    repo = make_repo(tmp_path / "proj-a", hook=False)
    d = _outside_hooks(repo, pre_push=None)
    (d / "pre-push").mkdir()  # exists but cannot be read as a file
    assert len(projects.hooks_warnings(_dproj(repo))) == 1
    (d / "pre-push").rmdir()
    assert len(projects.hooks_warnings(_dproj(repo))) == 1  # missing counts as not containing the check


def test_project_set_warns_but_exits_zero(env, tmp_path, capsys):
    repo = make_repo(tmp_path / "proj-a", hook=False)
    _outside_hooks(repo)
    assert cli.main(add_args(repo, "proj-a")) == 0
    assert "warning" not in capsys.readouterr().err
    cfg = tmp_path / "devops.json"
    cfg.write_text(json.dumps(_devops(tmp_path)))
    assert cli.main(["project", "set", "--project", "proj-a", "--ticket-source", "azure-devops",
                     "--devops-json", str(cfg)]) == 0
    assert "sf-status: warning: hooks folder" in capsys.readouterr().err


@pytest.mark.parametrize("url, expected", [
    ("https://dev.azure.com/org/p/_git/r", True),
    ("https://user@dev.azure.com/org/p/_git/r", True),
    ("git@ssh.dev.azure.com:v3/org/p/r", True),
    ("ssh://git@ssh.dev.azure.com:22/v3/org/p/r", True),
    ("https://org.visualstudio.com/p/_git/r", True),
    ("org@vs-ssh.visualstudio.com:v3/org/p/r", True),
    ("https://DEV.AZURE.COM/org/p/_git/r", True),
    ("https://github.com/org/r.git", False),
    ("git@github.com:org/dev.azure.com.git", False),
    ("https://dev.azure.com.example.invalid/r", False),
    (None, True),  # origin unknown: stay on the main server
])
def test_main_only_follows_the_host_of_the_code(tmp_path, url, expected):
    repo = make_repo(tmp_path / "r")
    if url:
        subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", url], check=True)
    assert projects.main_only(proj(repo, ticket_source="azure-devops")) is expected
    assert projects.main_only(proj(repo)) is False


def test_main_only_without_a_readable_repository(tmp_path):
    assert projects.main_only(proj(tmp_path / "gone", ticket_source="azure-devops")) is True
