"""Writing step of the phone page: heartbeat, delta, asset upload and failure handling.

The only caller of `claude` for writing; every call goes through `claude.invoke`. A failure only
ever becomes a notice (level warning, strand server); nothing here raises out of `run`.
"""
from __future__ import annotations

import json
import shutil
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from .. import events, review as review_mod
from ..projects import Project
from . import claude, target as target_mod
from .config import PageConfig, page_dir

GROUP_MAX = 50
COLLECTIONS_MAX = 3  # 3 db_list + 1 db_write + the answer = 5 of 6 turns, one left for a nextCursor page
UPLOAD_MAX = 10
FAIL_LIMIT = 3
REPAIR_MAX = 2  # repeats of a write whose data did not match the order
PAUSE = timedelta(minutes=30)
NOTICE_TITLE = "Seite nicht beschreibbar"
NOTICE_TEXT_MAX = 300
MACHINE_THROTTLE_S = 360  # board/machines follows a coarse change at most this often


# what belongs to one page; a new slug starts without it (`seen` stays, `page baseline` covers a page with answers)
SLUG_BOUND = ("written", "written_hash", "assets", "write_fail", "pause_until", "read_fail", "read_pause_until",
              "machine_trigger", "machine_write")


def state_path(state_dir: Path) -> Path:
    return page_dir(state_dir) / "state.json"


def load_state(state_dir: Path, slug: str) -> tuple[dict, bool]:
    """(state.json for the page `slug`, whether the state of another or an unnamed page was dropped). Never writes."""
    st = events.load_json(state_path(Path(state_dir)))
    if st.get("slug") == slug:
        return st, False
    for k in SLUG_BOUND:
        st.pop(k, None)
    st["slug"] = slug
    return st, True


def notice_project(items: list[Project]) -> str | None:
    """First supervisor project (by name), else the first project, else None."""
    ordered = sorted(items, key=lambda p: p.name)
    return next((p.name for p in ordered if p.supervisor), ordered[0].name if ordered else None)


def notify(state_dir: Path, items: list[Project], title: str, text: str, now: datetime) -> None:
    """Warning notice on strand server; without a project only calls.jsonl gets a line."""
    text = text[:NOTICE_TEXT_MAX]
    project = notice_project(items)
    if project is None:
        claude.log_call(state_dir, "notice", False, f"{title}: {text}", 0)
        return
    try:
        events.append(state_dir, project, {"kind": "notice", "strand": "server", "level": "warning",
                                           "title": title, "text": text}, now)
    except (OSError, ValueError) as e:
        claude.log_call(state_dir, "notice", False, f"notice not written: {e}", 0)


def _save(state_dir: Path, st: dict) -> None:
    try:
        events.save_json(state_path(state_dir), st)
    except OSError as e:
        claude.log_call(state_dir, "state", False, f"state.json not written: {e.strerror or e}", 0)


def _num(value) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def _reason(res: claude.Result) -> str:
    so = res.structured
    if so is None:
        return "no usable answer from claude"
    return str(so.get("reason") or "")


def _call(cfg: PageConfig, state_dir: Path, mode: str, data: dict, schema: dict,
          n_ops: int | None = None, read_files=(), cwd: Path | None = None) -> claude.Result:
    prompt = claude.build_prompt(mode, cfg.slug, data)
    res = claude.invoke(prompt, mode=mode, model=cfg.model, schema=schema, cwd=cwd or page_dir(state_dir),
                        read_files=read_files)
    claude.save_limits(state_dir, res.limits)
    so = res.structured
    ok = bool(so) and so.get("result") == "ok" and res.denied == 0
    reason = "" if ok else (_reason(res) or ("tool call denied" if res.denied else "result is not ok"))
    claude.log_call(state_dir, mode, ok, reason, res.denied, {"n": n_ops} if n_ops else None)
    return res


