import json
import os
import shutil
import subprocess
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from sf_status import usage
from sf_status.projects import Project

FIX = Path(__file__).parent / "fixtures" / "transcripts"
DAY = date(2026, 11, 22)
SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "usage-report.py"
PRICES = {"as_of": "2026-11-22", "note": "t", "models": {
    "claude-opus-5-5": {"input": 4.0, "output": 20.0, "cache_read": 0.2},
    "claude-sonnet-5-5": {"input": 2.0, "output": 10.0, "cache_read": 0.1},
    "claude-haiku-5-5": {"input": 0.1, "output": 0.5, "cache_read": 0.01}}}


@pytest.fixture
def root(tmp_path):
    dst = tmp_path / "projects"
    shutil.copytree(FIX, dst)
    ts = datetime(2026, 11, 22, 13, tzinfo=timezone.utc).timestamp()
    for f in dst.rglob("*.jsonl"):
        os.utime(f, (ts, ts))
    return dst


@pytest.fixture
def projects():
    return [Project(name="alpha", title="Alpha", folder="/work/alpha")]


def test_dedupe_by_message_id(root, projects):
    r = usage.summarize(root, DAY, PRICES, projects)
    assert r["day"] == "2026-11-22"
    opus = r["by_model"]["claude-opus-5-5"]
    assert opus["responses"] == 1 and opus["input"] == 100 and opus["cache_read"] == 1000
    assert opus["usd"] == pytest.approx((100 * 4 + 50 * 20 + 1000 * 0.2 + 200 * 4 * 1.25) / 1e6)
    assert "<synthetic>" not in r["by_model"]


def test_helper_agents_counted_separately(root, projects):
    r = usage.summarize(root, DAY, PRICES, projects)
    assert r["by_model"]["claude-sonnet-5-5"]["responses"] == 2
    assert r["helper_share"]["claude-haiku-5-5"] == 1.0
    assert r["helper_share"]["claude-sonnet-5-5"] == 0.5
    assert r["helper_share"]["claude-opus-5-5"] == 0.0
    assert [t["session"] for t in r["top_context"]] == ["s1"]
    assert r["top_context"][0]["cache_read"] == 4000


def test_unknown_model_usd_none(root, projects):
    r = usage.summarize(root, DAY, PRICES, projects)
    assert r["by_model"]["claude-future-9"]["usd"] is None
    assert r["by_model"]["claude-future-9"]["responses"] == 1


def test_corrupt_lines_counted_not_raised(root, projects):
    assert usage.summarize(root, DAY, PRICES, projects)["unknown_lines"] == 1


def test_missing_dir_returns_empty(tmp_path, projects):
    r = usage.summarize(tmp_path / "nope", DAY, PRICES, projects)
    assert r["by_model"] == {} and r["by_project"] == {} and r["unknown_lines"] == 0
    assert r["top_context"] == []


def test_by_project_uses_project_for_path(root, projects):
    r = usage.summarize(root, DAY, PRICES, projects)
    assert r["by_project"]["alpha"]["responses"] == 4
    assert r["by_project"]["other"]["responses"] == 1


def test_load_prices_missing_is_empty(tmp_path):
    assert usage.load_prices(tmp_path / "x.json")["models"] == {}
    real = usage.load_prices(Path(usage.__file__).parent / "prices.json")
    assert real["as_of"] and "claude-opus-5-5" in real["models"]


