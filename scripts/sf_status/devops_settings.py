"""Azure DevOps settings of a project (Project.devops): parsing and validation, no network."""
import json
import os
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

AUTHS = ("service-principal", "pat", "azure-cli")
REPO_FILE = ".factory/devops.json"
DEFAULT_TYPE_MAP = {"epic": "Epic", "feature": "Feature", "story": "User Story"}
DEFAULT_CRITERIA_FIELD = "Microsoft.VSTS.Common.AcceptanceCriteria"
_CRITERIA_FIELD = re.compile(r"Microsoft\.VSTS\.Common\.AcceptanceCriteria|Custom\.[A-Za-z0-9_]+")
PAT_MAX_DAYS = 90

# Boards priority (1-4) -> rank, per work item kind (spec section 5)
DEFAULT_RANK_MAP = {
    "bug": {"1": "critical", "2": "high", "3": "normal", "4": "normal"},
    "feature": {"1": "high", "2": "high", "3": "normal", "4": "low"},
}
# Boards state -> state of the mirror; the states set by the factory itself are not mapped here
DEFAULT_STATE_MAP = {
    "New": "new",
    "Active": "planned",
    "Resolved": "in-train",
    "Closed": "shipped",
    "Removed": "rejected",
}

MODES = ("customer", "own-org")
# own-org: board states map 1:1 to the ticket states; rank from Priority (no priority 4 for bugs)
OWN_ORG_STATE_MAP = {
    "New": "new", "Assessed": "assessed", "Planned": "planned", "In Progress": "in-progress",
    "In Train": "in-train", "Shipped": "shipped", "Deferred": "deferred", "Rejected": "rejected",
}
OWN_ORG_RANK_MAP = {
    "bug": {"1": "critical", "2": "high", "3": "normal"},
    "feature": {"2": "high", "3": "normal", "4": "low"},
}


@dataclass(frozen=True)
class DevopsSettings:
    org: str
    project: str
    repo: str
    auth: str
    credential: Path
    tenant: str
    client_id: str
    owner_id: str
    customer_reviewer: str
    language: str
    tag: str
    interval_minutes: int
    pat_expires: str | None
    rank_map: dict = field(default_factory=lambda: {k: dict(v) for k, v in DEFAULT_RANK_MAP.items()})
    state_map: dict = field(default_factory=lambda: dict(DEFAULT_STATE_MAP))
    iteration_root: str = ""
    source_label: str = "Kunde A, Boards"
    mode: str = "customer"
    type_map: dict = field(default_factory=lambda: dict(DEFAULT_TYPE_MAP))
    criteria_field: str = DEFAULT_CRITERIA_FIELD

    @property
    def own_org(self) -> bool:
        return self.mode == "own-org"


def _text(d: dict, key: str, default: str | None = None) -> str:
    value = d.get(key, default)
    if value is None:
        raise ValueError(f"devops.{key} is required")
    if not isinstance(value, str) or (not value.strip() and default is None):
        raise ValueError(f"devops.{key} must be a non-empty string")
    return value


def _inside(path: Path, folder: Path) -> bool:
    try:
        Path(os.path.realpath(path)).relative_to(os.path.realpath(folder))
        return True
    except ValueError:
        return False


