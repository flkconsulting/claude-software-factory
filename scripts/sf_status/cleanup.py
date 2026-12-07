"""Automatic cleanup at the end of a collect run: docker stacks of finished strands and old ryuk containers,
then images and build cache.

Only two kinds of container are ever removed: a compose stack whose project is `<project>-<short>` (or starts
with `<project>-<short>-`) of a strand whose last report is done/blocked, and testcontainers/ryuk containers
older than RYUK_HOURS. A stack belongs to the strand with the longest matching name; everything else stays.

Images: after the containers, tags named like a finished strand's stack and all but the highest `X.Y.Z-test.N`
of each (repository, X.Y.Z) are removed (`docker rmi`, never forced), then (if any image was removed) dangling images and
old build cache are pruned. Release tags, `probe`, `<none>` and every image a remaining container (also stopped) uses always stay.
"""
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import effects, events
from .collect import FINISHED
from .config import ServerConfig, find_workbench
from .projects import SYSTEM_STRAND, Project, _log

RYUK_HOURS = 2
RYUK_IMAGE = "testcontainers/ryuk"
KEEP_TAGS = frozenset({"probe"})
TEST_TAG_RE = re.compile(r"^(\d+\.\d+\.\d+)-test\.(\d+)$")


def _owner(compose: str, names: dict[str, str]) -> str | None:
    """Key of `names` (full stack names `<project>-<short>`) that owns the compose project: longest match."""
    hits = [k for k in names if compose == k or compose.startswith(k + "-")]
    return max(hits, key=len) if hits else None


def _is_ryuk(image: str) -> bool:
    """testcontainers/ryuk with or without registry prefix and tag; look-alikes (ryuk-tools/x) are not."""
    first = image.split("/", 1)[0]
    if "/" in image and ("." in first or ":" in first or first == "localhost"):
        image = image.split("/", 1)[1]
    return image == RYUK_IMAGE or image.startswith((RYUK_IMAGE + ":", RYUK_IMAGE + "@"))


