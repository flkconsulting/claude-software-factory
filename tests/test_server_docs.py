import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_setup_offers_variant_b():
    text = (ROOT / "commands" / "setup-workflow.md").read_text(encoding="utf-8")
    assert "not yet available" not in text
    assert "sf-status project add" in text
    assert "crontab" in text
    assert "never installs" in text


def test_server_setup_doc_sections():
    text = (ROOT / "docs" / "05-server-setup.md").read_text(encoding="utf-8")
    headings = [h.lower() for h in re.findall(r"^#{1,3} (.+)$", text, re.M)]
    for word in ("prerequisites", "login", "cron", "answering", "switching off", "security"):
        assert any(word in h for h in headings), word


def test_server_doc_has_no_ip_or_hostname():
    text = (ROOT / "docs" / "05-server-setup.md").read_text(encoding="utf-8")
    assert not re.search(r"\b\d{1,3}(\.\d{1,3}){3}\b", text)
    for plugin in ("software-factory@claude-software-factory", "superpowers@claude-plugins-official"):
        text = text.replace(plugin, "")
    assert not re.search(r"\b[\w.-]+@[\w-]+(\.[\w-]+)*\b", text)


def _doc():
    return (ROOT / "docs" / "05-server-setup.md").read_text(encoding="utf-8")


def test_doc_has_supervisor_switch_on_section():
    text = _doc()
    section = text.split("## Switching the supervisor on", 1)[1].split("\n## ", 1)[0]
    for needle in ("--supervisor yes", "--approval-quote", "sf-status project remove", "sf-status wake fast-forward",
                   '"supervisor": true'):
        assert needle in section, needle


def test_doc_security_wording_is_honest():
    text = _doc()
    assert "The real guards are the pre-push hook" not in text
    assert "receive.denyNonFastForwards" in text and "receive.denyDeletes" in text
    assert "refs/heads/main" in text and "--no-verify" in text and "branch protection" in text
    assert "Replace `<state-dir>` replaced" not in text


def test_doc_worktree_trust_note():
    text = _doc()
    assert "folder-trust dialog" in text and "acceptance run" in text


def test_doc_acceptance_fixes():
    text = _doc()
    assert "8.19 or newer" in text and "gitleaks git --help" in text
    assert '"additionalDirectories": ["<state-dir>"]' in text
    assert "claude plugin list" in text and "superpowers@claude-plugins-official" in text
    assert "git merge --ff-only <other-branch>" not in text
    assert "branch, base, migrations" in text and "worktree add -b <branch> <project-folder>-<short> [<base>]" in text


def test_setup_and_skill_wording_consistent():
    setup = (ROOT / "commands" / "setup-workflow.md").read_text(encoding="utf-8")
    skill = (ROOT / "skills" / "delegate-work" / "SKILL.md").read_text(encoding="utf-8")
    assert "are the real guard" not in setup and "are the real guard" not in skill
    assert "the pre-push hook and branch protection are the real guard" not in skill
    assert "project's `.claude/settings.json`" not in skill and "settings.json" in skill
    assert "`<state-dir>`" in setup.split("11. **Wave plan", 1)[1].split("12. **", 1)[0]


def test_doc_local_steps_section():
    text = _doc()
    assert "\n## Local steps" in text
    section = text.split("\n## Local steps", 1)[1].split("\n## ", 1)[0]
    for needle in ("local_notice_hours", "local-watch.sh", "sf-status local pending", "run_in_background",
                   "shared remote", "SF_LOCAL_WATCH_SSH_TIMEOUT", "SF_LOCAL_WATCH_REMOTE=", "withdrawn", "information only", "sf-status deliver --project <name> --strand <short> - <<'EOF'", "exit code 10", "exit code 11", "exit code 12"):
        assert needle in section, needle


def test_readme_lists_local_watcher():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    table = text.split("## What is in the box", 1)[1].split("\n## ", 1)[0]
    assert "local-watch.sh" in table


def test_doc_tickets_section():
    text = _doc()
    section = text.split("\n## Tickets", 1)[1].split("\n## ", 1)[0]
    for needle in ("TICKETS.md", "RELEASES.md", "ticket_critical_hours", "sf-status tickets",
                   "sf-status backport", "git cherry", "## Versions", "## Deliveries",
                   "once per ticket and finding", "customer A"):
        assert needle in section, needle
    table = text.split("## Server settings", 1)[1].split("\n## ", 1)[0]
    assert "`ticket_critical_hours`" in table


def test_doc_release_train_section():
    text = _doc()
    assert "\n## Release train" in text
    section = text.split("\n## Release train", 1)[1].split("\n## ", 1)[0]
    for needle in ("train_day", "train_time", "train_tz", "train_skip", "sf-status project set",
                   "train-<date>", "zug-", "cut-off", "24 hours", "one train strand",
                   "markers/train.json", "Next train", "git cherry", "| Setting |"):
        assert needle in section, needle
    method = (ROOT / "docs" / "03-working-method.md").read_text(encoding="utf-8")
    assert "release train" in method