def _group_ok(res: claude.Result, group: list[dict]) -> tuple[bool, str]:
    so = res.structured
    if so is None or so.get("result") != "ok":
        return False, _reason(res) or "result is not ok"
    if res.denied:
        return False, f"{res.denied} tool call(s) denied"
    written = so.get("written")
    low = sum(1 for o in group if o["op"] != "delete")
    if isinstance(written, bool) or not isinstance(written, int) or not low <= written <= len(group):
        return False, f"unexpected count written={written!r} for {len(group)} ops"
    return True, ""


def _same(a, b) -> bool:
    """Equal JSON values; true and 1 differ, 5 and 5.0 do not."""
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, dict):
        return isinstance(b, dict) and a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return isinstance(b, list) and len(a) == len(b) and all(map(_same, a, b))
    return a == b


def _wrong(group: list[dict], writes: list[dict] | None, docs: dict[str, dict]) -> tuple[list[str], list[str]]:
    """(paths whose sent data differs from the order, paths that got a page field) of one inline write.

    board/* is left out: it is rewritten with every heartbeat and the model often miscopies its long lists.
    A repeated `open` is fine when it has the right value."""
    if writes is None:
        return [], []
    sent = {w.get("path"): w.get("data") for w in writes if w.get("op") != "delete"}
    wrong, tainted = [], []
    for o in group:
        path = o["path"]
        if o["op"] == "delete" or path.startswith("board/"):
            continue
        data = sent.get(path)
        if not isinstance(data, dict):
            wrong.append(path)
            continue
        if data.keys() & target_mod.PAGE_FIELDS:
            tainted.append(path)
        want = claude.strip_markers(o["data"])
        if "open" in data and "open" not in want and "open" in docs.get(path, {}):
            want = {**want, "open": docs[path]["open"]}
        if not _same(want, data):
            wrong.append(path)
    return wrong, tainted


def _send(cfg: PageConfig, state_dir: Path, group: list[dict], docs: dict[str, dict]) -> tuple[bool, str]:
    """Write one group and compare the real call with the order; differing documents are sent again."""
    if cfg.write_via == "files" and group[0]["op"] != "delete":
        return _send_files(cfg, state_dir, group)
    retried = False
    repairs = 0
    while True:
        data = {"collections": sorted({o["path"].split("/", 1)[0] for o in group}), "ops": group}
        res = _call(cfg, state_dir, "write", data, claude.SCHEMA_WRITE, len(group))
        ok, reason = _group_ok(res, group)
        if not ok:
            if retried or "version_mismatch" not in reason:
                return ok, reason
            retried = True
            continue
        wrong, tainted = _wrong(group, res.writes, docs)
        if not wrong and not tainted:
            return True, ""
        names = ", ".join(sorted({*wrong, *tainted}))
        claude.log_call(state_dir, "verify", False, f"written differently than ordered: {names}", 0)
        if tainted:  # an invented answer or decision must never be read back as the human's
            drop = [{"op": "delete", "path": p} for p in tainted]
            done, why = _send(cfg, state_dir, drop, docs)
            if not done:
                return False, f"page field written by the model and not removed: {', '.join(tainted)} ({why})"
        if repairs == REPAIR_MAX:
            return False, f"written differently than ordered: {names}"
        repairs += 1
        # whole documents: the wrong write may have changed any field, `open` included
        group = [{**o, "data": {**o["data"], **{k: v for k, v in docs.get(o["path"], {}).items()
                                                if k not in target_mod.PAGE_FIELDS}}}
                 for o in group if o["path"] in wrong or o["path"] in tainted]


