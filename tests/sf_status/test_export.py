import json
import re

import pytest

from sf_status import brake, cli, effects, events, export, projects, strand_files as sfl
from sf_status.config import ServerConfig


@pytest.fixture
def proj(tmp_path):
    return projects.Project(name="proj-a", title="Proj A", folder=str(tmp_path / "proj-a"))


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    monkeypatch.setattr(effects, "tmux_sessions", lambda: [])
    monkeypatch.setattr(effects, "read_meminfo", lambda host=None: None)


def _three(state):
    events.append(state, "proj-a", {"kind": "report", "strand": "x", "state": "running", "text": "one"})
    events.append(state, "proj-a", {"kind": "question", "strand": "x", "id": "x-1", "question": "q?",
                                    "background": "b", "recommendation": "r"})
    events.append(state, "proj-a", {"kind": "notice", "strand": "x", "level": "info", "title": "t", "text": "n"})


def test_export_all_kinds_from_offset(state, cfg, proj):
    _three(state)
    f = state / "events" / "proj-a.jsonl"
    first_end = f.read_bytes().index(b"\n") + 1
    out = export.build(cfg, proj, first_end)
    assert [e["kind"] for e in out["events"]] == ["question", "notice"]
    assert out["offset"] == f.stat().st_size and out["reset"] is False
    assert out["project"] == "proj-a"
    assert [e["kind"] for e in export.build(cfg, proj, 0)["events"]] == ["report", "question", "notice"]


def test_export_partial_last_line_waits(state, cfg, proj):
    _three(state)
    f = state / "events" / "proj-a.jsonl"
    size = f.stat().st_size
    with open(f, "ab") as fh:
        fh.write(b'{"kind": "report", "strand"')
    out = export.build(cfg, proj, 0)
    assert len(out["events"]) == 3 and out["offset"] == size


def test_export_offset_beyond_file_resets(state, cfg, proj):
    _three(state)
    size = (state / "events" / "proj-a.jsonl").stat().st_size
    out = export.build(cfg, proj, size + 100)
    assert out["reset"] is True and len(out["events"]) == 3 and out["offset"] == size


def test_export_no_event_file(state, cfg, proj):
    out = export.build(cfg, proj, 0)
    assert out["events"] == [] and out["offset"] == 0 and out["reset"] is False


def test_export_reports_full_text(state, cfg, proj):
    d = state / "reports" / "proj-a"
    d.mkdir(parents=True)
    (d / "x.md").write_text("DONE first\nsecond line\nuber\n", encoding="utf-8")
    (d / "bad name.md").write_text("ignored\n")
    out = export.build(cfg, proj, 0)
    assert out["reports"] == {"x": "DONE first\nsecond line\nuber\n"}


def test_export_report_over_64kib_cut_with_marker_line(state, cfg, proj):
    d = state / "reports" / "proj-a"
    d.mkdir(parents=True)
    body = "FIRST LINE\n" + "".join(f"line {i:06d} " + "x" * 50 + "\n" for i in range(3000))
    assert len(body.encode()) > export.REPORT_MAX
    (d / "x.md").write_text(body, encoding="utf-8")
    text = export.build(cfg, proj, 0)["reports"]["x"]
    assert len(text.encode("utf-8")) <= export.REPORT_MAX
    lines = text.split("\n")
    assert lines[0] == "FIRST LINE" and lines[-1] == "[truncated by export]"
    assert all(ln.startswith("line ") and ln.endswith("x" * 50) for ln in lines[1:-1])  # cut at a line border


def test_export_report_first_line_kept_when_huge(state, cfg, proj):
    d = state / "reports" / "proj-a"
    d.mkdir(parents=True)
    (d / "x.md").write_text("A" * 100000 + "\nrest\n", encoding="utf-8")
    text = export.build(cfg, proj, 0)["reports"]["x"]
    assert len(text.encode()) <= export.REPORT_MAX
    assert text.startswith("A" * 1000) and text.endswith("\n[truncated by export]")


def test_export_has_version_and_remote_now(state, cfg, proj):
    out = export.build(cfg, proj, 0)
    assert isinstance(out["version"], str) and out["version"]
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", out["now"])
    assert export.VERSION == out["version"]


def test_export_now_uses_effects_clock(state, cfg, proj, monkeypatch):
    from datetime import datetime, timezone
    monkeypatch.setattr(effects, "now", lambda: datetime(2030, 1, 2, 3, 4, 5, tzinfo=timezone.utc))
    assert export.build(cfg, proj, 0)["now"] == "2030-01-02T03:04:05Z"


def test_export_signals_no_raw_text(state, cfg, proj, tmp_path, monkeypatch):
    events.append(state, "proj-a", {"kind": "start", "strand": "x", "topic": "t", "text": "go"})
    sessions = [("proj-a-x", str(tmp_path / "proj-a")), ("proj-a-supervisor", str(tmp_path / "proj-a")),
                ("other", "/home/user/other")]
    monkeypatch.setattr(effects, "tmux_sessions", lambda: sessions)
    monkeypatch.setattr(effects, "capture_pane", lambda s: "SECRET PANE TEXT")
    monkeypatch.setattr(effects, "child_process_names", lambda s: ["node", "git"])
    monkeypatch.setattr(effects, "last_transcript_message", lambda s: "2026-01-02T03:04:05Z")
    for i in range(2):
        sfl.update(state, "proj-a", "x", {"hook_event_name": "SubagentStart", "agent_id": f"h{i}"}, effects.now())
    out = export.build(cfg, proj, 0)
    assert out["sessions"] == [{"name": n, "path": p} for n, p in sessions]
    from sf_status import stall
    assert out["signals"] == {"proj-a-x": {"pane_hash": stall.pane_hash("SECRET PANE TEXT"),
                                           "last_message": "2026-01-02T03:04:05Z",
                                           "children": ["node", "git"], "helpers": 2}}
    assert "SECRET" not in json.dumps(out)


