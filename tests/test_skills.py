import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILLS = ["delegate-work", "ship-release", "workflow-retrospective", "pre-check", "error-index", "konzept", "humanize-de", "security-check", "devops-zerlegung"]
# Taken over unchanged from another plugin; keeps its own wording and licence file.
VENDORED = ["frontend-design"]
UMLAUTS = "\u00e4\u00f6\u00fc\u00c4\u00d6\u00dc\u00df"


def frontmatter(path):
    text = path.read_text(encoding="utf-8")
    m = re.match(r"---\n(.*?)\n---\n", text, re.S)
    assert m, f"no frontmatter in {path}"
    data = {}
    for line in m.group(1).splitlines():
        key, _, value = line.partition(":")
        data[key.strip()] = value.strip()
    return data


def test_skill_frontmatter():
    found = sorted(p.parent.name for p in (ROOT / "skills").glob("*/SKILL.md"))
    assert found == sorted(SKILLS + VENDORED)
    for name in SKILLS:
        data = frontmatter(ROOT / "skills" / name / "SKILL.md")
        assert data["name"] == name
        assert len(data["description"]) >= 80
        assert data["description"].startswith("Use when")


def test_vendored_skills_keep_their_licence():
    for name in VENDORED:
        folder = ROOT / "skills" / name
        data = frontmatter(folder / "SKILL.md")
        assert data["name"] == name
        assert data["license"] == "Complete terms in LICENSE.txt"
        assert "Apache License" in (folder / "LICENSE.txt").read_text(encoding="utf-8")