def parse(d: dict, home: Path, folder: Path | None = None, today: date | None = None) -> DevopsSettings:
    """Validate a devops dict; ValueError names the field. Does not read the credential's content."""
    if not isinstance(d, dict):
        raise ValueError("devops settings must be an object")
    mode_name = d.get("mode", "customer")
    if mode_name not in MODES:
        raise ValueError(f"devops.mode must be one of {', '.join(MODES)}")
    auth = d.get("auth", "service-principal")
    if auth not in AUTHS:
        raise ValueError(f"devops.auth must be one of {', '.join(AUTHS)}")
    if auth == "azure-cli":
        cred = Path()
    else:
        cred_text = _text(d, "credential")
        cred = Path(cred_text)
        if cred_text == "~" or cred_text.startswith("~/"):
            cred = Path(home) / cred_text[2:]
        if not cred.is_absolute():
            raise ValueError("devops.credential must be an absolute path (or start with ~/)")
        if folder is not None and _inside(cred, Path(folder)):
            raise ValueError("devops.credential must lie outside the project folder (the repository)")
        try:
            mode = cred.stat().st_mode & 0o777
        except OSError:
            raise ValueError(f"devops.credential {cred} is not readable") from None
        if mode != 0o600:
            raise ValueError(f"devops.credential {cred} must have mode 600, not {mode:o}")
    type_map = d["type_map"] if "type_map" in d else dict(DEFAULT_TYPE_MAP)
    if not isinstance(type_map, dict):
        raise ValueError("devops.type_map must be an object")
    for key, value in type_map.items():
        if key not in DEFAULT_TYPE_MAP:
            raise ValueError(f"devops.type_map keys must be {', '.join(DEFAULT_TYPE_MAP)}")
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"devops.type_map.{key} must be a non-empty string")
    type_map = {**DEFAULT_TYPE_MAP, **type_map}
    interval = d.get("interval_minutes", 10)
    if not isinstance(interval, int) or isinstance(interval, bool) or interval < 1:
        raise ValueError("devops.interval_minutes must be a whole number of at least 1")
    pat_expires = d.get("pat_expires")
    if auth == "pat":
        if not isinstance(pat_expires, str):
            raise ValueError("devops.pat_expires (YYYY-MM-DD) is required with auth pat")
        try:
            expires = date.fromisoformat(pat_expires)
        except ValueError:
            raise ValueError("devops.pat_expires must be a valid date YYYY-MM-DD") from None
        if expires > (today or date.today()) + timedelta(days=PAT_MAX_DAYS):
            raise ValueError(f"devops.pat_expires must be at most {PAT_MAX_DAYS} days ahead")
    elif pat_expires is not None and not isinstance(pat_expires, str):
        raise ValueError("devops.pat_expires must be a string")
    default_ranks, default_states = (
        (OWN_ORG_RANK_MAP, OWN_ORG_STATE_MAP) if mode_name == "own-org" else (DEFAULT_RANK_MAP, DEFAULT_STATE_MAP))
    rank_map = d["rank_map"] if "rank_map" in d else {k: dict(v) for k, v in default_ranks.items()}
    state_map = d["state_map"] if "state_map" in d else dict(default_states)
    if not isinstance(rank_map, dict):
        raise ValueError("devops.rank_map must be an object")
    if not isinstance(state_map, dict):
        raise ValueError("devops.state_map must be an object")
    tenant = _text(d, "tenant", "")
    client_id = _text(d, "client_id", "")
    if auth == "service-principal":
        for name, value in (("tenant", tenant), ("client_id", client_id)):
            if not value.strip():
                raise ValueError(f"devops.{name} is required with auth service-principal")
    criteria_field = _text(d, "criteria_field", DEFAULT_CRITERIA_FIELD)
    if criteria_field and not _CRITERIA_FIELD.fullmatch(criteria_field):
        raise ValueError("devops.criteria_field must be Microsoft.VSTS.Common.AcceptanceCriteria or Custom.<name>")
    return DevopsSettings(
        org=_text(d, "org"), project=_text(d, "project"), repo=_text(d, "repo"), auth=auth,
        credential=cred, tenant=tenant, client_id=client_id,
        owner_id=_text(d, "owner_id"), customer_reviewer=_text(d, "customer_reviewer", ""),
        language=_text(d, "language", "de"), tag=_text(d, "tag", "FLK-bewerten"),
        interval_minutes=interval, pat_expires=pat_expires, rank_map=rank_map, state_map=state_map,
        iteration_root=_text(d, "iteration_root", ""), source_label=_text(d, "source_label", "Kunde A, Boards"),
        mode=mode_name, type_map=type_map, criteria_field=criteria_field)


def read_repo_data(folder: Path, missing_ok: bool = False) -> dict:
    """Content of .factory/devops.json (read once) with repo defaulting to project; ValueError names the file."""
    try:
        text = (Path(folder) / REPO_FILE).read_text(encoding="utf-8")
    except FileNotFoundError:
        if missing_ok:
            return {}
        raise ValueError(f"{REPO_FILE} is missing") from None
    except OSError:
        raise ValueError(f"{REPO_FILE} cannot be read") from None
    try:
        data = json.loads(text)
    except ValueError:
        raise ValueError(f"{REPO_FILE} is not valid JSON") from None
    if not isinstance(data, dict):
        raise ValueError(f"{REPO_FILE} must contain an object")
    if "repo" not in data and isinstance(data.get("project"), str):
        data = {**data, "repo": data["project"]}
    return data


def load_repo(folder: Path) -> DevopsSettings:
    """Project settings from .factory/devops.json in the repository; sign-in is always the Azure CLI."""
    data = read_repo_data(folder)
    if data.get("auth", "azure-cli") != "azure-cli":
        raise ValueError("devops.auth in .factory/devops.json must be azure-cli")
    return parse({**data, "auth": "azure-cli"}, Path.home(), folder=Path(folder))
