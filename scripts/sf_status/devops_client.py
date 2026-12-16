"""Azure DevOps REST adapter (urllib only). Writes only: new comment, PR create/publish, thread reply.
Own-org mode adds exactly two more writes: create a work item (state left to the board) and set
System.State to "In Progress" or "In Train". Never IterationPath, never other states or fields.

Errors name method, path and HTTP status only; no header, token or body ever lands in a message.
"""
import base64
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, Protocol

from .devops_settings import DevopsSettings

API_VERSION = "7.1"
COMMENTS_API_VERSION = "7.1-preview.4"  # probed: the comments endpoint only answers with the preview version
TIMEOUT_SECONDS = 30
MAX_RETRIES = 2
BATCH = 200
DEFAULT_TARGET = "main"


class DevopsError(Exception):
    """Failed call; text holds only the call and the HTTP status. `status` carries the HTTP status when there was one."""

    def __init__(self, message: str = "", status: int | None = None):
        super().__init__(message)
        self.status = status


class RevisionConflict(DevopsError):
    """PATCH with `test /rev` failed: the work item changed since it was read (HTTP 412, VS403351)."""


REV_CONFLICT_STATUS = 412
REV_CONFLICT_MARKER = b"VS403351"


class Transport(Protocol):
    def request(self, method: str, url: str, headers: dict[str, str], body: bytes | None,
                timeout: float) -> tuple[int, bytes]:
        """Return (status, body). For status 429 the body is the Retry-After seconds as text."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: the Authorization header must not travel to another host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class UrllibTransport:
    def __init__(self):
        self._opener = urllib.request.build_opener(_NoRedirect)

    def request(self, method, url, headers, body, timeout):
        req = urllib.request.Request(url, method=method, data=body, headers=headers)
        try:
            with self._opener.open(req, timeout=timeout) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            if e.code == 429:
                return 429, (e.headers.get("Retry-After") or "").encode()
            if e.code == REV_CONFLICT_STATUS:  # body is needed to tell a stale revision from other 412s
                return e.code, e.read()
            return e.code, b""
        except urllib.error.URLError as e:
            if isinstance(e.reason, TimeoutError):
                raise TimeoutError("timed out") from None
            raise DevopsError(f"{method} {urllib.parse.urlsplit(url).path}: network error") from None
        except TimeoutError:
            raise
        except OSError:  # ssl.SSLError, ConnectionResetError, ...
            raise DevopsError(f"{method} {urllib.parse.urlsplit(url).path}: network error") from None


def _quote(value: str) -> str:
    return urllib.parse.quote(value, safe="")


def _wiql_text(value: str) -> str:
    return value.replace("'", "''")


def parent_op(org: str, wid: int) -> dict:
    """JSON-patch op linking the item being written to parent `wid`."""
    return {"op": "add", "path": "/relations/-", "value": {
        "rel": "System.LinkTypes.Hierarchy-Reverse",
        "url": f"https://dev.azure.com/{org}/_apis/wit/workItems/{int(wid)}"}}


class DevopsClient:
    def __init__(self, settings: DevopsSettings, token: Callable[[], str], transport: Transport,
                 sleep: Callable[[float], None] = time.sleep):
        self.s = settings
        self._token = token
        self._transport = transport
        self._sleep = sleep

    # --- plumbing ---
    def _url(self, path: str, api: str = API_VERSION, query: dict | None = None) -> str:
        """Central URL builder: https://dev.azure.com/<org>/<project>/_apis/<path>?api-version=..."""
        q = "&".join([f"{k}={v}" for k, v in (query or {}).items()] + [f"api-version={api}"])
        return f"https://dev.azure.com/{_quote(self.s.org)}/{_quote(self.s.project)}/_apis/{path}?{q}"

    def _auth(self) -> str:
        secret = self._token()
        if self.s.auth == "pat":
            return "Basic " + base64.b64encode(f":{secret}".encode()).decode()
        return f"Bearer {secret}"

    def _call(self, method: str, url: str, payload=None, retry_timeout: bool | None = None,
              content_type: str = "application/json"):
        """A timeout is retried only when repeating is harmless: GET, PUT and read-only POSTs (retry_timeout=True)."""
        if retry_timeout is None:
            retry_timeout = method in ("GET", "PUT")
        path = urllib.parse.urlsplit(url).path.split("/_apis/", 1)[-1]
        what = f"{method} {path}"
        body = None if payload is None else json.dumps(payload).encode()
        headers = {"Authorization": self._auth(), "Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = content_type
        attempt = 0
        while True:
            try:
                status, data = self._transport.request(method, url, headers, body, TIMEOUT_SECONDS)
            except TimeoutError:
                if not retry_timeout:
                    raise DevopsError(f"{what}: timed out; the call may have been processed, check before retrying") from None
                if attempt >= MAX_RETRIES:
                    raise DevopsError(f"{what}: timed out") from None
                self._sleep(2 ** attempt)
                attempt += 1
                continue
            if status == 429:
                if attempt >= MAX_RETRIES:
                    raise DevopsError(f"{what}: HTTP 429", 429)
                try:
                    wait = min(max(float(data.decode().strip()), 0), 120)
                except ValueError:
                    wait = 2 ** (attempt + 1)
                self._sleep(wait if wait != int(wait) else int(wait))
                attempt += 1
                continue
            break
        if status == REV_CONFLICT_STATUS and REV_CONFLICT_MARKER in (data or b""):
            raise RevisionConflict(f"{what}: HTTP {status} (revision changed)", status)
        if status >= 300 or status < 200:  # 3xx is never followed, so it is an error
            raise DevopsError(f"{what}: HTTP {status}", status)
        try:
            return json.loads(data) if data else {}
        except ValueError:
            raise DevopsError(f"{what}: answer is not valid JSON") from None

    def _repo(self, tail: str) -> str:
        return f"git/repositories/{_quote(self.s.repo)}/{tail}"

    # --- work items (read) and comments (new only) ---
    def item_query(self) -> str:
        if self.s.own_org:
            return ("SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = @project "
                    "AND [System.WorkItemType] IN ('User Story','Bug') ORDER BY [System.Id]")
        return self.tag_query()

    def tag_query(self) -> str:
        return ("SELECT [System.Id] FROM WorkItems WHERE "
                f"[System.TeamProject] = '{_wiql_text(self.s.project)}' "
                f"AND [System.Tags] CONTAINS '{_wiql_text(self.s.tag)}' ORDER BY [System.Id]")

    def wiql(self, query: str | None = None) -> list[int]:
        got = self._call("POST", self._url("wit/wiql"), {"query": query or self.item_query()},
                         retry_timeout=True)
        return [int(w["id"]) for w in got.get("workItems", [])]

    def work_items(self, ids: list[int]) -> list[dict]:
        out: list[dict] = []
        for i in range(0, len(ids), BATCH):
            chunk = ",".join(str(int(x)) for x in ids[i:i + BATCH])
            out += self._call("GET", self._url("wit/workitems", query={"ids": chunk, "$expand": "all", "errorPolicy": "omit"})).get("value", [])
        return out

    def iterations(self) -> list[dict]:
        root = self._call("GET", self._url("wit/classificationnodes/iterations", query={"$depth": 5}))
        flat: list[dict] = []

        def walk(node: dict) -> None:
            flat.append({k: v for k, v in node.items() if k != "children"})
            for child in node.get("children", []):
                walk(child)
        if root:
            walk(root)
        return flat

    def create_own_item(self, kind: str, title: str, source: str | None) -> int:
        """Own-org only. POST is never repeated: after a timeout the item may exist."""
        if not self.s.own_org:
            raise DevopsError("create_own_item is only allowed in own-org mode")
        wtype = {"bug": "$Bug", "feature": "$User Story"}.get(kind)
        if wtype is None:
            raise ValueError("kind must be bug or feature")
        ops = [{"op": "add", "path": "/fields/System.Title", "value": title}]
        if source:
            ops.append({"op": "add", "path": "/fields/Custom.Quelle", "value": source})
        try:
            got = self._call("POST", self._url(f"wit/workitems/{_quote(wtype).replace('%24', '$')}"), ops,
                             retry_timeout=False, content_type="application/json-patch+json")
        except DevopsError as e:
            if "timed out" in str(e):
                raise DevopsError("POST wit/workitems: Anlegen unklar, Board pr\u00fcfen") from None
            raise
        return int(got["id"])

    def set_state(self, item_id: int, state: str) -> None:
        """Own-org only; only In Progress / In Train. The one field write besides create."""
        if state not in ("In Progress", "In Train"):
            raise ValueError("state must be 'In Progress' or 'In Train'")
        if not self.s.own_org:
            raise DevopsError("set_state is only allowed in own-org mode")
        self._call("PATCH", self._url(f"wit/workitems/{int(item_id)}"),
                   [{"op": "add", "path": "/fields/System.State", "value": state}],
                   retry_timeout=False, content_type="application/json-patch+json")

    # --- history and JSON-patch writes (no delete, no System.State here) ---
    def updates(self, wid: int) -> list[dict]:
        out: list[dict] = []
        skip = 0
        while True:
            page = self._call("GET", self._url(f"wit/workItems/{int(wid)}/updates",
                                               query={"$top": BATCH, "$skip": skip})).get("value", [])
            out += page
            if len(page) < BATCH:
                return out
            skip += BATCH

    def work_item(self, wid: int) -> dict | None:
        """None when the item is not visible to this account (errorPolicy=omit answers null)."""
        got = self._call("GET", self._url("wit/workitems", query={
            "ids": int(wid), "$expand": "relations", "errorPolicy": "omit"})).get("value", [])
        return got[0] if got else None

    def _guard_patch(self, ops: list[dict], validate_only: bool) -> None:
        """Only the managed fields, the parent link and the revision test may be written, and only with azure-cli."""
        if not validate_only and self.s.auth != "azure-cli":
            raise DevopsError("work items are written only with the owner's own sign-in (auth azure-cli)")
        fields = {f"/fields/{r}" for r in ("System.Title", "System.Description", "System.Tags")}
        if self.s.criteria_field:
            fields.add(f"/fields/{self.s.criteria_field}")
        for op in ops:
            if not isinstance(op, dict):
                raise DevopsError("patch operation not allowed: not an object")
            path, kind = op.get("path"), op.get("op")
            if not isinstance(path, str) or not isinstance(kind, str):
                raise DevopsError("patch operation not allowed: path and op must be text")
            if kind == "add" and path in fields:
                continue
            if kind == "add" and path == "/relations/-":
                if self._is_parent_link(op.get("value")):
                    continue
                raise DevopsError("patch operation not allowed: relation is not a parent link in this organization")
            if kind == "test" and path == "/rev":
                continue
            raise DevopsError(f"patch operation not allowed: {kind} {path}")

    def _is_parent_link(self, value) -> bool:
        """True only for exactly what parent_op builds for this organization (tail = digits at the end of the URL)."""
        if not isinstance(value, dict) or value.get("rel") != "System.LinkTypes.Hierarchy-Reverse":
            return False
        url = value.get("url")
        match = re.search(r"(\d+)$", url) if isinstance(url, str) else None
        if not match:
            return False
        return url == parent_op(self.s.org, int(match.group(1)))["value"]["url"]

    def create_item(self, type_name: str, ops: list[dict], validate_only: bool = False) -> dict:
        """POST is never repeated: after a timeout the item may exist."""
        self._guard_patch(ops, validate_only)
        query = {"validateOnly": "true"} if validate_only else None
        return self._call("POST", self._url(f"wit/workitems/${_quote(type_name)}", query=query), ops,
                          retry_timeout=False, content_type="application/json-patch+json")

    def update_item(self, wid: int, ops: list[dict], rev: int | None, validate_only: bool = False) -> dict:
        self._guard_patch(ops, validate_only)
        if rev is not None:
            ops = [{"op": "test", "path": "/rev", "value": rev}] + list(ops)
        query = {"validateOnly": "true"} if validate_only else None
        return self._call("PATCH", self._url(f"wit/workitems/{int(wid)}", query=query), ops,
                          retry_timeout=False, content_type="application/json-patch+json")

    def add_comment(self, wid: int, html: str) -> int:
        got = self._call("POST", self._url(f"wit/workItems/{int(wid)}/comments", COMMENTS_API_VERSION), {"text": html})
        return int(got["id"])

    def comments(self, wid: int) -> list[dict]:
        return self._call("GET", self._url(f"wit/workItems/{int(wid)}/comments", COMMENTS_API_VERSION)).get("comments", [])

    # --- pull requests ---
    def create_pr(self, source: str, title: str, body: str, draft: bool, target: str = DEFAULT_TARGET,
                  work_item_ids: list[int] | None = None) -> dict:
        ref = lambda b: b if b.startswith("refs/") else f"refs/heads/{b}"
        payload = {"sourceRefName": ref(source), "targetRefName": ref(target), "title": title,
                   "description": body, "isDraft": bool(draft)}
        if work_item_ids:  # GitPullRequestCreate.workItemRefs (ResourceRef: id as text)
            payload["workItemRefs"] = [{"id": str(int(i))} for i in work_item_ids]
        return self._call("POST", self._url(self._repo("pullrequests")), payload)

    def pr(self, pr_id: int) -> dict:
        return self._call("GET", self._url(self._repo(f"pullrequests/{int(pr_id)}")))

    def publish_pr(self, pr_id: int, reviewer_id: str = "") -> dict:
        """Take the PR out of draft (the reviewer is added separately by add_reviewer)."""
        return self._call("PATCH", self._url(self._repo(f"pullrequests/{int(pr_id)}")), {"isDraft": False})

    def pr_statuses(self, pr_id: int) -> list[dict]:
        return self._call("GET", self._url(self._repo(f"pullrequests/{int(pr_id)}/statuses"))).get("value", [])

    def add_reviewer(self, pr_id: int, reviewer_id: str) -> dict:
        """Add a reviewer without a vote (vote 0)."""
        return self._call("PUT", self._url(self._repo(f"pullrequests/{int(pr_id)}/reviewers/{_quote(reviewer_id)}")),
                          {"vote": 0})

    def threads(self, pr_id: int) -> list[dict]:
        return self._call("GET", self._url(self._repo(f"pullrequests/{int(pr_id)}/threads"))).get("value", [])

    def reply(self, pr_id: int, thread_id: int, text: str) -> dict:
        return self._call("POST", self._url(self._repo(f"pullrequests/{int(pr_id)}/threads/{int(thread_id)}/comments")),
                          {"parentCommentId": 1, "content": text, "commentType": 1})
