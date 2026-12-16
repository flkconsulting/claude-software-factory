"""Customer-facing text rules: internals check (shared by comment, PR text and thread replies) and the assessment comment."""
import html
import re
import unicodedata

MARKER = "Agenten der FLK"  # origin note; the mirror recognizes an agent comment by it
SECTIONS = {
    "de": ("Verst\u00e4ndnis", "L\u00f6sungsweg", "Risiken", "Aufwand"),
    "en": ("Understanding", "Approach", "Risks", "Effort"),
}
EFFORT_LABEL = {"de": "Aufwand", "en": "Effort"}
SIZES = ("S", "M", "L", "XL")
ORIGIN = {
    "de": f"Verfasst von den {MARKER}.",
    "en": f"Written by the agents of FLK ({MARKER}).",
}

_NUM = r"\d+(?:[.,]\d+)?"
_HOURS = (r"h|hr|hrs|std|stunden?|hours?|pt|personentage?|person[- ]?days?|min|minutes?|minuten?")
_DAYS = r"d|days?|tage?|tagen|weeks?|wochen?"
_ESTIMATE = (r"(?:(?<!\w)(?:aufwand|effort|dauert|dauer|ca|etwa|circa|approx\w*|estimat\w*|takes?|sch\u00e4tz\w*|"
             r"schaetz\w*)(?!\w)|~)")
_INTERNAL_RULES = (
    ("decision/question/finding number (D-, Q-, F-)",
     re.compile(r"(?<!\w)[dqf](?:[\s_-]+\d+|\d{2,})(?!\w)(?!\.\d)")),
    ("path under planning/", re.compile(
        r"(?<!\w)planning[/\\](?:[\w.-]*\.\w{1,5}(?!\w)|(?:tickets|releases|wave)|(?!\w))")),
    ("time estimate (number with hours or minutes)", re.compile(
        rf"(?<!\w){_NUM}\s*(?:{_HOURS})(?!\w)|(?<!\w)\d+\s*h\d+")),
    ("time estimate (days or weeks in estimate wording)", re.compile(
        rf"{_ESTIMATE}[^\d]{{0,15}}{_NUM}\s*(?:{_DAYS})(?!\w)")),
    ("model name", re.compile(r"(?<!\w)(?:opus|sonnet|haiku|fable|claude|gpt|llm)(?!\w)")),
    ("token information", re.compile(
        r"(?<!\w)\d[\d.,]*\s*[km]?\s*tokens?(?!\w)|(?<!\w)tokens?[\s_-]*(?:usage|cost|kosten|verbrauch|budget|count)"
        r"|(?<!\w)(?:input|output|context)[\s_-]+tokens?(?!\w)")),
    ("cost information", re.compile(rf"(?:{_NUM}\s*(?:usd|eur|euro|dollars?|\u20ac|\$)|[$\u20ac]\s*{_NUM})")),
)
_HOUR_HEADER = re.compile(r"(?<!\w)(?:h|hrs?|std|stunden|hours?|pt|personentage|person[- ]?days?)(?!\w)")
_SEPARATOR_ROW = re.compile(r"^\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?$")
_DASHES = dict.fromkeys(list(range(0x2010, 0x2016)) + [0x2212, 0xFE58, 0xFE63], "-")
_HEADING = re.compile(r"^##(?!#)[ \t]+(.*?)[ \t]*$", re.MULTILINE)


def normalize(text: str) -> str:
    """NFKC, no format characters (zero-width etc.) or Markdown escapes, dash variants as '-'."""
    t = unicodedata.normalize("NFKC", text or "")
    t = "".join(c for c in t if unicodedata.category(c) != "Cf")
    t = re.sub(r"\\(?=[^\w\s])", "", t)  # Markdown escapes such as \-, not path separators
    return t.translate(_DASHES)


def _hour_table_cells(norm: str) -> bool:
    """True if a bare number stands under a hours/PT column header of a Markdown table."""
    lines = norm.splitlines()
    for i, line in enumerate(lines[:-1]):
        if not line.strip().startswith("|") or not _SEPARATOR_ROW.match(lines[i + 1].strip()):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        cols = [k for k, c in enumerate(cells) if _HOUR_HEADER.search(c)]
        for row in lines[i + 2:]:
            if not row.strip().startswith("|"):
                break
            vals = [c.strip() for c in row.strip().strip("|").split("|")]
            if any(k < len(vals) and re.fullmatch(_NUM, vals[k]) for k in cols):
                return True
    return False