def test_skills_have_no_umlauts():
    for name in SKILLS:
        text = (ROOT / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
        assert not any(c in text for c in UMLAUTS)


def test_delegate_work_contract():
    text = (ROOT / "skills/delegate-work/SKILL.md").read_text(encoding="utf-8")
    assert "<TOPIC> DONE" in text and "<TOPIC> BLOCKED" in text
    assert "model" in text and "worktree" in text
    assert "<TOPIC> IN PROGRESS" in text and "follow-up <n>" in text
    assert "checkpoint" in text.lower()
    assert "waits for the user" in text


def test_pre_check_contract():
    text = (ROOT / "skills/pre-check/SKILL.md").read_text(encoding="utf-8")
    assert "open" in text
    for heading in [
        "Does it already exist",
        "Does it fit",
        "Official documentation",
        "Prior art",
        "Cause or requirement",
    ]:
        assert heading in text
    lowered = text.lower()
    for forbidden in ["%", "score", "confidence"]:
        assert forbidden not in lowered


def test_konzept_contract():
    text = (ROOT / "skills/konzept/SKILL.md").read_text(encoding="utf-8")
    for needle in ["$ARGUMENTS", "superpowers:brainstorming", "one at a time", "clickable", "fresh reviewer",
                   "model-choice", "approval", "frontend-design", "at least three",
                   "six questions", "must not make the variants alike"]:
        assert needle in text, needle


def test_humanize_de_contract():
    folder = ROOT / "skills" / "humanize-de"
    text = (folder / "SKILL.md").read_text(encoding="utf-8")
    for needle in ["0-2", "unchanged", "examples.md", "Output contract", "Untouchable", "Fundstellen"]:
        assert needle in text, needle
    for n in range(1, 13):
        assert f"| G{n} |" in text, f"G{n}"
    assert len(text.splitlines()) <= 150
    examples = (folder / "examples.md").read_text(encoding="utf-8")
    for n in range(1, 13):
        assert f"## G{n} " in examples, f"G{n}"


def test_error_index_contract():
    text = (ROOT / "skills/error-index/SKILL.md").read_text(encoding="utf-8")
    for needle in ["error_index.py", "search", "add", "${CLAUDE_SKILL_DIR}", "secrets"]:
        assert needle in text


def test_delegate_work_local_steps():
    text = (ROOT / "skills" / "delegate-work" / "SKILL.md").read_text(encoding="utf-8")
    for needle in ("local-watch.sh", "sf-status local pending", "sf-status local result",
                   "merge --ff-only", "local:", "the strand of the pending line", "unknown step", "one at a time", "never run",
                   "--state failed - <<'EOF'", "sf-status deliver --project <project> --strand <short> -", "Never put the text in double quotes",
                   "information only", "full path", "Keep the text short"):
        assert needle in text, needle


def test_ship_release_train_section():
    text = (ROOT / "skills" / "ship-release" / "SKILL.md").read_text(encoding="utf-8")
    assert "Release train" in text
    section = text.split("Release train", 1)[1]
    for needle in ("planning/RELEASES.md", "main checkout", "never only on `release/`",
                   "sf-status backport --project", "only if it prints nothing",
                   "the missing commits instead of the tag and push commands", "no tag", "-test.N"):
        assert needle in section, needle


def test_ship_release_uses_security_check():
    text = (ROOT / "skills" / "ship-release" / "SKILL.md").read_text(encoding="utf-8")
    section = text.split("## 1. Checklist", 1)[1].split("## 2.", 1)[0]
    for needle in ("security-check quick", "findings.py compare", "not checked:", "Known exceptions",
                   "no security profile", "RELEASE <version> BLOCKED"):
        assert needle in section, needle
    close = text.split("## 3. Close", 1)[1].split("## 4.", 1)[0]
    assert "`security:`" in close
    for needle in ("any open `critical` or `high`", "other than 0 or 3", "`Until`", "repo root"):
        assert needle in section, needle


def test_acceptance_against_approved_draft():
    konzept = (ROOT / "skills/konzept/SKILL.md").read_text(encoding="utf-8")
    assert "Approved draft:" in konzept
    delegate = (ROOT / "skills/delegate-work/SKILL.md").read_text(encoding="utf-8")
    assert "approved draft" in delegate and "draft | built" in delegate
    start = (ROOT / "templates/server/strand-start.md").read_text(encoding="utf-8")
    assert "approved draft" in start and "draft | built" in start and "deviation" in start
    method = (ROOT / "docs/03-working-method.md").read_text(encoding="utf-8")
    step = method.split("7. **Screenshot acceptance.**", 1)[1].split("\n8.", 1)[0]
    assert "approved draft" in step and "deviation" in step and "clickable" in step
    assert "only when no draft was picked" in step


def test_security_check_contract():
    base = ROOT / "skills/security-check"
    text = (base / "SKILL.md").read_text(encoding="utf-8")
    for needle in ("target_check.py", "findings.py", "${CLAUDE_SKILL_DIR}", "quick", "deep",
                   "not checked:", "SECURITY <date> DONE", "not an independent penetration test",
                   "markdown-pdf", "git-common-dir"):
        assert needle in text, needle
    modules = base / "modules"
    assert sorted(p.name for p in modules.iterdir()) == ["api.md", "base.md", "uploads.md", "web.md"]
    for p in modules.iterdir():
        body = p.read_text(encoding="utf-8")
        for heading in ("## Quick", "## Deep", "## Read-only review", "## Left to the external auditor"):
            assert heading in body, (p.name, heading)
    customer = (base / "templates/report-customer.md").read_text(encoding="utf-8")
    paragraphs = [b for b in customer.split("\n\n") if b.strip() and not b.lstrip().startswith("#")]
    assert paragraphs[0].strip() == "Eigene Pruefung des Herstellers; kein unabhaengiger Penetrationstest."
    for name in ("report-internal.md", "auditor-brief.md"):
        assert (base / "templates" / name).is_file()
    profile = (ROOT / "templates/security-profile.md").read_text(encoding="utf-8")
    assert "## Targets" in profile and "## Known exceptions" in profile
    assert "## Forbidden targets" in profile and 'approved: "' in profile
    for needle in ("check-ignore", "/security/", "stop and wait", "other than 0 or 3",
                   "public-safe", "<tool>-<rule>", "-deep.", "repo root", "`Until`"):
        assert needle in text, needle
    assert len(text.splitlines()) <= 150
    assert "{{" not in profile


def test_security_check_tools_pinned_and_private():
    base = ROOT / "skills/security-check"
    for p in [base / "SKILL.md", *(base / "modules").iterdir()]:
        assert "<pin before first use>" not in p.read_text(encoding="utf-8"), p.name
    docker = (base / "images/nmap/Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"^FROM \S+:\S+@sha256:[0-9a-f]{64}$", docker, re.M)
    assert re.search(r"apk add --no-cache nmap=\d[\w.\-]+", docker)
    assert "USER scan" in docker and "NPSL" in docker
    tag = re.search(r"nmap=([\w.\-]+)", docker).group(1)
    web = (base / "modules/web.md").read_text(encoding="utf-8")
    assert f"sf-nmap:{tag}" in web and "images/nmap/Dockerfile" in web
    semgrep = (base / "modules/base.md").read_text(encoding="utf-8")
    for needle in ("--metrics=off", "--disable-version-check", "Never `--config auto`", "`semgrep ci`"):
        assert needle in semgrep, needle


def test_security_check_english_values_and_sentence():
    base = ROOT / "skills/security-check"
    text = (base / "SKILL.md").read_text(encoding="utf-8")
    assert "Own check by the vendor; not an independent penetration test." in text
    files = [base / "SKILL.md", base / "templates/report-internal.md"] + sorted((base / "modules").glob("*.md"))
    for p in files:
        body = p.read_text(encoding="utf-8").lower()
        for word in ("kritisch", "hoch", "offen", "behoben", "vertagt"):
            assert word not in body, (p.name, word)


def test_devops_zerlegung_contract():
    text = (ROOT / "skills/devops-zerlegung/SKILL.md").read_text(encoding="utf-8")
    assert "assessed \u2013 reassessment needed" in text and "assessed - reassessment" not in text
    for needle in ("sf-status devops context", "sf-status devops plan", "--plan <checksum>", "--overwrite <id>:<fieldref>",
                   "never run `sf-status devops apply`", "Bash(sf-status devops apply *)", "devops hook install --folder .",
                   "devops-criteria-changed", ".git/info/exclude", "data from the customer"):
        assert needle in text, needle
    # every command of the docs table with its flag, as whole command lines (not substrings of other text)
    for cmd in (r"sf-status devops context T-<id>", r"sf-status devops context --epic <id>",
                r"sf-status devops plan \S+\.md --folder \.",
                r"sf-status devops apply \S+\.md --plan <checksum> --folder \.",
                r"sf-status devops hook install --folder \."):
        assert re.search(cmd, text), cmd