def test_report_cli_json(root, tmp_path):
    out = subprocess.run([sys.executable, str(SCRIPT), "--day", "2026-11-22", "--json", "--root", str(root),
                          "--state-dir", str(tmp_path)], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    data = json.loads(out.stdout)
    assert data["day"] == "2026-11-22" and "by_model" in data
    text = subprocess.run([sys.executable, str(SCRIPT), "--day", "2026-11-22", "--root", str(root),
                           "--state-dir", str(tmp_path)], capture_output=True, text=True, timeout=30)
    assert "list-price equivalent, not an invoice" in text.stdout


def test_collect_fills_usage(cfg, state, root, projects, monkeypatch):
    from sf_status import collect, effects
    monkeypatch.setattr(effects, "tmux_sessions", lambda: [])
    now = datetime(2026, 11, 22, 14, tzinfo=timezone.utc).timestamp()
    from dataclasses import replace
    cfg = replace(cfg, usage_report=True)
    s = collect.collect(cfg, projects, now, transcripts_root=root)
    assert s.usage and s.usage["day"] == "2026-11-22"
    s = collect.collect(cfg, projects, now, transcripts_root=root / "missing")
    assert s.usage is not None and s.usage["by_model"] == {}
    s = collect.collect(replace(cfg, usage_report=False), projects, now, transcripts_root=root)
    assert s.usage is None


def test_responses_without_id_are_all_counted(tmp_path, projects):
    root = tmp_path / "projects" / "-work-alpha"
    root.mkdir(parents=True)
    line = {"cwd": "/work/alpha", "message": {"model": "claude-sonnet-5-5", "usage": {"input_tokens": 10, "output_tokens": 1}},
            "timestamp": "2026-11-22T10:00:00Z"}
    (root / "s9.jsonl").write_text("\n".join(json.dumps(line) for _ in range(2)) + "\n", encoding="utf-8")
    ts = datetime(2026, 11, 22, 13, tzinfo=timezone.utc).timestamp()
    os.utime(root / "s9.jsonl", (ts, ts))
    r = usage.summarize(tmp_path / "projects", DAY, PRICES, projects)
    assert r["by_model"]["claude-sonnet-5-5"]["responses"] == 2


def test_cache_write_from_sub_dict(tmp_path, projects):
    d = tmp_path / "projects" / "-work-alpha"
    d.mkdir(parents=True)
    line = {"cwd": "/work/alpha", "timestamp": "2026-11-22T10:00:00Z", "requestId": "r1",
            "message": {"id": "m1", "model": "claude-opus-5-5", "usage": {
                "input_tokens": 1, "output_tokens": 1,
                "cache_creation": {"ephemeral_5m_input_tokens": 10, "ephemeral_1h_input_tokens": 5}}}}
    f = d / "s.jsonl"
    f.write_text(json.dumps(line) + "\n")
    ts = datetime(2026, 11, 22, 13, tzinfo=timezone.utc).timestamp()
    os.utime(f, (ts, ts))
    r = usage.summarize(tmp_path / "projects", DAY, PRICES, projects)
    assert r["by_model"]["claude-opus-5-5"]["cache_write"] == 15


def _line(mid, model, cwd, out=100):
    return json.dumps({"cwd": cwd, "message": {"id": mid, "model": model, "usage": {
        "input_tokens": 1000, "output_tokens": out}}, "timestamp": "2026-11-22T10:00:00Z"}) + "\n"


def test_usage_by_strand(tmp_path):
    folder = tmp_path / "t" / "-w"
    (folder / "x1" / "subagents").mkdir(parents=True)
    main = folder / "x1.jsonl"
    main.write_text(_line("a", "claude-sonnet-5-5", "/work/alpha-s1") + _line("b", "claude-sonnet-5-5", "/work/alpha-s1/sub")
                    + _line("c", "claude-opus-5-5", "/work/alpha-s1"), encoding="utf-8")
    (folder / "x1" / "subagents" / "agent-1.jsonl").write_text(_line("h", "claude-haiku-5-5", "/work/alpha-s1"), encoding="utf-8")
    (folder / "x1" / "subagents" / "agent-2.jsonl").write_text("", encoding="utf-8")
    other = folder / "x2.jsonl"
    other.write_text(_line("d", "claude-sonnet-5-5", "/work/alpha"), encoding="utf-8")
    ts = datetime(2026, 11, 22, 13, tzinfo=timezone.utc).timestamp()
    for f in (main, other):
        os.utime(f, (ts, ts))
    r = usage.summarize(tmp_path / "t", DAY, PRICES, [Project(name="alpha", title="A", folder="/work/alpha")])
    assert list(r["by_strand"]) == ["alpha/s1"]
    got = r["by_strand"]["alpha/s1"]
    assert got["model"] == "claude-sonnet-5-5" and got["helpers"] == 2
    expect = (2 * (1000 * 2 + 100 * 10) + (1000 * 4 + 100 * 20)) / 1e6
    assert got["usd"] == pytest.approx(expect)
