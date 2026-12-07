import json
from pathlib import Path

import pytest

from sf_status import cli, effects, events
from sf_status.page import claude as claude_mod
from sf_status.page.claude import Result
from sf_status.page import config as page_config
from sf_status.projects import Project

SLUG = "0123abcd-0123-0123-0123-0123456789ab"
NEW_SLUG = "89abcdef-0123-4567-89ab-0123456789ab"


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    state = tmp_path / "state"
    (home / ".claude").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(effects, "tmux_sessions", lambda: [])
    monkeypatch.setattr(effects, "spawn_detached", lambda argv, cwd, env: True)
    folder = tmp_path / "work" / "alpha"
    folder.mkdir(parents=True)
    state.mkdir()
    (state / "projects.json").write_text(json.dumps({"projects": [
        Project(name="alpha", title="Alpha", folder=str(folder), supervisor=False).__dict__]}))
    template = tmp_path / "template" / "index.html"
    template.parent.mkdir()
    template.write_text("<html>page</html>")
    monkeypatch.setattr("sf_status.page.TEMPLATE", template)

    class Env:
        pass

    e = Env()
    e.state, e.home, e.template = state, home, template
    e.cfg_path = home / ".claude" / "software-factory.json"

    def configure(page=None):
        data = {"server": {"enabled": True, "state_dir": str(state)}}
        if page is not None:
            data["page"] = page
        e.cfg_path.write_text(json.dumps(data))

    e.configure = configure
    return e


def tree(root: Path) -> dict:
    return {str(p.relative_to(root)): (p.read_text() if p.is_file() else None)
            for p in sorted(root.rglob("*")) if p.name != "run.log"}


def ask(env):
    events.append(env.state, "alpha", {"kind": "question", "strand": "s1", "question": "Which?",
                                       "id": "s1-1", "background": "b", "recommendation": "A"},
                  effects.now())


def modes(fake):
    return [c[0] for c in fake.calls]


def test_run_with_page_off_makes_no_call_and_no_page_folder(env, fake_claude):
    for page in (None, {}, {"slug": ""}, {"slug": 5}):
        env.configure(page)
        assert cli.main(["run"]) == 0
        assert cli.main(["run"]) == 0
    assert fake_claude.calls == [] and not (env.state / "page").exists()


def test_run_with_page_off_leaves_same_files_each_run(env, fake_claude, monkeypatch):
    fixed = effects.now()
    monkeypatch.setattr(effects, "now", lambda: fixed)
    env.configure(None)
    cli.main(["run"])
    first = tree(env.state)
    cli.main(["run"])
    assert tree(env.state) == first
    assert not (env.state / "run.log").exists() and "page" not in " ".join(first)


def test_run_reads_before_triggers_and_writes_after(env, fake_claude):
    env.configure({"slug": SLUG})
    ask(env)
    fake_claude.queue(Result({"result": "ok", "entries": [{"path": "questions/alpha-s1-1", "updated_at": "x",
                                           "fields": {"answer": "yes"}}]}, 0))
    assert cli.main(["run"]) == 0
    assert modes(fake_claude)[:2] == ["read", "write"]
    answers = [e for e in events.read(env.state, "alpha")[0] if e["kind"] == "answer"]
    assert answers and answers[0]["source"] == "page"
    log = (env.state / "run.log").read_text()
    assert "page read: 1 recorded" in log and "page write:" in log


def test_supervisor_starts_before_the_write_step(env, fake_claude, monkeypatch):
    order = []
    folder = json.loads((env.state / "projects.json").read_text())["projects"][0]["folder"]
    (env.state / "projects.json").write_text(json.dumps({"projects": [
        Project(name="alpha", title="Alpha", folder=folder, supervisor=True).__dict__]}))
    env.configure({"slug": SLUG})
    data = json.loads(env.cfg_path.read_text())
    data["server"]["supervisor"] = True
    env.cfg_path.write_text(json.dumps(data))
    ask(env)
    monkeypatch.setattr(effects, "spawn_detached", lambda argv, cwd, e: order.append("supervisor") or True)
    real = claude_mod.invoke
    monkeypatch.setattr(claude_mod, "invoke", lambda prompt, **kw: order.append(kw["mode"]) or real(prompt, **kw))
    assert cli.main(["run"]) == 0
    assert order.index("read") < order.index("supervisor") < order.index("write")


