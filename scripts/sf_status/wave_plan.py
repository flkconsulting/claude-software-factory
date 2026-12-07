"""Wave plan parser: a markdown table with one row per planned strand.

Columns: short | strand | approval | starts when | branch | base | migrations | may change | tickets | review | server
Cells are read by the names in the header row, so plans without the `base` column keep working.
The optional `tickets` cell is free text for the human and not part of row_hash (a function of the row text only).
`server` names the host the strand runs on (a workbench name or this server's name); empty: the supervisor picks one.
`review` (cell starts with `yes`) marks strands whose work is reviewed by a human before it counts as done.
An approval cell starting with `requested` (and not approved) means the supervisor asked for the approval.
Without a header row the columns are taken in the order above, without `base`.
"""
import hashlib
import re
from dataclasses import dataclass

_SEPARATOR = re.compile(r"^:?-{1,}:?$")
_DEFAULT = ("short", "strand", "approval", "starts when", "branch", "migrations", "may change")


@dataclass(frozen=True)
class WaveRow:
    short: str
    strand: str
    approved: bool
    starts_when: str
    branch: str
    row_hash: str
    base: str = ""  # branch the worktree starts from; empty means the main branch
    tickets: str = ""  # optional cell: ticket numbers the strand works on
    review: bool = False  # column `review`: cell starts with "yes"
    requested: bool = False  # approval cell starts with "requested" and the row is not approved
    server: str = ""  # column `server`: host to run on; empty means pick-host chooses


def parse_wave_plan(text: str) -> list[WaveRow]:
    rows = []
    columns = {name: i for i, name in enumerate(_DEFAULT)}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [c.strip() for c in stripped.strip("|").split("|")]
        if len(cells) < 3 or all(_SEPARATOR.match(c) or not c for c in cells):
            continue
        if cells[0].lower() == "short":
            columns = {c.lower(): i for i, c in enumerate(cells)}
            continue
        if not cells[0]:
            continue

        def cell(name: str) -> str:
            i = columns.get(name)
            return cells[i] if i is not None and i < len(cells) else ""

        approval = cell("approval").lower()
        approved = approval.startswith("yes")
        rows.append(WaveRow(
            short=cell("short"),
            strand=cell("strand"),
            approved=approved,
            starts_when=cell("starts when"),
            branch=cell("branch"),
            row_hash=hashlib.sha1(stripped.encode("utf-8")).hexdigest()[:12],
            base=cell("base"),
            tickets=cell("tickets"),
            review=cell("review").lower().startswith("yes"),
            requested=not approved and approval.startswith("requested"),
            server=cell("server"),
        ))
    return rows


def set_cell(text: str, short: str, column: str, value: str) -> str | None:
    """`text` with one cell of the first row whose short cell equals `short` replaced by `value`.

    The column is found by its header name; all other bytes and the line ending stay unchanged.
    None if there is no such row or column. A value with "|" or a line break would break the table (ValueError).
    """
    if "|" in value or "\n" in value or "\r" in value:
        raise ValueError("a table cell must not contain '|' or a line break")
    columns = {name: i for i, name in enumerate(_DEFAULT)}
    out = text.splitlines(keepends=True)
    for n, raw in enumerate(out):
        body = raw.rstrip("\r\n")
        eol = raw[len(body):]
        stripped = body.strip()
        if not stripped.startswith("|"):
            continue
        cells = [c.strip() for c in stripped.strip("|").split("|")]
        if len(cells) < 3 or all(_SEPARATOR.match(c) or not c for c in cells):
            continue
        if cells[0].lower() == "short":
            columns = {c.lower(): i for i, c in enumerate(cells)}
            continue
        if cells[0] != short:
            continue
        index = columns.get(column.lower())
        if index is None or index >= len(cells):
            return None
        parts = body.split("|")
        # parts[0] is the text before the first pipe, the cell i sits in parts[i + 1]
        old = parts[index + 1]
        if old.strip():
            lead = old[: len(old) - len(old.lstrip())]
            trail = old[len(old.rstrip()):]
        else:
            lead = trail = " "
        parts[index + 1] = lead + value + trail
        out[n] = "|".join(parts) + eol
        return "".join(out)
    return None
