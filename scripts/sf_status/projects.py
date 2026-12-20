"""Project registry: <state>/projects.json, registration rules, path lookup."""
import json
import math
import os
import re
import subprocess
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import devops_settings, effects, events

NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
# state keys of markers/wake.json that a valid project name could equal (see wake.STATE_KEYS)
RESERVED_NAMES = ("rows", "seen")
SYSTEM_STRAND = "server"  # strand id used for registry events
TRAIN_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
TRAIN_KEYS = ("train", "train_day", "train_time", "train_tz", "train_skip")
TIME_RE = re.compile(r"([01][0-9]|2[0-3]):([0-5][0-9])", re.ASCII)  # use fullmatch
AZURE_GIT_HOSTS = ("dev.azure.com", "ssh.dev.azure.com")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
PORTS_RE = re.compile(r"(\d{1,5})-(\d{1,5})", re.ASCII)  # use fullmatch
SETTING_KEYS = ("docker_prefix", "ports", "budget_usd_day", "push_plan")
TICKET_SOURCES = ("manual", "azure-devops")
SOURCE_KEYS = ("ticket_source", "devops")
PLAN_KEYS = ("wave_plan",)


class ProjectError(Exception):
    pass


@dataclass
class Project:
    name: str
    title: str
    folder: str
    main_branch: str = "main"
    supervisor: bool = False
    approval_quote: str | None = None
    wave_plan: str = "planning/wave-plan.md"
    never_touch: list[str] = field(default_factory=list)
    train: bool = False
    train_day: str = "tue"
    train_time: str = "18:00"
    train_tz: str = "Europe/Berlin"
    train_skip: list[str] = field(default_factory=list)
    docker_prefix: str = ""
    ports: str = ""  # "A-B", the port range the project's containers may use
    budget_usd_day: float | None = None
    push_plan: bool = False  # push the planning repository after an approval, see plan_push
    ticket_source: str = "manual"  # manual | azure-devops
    devops: dict = field(default_factory=dict)  # settings of azure-devops, see devops_settings.parse


def _file(state_dir: Path) -> Path:
    return Path(state_dir) / "projects.json"


def _log(state_dir: Path, line: str) -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        with open(Path(state_dir) / "run.log", "a", encoding="utf-8") as f:
            f.write(f"{stamp} {line}\n")
    except OSError:
        pass


def _from_dict(d: dict) -> Project:
    if not isinstance(d, dict) or not events.valid_id(d.get("name")) or not isinstance(d.get("folder"), str):
        raise ValueError("every entry needs a valid name and a folder")
    known = Project.__dataclass_fields__
    p = Project(**{k: v for k, v in d.items() if k in known})
    if not isinstance(p.supervisor, bool):
        raise ValueError("supervisor must be true or false")
    if not isinstance(p.train, bool):
        raise ValueError("train must be true or false")
    if not isinstance(p.push_plan, bool):
        raise ValueError("push_plan must be true or false")
    for key in ("title", "main_branch", "wave_plan", "train_day", "train_time", "train_tz"):
        if not isinstance(getattr(p, key), str):
            raise ValueError(f"{key} must be a string")
    if not isinstance(p.never_touch, list):
        raise ValueError("never_touch must be a list")
    if not isinstance(p.train_skip, list) or not all(isinstance(x, str) for x in p.train_skip):
        raise ValueError("train_skip must be a list of strings")
    for key in ("docker_prefix", "ports"):
        if not isinstance(getattr(p, key), str):
            raise ValueError(f"{key} must be a string")
    if p.budget_usd_day is not None and (
            not isinstance(p.budget_usd_day, (int, float)) or isinstance(p.budget_usd_day, bool)):
        raise ValueError("budget_usd_day must be a number")
    if p.ticket_source not in TICKET_SOURCES:
        raise ValueError(f"ticket_source must be one of {', '.join(TICKET_SOURCES)}")
    if not isinstance(p.devops, dict):
        raise ValueError("devops must be an object")
    return p