def check_internals(text: str) -> list[str]:
    """Reasons why a text must not reach the customer; empty = clean.

    Known limit: numbers written as words ("two hours") are not detected.
    """
    norm = normalize(text).casefold()
    reasons = [f"internal information: {name}" for name, rx in _INTERNAL_RULES if rx.search(norm)]
    if _hour_table_cells(norm):
        reasons.append("internal information: hours in a table column")
    return reasons


_FILE_RULES = ("time estimate (number with hours or minutes)", "time estimate (days or weeks in estimate wording)",
               "cost information", "token information")


def check_file_internals(text: str) -> list[str]:
    """Estimates, costs and tokens only (decomposition fields); no D/Q/F, model or path rule."""
    norm = normalize(text).casefold()
    reasons = [f"internal information: {name}" for name, rx in _INTERNAL_RULES
               if name in _FILE_RULES and rx.search(norm)]
    if _hour_table_cells(norm):
        reasons.append("internal information: hours in a table column")
    return reasons


def _split(text: str):
    """(text before first heading, [(heading, body)])."""
    found = list(_HEADING.finditer(text))
    pre = text[:found[0].start()] if found else text
    parts = [(m.group(1), text[m.end():(found[i + 1].start() if i + 1 < len(found) else len(text))].strip())
             for i, m in enumerate(found)]
    return pre.strip(), parts


def check_assessment(text: str, language: str) -> list[str]:
    """Reasons why the file is not a valid assessment (sections in fixed order, effort S|M|L|XL)."""
    expected = SECTIONS.get(language)
    if expected is None:
        return [f"unknown language {language!r}"]
    pre, parts = _split(normalize(text))
    names = [h for h, _ in parts]
    reasons = []
    for other, heads in SECTIONS.items():
        if other != language and any(n in heads and n not in expected for n in names):
            return [f"headings are in the wrong language (project language is {language}); use: "
                    + ", ".join(f"## {h}" for h in expected)]
    if pre:
        reasons.append("text before the first heading")
    for h in expected:
        if h not in names:
            reasons.append(f"missing section: ## {h}")
    for h in names:
        if h not in expected:
            reasons.append(f"unexpected section: ## {h}")
    if not reasons and names != list(expected):
        reasons.append("sections are in the wrong order; expected: " + ", ".join(expected))
    if reasons:
        return reasons
    bodies = dict(parts)
    for h in expected:
        if not bodies[h]:
            reasons.append(f"empty section: ## {h}")
    label = EFFORT_LABEL[language]
    lines = [ln.strip() for ln in bodies[expected[-1]].splitlines() if ln.strip()]
    efforts = [ln for ln in lines if re.match(rf"{label}\s*:", ln, re.IGNORECASE)]
    if len(efforts) != 1:
        reasons.append(f"effort section needs exactly one line '{label}: S|M|L|XL'")
    elif not re.fullmatch(rf"{label}\s*:\s*(?:{'|'.join(SIZES)})", efforts[0], re.IGNORECASE):
        reasons.append("effort must be exactly one of S, M, L, XL (no hours or days)")
    return reasons


def _block(body: str) -> str:
    out, para, items = [], [], []

    def flush():
        nonlocal para, items
        if para:
            out.append("<p>" + "<br>".join(html.escape(x) for x in para) + "</p>")
        if items:
            out.append("<ul>" + "".join(f"<li>{html.escape(x)}</li>" for x in items) + "</ul>")
        para, items = [], []

    for line in body.splitlines():
        s = line.strip()
        if not s:
            flush()
        elif re.match(r"[-*]\s+", s):
            if para:
                flush()
            items.append(re.sub(r"^[-*]\s+", "", s))
        else:
            if items:
                flush()
            para.append(s)
    flush()
    return "".join(out)


def render_comment(text: str, language: str) -> str:
    """HTML of a valid assessment, user text escaped, with the origin line. Call after check_assessment."""
    _, parts = _split(normalize(text))
    body = "".join(f"<h3>{html.escape(h)}</h3>{_block(b)}" for h, b in parts)
    return f"{body}<p><em>{html.escape(ORIGIN[language])}</em></p>"