def test_dry_run_makes_no_claude_call(env, fake_claude):
    env.configure({"slug": SLUG})
    assert cli.main(["run", "--dry-run"]) == 0
    assert fake_claude.calls == [] and not (env.state / "page").exists()


def test_page_off_after_on_makes_no_calls(env, fake_claude):
    env.configure({"slug": SLUG})
    cli.main(["run"])
    before = len(fake_claude.calls)
    assert before > 0 and (env.state / "page" / "state.json").exists()
    kept = (env.state / "page" / "state.json").read_text()
    env.configure(None)
    cli.main(["run"])
    assert len(fake_claude.calls) == before
    assert (env.state / "page" / "state.json").read_text() == kept


def test_page_steps_raising_never_change_the_exit_code(env, fake_claude, monkeypatch):
    env.configure({"slug": SLUG})

    def boom(*a, **k):
        raise RuntimeError("kaputt\nzweite zeile")

    monkeypatch.setattr("sf_status.page.read_step", boom)
    monkeypatch.setattr("sf_status.page.write_step", boom)
    assert cli.main(["run"]) == 0
    lines = [ln for ln in (env.state / "run.log").read_text().splitlines() if "page" in ln]
    assert len(lines) == 2 and all("RuntimeError: kaputt zweite zeile" in ln for ln in lines)
    assert not any("run failed" in ln for ln in (env.state / "run.log").read_text().splitlines())


def test_failing_claude_gives_notice_after_three_and_exit_0(env, fake_claude, monkeypatch):
    env.configure({"slug": SLUG, "write_minutes": 1, "read_minutes": 1})
    calls = {"n": 0}

    def invoke(prompt, *, mode, model, schema, cwd, read_files=()):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("boom")
        return Result(None, 0)

    monkeypatch.setattr(claude_mod, "invoke", invoke)
    for _ in range(4):
        assert cli.main(["run"]) == 0
    log = (env.state / "run.log").read_text()
    assert "RuntimeError: boom" in log
    assert "page write: failed" in log or "page read: failed" in log


# ---- page init ----------------------------------------------------------------