def _read(state_dir: Path) -> tuple[list[Project], str | None]:
    """(projects, problem): problem is None when the file is fine or missing."""
    try:
        raw = _file(state_dir).read_text(encoding="utf-8")
    except FileNotFoundError:
        return [], None
    except (OSError, ValueError) as e:  # ValueError covers UnicodeDecodeError
        return [], str(e)
    try:
        data = json.loads(raw)
        if not isinstance(data, dict) or not isinstance(data.get("projects"), list):
            raise ValueError('top level must be {"projects": [...]}')
        items = [_from_dict(d) for d in data["projects"]]
    except (ValueError, TypeError) as e:
        return [], str(e)
    seen: set[str] = set()
    for p in items:
        if p.name in seen:
            return [], f"duplicate project name {p.name}"
        seen.add(p.name)
    return items, None


def load(state_dir: Path) -> list[Project]:
    """All registered projects; a missing file is empty, a broken one is empty plus a log line."""
    items, problem = _read(state_dir)
    if problem:
        _log(state_dir, f"projects.json unreadable, treated as empty: {problem}")
    return items


def load_strict(state_dir: Path) -> list[Project]:
    """Like load, but a file that exists and is broken raises ProjectError (for add/remove/list)."""
    items, problem = _read(state_dir)
    if problem:
        raise ProjectError(f"projects.json unreadable: {problem}")
    return items


def _save(state_dir: Path, items: list[Project]) -> None:
    target = _file(state_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"projects": [asdict(p) for p in items]}, ensure_ascii=False,
                              indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, target)


def _hooks_dir(folder: Path) -> Path:
    out = effects.git_config(folder, "core.hooksPath")
    if out:
        p = Path(out).expanduser()
        return p if p.is_absolute() else Path(folder) / p
    return Path(folder) / ".git" / "hooks"


def hooks_warnings(project: Project) -> list[str]:
    """Warnings for a customer-mode azure-devops project whose hooks folder lies outside the git directory."""
    if project.ticket_source != "azure-devops" or project.devops.get("mode", "customer") != "customer":
        return []
    folder = Path(project.folder)
    hooks = _hooks_dir(folder)
    from .devops_hooks import _git_common_dir
    try:
        common = _git_common_dir(folder)
    except (subprocess.CalledProcessError, OSError):
        return []  # not a git clone: add/set report that elsewhere
    if common in Path(os.path.realpath(hooks)).parents:
        return []
    try:
        text = (hooks / "pre-push").read_text(encoding="utf-8")
    except (OSError, ValueError):  # missing, unreadable or not text: the check cannot be shown to run
        text = ""
    if "devops hook pre-push" in text:
        return []
    return [f"hooks folder {hooks} lies outside the git directory (core.hooksPath); `devops hook install` will "
            "refuse it, so the internals filter does not run: add `sf-status devops hook pre-push` to its "
            "pre-push or remove core.hooksPath"]


def _runs_gitleaks(hook: Path) -> bool:
    try:
        return hook.is_file() and os.access(hook, os.X_OK) and "gitleaks" in hook.read_text(
            encoding="utf-8", errors="replace")
    except OSError:
        return False


def has_gitleaks_pre_push(folder: Path) -> bool:
    hooks = _hooks_dir(Path(folder))
    hook = hooks / "pre-push"
    try:
        text = hook.read_text(encoding="utf-8", errors="replace") if hook.is_file() else ""
        chained = "devops hook" in text and "pre-push.gitleaks" in text
    except OSError:
        return False
    if chained:  # the devops pre-push hands over to pre-push.gitleaks: that one must scan
        return os.access(hook, os.X_OK) and _runs_gitleaks(hooks / "pre-push.gitleaks")
    return _runs_gitleaks(hook)


def main_only(project: Project) -> bool:
    """Strands of the project run on the main server only: the access to Azure Repos lives there and nowhere else, so
    a workbench could neither fetch nor push. An azure-devops project whose code is hosted elsewhere (only the tickets
    are in Azure) may use workbenches. An origin that cannot be read counts as Azure."""
    if project.ticket_source != "azure-devops":
        return False
    r = effects.git(Path(project.folder), "remote", "get-url", "origin")
    url = r.stdout.strip().lower() if r is not None and r.returncode == 0 else ""
    host = re.sub(r"^(?:[a-z+]+://)?(?:[^@/]*@)?([^:/]*).*$", r"\1", url)
    return not host or host in AZURE_GIT_HOSTS or host.endswith(".visualstudio.com")