def _send_files(cfg: PageConfig, state_dir: Path, group: list[dict]) -> tuple[bool, str]:
    """Write one group with db_write_files: the data goes from files, the model only passes the paths on."""
    folder = Path(tempfile.mkdtemp(prefix="sf-page-"))
    try:
        files = []
        for o in group:
            file = folder / (o["path"].replace("/", "--") + ".json")
            file.write_text(json.dumps(o["data"], sort_keys=True, ensure_ascii=False), encoding="utf-8")
            files.append({"op": o["op"], "path": o["path"], "file_path": str(file)})
        data = {"collections": sorted({o["path"].split("/", 1)[0] for o in group}), "files": files}
        want = {f["path"]: f["file_path"] for f in files}
        ok, reason = False, ""
        for _ in (1, 2):
            res = _call(cfg, state_dir, "write_files", data, claude.SCHEMA_WRITE, len(group),
                        read_files=tuple(want.values()), cwd=folder)
            ok, reason = _group_ok(res, group)
            if ok and res.writes is not None and {w.get("path"): w.get("file_path") for w in res.writes} != want:
                ok, reason = False, "files were written to other documents than ordered"
                claude.log_call(state_dir, "verify", False, reason, 0)
                continue
            if ok or "version_mismatch" not in reason:
                break
        return ok, reason
    except (OSError, ValueError) as e:
        return False, f"files not staged: {e}"
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _chunks(part: list[dict]) -> list[list[dict]]:
    """At most GROUP_MAX ops and COLLECTIONS_MAX collections per call (one db_list each fits the turn budget)."""
    out: list[list[dict]] = []
    for o in part:
        col = o["path"].split("/", 1)[0]
        if out and len(out[-1]) < GROUP_MAX and (
                col in {x["path"].split("/", 1)[0] for x in out[-1]}
                or len({x["path"].split("/", 1)[0] for x in out[-1]}) < COLLECTIONS_MAX):
            out[-1].append(o)
        else:
            out.append([o])
    return out


def _groups(all_ops: list[dict]) -> list[list[dict]]:
    sets = [o for o in all_ops if o["op"] != "delete"]
    dels = [o for o in all_ops if o["op"] == "delete"]
    return _chunks(sets) + _chunks(dels)


def _missing_images(state_dir: Path, items: list[Project], t: target_mod.Target, assets: dict) -> list[dict]:
    """Images of open reviews without an asset id: {sha256, path, name} (verified PNGs only)."""
    files: list[dict] = []
    seen: set[str] = set()
    for path in sorted(t.index):
        kind, project, strand, extra = t.index[path]
        if kind != "review" or not t.docs[path].get("open"):
            continue
        req = None
        for e in events.read(state_dir, project)[0]:
            if e.get("kind") == "review_request" and e.get("strand") == strand:
                req = e
        if req is None:
            continue
        for image in req.get("images", []):
            sha, name = image.get("sha256"), image.get("name")
            if not isinstance(sha, str) or sha in assets or sha in seen:
                continue
            try:
                data = review_mod.image_bytes(state_dir, project, strand, req["round"], name)
                if len(data) > review_mod.MAX_BYTES:
                    raise ValueError("image is larger than 5 MB")
            except (ValueError, KeyError) as e:
                claude.log_call(state_dir, "upload", False, f"image {project}/{strand}/{name} skipped: {e}", 0)
                continue
            seen.add(sha)
            files.append({"sha256": sha, "path": str(review_mod.round_dir(state_dir, project, strand, req["round"]) / name),
                          "name": name})
    return files


def _upload(cfg: PageConfig, state_dir: Path, items: list[Project], t: target_mod.Target, st: dict) -> None:
    """One upload run for at most 10 missing images; only requested hashes are accepted."""
    assets = st.setdefault("assets", {})
    files = _missing_images(state_dir, items, t, assets)[:UPLOAD_MAX]
    if not files:
        return
    try:
        with claude.staged([f["path"] for f in files]) as (folder, copies):
            sent = [{**f, "path": c} for f, c in zip(files, copies)]
            res = _call(cfg, state_dir, "upload", {"files": sent}, claude.SCHEMA_UPLOAD,
                        read_files=tuple(copies), cwd=folder)
    except OSError as e:  # no temp folder or an image vanished: the delta still goes out
        claude.log_call(state_dir, "upload", False, f"images not staged: {e.strerror or e}", 0)
        return
    so = res.structured
    if not so or so.get("result") != "ok" or res.denied:
        return
    requested = {f["sha256"] for f in files}
    for u in so.get("uploaded", []):
        if isinstance(u, dict) and u.get("sha256") in requested and isinstance(u.get("opaque_id"), str) and u["opaque_id"]:
            assets[u["sha256"]] = u["opaque_id"]