def test_export_signals_follow_clone_path_of_main_server(state, cfg, tmp_path, monkeypatch):
    # registered with the real folder; worktrees named after the clone path the main server knows (a symlink)
    real = projects.Project(name="proj-a", title="Proj A", folder=str(tmp_path / "real-folder"))
    events.append(state, "proj-a", {"kind": "start", "strand": "x", "topic": "t", "text": "go"})
    monkeypatch.setattr(effects, "tmux_sessions", lambda: [("proj-a-x", str(tmp_path / "proj-a-x"))])
    monkeypatch.setattr(effects, "capture_pane", lambda s: "pane")
    monkeypatch.setattr(effects, "child_process_names", lambda s: [])
    monkeypatch.setattr(effects, "last_transcript_message", lambda s: None)
    assert export.build(cfg, real, 0)["signals"] == {}
    from sf_status import stall
    got = export.build(cfg, real, 0, clone=tmp_path / "proj-a")["signals"]
    assert got == {"proj-a-x": {"pane_hash": stall.pane_hash("pane"), "last_message": None, "children": [],
                                "helpers": None}}


def test_export_cli_passes_clone(state, cfg, proj, monkeypatch, capsys):
    seen = {}
    monkeypatch.setattr(cli, "_config", lambda: cfg)
    monkeypatch.setattr(cli, "_project", lambda name, state_dir: proj)
    monkeypatch.setattr(export, "build", lambda c, p, since, clone=None: seen.update(clone=clone) or {})
    assert cli.main(["export", "--project", "proj-a", "--clone", "/home/user/proj-a"]) == 0
    assert str(seen["clone"]) == "/home/user/proj-a"
    assert cli.main(["export", "--project", "proj-a"]) == 0
    assert seen["clone"] is None


def test_export_signals_source_failures_fill_none(state, cfg, proj, tmp_path, monkeypatch):
    events.append(state, "proj-a", {"kind": "start", "strand": "x", "topic": "t", "text": "go"})
    monkeypatch.setattr(effects, "tmux_sessions", lambda: [("proj-a-x", str(tmp_path / "proj-a"))])
    monkeypatch.setattr(effects, "capture_pane", lambda s: None)
    monkeypatch.setattr(effects, "child_process_names", lambda s: [])
    monkeypatch.setattr(effects, "last_transcript_message", lambda s: None)
    assert export.build(cfg, proj, 0)["signals"] == {"proj-a-x": {"pane_hash": None, "last_message": None,
                                                                  "children": [], "helpers": None}}


def test_export_survives_machine_failure(state, cfg, proj, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("detail")
    monkeypatch.setattr(export.machines, "local", boom)
    out = export.build(cfg, proj, 0)
    assert "machine" not in out and out["version"]


def test_export_mem_none_when_unreadable(state, cfg, proj, monkeypatch):
    assert export.build(cfg, proj, 0)["mem"] is None
    monkeypatch.setattr(effects, "read_meminfo", lambda host=None: "MemTotal: 16777216 kB\nMemAvailable: 8388608 kB\n")
    assert export.build(cfg, proj, 0)["mem"] == {"total_kb": 16777216, "available_kb": 8388608}
    monkeypatch.setattr(effects, "read_meminfo", lambda host=None: "garbage")
    assert export.build(cfg, proj, 0)["mem"] is None


def test_cli_export_prints_one_json_object(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    sdir = tmp_path / ".claude" / "software-factory" / "server"
    repo = tmp_path / "proj-a"
    (repo / ".git" / "hooks").mkdir(parents=True)
    hook = repo / ".git" / "hooks" / "pre-push"
    hook.write_text("gitleaks\n")
    hook.chmod(0o755)
    projects.add(sdir, projects.Project(name="proj-a", title="P", folder=str(repo)))
    _three(sdir)
    assert cli.main(["export", "--project", "proj-a", "--since", "0"]) == 0
    out = capsys.readouterr().out
    assert out.count("\n") == 1
    data = json.loads(out)
    assert data["project"] == "proj-a" and len(data["events"]) == 4


def test_cli_export_unknown_project_exit_1(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert cli.main(["export", "--project", "nope", "--since", "0"]) == 1
    assert capsys.readouterr().out == ""


def test_export_has_machine_and_file_helpers(state, cfg, proj, tmp_path, monkeypatch):
    events.append(state, "proj-a", {"kind": "start", "strand": "x", "topic": "t", "text": "go"})
    monkeypatch.setattr(effects, "tmux_sessions", lambda: [("proj-a-x", str(tmp_path / "proj-a"))])
    monkeypatch.setattr(effects, "capture_pane", lambda s: "p")
    monkeypatch.setattr(effects, "child_process_names", lambda s: [])
    monkeypatch.setattr(effects, "last_transcript_message", lambda s: None)
    monkeypatch.setattr(effects, "session_usage", lambda s: (1.25, 7.0))
    monkeypatch.setattr(effects, "read_meminfo", lambda host=None: "MemTotal: 16777216 kB\nMemAvailable: 8388608 kB\n")
    sfl.update(state, "proj-a", "x", {"hook_event_name": "SubagentStart", "agent_id": "h1", "agent_type": "Explore"},
               effects.now())
    out = export.build(cfg, proj, 0)
    assert out["signals"]["proj-a-x"]["helpers"] == 1
    m = out["machine"]
    assert m["mem_total_gb"] == 16.0 and m["mem_used_gb"] == 8.0
    assert [(r["strand"], r["rss_gb"], len(r["helpers"])) for r in m["strands"]] == [("x", 1.25, 1)]
    json.dumps(out)
