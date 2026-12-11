import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "skills" / "security-check" / "findings.py"


def run(tmp_path, *args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), args[0], "--dir", str(tmp_path / "security"), *args[1:]],
        capture_output=True, text=True, cwd=tmp_path,
    )


def add(tmp_path, fid, severity="medium", title="t", module="m", evidence="e"):
    return run(tmp_path, "add", "--id", fid, "--module", module, "--severity", severity,
               "--title", title, "--evidence", evidence)


def store(tmp_path):
    return tmp_path / "security" / "findings.jsonl"


def test_add_and_summary_without_evidence(tmp_path):
    assert add(tmp_path, "F1", title="Open redirect", evidence="SECRET-PAYLOAD").returncode == 0
    r = run(tmp_path, "summary")
    assert r.returncode == 0
    assert "Open redirect" in r.stdout
    assert "SECRET-PAYLOAD" not in r.stdout
    assert "| ID | Module | Severity | Title | Status | Note |" in r.stdout


def test_title_sanitized(tmp_path):
    add(tmp_path, "F1", title="a|b\nc")
    r = run(tmp_path, "summary")
    rows = [l for l in r.stdout.splitlines() if l.startswith("| F1")]
    assert len(rows) == 1
    assert "a\\|b c" in rows[0]


def test_note_sanitized(tmp_path):
    add(tmp_path, "F1")
    run(tmp_path, "set", "--id", "F1", "--status", "fixed", "--note", "x|y\nz")
    rows = [l for l in run(tmp_path, "summary").stdout.splitlines() if l.startswith("| F1")]
    assert len(rows) == 1 and "x\\|y z" in rows[0]


def test_duplicate_id_refused(tmp_path):
    add(tmp_path, "F1")
    before = store(tmp_path).read_bytes()
    assert add(tmp_path, "F1").returncode == 1
    assert store(tmp_path).read_bytes() == before


def test_unknown_severity_refused(tmp_path):
    add(tmp_path, "F1")
    before = store(tmp_path).read_bytes()
    assert add(tmp_path, "F2", severity="urgent").returncode == 1
    assert store(tmp_path).read_bytes() == before


def test_invalid_status_and_until_refused(tmp_path):
    add(tmp_path, "F1")
    before = store(tmp_path).read_bytes()
    assert run(tmp_path, "set", "--id", "F1", "--status", "weird").returncode == 1
    r = run(tmp_path, "set", "--id", "F1", "--status", "deferred", "--note", "n",
            "--until", "tomorrow", "--decided-by", "p")
    assert r.returncode == 1
    assert store(tmp_path).read_bytes() == before


def test_set_unknown_id(tmp_path):
    assert run(tmp_path, "set", "--id", "NOPE", "--status", "fixed").returncode == 1


def test_broken_line_reports_line_number(tmp_path):
    add(tmp_path, "F1")
    p = store(tmp_path)
    p.write_text(p.read_text() + "not json\n")
    before = p.read_bytes()
    for cmd in (["summary"], ["add", "--id", "F2", "--module", "m", "--severity", "low",
                              "--title", "t", "--evidence", "e"]):
        r = run(tmp_path, *cmd)
        assert r.returncode == 1
        assert "findings.jsonl:2" in r.stderr
    assert p.read_bytes() == before


def test_broken_store_unknown_severity_and_duplicate(tmp_path):
    p = store(tmp_path)
    p.parent.mkdir()
    good = {"id": "F1", "module": "m", "severity": "low", "title": "t", "evidence": "",
            "status": "open"}
    p.write_text(json.dumps(good) + "\n" + json.dumps({**good, "id": "F2", "severity": "bad"}) + "\n")
    r = run(tmp_path, "summary")
    assert r.returncode == 1 and "findings.jsonl:2" in r.stderr
    p.write_text(json.dumps(good) + "\n" + json.dumps(good) + "\n")
    r = run(tmp_path, "summary")
    assert r.returncode == 1 and "findings.jsonl:2" in r.stderr


def test_empty_file_is_empty_store(tmp_path):
    store(tmp_path).parent.mkdir()
    store(tmp_path).write_text("")
    r = run(tmp_path, "summary")
    assert r.returncode == 0
    assert len([l for l in r.stdout.splitlines() if l.startswith("| ") and "---" not in l]) == 1


def test_missing_file_is_empty(tmp_path):
    r = run(tmp_path, "summary")
    assert r.returncode == 0
    assert len([l for l in r.stdout.splitlines() if l.startswith("| ") and "---" not in l]) == 1


def test_defer_high_needs_decider(tmp_path):
    add(tmp_path, "F1", severity="high")
    before = store(tmp_path).read_bytes()
    r = run(tmp_path, "set", "--id", "F1", "--status", "deferred", "--note", "n", "--until", "2027-01-31")
    assert r.returncode == 1
    assert store(tmp_path).read_bytes() == before
    r = run(tmp_path, "set", "--id", "F1", "--status", "deferred", "--note", "n",
            "--until", "2027-01-31", "--decided-by", "person-a")
    assert r.returncode == 0
    assert "deferred" in run(tmp_path, "summary").stdout


def test_compare_first_run(tmp_path):
    add(tmp_path, "F1", severity="medium")
    run(tmp_path, "run-save", "--version", "0.1.0")
    r = run(tmp_path, "compare", "--version", "0.1.0")
    assert r.returncode == 0
    assert "no previous run" in r.stdout
    assert "1 new" in r.stdout and "F1" in r.stdout