def _fail(cfg: PageConfig, state_dir: Path, items: list[Project], st: dict, h: str, reason: str,
          now: datetime) -> str:
    fail = st.get("write_fail") if isinstance(st.get("write_fail"), dict) else {}
    n = int(_num(fail.get("n"))) + 1 if fail.get("hash") == h else 1
    notified = bool(fail.get("notified"))
    if n >= FAIL_LIMIT or notified:  # a notified series pauses after every failed try
        st["pause_until"] = (now + PAUSE).timestamp()
        if not notified:
            notify(state_dir, items, NOTICE_TITLE,
                   f"Die Seite laesst sich nicht beschreiben ({n} Fehlversuche, danach 30 Minuten Pause): {reason}", now)
            notified = True
    st["write_fail"] = {"hash": h, "n": n, "notified": notified}
    return f"page write: failed ({reason[:80]})"


def run(cfg: PageConfig, state_dir: Path, items: list[Project], state, now: datetime, dry_run: bool = False) -> str:
    if not cfg.enabled:
        return ""
    state_dir = Path(state_dir)
    st, rebound = load_state(state_dir, cfg.slug)
    if rebound and not dry_run:
        _save(state_dir, st)  # target.build reads the asset ids from state.json
    t = target_mod.build(state_dir, items, state, now)
    written = st.get("written") if isinstance(st.get("written"), dict) else {}
    ts = now.timestamp()
    changed = t.hash != st.get("written_hash")
    due = ts - _num(st.get("last_write")) >= cfg.write_minutes * 60
    machine_due = bool(t.trigger) and t.trigger != st.get("machine_trigger") \
        and ts - _num(st.get("machine_write")) >= MACHINE_THROTTLE_S
    heartbeat = not changed
    if dry_run:
        if not changed and not due and not machine_due:
            return "would write: 0 ops (current)"
        to_set, to_del = target_mod.delta(t, written, heartbeat)
        return f"would write: {len(target_mod.ops(to_set, to_del, written))} ops ({'heartbeat' if heartbeat else 'delta' if written else 'full'})"
    if ts < _num(st.get("pause_until")):
        return "page write: pause"
    if not changed and not due and not machine_due:
        return "page write: current"
    if changed:
        _upload(cfg, state_dir, items, t, st)
        _save(state_dir, st)  # the rebuild reads the asset ids from state.json
        t = target_mod.build(state_dir, items, state, now)
        changed = t.hash != st.get("written_hash")
        heartbeat = not changed
    to_set, to_del = target_mod.delta(t, written, heartbeat)
    all_ops = target_mod.ops(to_set, to_del, written)
    kept = dict(written)
    result = ""
    for group in _groups(all_ops):
        ok, reason = _send(cfg, state_dir, group, {p: target_mod._with_volatile(t, p) for p in t.docs})
        if not ok:
            result = _fail(cfg, state_dir, items, st, t.hash, reason, now)
            break
        for o in group:
            if o["op"] == "delete":
                kept.pop(o["path"], None)
            elif not heartbeat:
                kept[o["path"]] = t.docs[o["path"]]
    else:
        if not heartbeat:
            kept = dict(t.docs)
            st["written_hash"] = t.hash
        st["last_write"] = ts
        st["machine_trigger"] = t.trigger
        st["machine_write"] = ts
        st.pop("write_fail", None)
        st.pop("pause_until", None)
        result = f"page write: {'heartbeat' if heartbeat else f'{len(all_ops)} ops (delta)'}"
    if not heartbeat:
        st["written"] = kept
    _save(state_dir, st)
    return result
