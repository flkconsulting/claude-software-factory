"""Plan of a decomposition file against Azure DevOps: what `apply` would create or change, and conflicts."""
import hashlib
import json
from dataclasses import asdict, dataclass, field

from . import devops_context, devops_map, devops_zerlegung
from .devops_client import DevopsError, parent_op
from .devops_text import text_to_html

TITLE = "System.Title"
DESCRIPTION = "System.Description"
TAGS = "System.Tags"
WORDS = {"epic": "Epic", "feature": "Feature", "story": "Story"}


def managed_fields(settings) -> "tuple[str, ...]":
    """Fields apply writes; the criteria field is per project and absent in templates without one."""
    return (TITLE, DESCRIPTION) + ((settings.criteria_field,) if settings.criteria_field else ())


@dataclass
class Action:
    kind: str  # "create" | "update"
    key: str
    wid: "int | None"
    type_name: str
    fields: "dict[str, str]"
    parent: "int | str | None"
    add_tag: bool
    rev: "int | None"
    reassess: bool
    old: "dict[str, str]" = field(default_factory=dict)  # last written values (display only, not in the checksum)
    title: str = ""  # the entry's title for display; part of the checksum


@dataclass
class Conflict:
    wid: int
    field: str
    by: str
    when: str
    old: str
    new: str


@dataclass
class Plan:
    actions: "list[Action]" = field(default_factory=list)
    conflicts: "list[Conflict]" = field(default_factory=list)
    gone: "list[int]" = field(default_factory=list)
    warnings: "list[str]" = field(default_factory=list)


def ops_for(action: Action, settings, item: "dict | None" = None, with_parent: bool = True) -> "list[dict]":
    """JSON-patch operations of one action. `item` (current work item) merges the tag into existing tags."""
    ops = [{"op": "add", "path": f"/fields/{ref}", "value": value} for ref, value in action.fields.items()]
    if action.add_tag:
        tags = [t.strip() for t in str((item or {}).get("fields", {}).get(TAGS, "")).split(";") if t.strip()]
        if settings.tag.lower() not in {t.lower() for t in tags}:
            tags.append(settings.tag)
        ops.append({"op": "add", "path": f"/fields/{TAGS}", "value": "; ".join(tags)})
    if with_parent and isinstance(action.parent, int):
        ops.append(parent_op(settings.org, action.parent))
    return ops


def _evidence_record(evidence: dict, rel_path: str, wid: int) -> "dict | None":
    own = evidence.get("files", {}).get(rel_path, {})
    if str(wid) in own:
        return own[str(wid)]
    for entries in evidence.get("files", {}).values():
        if str(wid) in entries:
            return entries[str(wid)]
    return None


def wanted_fields(e, settings) -> "dict[str, str]":
    wanted = {TITLE: e.title}
    if e.description:
        wanted[DESCRIPTION] = text_to_html(e.description)
    if e.criteria and settings.criteria_field:
        wanted[settings.criteria_field] = text_to_html(e.criteria)
    return wanted


def walk(entries):
    for e in entries:
        yield e
        yield from walk(e.children)


def find_conflicts(client, wid: int, record: dict, managed) -> "list[Conflict]":
    seen = set(record.get("revs", []))
    base = int(record.get("rev", 0))
    merged: "dict[str, Conflict]" = {}
    for u in client.updates(wid):
        rev = u.get("rev")
        if not isinstance(rev, int) or rev <= base or rev in seen:
            continue
        for ref, change in (u.get("fields") or {}).items():
            if ref not in managed:
                continue
            by = str((u.get("revisedBy") or {}).get("displayName") or "")
            when = devops_map.change_time(u)
            old, new = str(change.get("oldValue", "")), str(change.get("newValue", ""))
            if ref in merged:  # several foreign edits of one field: first old value, last new value
                merged[ref].by, merged[ref].when, merged[ref].new = by, when, new
            else:
                merged[ref] = Conflict(wid, ref, by, when, old, new)
    return list(merged.values())


def _child_ids(item: dict) -> "list[int]":
    out = []
    for r in item.get("relations") or []:
        if r.get("rel") == "System.LinkTypes.Hierarchy-Forward":
            tail = str(r.get("url", "")).rsplit("/", 1)[-1]
            if tail.isdigit():
                out.append(int(tail))
    return out


