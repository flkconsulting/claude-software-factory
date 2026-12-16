"""Decomposition file (Markdown) and evidence file for Azure DevOps work items. Pure: no client, no network."""
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

EVIDENCE = ".factory/devops-zerlegung.json"
LEVELS = {"Epic": "epic", "Feature": "feature", "Story": "story"}
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
_ID_COMMENT = re.compile(r"<!--\s*id:\s*(.*?)\s*-->\s*$")
_COMMENT = re.compile(r"<!--.*?-->")
_FENCE = re.compile(r"^\s*(```|~~~)")


def _no_comment(line_no: int, text: str) -> None:
    """A hidden HTML comment would travel to Boards unseen by the owner; only `<!-- id: N -->` is allowed."""
    if "<!--" in text:
        raise ZerlegungError(line_no, "HTML comment not allowed here (only '<!-- id: N -->' after a heading)")


class ZerlegungError(Exception):
    def __init__(self, line: int, reason: str):
        super().__init__(f"line {line}: {reason}")
        self.line = line
        self.reason = reason


@dataclass
class Entry:
    level: str
    title: str
    description: str
    criteria: str
    assess: bool
    id: "int | None"
    line: int
    children: "list[Entry]" = field(default_factory=list)


@dataclass
class Decomposition:
    title: str
    parent: "int | None"
    roots: "list[Entry]"


def _heading_parts(line_no: int, text: str):
    """Split a heading text into (type word, title, id)."""
    wid = None
    m = _ID_COMMENT.search(text)
    if m:
        raw = m.group(1)
        if not re.fullmatch(r"[0-9]+", raw) or int(raw) <= 0:
            raise ZerlegungError(line_no, f"id is not an integer: {raw!r}")
        wid = int(raw)
        text = text[:m.start()].rstrip()
    word, sep, title = text.partition(":")
    word = word.strip()
    if not sep or word not in LEVELS:
        raise ZerlegungError(line_no, f"unknown type word: {word!r} (use Epic, Feature or Story)")
    title = title.strip()
    if not title:
        raise ZerlegungError(line_no, "empty title")
    _no_comment(line_no, title)
    return LEVELS[word], title, wid


def parse(text: str) -> Decomposition:
    lines = text.lstrip("\ufeff").splitlines()
    first = _HEADING.match(lines[0]) if lines else None
    if not first or len(first.group(1)) != 1 or not first.group(2).startswith("Zerlegung:"):
        raise ZerlegungError(1, "missing '# Zerlegung: <title>' heading")
    title = first.group(2).partition(":")[2].strip()
    if not title:
        raise ZerlegungError(1, "empty title")

    parent = None
    roots: list[Entry] = []
    stack: list[Entry] = []
    depths: list[int] = []  # heading depth (number of #) per stack entry
    seen: set[int] = set()
    cur = None  # current entry
    body: list[str] = []  # description lines
    crit: list[str] = []
    crit_line = 0
    in_crit = False
    in_fence = False

    def finish():
        if cur is None:
            return
        cur.description = "\n".join(body).strip()
        if in_crit:
            cur.criteria = "\n".join(crit).strip()
            if not cur.criteria:
                raise ZerlegungError(crit_line, "empty criteria block")

    for no, raw in enumerate(lines[1:], start=2):
        if _FENCE.match(raw):
            in_fence = not in_fence
        m = None if in_fence or _FENCE.match(raw) else _HEADING.match(raw)
        if m:
            if len(m.group(1)) == 1:
                raise ZerlegungError(no, "unexpected level-1 heading")
            finish()
            level, etitle, wid = _heading_parts(no, m.group(2))
            if wid is not None:
                if wid in seen:
                    raise ZerlegungError(no, f"duplicate id: {wid}")
                seen.add(wid)
            depth = len(m.group(1))
            if level == "feature" and stack and stack[-1].level == "story" and depth > depths[-1]:
                raise ZerlegungError(no, "feature under story")
            if level == "epic":
                stack.clear()
            elif level == "feature":
                while stack and stack[-1].level != "epic":
                    stack.pop()
            else:
                while stack and stack[-1].level != "feature":
                    stack.pop()
                if not stack:
                    raise ZerlegungError(no, "story without feature")
            cur = Entry(level, etitle, "", "", False, wid, no)
            (stack[-1].children if stack else roots).append(cur)
            stack.append(cur)
            depths[:] = [*depths[:len(stack) - 1], depth]
            body, crit, in_crit = [], [], False
            continue
        if in_crit:
            if not (in_fence or _FENCE.match(raw)):
                _no_comment(no, raw)
            crit.append(raw)
            continue
        if in_fence or _FENCE.match(raw):
            if cur is not None:
                body.append(raw)
            continue
        if cur is None:
            pm = re.match(r"^Elternteil:\s*(.*?)\s*$", _COMMENT.sub("", raw))
            if pm:
                pid = re.fullmatch(r"#([0-9]+)", pm.group(1))
                if not pid or int(pid.group(1)) <= 0 or parent is not None:
                    raise ZerlegungError(no, "parent must be written once as 'Elternteil: #<id>'")
                parent = int(pid.group(1))
            continue
        if re.match(r"^Elternteil:", raw):
            raise ZerlegungError(no, "parent must come before the first entry")
        bm = re.match(r"^Bewerten:\s*(.*?)\s*$", _COMMENT.sub("", raw))
        if bm:
            val = bm.group(1).lower()
            if val not in ("ja", "nein"):
                raise ZerlegungError(no, "Bewerten must be 'ja' or 'nein'")
            cur.assess = val == "ja"
            continue
        am = re.match(r"^Akzeptanzkriterien:\s*(.*?)\s*$", raw)
        if am:
            _no_comment(no, am.group(1))
            in_crit, crit_line = True, no
            crit = [am.group(1)] if am.group(1) else []
            continue
        _no_comment(no, raw)
        body.append(raw)
    finish()
    return Decomposition(title, parent, roots)


def set_id(text: str, line: int, wid: int) -> str:
    """Replace or append the `<!-- id: N -->` comment on the heading in 1-based `line`."""
    parts = text.splitlines(keepends=True)
    if not 1 <= line <= len(parts):
        raise ZerlegungError(line, "line out of range")
    raw = parts[line - 1]
    body = (raw.splitlines() or [""])[0]  # same separators as splitlines/parse
    ending = raw[len(body):]
    if not _HEADING.match(body) or body.startswith("# "):
        raise ZerlegungError(line, "not an entry heading")
    comment = f"<!-- id: {wid} -->"
    if _ID_COMMENT.search(body):
        body = _ID_COMMENT.sub(comment, body)
    else:
        body = f"{body.rstrip()}  {comment}"
    parts[line - 1] = body + ending
    return "".join(parts)


def load_evidence(repo: Path) -> dict:
    path = Path(repo) / EVIDENCE
    if not path.is_file():
        return {"files": {}}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.setdefault("files", {}), dict):
        raise ValueError("evidence is not a JSON object")
    return data


def save_evidence(repo: Path, data: dict) -> None:
    path = Path(repo) / EVIDENCE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def known_ids(evidence: dict) -> "set[int]":
    return {int(i) for entries in evidence.get("files", {}).values() for i in entries}


def set_id_file(path: Path, line: int, wid: int) -> None:
    """Atomic variant for files: write next to the target, then `os.replace`.

    The file is read and written as UTF-8 with its line endings unchanged.
    """
    path = Path(path)
    new = set_id(path.read_bytes().decode("utf-8"), line, wid)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_bytes(new.encode("utf-8"))
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