def test_doc_watcher_stage3_sections():
    text = (ROOT / "docs" / "05-server-setup.md").read_text(encoding="utf-8")
    headings = [h.lower() for h in re.findall(r"^#{1,3} (.+)$", text, re.M)]
    for word in ("image review", "approvals", "nudging", "notes, quota, tomorrow", "project limits", "two channels"):
        assert word in headings, word
    for needle in ("server.nudge", "`nudge`", "--source", "ignored", "--docker-prefix", "--ports",
                   "--folder-root", "--budget-usd-day", "sf-status quota", "sf-status tomorrow",
                   "review:<strand>:<round>", "rejected:<short>", "note:<id>", "follow-up:<id>",
                   "server first", "`reviews`", "`approvals`", "`board`", "`info`", "`projects`"):
        assert needle in text, needle


def test_readme_lists_watcher_stage3_actions():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    for needle in ("watcher.person", "Bilder laden", "Abgenommen", "Anmerkungen senden", "Ablehnen"):
        assert needle in text, needle


def test_ci_runs_watch_images_test():
    text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "tests/sf_status/test_watch_images.py" in text


def test_server_doc_documents_workbench():
    text = _doc()
    headings = [h.lower() for h in re.findall(r"^#{1,3} (.+)$", text, re.M)]
    assert any("workbench" in h for h in headings)
    for needle in ("min_free_gb", "workbenches", "pick-host", "prepare", "fast-forward", "75"):
        assert needle in text, needle


def test_changelog_0_12_0_mentions_workbench():
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    section = text.split("## [0.12.0]", 1)[1].split("\n## [", 1)[0]
    assert "### Added" in section and "### Changed" in section
    assert "orkbench" in section and "75" in section


def test_devops_doc_mentions_commands():
    text = (ROOT / "docs" / "05-server-setup.md").read_text(encoding="utf-8")
    for needle in ("ticket_source", "devops pull", "devops comment", "devops pr publish", "git-credential",
                   "FLK-bewerten", "AVV", "devops hook install", "devops-access-expiring", "devops-hand-edit",
                   "devops-pull-failed", "--force", "`Aufwand: <size>`", "`Effort: <size>`", "Customer checklist", "Limits",
                   "openssl req -x509", "_apis/connectionData", "authenticatedUser.id", "value[0].id",
                   "devops-assess-waiting", "devops/cert-expiring", "What the owner does"):
        assert needle in text, needle
    assert re.search(r"^## Azure DevOps$", text, re.M)
    assert text.index("## Tickets") < text.index("## Azure DevOps") < text.index("## Release train")


def test_devops_project_template_is_valid_json():
    import json
    raw = (ROOT / "templates" / "server" / "devops-project.json").read_text(encoding="utf-8")
    assert "{{" not in raw
    data = json.loads(raw)
    for key in ("org", "project", "repo", "auth", "credential", "tenant", "client_id", "owner_id"):
        assert key in data, key
    assert "<tenant-id>" in raw and "<client-id>" in raw and "kunde-a" in raw


def test_planning_templates_mention_mirror_and_xl():
    tickets = (ROOT / "templates" / "planning" / "TICKETS.md").read_text(encoding="utf-8")
    readme = (ROOT / "templates" / "planning" / "README.md").read_text(encoding="utf-8")
    assert "XL" in tickets and "mirrored" in tickets
    assert "mirrored" in readme and "devops pull" in readme
    assert "[Unreleased]" in (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")


def test_devops_doc_project_add_has_no_source_flags():
    text = (ROOT / "docs" / "05-server-setup.md").read_text(encoding="utf-8")
    assert "possible with `project add`" not in text


def test_doc_has_strand_view_section():
    text = _doc()
    section = text.split("## Strand view", 1)[1].split("\n## ", 1)[0]
    for needle in ('"strand_view": {"enabled": true}', "strands/<project>/<strand>.json", "machines.json",
                   "sf-status maschinen", "--settings", "sf-status page update", "360 s", "enabled\": false"):
        assert needle in section, needle


def test_doc_own_org_section():
    text = _doc()
    section = text.split("### Mode own-org", 1)[1].split("\n### ", 1)[0]
    for needle in ("own-org", "Contributors", "Restrict the transition to state", "Current user is not member of group", "<owner-group>", "<agents-group>",
                   "Assessed", "Planned", "Shipped", "Deferred", "Rejected", "devops-project-own-org.json",
                   "sf-status devops create", "never changes fields"):
        assert needle in section, needle


def test_doc_own_org_branch_policy_section():
    text = _doc()
    section = text.split("### Pull requests", 1)[1].split("### Branch policy in own-org", 1)[1].split("### Hooks in the customer clone", 1)[0]
    for needle in ("feature/vX.Y", "release/", "exact", "Bypass policies when pushing", "Force push",
                   "pr create --project proj-a --source", "--target feature/vX.Y", "pr publish", "Contributors",
                   "Require a minimum number of reviewers", "Allow requestors to approve their own changes",
                   "Reset all approval votes", "Permissions management", "pre-push.gitleaks"):
        assert needle in section, needle


def test_doc_secret_scan_is_installed_with_the_hooks():
    text = _doc()
    section = text.split("### Hooks in the customer clone", 1)[1].split("\n### ", 1)[0]
    assert "without one it writes the plugin's template (`templates/git-hooks/pre-push`)" in section
    assert "the secret scan in `pre-push.gitleaks` still runs in both modes" in section
    assert "A clone set up before 0.21.0 without the gitleaks hook has no secret scan" in section
