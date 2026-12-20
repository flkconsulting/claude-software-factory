"""Git hooks of the customer clone: keep internals out of commit messages and branch names.

Mode customer (default) checks; mode own-org (`.factory/devops.json`) skips the internals filter.

The rules live in devops_guard.check_internals; the hook scripts only call `sf-status devops hook ...`.
"""
import json
import os
import re
import stat
from pathlib import Path
from typing import Callable

from . import devops_guard, devops_settings
from .devops_zerlegung import EVIDENCE as EVIDENCE_FILE

NULL = "0" * 40
HOOK_NAMES = ("commit-msg", "pre-commit", "pre-push")
FILE_GLOB = "docs/**/*.md and .factory/devops-zerlegung.json"  # planning files checked for calculation data
TEMPLATE_DIR = Path(__file__).resolve().parents[2] / "templates" / "server" / "devops-hooks"
SECRET_SCAN = Path(__file__).resolve().parents[2] / "templates" / "git-hooks" / "pre-push"
_OURS = "devops hook"  # marker of our own hook scripts


def toplevel() -> Path:
    """Root of the work tree of the current folder; ValueError outside a git work tree."""
    import subprocess
    try:
        out = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        raise ValueError("not inside a git work tree") from None
    return Path(out.stdout.strip())


def _mode_of(data: dict) -> str:
    mode = data.get("mode", "customer")
    if not isinstance(mode, str) or mode not in devops_settings.MODES:
        raise ValueError(f"{devops_settings.REPO_FILE}: devops.mode must be one of {', '.join(devops_settings.MODES)}")
    return mode


def repo_mode(folder: Path) -> str:
    """customer or own-org from .factory/devops.json (missing file or key: customer); ValueError otherwise."""
    return _mode_of(devops_settings.read_repo_data(Path(folder), missing_ok=True))


def mode_at(rev: str, git: Callable[[list[str]], str]) -> str:
    """Mode of .factory/devops.json as committed in rev (missing: customer); ValueError if broken."""
    path = devops_settings.REPO_FILE
    if not git(["ls-tree", "--name-only", rev, "--", path]).strip():
        return "customer"
    try:
        data = json.loads(git(["show", f"{rev}:{path}"]))
    except ValueError:
        raise ValueError(f"{path} is not valid JSON in commit {rev[:8]}") from None
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain an object in commit {rev[:8]}")
    return _mode_of(data)


def check_mode_switch(refs: list[tuple[str, ...]], git: Callable[[list[str]], str], worktree_mode: str) -> list[str]:
    """Reasons to block a push that switches the clone away from mode customer.

    Checked before the mode decides anything: a pushed commit (not on any remote yet) that sets a mode other
    than customer and other than its parents', and a working tree whose mode differs from HEAD. Only the
    owner switches the mode, by hand outside the factory; a switch back to customer is allowed.
    """
    reasons = []
    if worktree_mode != mode_at("HEAD", git):
        reasons.append(f"{devops_settings.REPO_FILE}: devops.mode changed in the working tree but not committed")
    for ref in refs:
        if ref[1] == NULL:
            continue
        for c in git(["rev-list", ref[1], "--not", "--remotes"]).split():
            mode = mode_at(c, git)
            parents = git(["rev-list", "--parents", "-n", "1", c]).split()[1:]
            before = {mode_at(p, git) for p in parents} or {"customer"}
            if mode != "customer" and before != {mode}:
                reasons.append(f"commit {c[:8]}: switches devops.mode to {mode}")
    return reasons


def strip_git_comments(text: str) -> str:
    """The message as git will store it: comment lines removed (commit-msg hook only)."""
    return "\n".join(ln for ln in (text or "").splitlines() if not ln.startswith("#")).strip()


def check_commit_message(text: str) -> list[str]:
    """Reasons why a commit message must not be pushed to the customer; checks every line."""
    return devops_guard.check_internals(text or "")


def is_checked_file(path: str) -> bool:
    """docs/**/*.md and the evidence file; code and everything else is not checked."""
    p = path.replace("\\", "/")
    return p == EVIDENCE_FILE or (p.startswith("docs/") and p.lower().endswith(".md"))


def check_files(paths: list[str], read: Callable[[str], str]) -> list[str]:
    """Reasons ("<path>: <reason>") for the matching files; an unreadable file blocks (fail closed)."""
    import subprocess
    reasons = []
    for path in paths:
        if not is_checked_file(path):
            continue
        try:
            text = read(path)
        except (OSError, UnicodeDecodeError, subprocess.CalledProcessError) as e:
            reasons.append(f"{path}: cannot be read ({type(e).__name__})")
            continue
        reasons += [f"{path}: {r}" for r in devops_guard.check_file_internals(text)]
    return reasons