def compute(rel_path: str, decomp, evidence: dict, client, settings) -> Plan:
    managed = managed_fields(settings)
    entries = list(walk(decomp.roots))
    # checks that need no network
    known = devops_zerlegung.known_ids(evidence)
    for e in entries:
        if e.id is not None and e.id not in known:
            raise ValueError(f"#{e.id} does not come from a decomposition; apply only changes its own work items")
        if e.criteria and not settings.criteria_field:
            raise ValueError(f"line {e.line}: this project has no acceptance criteria field; remove the criteria block")
        if not settings.type_map.get(e.level):
            raise ValueError(f"line {e.line}: no work item type configured for {WORDS[e.level]} (type_map)")

    plan = Plan()
    children_cache: "dict[int, dict[str, int]]" = {}
    items: "dict[int, dict | None]" = {}  # one fetch per work item in this run

    def get_item(wid: int) -> "dict | None":
        if wid not in items:
            items[wid] = client.work_item(wid)
        return items[wid]

    def titles_under(parent_id: int) -> "dict[str, int]":
        if parent_id not in children_cache:
            titles: "dict[str, int]" = {}
            item = get_item(parent_id)
            for cid in _child_ids(item or {}):
                child = get_item(cid)
                if child:
                    titles.setdefault(str(child.get("fields", {}).get(TITLE, "")), cid)
            children_cache[parent_id] = titles
        return children_cache[parent_id]

    def visit(e, parent_key: "str | None", parent_ref: "int | str | None") -> None:
        key = (parent_key + "/" if parent_key else "") + f"{WORDS[e.level]}:{e.title}"
        wanted = wanted_fields(e, settings)
        type_name = settings.type_map[e.level]
        if e.id is None:
            if isinstance(parent_ref, int):
                dup = titles_under(parent_ref).get(e.title)
                if dup is not None:
                    plan.warnings.append(f'possible duplicate: "{e.title}" under #{parent_ref} is #{dup}')
            plan.actions.append(Action("create", key, None, type_name, wanted, parent_ref, e.assess, None, False,
                                       title=e.title))
            ref: "int | str | None" = key
        else:
            ref = e.id
            record = _evidence_record(evidence, rel_path, e.id) or {}
            written = record.get("written", {})
            item = get_item(e.id)
            if item is None:  # not visible: no history call (it would fail), but never silent
                plan.warnings.append(f"not visible (#{e.id})")
            else:
                # a foreign edit only matters for a field the file changes, and not if it already says what the file says
                wanted_changed = {r: v for r, v in wanted.items() if v != written.get(r)}
                found = [c for c in find_conflicts(client, e.id, record, managed)
                         if c.field in wanted_changed and c.new != wanted_changed[c.field]]
                plan.conflicts += found
                blocked = {c.field for c in found}
                current = item.get("fields", {})
                changed = {r: v for r, v in wanted_changed.items() if r not in blocked and v != current.get(r)}
                tags = {t.strip().lower() for t in str(current.get(TAGS, "")).split(";")}
                tag = e.assess and settings.tag.lower() not in tags
                if changed or tag:
                    reassess = bool({DESCRIPTION, settings.criteria_field} & set(changed)) and \
                        devops_map.last_assessment(client.comments(e.id)) is not None
                    plan.actions.append(Action("update", key, e.id, type_name, changed, record.get("parent"), tag,
                                               item.get("rev"), reassess,
                                               {r: str(written.get(r, "")) for r in changed}, e.title))
        for c in e.children:
            visit(c, key, ref)

    for root in decomp.roots:
        visit(root, None, decomp.parent)
    present = {e.id for e in entries if e.id is not None}
    plan.gone = sorted(int(i) for i in evidence.get("files", {}).get(rel_path, {}) if int(i) not in present)

    for a in plan.actions:  # one dry run per action; only a create carries a parent link (an update never re-adds it, like the real write); a new entry under a new parent has none yet
        item = get_item(a.wid) if a.wid else None
        ops = ops_for(a, settings, item, with_parent=a.kind == "create" and isinstance(a.parent, int))
        try:
            if a.kind == "create":
                client.create_item(a.type_name, ops, validate_only=True)
            else:
                client.update_item(a.wid, ops, a.rev, validate_only=True)
        except DevopsError as e:
            raise ValueError(f"Boards rejected {a.key}: {e}") from None
    return plan


def checksum(plan: Plan) -> str:
    actions = [{k: v for k, v in asdict(a).items() if k not in ("rev", "old")} for a in plan.actions]
    conflicts = [{k: v for k, v in asdict(c).items() if k != "when"} for c in plan.conflicts]
    blob = json.dumps({"actions": actions, "conflicts": conflicts}, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:12]


def render(plan: Plan) -> str:
    out: "list[str]" = [devops_context.NOTICE, ""]  # the plan shows customer text
    creates = [a for a in plan.actions if a.kind == "create"]
    updates = [a for a in plan.actions if a.kind == "update"]
    titles = {a.key: a.title for a in creates if a.title}
    if creates:
        out.append("create:")
        for a in creates:
            parent = titles.get(a.parent, a.parent)
            under = f" under {'#' + str(parent) if isinstance(parent, int) else parent}" if parent else ""
            tag = " (+tag)" if a.add_tag else ""
            out.append(f"  {a.type_name}: {a.title or a.key}{under}{tag}")
    if updates:
        out.append("update:")
        for a in updates:
            note = "  assessed – reassessment needed" if a.reassess else ""
            out.append(f"  #{a.wid} {a.title or a.key}{note}")
            for ref, new in a.fields.items():
                out.append(f"    {ref}: {a.old.get(ref, '')} → {new}")
            if a.add_tag:
                out.append("    tag: add")
    if plan.conflicts:
        out.append("conflicts (field not written):")
        for c in plan.conflicts:
            out.append(f"  #{c.wid} {c.field}: changed by {c.by} at {c.when}: {c.old} → {c.new}")
    if plan.gone:
        out.append("not in the file any more (nothing is deleted):")
        out += [f"  #{i}" for i in plan.gone]
    if plan.warnings:
        out.append("warnings:")
        out += [f"  {w}" for w in plan.warnings]
    if not (creates or updates or plan.conflicts or plan.gone or plan.warnings):
        out.append("no changes")
    out.append(f"plan checksum: {checksum(plan)}")
    return "\n".join(out) + "\n"
