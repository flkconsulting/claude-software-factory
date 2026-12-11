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
    r = run(tmp_path, ["- 192.0.2.5"], "192.0.2.6")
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


def test_ambiguous_targets_refused(tmp_path):
    prof = ["- 127.0.0.1:8443", "- localhost"]
    for t in ("http://evil.test\\@127.0.0.1:8443/", "http://user@localhost",
              "local\nhost", "local\thost", "localhost\r", "local host"):
        assert run(tmp_path, prof, t).returncode != 0, t
        assert run(tmp_path, prof, t).returncode in (1, 2), t


def test_bad_profile_entry_exit_2(tmp_path):
    for entry in ("- user@localhost", "- local\\host", "- local host"):
        assert run(tmp_path, [entry], "localhost").returncode == 2, entry


def test_approval_only_for_matching_entry(tmp_path):
    prof = ['- example.test:443 | approved: "x"', "- example.test:8080"]
    assert run(tmp_path, prof, "https://example.test").returncode == 0
    assert run(tmp_path, prof, "https://example.test:8080").returncode == 1


def test_no_scheme_no_port_refused_when_profile_has_port(tmp_path):
    # intended: port unknown, refuse
    assert run(tmp_path, ["- localhost:8443"], "localhost").returncode == 1


def test_comment_line_does_not_end_section(tmp_path):
    prof = ["#comment", "- localhost"]
    assert run(tmp_path, prof, "localhost").returncode == 2


def run_text(tmp_path, text, target):
    profile = tmp_path / "profile.md"
    profile.write_text(text, encoding="utf-8")
    return subprocess.run([sys.executable, str(SCRIPT), str(profile), target],
                          capture_output=True, text=True, cwd=tmp_path)


def test_forbidden_section_refuses_even_if_listed(tmp_path):
    text = "## Targets\n- 192.0.2.9\n- 192.0.2.5\n\n## Forbidden targets\n- 192.0.2.9\n"
    r = run_text(tmp_path, text, "192.0.2.9")
    assert r.returncode == 1 and "forbidden" in r.stderr
    assert run_text(tmp_path, text, "192.0.2.5").returncode == 0


def test_forbidden_line_inside_targets_is_not_an_allowed_target(tmp_path):
    text = "## Targets\n- 127.0.0.1\n\nForbidden targets:\n- 192.0.2.9\n"
    r = run_text(tmp_path, text, "192.0.2.9")
    assert r.returncode == 2 and "Forbidden targets" in r.stderr


def test_bare_host_with_path_range_or_list_refused(tmp_path):
    for t in ("192.0.2.5/24", "192.0.2.5,192.0.2.6", "192.0.2.5-9", "192.0.2.5/"):
        r = run(tmp_path, ["- 192.0.2.5"], t)
        assert r.returncode in (1, 2), t
        assert r.returncode != 0, t
    assert run(tmp_path, ["- 192.0.2.5"], "http://192.0.2.5/login").returncode == 0


FORBID = "## Targets\n- 127.0.0.1\n- 192.0.2.9\n\n"


def test_forbidden_heading_case_variant_is_the_section(tmp_path):
    text = FORBID + "## Forbidden Targets\n- 192.0.2.9\n"
    r = run_text(tmp_path, text, "192.0.2.9")
    assert r.returncode == 1 and "forbidden" in r.stderr


def test_forbidden_heading_other_level_exit_2(tmp_path):
    for h in ("### Forbidden targets", "# Forbidden targets", "## Forbidden", "#### FORBIDDEN stuff"):
        r = run_text(tmp_path, FORBID + h + "\n- 192.0.2.9\n", "192.0.2.9")
        assert r.returncode == 2 and "## Forbidden targets" in r.stderr, h


def test_forbidden_bold_line_inside_targets_exit_2(tmp_path):
    for line in ("**Forbidden targets:**", "- Forbidden: x", "_forbidden_", "> forbidden", "Forbidden targets:"):
        text = "## Targets\n- 127.0.0.1\n" + line + "\n- 192.0.2.9\n"
        r = run_text(tmp_path, text, "192.0.2.9")
        assert r.returncode == 2, line


def test_lowercase_targets_heading_works(tmp_path):
    assert run_text(tmp_path, "## targets\n- localhost\n", "localhost").returncode == 0
    assert run_text(tmp_path, "## TARGETS\n- localhost\n", "localhost").returncode == 0


def test_template_text_is_not_rejected(tmp_path):
    tpl = (Path(__file__).resolve().parent.parent / "templates" / "security-profile.md").read_text(encoding="utf-8")
    tpl = tpl.replace("<host or host:port>", "192.0.2.9")
    r = run_text(tmp_path, tpl, "127.0.0.1:8443")
    assert r.returncode == 0, r.stderr


H = "## Targets\n- 192.0.2.1\n"


def _code(tmp_path, text, target="192.0.2.9"):
    return run_text(tmp_path, text, target).returncode


