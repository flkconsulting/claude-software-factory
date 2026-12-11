import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "skills" / "security-check" / "target_check.py"


def run(tmp_path, profile_lines, target):
    profile = tmp_path / "profile.md"
    if profile_lines is not None:
        profile.write_text("# Profile\n\n## Targets\n" + "\n".join(profile_lines) + "\n\n## Other\n- x\n", encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(profile), target],
        capture_output=True, text=True, cwd=tmp_path,
    )


def test_listed_loopback_allowed(tmp_path):
    r = run(tmp_path, ["- 127.0.0.1:8443"], "http://127.0.0.1:8443/login")
    assert r.returncode == 0
    assert "allowed: 127.0.0.1" in r.stdout


def test_unlisted_refused(tmp_path):
    r = run(tmp_path, ["- 10.0.0.5"], "10.0.0.6")
    assert r.returncode == 1
    assert "refused" in r.stderr


def test_port_must_match(tmp_path):
    r = run(tmp_path, ["- localhost:8443"], "localhost:9000")
    assert r.returncode == 1
    assert run(tmp_path, ["- localhost:8443"], "localhost:8443").returncode == 0
    assert run(tmp_path, ["- localhost"], "localhost:9000").returncode == 0


def test_public_needs_approval(tmp_path):
    assert run(tmp_path, ["- example.test"], "https://example.test").returncode == 1
    r = run(tmp_path, ['- example.test | approved: "ok"'], "https://example.test")
    assert r.returncode == 0


def test_case_and_ipv6(tmp_path):
    assert run(tmp_path, ["- localhost"], "LOCALHOST:80").returncode == 0
    assert run(tmp_path, ["- ::1"], "[::1]:443").returncode == 0


def test_lookalike_hostname(tmp_path):
    r = run(tmp_path, ["- 127.0.0.1.example.test"], "127.0.0.1.example.test")
    assert r.returncode == 1


def test_numeric_forms_refused(tmp_path):
    for target in ("0x7f000001", "2130706433"):
        assert run(tmp_path, ["- 127.0.0.1"], target).returncode == 1


def test_missing_targets_section(tmp_path):
    p = tmp_path / "profile.md"
    p.write_text("# Profile\n\nnothing\n", encoding="utf-8")
    r = subprocess.run([sys.executable, str(SCRIPT), str(p), "localhost"], capture_output=True, text=True)
    assert r.returncode == 2
    p.write_text("# Profile\n\n## Targets\n\n## Other\n- x\n", encoding="utf-8")
    r = subprocess.run([sys.executable, str(SCRIPT), str(p), "localhost"], capture_output=True, text=True)
    assert r.returncode == 2
    r = subprocess.run([sys.executable, str(SCRIPT), str(tmp_path / "none.md"), "localhost"], capture_output=True, text=True)
    assert r.returncode == 2
