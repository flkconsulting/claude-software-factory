"""Apply a shown plan: create and change work items from the owner's own terminal, never from an agent."""
from dataclasses import dataclass, field
from pathlib import Path

from . import devops_guard, devops_map, devops_plan, devops_zerlegung
from .devops_client import DevopsError, RevisionConflict, parent_op


class ApplyError(Exception):
    pass


@dataclass
class ApplyResult:
    created: "list[int]" = field(default_factory=list)
    updated: "list[int]" = field(default_factory=list)
    skipped: "list[str]" = field(default_factory=list)
    reassess: "list[int]" = field(default_factory=list)


def confirm(stdin, stdout, question: str) -> bool:
    """True only on a real terminal (both ends) and the answer `ja`."""
    try:
        if not (stdin.isatty() and stdout.isatty()):
            return False
    except (AttributeError, ValueError):
        return False
    stdout.write(question)
    stdout.flush()
    return stdin.readline().strip() == "ja"


def _record_write(repo: Path, rel_path: str, wid: int, rev, written: dict, parent) -> None:
    evidence = devops_zerlegung.load_evidence(repo)
    files = evidence["files"].setdefault(rel_path, {})
    old = files.get(str(wid), {})
    revs = list(old.get("revs", []))
    if isinstance(rev, int):
        revs.append(rev)
    files[str(wid)] = {"rev": rev if isinstance(rev, int) else old.get("rev"), "revs": revs,
                       "written": {**old.get("written", {}), **written},
                       "parent": parent if parent is not None else old.get("parent")}
    devops_zerlegung.save_evidence(repo, evidence)


def apply(repo: Path, rel_path: str, expected: str, client, settings, overwrite: "set[tuple[int, str]]",
          confirm) -> ApplyResult:
    repo = Path(repo)
    if settings.auth != "azure-cli":
        raise ApplyError("apply needs the owner's own sign-in (auth azure-cli)")
    path = repo / rel_path
    try:
        decomp = devops_zerlegung.parse(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, devops_zerlegung.ZerlegungError) as e:
        raise ApplyError(f"cannot use {rel_path}: {e}") from None
    evidence = devops_zerlegung.load_evidence(repo)
    plan = devops_plan.compute(rel_path, decomp, evidence, client, settings)
    if devops_plan.checksum(plan) != expected:
        raise ApplyError("plan changed since it was shown; run plan again")

    managed = devops_plan.managed_fields(settings)
    entries = list(devops_plan.walk(decomp.roots))
    by_id = {e.id: e for e in entries if e.id is not None}
    new_entries = [e for e in entries if e.id is None]
    actions = list(plan.actions)
    creates = [a for a in actions if a.kind == "create"]
    if len(creates) != len(new_entries):
        raise ApplyError("plan and file do not match; run plan again")

    # overwrite: only a field shown as a conflict; the wanted value joins the action of its item
    overwritten: "dict[int, dict[str, str]]" = {}
    shown = {(c.wid, c.field) for c in plan.conflicts}
    for wid, ref in sorted(overwrite):
        if (wid, ref) not in shown:
            raise ApplyError(f"#{wid} {ref} is not a conflict in the plan")
        want = devops_plan.wanted_fields(by_id[wid], settings).get(ref)
        if want is None:
            raise ApplyError(f"#{wid} {ref}: the file has no text for this field")
        overwritten.setdefault(wid, {})[ref] = want
    for wid, extra in overwritten.items():
        own = next((a for a in actions if a.kind == "update" and a.wid == wid), None)
        if own is None:
            item = client.work_item(wid) or {}
            own = devops_plan.Action("update", "", wid, "", {}, None, False, item.get("rev"),
                                     False)
            actions.append(own)
        own.fields = {**own.fields, **extra}
        if {devops_plan.DESCRIPTION, settings.criteria_field} & set(extra) and \
                devops_map.last_assessment(client.comments(wid)) is not None:
            own.reassess = True

    # nothing leaves this machine if a field carries internals (before the first write)
    sources = {id(a): None for a in actions}
    for a, e in zip(creates, new_entries):
        sources[id(a)] = e
    for a in actions:
        texts = list(a.fields.values())
        e = sources[id(a)] or by_id.get(a.wid)
        if e is not None:
            texts += [e.title, e.description, e.criteria]
        for text in texts:
            reasons = devops_guard.check_file_internals(text)
            if reasons:
                raise ApplyError(f"{a.key or '#' + str(a.wid)}: {reasons[0]}; nothing was written")

    if not confirm(devops_plan.render(plan) + "Apply this plan? Type ja: "):
        return ApplyResult()
    for wid, ref in sorted(overwrite):
        if not confirm(f"Overwrite #{wid} {ref} with the file's text (the customer's change is lost)? Type ja: "):
            return ApplyResult()

    result = ApplyResult()
    ids: "dict[str, int]" = {}
    new_by_action = {id(a): e for a, e in zip(creates, new_entries)}
    for a in actions:
        if a.kind == "create":
            parent = ids.get(a.parent) if isinstance(a.parent, str) else a.parent
            if isinstance(a.parent, str) and not parent:
                raise ApplyError(f"{a.key}: its parent was not created; nothing more was written, run plan again")
            ops = devops_plan.ops_for(a, settings, None, with_parent=False)
            if parent:
                ops.append(parent_op(settings.org, parent))
            made = client.create_item(a.type_name, ops)
            wid = int(made["id"])
            ids[a.key] = wid
            e = new_by_action[id(a)]
            path.write_text(devops_zerlegung.set_id(path.read_text(encoding="utf-8"), e.line, wid),
                            encoding="utf-8")
            _record_write(repo, rel_path, wid, made.get("rev"), dict(a.fields), parent)
            result.created.append(wid)
            continue
        _update(repo, rel_path, a, client, settings, managed, set(overwritten.get(a.wid, {})), result)
    return result


def _update(repo, rel_path, a, client, settings, managed, forced: set, result: ApplyResult) -> None:
    item = client.work_item(a.wid)
    if item is None:
        result.skipped.append(f"#{a.wid}: not visible")
        return
    rev = a.rev
    for attempt in (1, 2):
        ops = devops_plan.ops_for(a, settings, item, with_parent=False)
        if not ops:
            return
        try:
            done = client.update_item(a.wid, ops, rev)
            break
        except RevisionConflict:
            if attempt == 2:
                result.skipped.append(f"#{a.wid}: changed again while writing; run plan again")
                return
            item = client.work_item(a.wid)
            if item is None:
                result.skipped.append(f"#{a.wid}: not visible")
                return
            record = devops_plan._evidence_record(devops_zerlegung.load_evidence(repo), rel_path, a.wid) or {}
            clash = [c.field for c in devops_plan.find_conflicts(client, a.wid, record, managed)
                     if c.field in a.fields and c.field not in forced]
            if clash:
                result.skipped.append(f"#{a.wid}: {', '.join(clash)} changed meanwhile; run plan again")
                return
            rev = item.get("rev")
    new_rev = done.get("rev") if isinstance(done, dict) else None
    _record_write(repo, rel_path, a.wid, new_rev, dict(a.fields), None)
    result.updated.append(a.wid)
    if a.reassess:
        result.reassess.append(a.wid)