def _older_than(created: str, now: datetime, hours: int) -> bool:
    try:
        made = datetime.strptime(created, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return False
    return now - made > timedelta(hours=hours)


def _competing(project: str, strands: dict[str, str], foreign: dict[str, str] | None) -> tuple[dict, dict]:
    names = {f"{project}-{short}": state for short, state in strands.items()}
    competing = dict(foreign or {})
    for key, state in names.items():  # same stack name in two projects: stays unless both are finished
        other = competing.get(key)
        competing[key] = state if other is None or other in FINISHED else other
    return names, competing


def in_use(images: list[dict], containers: list[dict]) -> set[str]:
    """IDs of images a container uses (by image id, repo:tag, repo with tag latest, or id prefix with or without
    `sha256:`). `image_id` is used only if present (`docker ps --format json` has no such field)."""
    used: set[str] = set()
    for cont in containers:
        ref = str(cont.get("image") or "").removeprefix("sha256:")  # a moved tag: docker ps shows the bare id
        cid = str(cont.get("image_id") or "")
        for im in images:
            iid = im["id"]
            bare = iid.removeprefix("sha256:")
            if (cid and cid == iid) or ref == f"{im['repo']}:{im['tag']}" \
                    or (ref == im["repo"] and im["tag"] == "latest") or (ref and bare.startswith(ref)):
                used.add(iid)
    return used


def _candidate(im: dict, used: set[str]) -> bool:
    return "<none>" not in (im["repo"], im["tag"]) and im["tag"] not in KEEP_TAGS and im["id"] not in used


def strand_image_plan(images: list[dict], used: set[str], project: str, strands: dict[str, str],
                      foreign: dict[str, str] | None = None) -> list[str]:
    """repo:tag of images whose tag is the stack name of a finished strand of this project."""
    names, competing = _competing(project, strands, foreign)
    out = []
    for im in images:
        if not _candidate(im, used):
            continue
        owner = _owner(im["tag"], competing)
        if owner is not None and owner in names and competing[owner] in FINISHED:
            out.append(f"{im['repo']}:{im['tag']}")
    return out


def test_image_plan(images: list[dict], used: set[str]) -> list[str]:
    """repo:tag of old `X.Y.Z-test.N` builds: per (repo, X.Y.Z) only the highest N stays."""
    groups: dict[tuple[str, str], list[tuple[int, dict]]] = {}
    for im in images:
        m = TEST_TAG_RE.match(im["tag"])
        if m and "<none>" not in (im["repo"], im["tag"]):
            groups.setdefault((im["repo"], m.group(1)), []).append((int(m.group(2)), im))
    out = []
    for members in groups.values():
        newest = max(n for n, _ in members)
        out += [f"{im['repo']}:{im['tag']}" for n, im in members if n != newest and _candidate(im, used)]
    return out


def plan(containers: list[dict], project: str, strands: dict[str, str], now: datetime,
         foreign: dict[str, str] | None = None) -> list[dict]:
    """The containers to remove. `strands` = {short: last report state or "running"} of this project;
    `foreign` = stack names `<project>-<short>` of other projects, which compete for the longest match."""
    names, competing = _competing(project, strands, foreign)
    remove = []
    for cont in containers:
        if _is_ryuk(str(cont.get("image") or "")):
            if _older_than(str(cont.get("created") or ""), now, RYUK_HOURS):
                remove.append(cont)
            continue
        compose = cont.get("project") or ""
        owner = _owner(compose, competing) if compose else None
        if owner is not None and owner in names and competing[owner] in FINISHED:
            remove.append(cont)
    return remove


def strand_states(state_dir: Path, project: str) -> dict[str, str]:
    """{short: state of the last report; "running" if the last event of the strand is a start or a follow-up delivery
    after its done/blocked report} of a project."""
    states: dict[str, str] = {}
    for e in events.read(state_dir, project)[0]:  # file order: the last start or report of a strand counts
        strand = e.get("strand")
        if not isinstance(strand, str):
            continue
        if e.get("kind") == "start":  # a finished short name may be started again
            states[strand] = "running"
        elif e.get("kind") == "report":
            states[strand] = str(e.get("state") or "running")
        elif e.get("kind") == "delivered" and states.get(strand) in FINISHED:
            # a follow-up reopens a finished strand; its own `IN PROGRESS` report line writes no event
            states[strand] = "running"
    states.pop(SYSTEM_STRAND, None)
    return states


def _clean_host(state_dir: Path, now: datetime, host_name: str, wb, scope: list[str],
                all_states: dict[str, dict[str, str]]) -> None:
    containers = effects.docker_ps(wb)
    if containers is None or not scope:
        return
    chosen: dict[str, str] = {}  # container id -> project that asked for it
    for project in scope:
        foreign = {f"{p}-{s}": st for p, states in all_states.items() if p != project for s, st in states.items()}
        for cont in plan(containers, project, all_states[project], now, foreign):
            chosen.setdefault(cont["id"], project)
    removed = 0
    if chosen:
        if not effects.docker_rm(list(chosen), wb):
            _log(state_dir, f"cleanup {host_name}: docker rm failed for {len(chosen)} containers")
            return
        removed = len(chosen)
    owner_project = next(iter(chosen.values())) if chosen else scope[0]
    gone = set(chosen)
    images = effects.docker_images(wb)
    n_images = 0
    if images is None:
        _log(state_dir, f"cleanup {host_name}: docker images failed")
    else:
        used = in_use(images, [x for x in containers if x["id"] not in gone])
        refs: list[str] = []
        for project in scope:
            foreign = {f"{p}-{s}": st for p, states in all_states.items() if p != project for s, st in states.items()}
            refs += strand_image_plan(images, used, project, all_states[project], foreign)
        refs += test_image_plan(images, used)
        refs = list(dict.fromkeys(refs))
        if refs:
            failed = 0
            for ref in refs:  # one by one: a single bad ref must not block the rest
                if effects.docker_rmi([ref], wb):
                    n_images += 1
                else:
                    failed += 1
            if failed:
                _log(state_dir, f"cleanup {host_name}: docker rmi failed for {failed} images")
            if n_images and not effects.docker_image_prune(wb):
                _log(state_dir, f"cleanup {host_name}: docker image prune failed")
    cache = effects.docker_builder_prune(wb)
    if cache is None:
        _log(state_dir, f"cleanup {host_name}: docker builder prune failed")
    parts = []
    if removed:
        parts.append(f"{removed} containers")
    if n_images:
        parts.append(f"{n_images} images")
    if cache and cache != "0B":
        parts.append(f"{cache} build cache")
    if not parts:
        return
    title = "cleaned " + ", ".join(parts) + f" on {host_name}"
    events.append(state_dir, owner_project, {
        "kind": "notice", "strand": SYSTEM_STRAND, "level": "info", "title": title,
        "text": f"Removed {', '.join(parts)} of finished strands, old test builds or old ryuk on {host_name}."}, now)


def run(cfg: ServerConfig, projects: list[Project], state_dir: Path, now: datetime, remote: dict) -> None:
    """Clean this server and every workbench whose export was read in this run. Never raises."""
    try:
        all_states = {p.name: strand_states(state_dir, p.name) for p in projects}
        targets = [(cfg.name, None, [p.name for p in projects])]
        for host, snap in sorted(remote.items()):
            wb = find_workbench(cfg, host)
            if wb is not None and snap.ok and wb.project in all_states:
                targets.append((host, wb, [wb.project]))
    except Exception as e:
        _log(state_dir, f"cleanup: {type(e).__name__}: {e}")
        return
    for host_name, wb, scope in targets:
        try:
            _clean_host(state_dir, now, host_name, wb, scope, all_states)
        except Exception as e:
            _log(state_dir, f"cleanup {host_name}: {type(e).__name__}: {e}")
