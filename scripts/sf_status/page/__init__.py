from __future__ import annotations

import shutil
from pathlib import Path

from . import claude
from .config import SLUG_RE, page_dir
from .read import run as read_step  # noqa: F401
from .write import run as write_step  # noqa: F401

TEMPLATE = Path(__file__).resolve().parents[3] / "templates" / "page" / "index.html"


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
