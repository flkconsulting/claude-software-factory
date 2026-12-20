"""Phone page settings from the "page" section of ~/.claude/software-factory.json (off without a slug)."""
import json
import re
from dataclasses import dataclass
from pathlib import Path

PAGE_MODELS = ("haiku", "sonnet", "opus")
WRITE_VIA = ("inline", "files")  # files: db_write_files, needs a claude CLI that offers it (2.1.346 does, 2.1.318 not)
SLUG_RE = re.compile(r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")


@dataclass(frozen=True)
class PageConfig:
    slug: str = ""
    write_minutes: int = 20
    read_minutes: int = 10
    model: str = "haiku"
    write_via: str = "inline"

    @property
    def enabled(self) -> bool:
        return bool(self.slug)


def _positive_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def load_page_config(home: Path | None = None) -> PageConfig:
    """Never raises; every invalid key falls back to its default (an invalid slug means off)."""
    try:
        home = home if home is not None else Path.home()
        data = json.loads((home / ".claude" / "software-factory.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, RuntimeError, KeyError):
        return PageConfig()
    section = data.get("page") if isinstance(data, dict) else None
    if not isinstance(section, dict):
        return PageConfig()
    d = PageConfig()
    slug = section.get("slug")
    return PageConfig(
        slug=slug if isinstance(slug, str) and SLUG_RE.fullmatch(slug) else d.slug,
        write_minutes=section["write_minutes"] if _positive_int(section.get("write_minutes")) else d.write_minutes,
        read_minutes=section["read_minutes"] if _positive_int(section.get("read_minutes")) else d.read_minutes,
        model=section["model"] if section.get("model") in PAGE_MODELS else d.model,
        write_via=section["write_via"] if section.get("write_via") in WRITE_VIA else d.write_via,
    )


def page_dir(state_dir: Path) -> Path:
    """Working folder of the page runs; the caller creates it when it needs it."""
    return Path(state_dir) / "page"
