"""Git hooks of the customer clone: keep internals out of commit messages and branch names.

The rules live in devops_guard.check_internals; the hook scripts only call `sf-status devops hook ...`.
"""
import re
import stat
from pathlib import Path
from typing import Callable

from . import devops_guard

NULL = "0" * 40
HOOK_NAMES = ("commit-msg", "pre-push")
TEMPLATE_DIR = Path(__file__).resolve().parents[2] / "templates" / "server" / "devops-hooks"
_OURS = "devops hook"  # marker of our own hook scripts


def check_commit_message(text: str) -> list[str]:
    """Reasons why a commit message must not be pushed to the customer; git comment lines are ignored."""
    body = "\n".join(ln for ln in (text or "").splitlines() if not ln.startswith("#"))
    return devops_guard.check_internals(body)


def check_push(refs: list[tuple[str, str]], git: Callable[[list[str]], str]) -> list[str]:
    """Reasons to block a push: branch names and messages of the commits that no remote has yet.

    refs: (local_ref, local_sha) pairs from the pre-push stdin; git: args -> stdout.
    """
    reasons = []
    for local_ref, sha in refs:
        if sha == NULL:  # deletion
            continue
        branch = re.sub(r"^refs/heads/", "", local_ref)
        reasons += [f"branch {branch}: {r}" for r in devops_guard.check_internals(branch)]
        shas = git(["rev-list", sha, "--not", "--remotes"]).split()
        for c in shas:
            msg = git(["log", "-1", "--format=%B", c])
            reasons += [f"commit {c[:8]}: {r}" for r in check_commit_message(msg)]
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


def skipped(folder: Path) -> list[Path]:
    """Hooks in the clone that are not ours and therefore stay untouched."""
    d = _hooks_dir(folder)
    return [d / n for n in HOOK_NAMES if (d / n).exists() and not _is_ours(d / n)]


def install(folder: Path) -> list[Path]:
    """Install the hooks into the clone; a foreign hook is left alone (see skipped). Repeatable."""
    d = _hooks_dir(folder)
    d.mkdir(parents=True, exist_ok=True)
    done = []
    for name in HOOK_NAMES:
        target = d / name
        if target.exists() and not _is_ours(target):
            continue
        target.write_text((TEMPLATE_DIR / name).read_text(encoding="utf-8"), encoding="utf-8")
        target.chmod(target.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        done.append(target)
    return done