def check_push(refs: list[tuple[str, ...]], git: Callable[[list[str]], str]) -> list[str]:
    """Reasons to block a push: local and remote branch names and the messages of the commits no remote has yet.

    refs: (local_ref, local_sha[, remote_ref]) from the pre-push stdin; git: args -> stdout.
    """
    reasons = []
    for ref in refs:
        local_ref, sha = ref[0], ref[1]
        if sha == NULL:  # deletion
            continue
        names = {re.sub(r"^refs/heads/", "", r) for r in ref[:1] + ref[2:3]}
        for branch in sorted(names):
            reasons += [f"branch {branch}: {r}" for r in devops_guard.check_internals(branch)]
        for c in git(["rev-list", sha, "--not", "--remotes"]).split():
            msg = git(["log", "-1", "--format=%B", c])
            reasons += [f"commit {c[:8]}: {r}" for r in check_commit_message(msg)]
            out = git(["diff-tree", "-m", "--root", "-z", "--no-commit-id", "--name-only", "-r", "--diff-filter=ACMR", c])
            changed = list(dict.fromkeys(x for x in out.split("\0") if x))  # -m lists a file once per parent
            reasons += [f"commit {c[:8]}: {r}" for r in check_files(changed, lambda p, c=c: git(["show", f"{c}:{p}"]))]
    return reasons


def _hooks_dir(folder: Path) -> Path:
    import subprocess
    out = subprocess.run(["git", "-C", str(folder), "rev-parse", "--git-path", "hooks"],
                         capture_output=True, text=True, check=True).stdout.strip()
    p = Path(out)
    return p if p.is_absolute() else folder / p


def _is_ours(path: Path) -> bool:
    try:
        return _OURS in path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False


def _runs_gitleaks(path: Path) -> bool:
    try:
        return "gitleaks" in path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False


def _chainable(d: Path) -> bool:
    """The existing pre-push is a secret-scan hook that can move to pre-push.gitleaks."""
    p, g = d / "pre-push", d / "pre-push.gitleaks"
    return p.is_file() and not _is_ours(p) and _runs_gitleaks(p) and not g.exists()


def skipped(folder: Path) -> list[Path]:
    """Hooks in the clone that are not ours and therefore stay untouched."""
    d = _hooks_dir(folder)
    return [d / n for n in HOOK_NAMES if (d / n).exists() and not _is_ours(d / n) and not (n == "pre-push" and _chainable(d))]


class HooksPathError(ValueError):
    """The hooks folder lies outside the git directory (core.hooksPath): checked in or shared."""


def _git_common_dir(folder: Path) -> Path:
    import subprocess
    out = subprocess.run(["git", "-C", str(folder), "rev-parse", "--git-common-dir"],
                         capture_output=True, text=True, check=True).stdout.strip()
    p = Path(out)
    return Path(os.path.realpath(p if p.is_absolute() else Path(folder) / p))


def _make_executable(path: Path) -> None:
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def no_scan(folder: Path) -> bool:
    """No executable hook of the clone runs gitleaks before a push (our pre-push hands over to pre-push.gitleaks)."""
    d = _hooks_dir(folder)
    p = d / "pre-push"
    scan = d / "pre-push.gitleaks" if _is_ours(p) else p
    return not all(os.access(x, os.X_OK) for x in (p, scan)) or not _runs_gitleaks(scan)


def install(folder: Path) -> list[Path]:
    """Install the hooks into the clone; a foreign hook is left alone (see skipped). Repeatable.

    The clone always gets a secret scan: an existing gitleaks pre-push is chained, without one the plugin's own
    template becomes pre-push.gitleaks. Only behind a foreign pre-push nothing can be chained.
    Refuses (HooksPathError, nothing changed) a hooks folder outside the git directory.
    """
    d = _hooks_dir(folder)
    common = _git_common_dir(folder)
    if common not in Path(os.path.realpath(d)).parents:
        raise HooksPathError(
            f"hooks folder {d} lies outside the git directory (core.hooksPath: checked in or shared); "
            "nothing changed. Mode own-org needs only the existing gitleaks pre-push there. "
            "Mode customer: add the devops check to that pre-push by hand "
            "(sf-status devops hook pre-push with the same input) or remove core.hooksPath.")
    d.mkdir(parents=True, exist_ok=True)
    done = []
    if _chainable(d):  # the factory's secret scan keeps running: devops check first, then pre-push.gitleaks
        (d / "pre-push").replace(d / "pre-push.gitleaks")
    scan = d / "pre-push.gitleaks"
    if not scan.exists() and (not (d / "pre-push").exists() or _is_ours(d / "pre-push")):
        scan.write_text(SECRET_SCAN.read_text(encoding="utf-8"), encoding="utf-8")
        _make_executable(scan)
        done.append(scan)
    for name in HOOK_NAMES:
        target = d / name
        if target.exists() and not _is_ours(target):
            continue
        template = "pre-push-chained" if name == "pre-push" and (d / "pre-push.gitleaks").exists() else name
        target.write_text((TEMPLATE_DIR / template).read_text(encoding="utf-8"), encoding="utf-8")
        _make_executable(target)
        done.append(target)
    return done
