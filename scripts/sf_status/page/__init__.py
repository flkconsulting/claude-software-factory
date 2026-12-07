from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

from . import claude
from .config import SLUG_RE, page_dir
from .read import run as read_step  # noqa: F401
from .write import run as write_step  # noqa: F401

TEMPLATE = Path(__file__).resolve().parents[3] / "templates" / "page" / "index.html"
# Which template a page was last republished with: {"slug": ..., "sha256": ...}. A file of its own, not
# state.json: `page update` runs by hand, outside the lock of `sf-status run`, which rewrites state.json.
PUBLISHED = "template.json"


def init(model: str, state_dir: Path) -> tuple[bool, str]:
    """Publish a new page from the template; (True, slug) or (False, reason)."""
    if not TEMPLATE.is_file():
        return False, f"page template not found: {TEMPLATE}"
    work = page_dir(state_dir)
    try:  # claude clients may refuse files outside their working folder
        work.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(TEMPLATE, work / "index.html")
    except OSError as e:
        return False, f"template not copied: {e.strerror or e}"
    try:  # publish_files attaches no file under ~/.claude: send a staged copy
        with claude.staged([work / "index.html"]) as (folder, copies):
            folder_page = Path(copies[0]).with_name("index.html")
            Path(copies[0]).rename(folder_page)
            prompt = claude.build_prompt("init", "", {"file": str(folder_page)})
            res = claude.invoke(prompt, mode="init", model=model, schema=claude.SCHEMA_INIT, cwd=folder,
                                read_files=(str(folder_page),))
    except OSError as e:
        return False, f"template not staged: {e.strerror or e}"
    so = res.structured
    if so is None:
        return False, "no usable answer from claude"
    if res.denied:
        return False, f"{res.denied} tool call(s) denied"
    if so.get("result") != "ok":
        return False, str(so.get("reason") or "result is not ok")
    slug = so.get("slug")
    if not isinstance(slug, str) or not SLUG_RE.fullmatch(slug):
        return False, "claude returned no valid slug"
    return True, slug


def verify(slug: str, model: str, state_dir: Path) -> tuple[bool, str]:
    """Check that the page has a database and assets; (True, "") or (False, reason)."""
    work = page_dir(state_dir)
    prompt = claude.build_prompt("verify", slug, {})
    res = claude.invoke(prompt, mode="verify", model=model, schema=claude.SCHEMA_VERIFY, cwd=work)
    so = res.structured
    if so is None:
        return False, "no usable answer from claude"
    if res.denied:
        return False, f"{res.denied} tool call(s) denied"
    if so.get("result") != "ok":
        return False, str(so.get("reason") or "result is not ok")
    if so.get("has_db") is not True:
        return False, "the page has no database"
    if so.get("has_assets") is not True:
        return False, "the page has no assets"
    return True, ""


def template_sha() -> str:
    return hashlib.sha256(TEMPLATE.read_bytes()).hexdigest()


def published_sha(state_dir: Path, slug: str) -> str | None:
    """The template hash last republished into this slug, or None (unknown, other slug, unreadable)."""
    try:
        data = json.loads((page_dir(state_dir) / PUBLISHED).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(data, dict) and data.get("slug") == slug and isinstance(data.get("sha256"), str):
        return data["sha256"]
    return None


def _record(state_dir: Path, slug: str, sha: str) -> None:
    work = page_dir(state_dir)
    work.mkdir(parents=True, exist_ok=True)
    tmp = work / (PUBLISHED + ".tmp")
    tmp.write_text(json.dumps({"slug": slug, "sha256": sha}, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(work / PUBLISHED)


def update(slug: str, model: str, state_dir: Path, force: bool = False) -> tuple[str, str]:
    """Republish the template into the existing page (same slug, title passed again, database and assets).
    Returns ("current", sha) without calling claude when this template was already published there,
    ("updated", version) after a publish whose page still has its database and assets, or ("error", reason)."""
    if not TEMPLATE.is_file():
        return "error", f"page template not found: {TEMPLATE}"
    sha = template_sha()
    if not force and published_sha(state_dir, slug) == sha:
        return "current", sha
    try:  # publish_files attaches no file under ~/.claude: send a staged copy named index.html
        with claude.staged([TEMPLATE]) as (folder, copies):
            folder_page = Path(copies[0]).with_name("index.html")
            Path(copies[0]).rename(folder_page)
            prompt = claude.build_prompt("update", slug, {"file": str(folder_page)})
            res = claude.invoke(prompt, mode="update", model=model, schema=claude.SCHEMA_UPDATE, cwd=folder,
                                read_files=(str(folder_page),))
    except OSError as e:
        return "error", f"template not staged: {e.strerror or e}"
    so = res.structured
    if so is None:
        reason = "no usable answer from claude"
    elif res.denied:
        reason = f"{res.denied} tool call(s) denied"
    elif so.get("result") != "ok":
        reason = str(so.get("reason") or "result is not ok")
    else:
        reason = ""
    claude.log_call(state_dir, "update", not reason, reason, res.denied)
    if reason:
        return "error", reason
    ok, why = verify(slug, model, state_dir)
    if not ok:
        return "error", f"published, but the check afterwards failed: {why}"
    _record(state_dir, slug, sha)
    return "updated", str(so.get("version") or "")