def test_init_new_page_prints_slug_and_command(env, fake_claude, capsys):
    env.configure(None)
    before = env.cfg_path.read_text()
    fake_claude.queue(Result({"result": "ok", "slug": NEW_SLUG}, 0))
    assert cli.main(["page", "init"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == f"slug: {NEW_SLUG}"
    assert out[1] == f'add to ~/.claude/software-factory.json: "page": {{"slug": "{NEW_SLUG}"}}'
    assert env.cfg_path.read_text() == before
    mode, prompt, _ = fake_claude.calls[0]
    assert mode == "init"
    # publish_files attaches no file under ~/.claude: a staged copy outside the state dir, gone afterwards
    (staged,) = fake_claude.read_files[0]
    assert json.loads(prompt.split("<<<DATEN\n")[1].split("\nDATEN>>>")[0]) == {"file": staged}
    assert not staged.startswith(str(env.state)) and fake_claude.cwds[0] == Path(staged).parent
    assert fake_claude.contents[0][staged] == env.template.read_bytes() and not Path(staged).exists()


def test_init_template_in_plugin_exists():
    from sf_status import page
    assert page.TEMPLATE == Path(page.__file__).resolve().parents[3] / "templates" / "page" / "index.html"
    assert page.TEMPLATE.is_file()


def test_init_without_template_fails_cleanly(env, fake_claude, capsys, monkeypatch):
    env.configure(None)
    monkeypatch.setattr("sf_status.page.TEMPLATE", env.template.parent / "missing.html")
    assert cli.main(["page", "init"]) == 1
    assert capsys.readouterr().err.strip() and fake_claude.calls == []


@pytest.mark.parametrize("answer", [Result(None, 0), Result({"result": "error", "slug": "", "reason": "no"}, 0),
                                    Result({"result": "ok", "slug": "not a slug"}, 0),
                                    Result({"result": "ok", "slug": NEW_SLUG}, 2)])
def test_init_failure_is_stderr_and_exit_1(env, fake_claude, capsys, answer):
    env.configure(None)
    fake_claude.queue(answer)
    assert cli.main(["page", "init"]) == 1
    cap = capsys.readouterr()
    assert cap.out == "" and cap.err.strip()


def test_init_verify_existing_slug(env, fake_claude, capsys):
    env.configure(None)
    fake_claude.queue(Result({"result": "ok", "has_db": True, "has_assets": True}, 0))
    assert cli.main(["page", "init", "--slug", SLUG]) == 0
    assert modes(fake_claude) == ["verify"] and SLUG in fake_claude.calls[0][1].split("<<<DATEN")[0]
    assert capsys.readouterr().out.splitlines()[0] == f"slug: {SLUG}"


def test_init_verify_without_database_fails(env, fake_claude, capsys):
    env.configure(None)
    fake_claude.queue(Result({"result": "ok", "has_db": False, "has_assets": True}, 0))
    assert cli.main(["page", "init", "--slug", SLUG]) == 1
    assert "database" in capsys.readouterr().err


def test_init_rejects_malformed_slug(env, fake_claude, capsys):
    env.configure(None)
    assert cli.main(["page", "init", "--slug", "nope"]) == 2
    assert fake_claude.calls == [] and capsys.readouterr().err.strip()


def test_init_model_is_passed(env, fake_claude, monkeypatch):
    env.configure(None)
    seen = []

    def invoke(prompt, *, mode, model, schema, cwd, read_files=()):
        seen.append((model, cwd))
        return Result(None, 0)

    monkeypatch.setattr(claude_mod, "invoke", invoke)
    cli.main(["page", "init", "--model", "sonnet"])
    assert [m for m, _ in seen] == ["sonnet"] and not str(seen[0][1]).startswith(str(env.state))


# ---- page baseline ------------------------------------------------------------

def test_baseline_requires_enabled_page(env, fake_claude, capsys):
    env.configure(None)
    assert cli.main(["page", "baseline"]) == 1
    assert "no page slug configured" in capsys.readouterr().err
    assert fake_claude.calls == [] and not (env.state / "page").exists()


def test_baseline_failure_exits_1(env, fake_claude, capsys):
    env.configure({"slug": SLUG})
    assert cli.main(["page", "baseline"]) == 1
    assert capsys.readouterr().err.strip()


def test_baseline_then_run_does_not_report_old_answers(env, fake_claude, capsys):
    env.configure({"slug": SLUG})
    ask(env)
    old = {"result": "ok", "entries": [{"path": "questions/alpha-s1-1", "updated_at": "x", "fields": {"answer": "old"}}]}
    fake_claude.queue(Result(old, 0))
    assert cli.main(["page", "baseline"]) == 0
    assert capsys.readouterr().out.strip() == "baseline: 1 entries marked as seen"
    assert not [e for e in events.read(env.state, "alpha")[0] if e["kind"] == "answer"]
    fake_claude.queue(Result(old, 0))
    assert cli.main(["run"]) == 0
    assert not [e for e in events.read(env.state, "alpha")[0] if e["kind"] == "answer"]


# ---- page update ----------------------------------------------------------------

INFO = Result({"result": "ok", "title": "Board <one> & two", "version": "v-1", "read": "owner"}, 0)
PUBLISHED = Result({"result": "ok", "version": "v-2"}, 0)
CHECKED = Result({"result": "ok", "has_db": True, "has_assets": True}, 0)
ROUND = (INFO, PUBLISHED, CHECKED)


def block(prompt):
    return json.loads(prompt.split("<<<DATEN\n")[1].split("\nDATEN>>>")[0])


def test_update_republishes_with_the_page_title_then_checks_it(env, fake_claude, capsys):
    env.template.write_text("<html><head><title>Software Factory</title></head>page</html>")
    env.configure({"slug": SLUG})
    fake_claude.queue(*ROUND)
    assert cli.main(["page", "update"]) == 0
    assert capsys.readouterr().out.strip() == f"page {SLUG}: republished from the template, version v-2"
    assert modes(fake_claude) == ["info", "update", "verify"]
    assert all(SLUG in c[1].split("<<<DATEN")[0] for c in fake_claude.calls)
    (staged,) = fake_claude.read_files[1]
    data = block(fake_claude.calls[1][1])
    assert data == {"file": staged, "base_version": "v-1", "title": "Board <one> & two", "read": "owner"}
    assert Path(staged).name == "index.html" and not staged.startswith(str(env.state))
    sent = fake_claude.contents[1][staged].decode()
    assert sent == "<html><head><title>Board &lt;one&gt; &amp; two</title></head>page</html>"
    assert not Path(staged).exists()
    calls = [json.loads(x) for x in (env.state / "page" / "calls.jsonl").read_text().splitlines()]
    assert [(c["mode"], c["ok"]) for c in calls] == [("update", True)]


def test_update_same_version_back_is_reported_as_unchanged(env, fake_claude, capsys):
    env.configure({"slug": SLUG})
    fake_claude.queue(INFO, Result({"result": "ok", "version": "v-1"}, 0), CHECKED)
    assert cli.main(["page", "update"]) == 0
    assert capsys.readouterr().out.strip() == f"page {SLUG}: already had this content, version v-1 kept"
    assert (env.state / "page" / "template.json").exists()


def test_update_same_template_twice_calls_claude_once(env, fake_claude, capsys):
    env.configure({"slug": SLUG})
    fake_claude.queue(*ROUND)
    assert cli.main(["page", "update"]) == 0
    capsys.readouterr()
    assert cli.main(["page", "update"]) == 0
    assert "already on template" in capsys.readouterr().out and modes(fake_claude) == ["info", "update", "verify"]


def test_update_after_template_change_or_with_force_publishes_again(env, fake_claude):
    env.configure({"slug": SLUG})
    fake_claude.queue(*ROUND * 3)
    assert cli.main(["page", "update"]) == 0
    env.template.write_text("<html>page 2</html>")
    assert cli.main(["page", "update"]) == 0
    assert cli.main(["page", "update", "--force"]) == 0
    assert modes(fake_claude) == ["info", "update", "verify"] * 3


def test_update_record_belongs_to_the_slug(env, fake_claude):
    env.configure({"slug": SLUG})
    fake_claude.queue(*ROUND * 2)
    assert cli.main(["page", "update"]) == 0
    assert cli.main(["page", "update", "--slug", NEW_SLUG]) == 0
    assert modes(fake_claude) == ["info", "update", "verify"] * 2
    assert NEW_SLUG in fake_claude.calls[3][1].split("<<<DATEN")[0]


@pytest.mark.parametrize("answers", [
    [Result(None, 0)],
    [Result({"result": "error", "title": "", "version": "", "read": "", "reason": "not found"}, 0)],
    [Result({"result": "ok", "title": "", "version": "v-1", "read": "owner"}, 0)],
    [Result({"result": "ok", "title": "T", "version": "", "read": "owner"}, 0)],
    [Result({"result": "ok", "title": "T", "version": "v-1", "read": "everyone"}, 0)],
    [INFO, Result(None, 0)],
    [INFO, Result({"result": "error", "version": "", "reason": "conflict"}, 0)],
    [INFO, Result({"result": "ok", "version": "v-2"}, 1)],
    [INFO, Result({"result": "ok", "version": ""}, 0)],
    [INFO, PUBLISHED, Result({"result": "ok", "has_db": False, "has_assets": True}, 0)],
])
def test_update_failure_is_stderr_exit_1_and_not_recorded(env, fake_claude, capsys, answers):
    env.configure({"slug": SLUG})
    fake_claude.queue(*answers)
    assert cli.main(["page", "update"]) == 1
    cap = capsys.readouterr()
    assert cap.out == "" and "page update failed" in cap.err
    assert not (env.state / "page" / "template.json").exists()
    assert len(fake_claude.calls) == len(answers)


def test_update_without_slug_or_with_bad_slug_makes_no_call(env, fake_claude, capsys):
    env.configure(None)
    assert cli.main(["page", "update"]) == 1
    assert cli.main(["page", "update", "--slug", "nope"]) == 2
    assert fake_claude.calls == [] and "--slug" in capsys.readouterr().err


def test_update_without_template_fails_cleanly(env, fake_claude, capsys, monkeypatch):
    env.configure({"slug": SLUG})
    monkeypatch.setattr("sf_status.page.TEMPLATE", env.template.parent / "missing.html")
    assert cli.main(["page", "update"]) == 1
    assert "template" in capsys.readouterr().err and fake_claude.calls == []


def test_with_title_replaces_only_the_first_title():
    from sf_status.page import with_title
    assert with_title("<TITLE>a</TITLE><svg><title>b</title></svg>", "X") == "<title>X</title><svg><title>b</title></svg>"
    assert with_title("<html>no title</html>", "X") == "<html>no title</html>"