def test_c1_wrong_list_markers_in_forbidden_section(tmp_path):
    for m in ("* 192.0.2.9", "+ 192.0.2.9", "1. 192.0.2.9", "2) 192.0.2.9"):
        assert _code(tmp_path, H + "\n## Forbidden targets\n" + m + "\n") == 2, m


def test_c2_heading_without_space(tmp_path):
    for h in ("##Forbidden targets", "#Forbidden", "##Targets"):
        assert _code(tmp_path, H + "\n" + h + "\n- 192.0.2.9\n") == 2, h


def test_i1_prefixed_forbidden_lines(tmp_path):
    for line in ("+ Forbidden targets:", "1. **Forbidden targets:**", "`Forbidden targets:`",
                 "<b>Forbidden targets:</b>", "| Forbidden | 192.0.2.9 |"):
        assert _code(tmp_path, H + line + "\n- 192.0.2.9\n") == 2, line


def test_i2_other_wording_and_structures(tmp_path):
    for line in ("**Verboten:**", "Excluded hosts", "Blocked: see below", "Ausgeschlossene Ziele", "Deny list"):
        assert _code(tmp_path, H + line + "\n- 192.0.2.9\n") == 2, line
    assert _code(tmp_path, H + "\nExcluded hosts\n---\n- 192.0.2.9\n") == 2
    assert _code(tmp_path, "## Targets\n- 192.0.2.9 | forbidden\n") == 2
    assert _code(tmp_path, H + "\n## Forbidden targets\n- 192.0.2.9 | note\n") == 2
    assert _code(tmp_path, H + "- 192.0.2.2\nsome prose\n") == 2


def test_i3_homoglyph_comment_fence_blockquote(tmp_path):
    assert _code(tmp_path, H + "\n## Forb\u0456dden targets\n- 192.0.2.9\n") == 2
    assert _code(tmp_path, H + "\n## For\u200bbidden targets\n- 192.0.2.9\n") == 2
    assert _code(tmp_path, H + "<!--\n- 192.0.2.9\n-->\n") == 2
    assert _code(tmp_path, H + "```\n- 192.0.2.9\n```\n") == 2
    assert _code(tmp_path, H + "~~~\n- 192.0.2.9\n") == 2
    assert _code(tmp_path, H + "> ## Forbidden targets\n- 192.0.2.9\n") == 2
    assert _code(tmp_path, "## Targets\n- 192.0.2.\u0455\n") == 2


def test_valid_structure_still_works(tmp_path):
    text = "## Targets\nProse is fine before entries.\n\n- 192.0.2.1\n- 192.0.2.9\n\n## Forbidden targets\nProse.\n- 192.0.2.9\n"
    assert _code(tmp_path, text) == 1
    assert _code(tmp_path, text, "192.0.2.1") == 0


def test_r2_malformed_markers_in_forbidden_section(tmp_path):
    base = "## Targets\n- 192.0.2.9\n## Forbidden targets\n"
    for x in ("-192.0.2.9", "-\t192.0.2.9", "-localhost", "– 192.0.2.9", "－ 192.0.2.9",
              "• 192.0.2.9", "localhost", "192.0.2.9", "example.test:8443", "192.0.2.9 is bad", "= 192.0.2.9"):
        assert _code(tmp_path, base + x + "\n") == 2, x
    assert _code(tmp_path, base + "-192.0.2.9\n- 192.0.2.5\n") == 2
    assert _code(tmp_path, "## Targets\n-192.0.2.9\n") == 2
    assert _code(tmp_path, "## Targets\nlocalhost\n- 192.0.2.9\n") == 2
    ok = base + 'Hosts that must never be scanned (production).\n"Quoted" prose too.\n- 192.0.2.9\n'
    assert _code(tmp_path, ok) == 1


def test_r3_host_like_tokens_in_forbidden_prose(tmp_path):
    base = "## Targets\n- 192.0.2.9\n- localhost\n## Forbidden targets\n"
    for x in ('"192.0.2.9"', "'localhost'", "(192.0.2.9)", "http://192.0.2.9", "localhost, 192.0.2.9",
              "localhost:", "Host: 192.0.2.9", "See https://example.test/path now", "Do not scan [::1]"):
        assert run_text(tmp_path, base + x + "\n", "192.0.2.9").returncode == 2, x
    ok = base + 'Hosts that must never be scanned (production).\n- 192.0.2.9\n'
    assert run_text(tmp_path, ok, "192.0.2.9").returncode == 1


def test_r4_keyword_prose_first_line_of_targets(tmp_path):
    for prose in ("Forbidden targets:", "Verbotene Ziele:", "Deny list:",
                  "Not allowed, excluded hosts below:", "Fоbidden:"):
        text = f"# Profile\n\n## Targets\n{prose}\n- 192.0.2.9\n"
        assert _code(tmp_path, text) == 2, prose