def check_train(p: Project) -> None:
    if p.train_day not in TRAIN_DAYS:
        raise ProjectError(f"train day must be one of {', '.join(TRAIN_DAYS)}")
    if not TIME_RE.fullmatch(p.train_time):
        raise ProjectError("train time must be HH:MM from 00:00 to 23:59")
    try:
        ZoneInfo(p.train_tz)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ProjectError(f"train time zone {p.train_tz!r} is unknown (or the system has no time zone data; "
                           "install tzdata)") from None
    for d in p.train_skip:
        try:
            if not DATE_RE.match(d):
                raise ValueError(d)
            date.fromisoformat(d)
        except ValueError:
            raise ProjectError(f"train skip date {d!r} must be a valid date YYYY-MM-DD") from None
    if p.train and not p.supervisor:
        raise ProjectError("train on needs supervisor yes (the supervisor asks the train question)")


def parse_ports(text: str) -> tuple[int, int]:
    """'A-B' as (A, B); 1024 <= A <= B <= 65535."""
    m = PORTS_RE.fullmatch(str(text).strip())
    if not m:
        raise ProjectError(f"ports {text!r}: use a range A-B, e.g. 9100-9199")
    low, high = int(m.group(1)), int(m.group(2))
    if low < 1024 or high > 65535 or low > high:
        raise ProjectError(f"ports {text!r}: range invalid (1024 to 65535, A at most B)")
    return low, high


def _prefix_collides(a: str, b: str) -> bool:
    return a == b or a.startswith(b + "-") or b.startswith(a + "-")


def check_settings(p: Project, others: list[Project]) -> None:
    """Docker prefix, port range and budget of p against the other registered projects."""
    if p.docker_prefix:
        if not NAME_RE.match(p.docker_prefix):
            raise ProjectError("docker prefix: only a-z, 0-9 and single hyphens (not at the start or end)")
        for o in others:
            if o.docker_prefix and _prefix_collides(p.docker_prefix, o.docker_prefix):
                raise ProjectError(f"docker prefix {p.docker_prefix!r} collides with {o.docker_prefix!r} "
                                   f"of project {o.name!r} (equal, or one starts with the other plus a hyphen)")
    if p.ports:
        low, high = parse_ports(p.ports)
        for o in others:
            if o.ports:
                try:
                    o_low, o_high = parse_ports(o.ports)
                except ProjectError:
                    continue
                if low <= o_high and o_low <= high:
                    raise ProjectError(f"ports {p.ports} overlap {o.ports} of project {o.name!r}")
    if p.budget_usd_day is not None and not (math.isfinite(p.budget_usd_day) and p.budget_usd_day > 0):
        raise ProjectError("budget must be a finite number above 0 (USD per day)")


def check_devops(p: Project) -> None:
    """With ticket source azure-devops the settings must be complete and safe (nothing is read from the credential)."""
    if p.ticket_source != "azure-devops":
        return
    if not p.devops:
        raise ProjectError("ticket source azure-devops needs devops settings (--devops-json <file>)")
    try:
        devops_settings.parse(p.devops, Path.home(), folder=Path(p.folder))
    except ValueError as e:
        raise ProjectError(str(e)) from None


def check_folder_root(folder: Path, root: Path) -> None:
    """The folder must lie below <root>/<company>, not be the root itself or outside it."""
    try:
        rel = Path(folder).relative_to(root)
    except ValueError:
        raise ProjectError(f"folder {folder} must lie under {root}/<company>/") from None
    if not rel.parts:
        raise ProjectError(f"folder {folder} is the root itself; it must lie under {root}/<company>/")