def test_compare_first_run_blocks_on_high(tmp_path):
    add(tmp_path, "F1", severity="critical")
    run(tmp_path, "run-save", "--version", "0.1.0")
    assert run(tmp_path, "compare", "--version", "0.1.0").returncode == 3
    assert run(tmp_path, "compare", "--version", "0.1.0", "--exceptions", "F1").returncode == 0


def test_compare_missing_run_file(tmp_path):
    r = run(tmp_path, "compare", "--version", "9.9.9")
    assert r.returncode == 1 and "9.9.9" in r.stderr


def test_compare_new_gone_and_block(tmp_path):
    add(tmp_path, "F1", severity="low")
    run(tmp_path, "run-save", "--version", "0.1.0")
    run(tmp_path, "set", "--id", "F1", "--status", "fixed")
    add(tmp_path, "F2", severity="high")
    run(tmp_path, "run-save", "--version", "0.2.0")
    r = run(tmp_path, "compare", "--version", "0.2.0")
    assert r.returncode == 3
    first = r.stdout.splitlines()[0]
    assert first == "security: 1 new, 1 gone, 1 open (high)"
    assert "F2" in r.stdout.splitlines()[1]
    assert run(tmp_path, "compare", "--version", "0.2.0", "--exceptions", "F2").returncode == 0


def test_run_save_sets_first_and_last_run(tmp_path):
    add(tmp_path, "F1")
    run(tmp_path, "run-save", "--version", "0.1.0")
    add(tmp_path, "F2")
    run(tmp_path, "run-save", "--version", "0.2.0")
    rows = [json.loads(l) for l in store(tmp_path).read_text().splitlines()]
    assert (rows[0]["first_run"], rows[0]["last_run"]) == ("0.1.0", "0.2.0")
    assert (rows[1]["first_run"], rows[1]["last_run"]) == ("0.2.0", "0.2.0")
    saved = json.loads((tmp_path / "security" / "runs" / "0.2.0.json").read_text())
    assert {"id", "severity", "status"} <= set(saved["findings"][0])


def test_version_order(tmp_path):
    for v, fid in (("0.9.0", "A"), ("0.10.0", "B"), ("0.11.0", "C")):
        add(tmp_path, fid, severity="low")
        run(tmp_path, "run-save", "--version", v)
    r = run(tmp_path, "compare", "--version", "0.11.0")
    # previous is 0.10.0 (A, B open) -> only C is new, nothing gone
    assert r.stdout.splitlines()[0] == "security: 1 new, 0 gone, 3 open (low)"


def test_suffix_version_sorts_after_numbers(tmp_path):
    add(tmp_path, "A", severity="low")
    run(tmp_path, "run-save", "--version", "0.2.0")
    add(tmp_path, "B", severity="low")
    run(tmp_path, "run-save", "--version", "0.2.0-test.1")
    r = run(tmp_path, "compare", "--version", "0.2.0-test.1")
    assert "no previous run" not in r.stdout


def test_bad_version_refused(tmp_path):
    assert run(tmp_path, "run-save", "--version", "../x").returncode == 1


def test_unicode_line_separators_roundtrip(tmp_path):
    title = "a b c\u0085d"
    assert add(tmp_path, "F1", title=title, evidence="x y\u0085z").returncode == 0
    r = run(tmp_path, "summary")
    assert r.returncode == 0
    rows = [l for l in r.stdout.splitlines() if l.startswith("| F1")]
    assert len(rows) == 1 and "a b c d" in rows[0]
    assert add(tmp_path, "F2").returncode == 0
    assert run(tmp_path, "set", "--id", "F1", "--status", "fixed", "--note", "n m").returncode == 0
    assert run(tmp_path, "run-save", "--version", "0.1.0").returncode == 0


def test_still_open_high_blocks_every_version(tmp_path):
    add(tmp_path, "F1", severity="high")
    run(tmp_path, "run-save", "--version", "0.2.0-test.1")
    assert run(tmp_path, "compare", "--version", "0.2.0-test.1").returncode == 3
    run(tmp_path, "run-save", "--version", "0.2.0-test.2")
    r = run(tmp_path, "compare", "--version", "0.2.0-test.2")
    assert r.returncode == 3
    assert r.stdout.splitlines()[0].startswith("security: 0 new, 0 gone, 1 open (high)")
    assert run(tmp_path, "compare", "--version", "0.2.0-test.2", "--exceptions", "F1").returncode == 0


def test_deferred_high_does_not_block(tmp_path):
    add(tmp_path, "F1", severity="high")
    run(tmp_path, "set", "--id", "F1", "--status", "deferred", "--note", "n",
        "--until", "2027-01-31", "--decided-by", "owner")
    run(tmp_path, "run-save", "--version", "0.1.0")
    assert run(tmp_path, "compare", "--version", "0.1.0").returncode == 0


def test_deep_run_is_not_previous_of_next_release(tmp_path):
    add(tmp_path, "A", severity="low")
    run(tmp_path, "run-save", "--version", "0.2.0")
    run(tmp_path, "set", "--id", "A", "--status", "fixed")
    run(tmp_path, "run-save", "--version", "0.2.0-deep.20261211")
    add(tmp_path, "B", severity="low")
    run(tmp_path, "run-save", "--version", "0.2.1")
    r = run(tmp_path, "compare", "--version", "0.2.1")
    # previous is the release 0.2.0 (A open), not the deep run
    assert r.stdout.splitlines()[0] == "security: 1 new, 1 gone, 1 open (low)"


def test_cell_escapes_backslash_before_pipe(tmp_path):
    add(tmp_path, "F1", title="a\\|b")
    row = [l for l in run(tmp_path, "summary").stdout.splitlines() if l.startswith("| F1")][0]
    assert "a\\\\\\|b" in row