def check(project: Project, existing: list[Project]) -> None:
    if not NAME_RE.match(project.name):
        raise ProjectError("name: only a-z, 0-9 and single hyphens (not at the start or end)")
    if project.name in RESERVED_NAMES:
        raise ProjectError(f"name {project.name!r} is reserved (it would collide with a state key of the wake marker)")
    if any(p.name == project.name for p in existing):
        raise ProjectError(f"project {project.name!r} is already registered")
    if not project.title.strip():
        raise ProjectError("title must not be empty")
    folder = Path(project.folder)
    if not folder.is_absolute() or ".." in folder.parts:
        raise ProjectError("folder must be an absolute path without '..'")
    if not folder.is_dir():
        raise ProjectError(f"folder {project.folder} does not exist")
    for p in existing:
        if Path(p.folder) == folder:
            raise ProjectError(f"folder already belongs to project {p.name!r}")
    if not (folder / ".git").exists():
        raise ProjectError(f"folder {project.folder} is not a git repository")
    if project.supervisor and not (project.approval_quote or "").strip():
        raise ProjectError("supervisor yes needs the human approval quoted verbatim (--approval-quote)")
    check_train(project)
    check_settings(project, existing)
    check_devops(project)
    if not has_gitleaks_pre_push(folder):
        raise ProjectError("the repository has no executable pre-push hook containing gitleaks "
                           "(core.hooksPath or .git/hooks); copy templates/git-hooks/pre-push "
                           "from the plugin there and make it executable first")


def add(state_dir: Path, project: Project) -> None:
    items = load_strict(state_dir)
    check(project, items)
    _save(state_dir, items + [project])
    events.append(state_dir, project.name, {"kind": "project_added", "strand": SYSTEM_STRAND})


def update(state_dir: Path, name: str, changes: dict) -> Project:
    """Change the train, docker prefix, port range, budget, ticket source or wave plan of a registered project."""
    items = load_strict(state_dir)
    old = next((p for p in items if p.name == name), None)
    if old is None:
        raise ProjectError(f"project {name!r} is not registered")
    extra = set(changes) - set(TRAIN_KEYS) - set(SETTING_KEYS) - set(SOURCE_KEYS) - set(PLAN_KEYS)
    if extra:
        raise ProjectError(f"cannot change {', '.join(sorted(extra))}")
    if "wave_plan" in changes and not str(changes["wave_plan"]).strip():
        raise ProjectError("wave plan must not be empty")
    new = replace(old, **changes)
    check_train(new)
    check_settings(new, [p for p in items if p.name != name])
    if new.ticket_source not in TICKET_SOURCES:
        raise ProjectError(f"ticket source must be one of {', '.join(TICKET_SOURCES)}")
    check_devops(new)
    if new.push_plan and not old.push_plan:
        from . import plan_push  # imports this module
        reason = plan_push.check(new)
        if reason:
            raise ProjectError(f"push plan on: {reason}")
    _save(state_dir, [new if p.name == name else p for p in items])
    return new


def remove(state_dir: Path, name: str) -> None:
    items = load_strict(state_dir)
    if name not in [p.name for p in items]:
        raise ProjectError(f"project {name!r} is not registered")
    events.append(state_dir, name, {"kind": "project_removed", "strand": SYSTEM_STRAND})
    _save(state_dir, [p for p in items if p.name != name])


def project_for_path(items: list[Project], path: Path) -> str | None:
    """Project whose folder equals path, contains it, or is a worktree prefix 'folder-'."""
    target = str(path).rstrip("/")
    best: tuple[int, str] | None = None
    for p in items:
        folder = p.folder.rstrip("/")
        if target == folder or target.startswith(folder + "/") or target.startswith(folder + "-"):
            if best is None or len(folder) > best[0]:
                best = (len(folder), p.name)
    return best[1] if best else None


def strand_for_path(items: list[Project], path: Path) -> tuple[str, str] | None:
    """(project, short) when path is '<folder>-<short>' or below it and short is a valid id."""
    target = str(path).rstrip("/")
    best: tuple[int, str, str] | None = None
    for p in items:
        folder = p.folder.rstrip("/")
        if not target.startswith(folder + "-"):
            continue
        short = target[len(folder) + 1:].split("/", 1)[0]
        if events.valid_id(short) and (best is None or len(folder) > best[0]):
            best = (len(folder), p.name, short)
    return (best[1], best[2]) if best else None
