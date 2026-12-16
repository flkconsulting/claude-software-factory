import json

import pytest

from sf_status import devops_client
from sf_status.devops_client import DevopsClient, DevopsError, RevisionConflict, parent_op
from sf_status.devops_settings import DevopsSettings

SECRET = "tok-SECRET-123"


class FakeTransport:
    """Records calls; answers from a queue of (status, body) or exceptions, else 200 {}."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def request(self, method, url, headers, body, timeout):
        self.calls.append({"method": method, "url": url, "headers": headers, "body": body, "timeout": timeout})
        if self.answers:
            a = self.answers.pop(0)
        else:
            a = (200, b"{}")
        if isinstance(a, Exception):
            raise a
        if isinstance(a, dict):
            return 200, json.dumps(a).encode()
        return a


def settings(tmp_path, **kw):
    base = dict(org="kunde-a", project="proj-a", repo="repo-a", auth="service-principal",
                credential=tmp_path / "k.pem", tenant="t-1", client_id="c-1", owner_id="u-1",
                customer_reviewer="", language="de", tag="FLK-bewerten", interval_minutes=10, pat_expires=None)
    base.update(kw)
    return DevopsSettings(**base)


def client(tmp_path, transport, sleeps=None, **kw):
    return DevopsClient(settings(tmp_path, **kw), lambda: SECRET, transport,
                        sleep=(sleeps.append if sleeps is not None else (lambda s: None)))


def test_wiql_builds_tag_query(tmp_path):
    t = FakeTransport({"workItems": [{"id": 5}, {"id": 7}]})
    assert client(tmp_path, t).wiql() == [5, 7]
    c = t.calls[0]
    assert c["method"] == "POST" and "api-version=7.1" in c["url"]
    assert "/kunde-a/proj-a/_apis/wit/wiql" in c["url"]
    q = json.loads(c["body"])["query"]
    assert "FLK-bewerten" in q and "proj-a" in q
    assert c["headers"]["Authorization"] == f"Bearer {SECRET}"
    assert c["timeout"] == 30


def test_wiql_quotes_in_values_are_escaped(tmp_path):
    t = FakeTransport({"workItems": []})
    client(tmp_path, t, tag="a'b").wiql()
    assert "a''b" in json.loads(t.calls[0]["body"])["query"]


def test_work_items_batches_of_200(tmp_path):
    t = FakeTransport({"value": [{"id": 1}]}, {"value": [{"id": 2}]}, {"value": [{"id": 3}]})
    got = client(tmp_path, t).work_items(list(range(450)))
    assert len(t.calls) == 3 and got == [{"id": 1}, {"id": 2}, {"id": 3}]
    assert all(c["method"] == "GET" for c in t.calls)
    assert t.calls[0]["url"].count(",") == 199 and t.calls[2]["url"].count(",") == 49


def test_work_items_asks_to_omit_missing_items(tmp_path):
    t = FakeTransport({"value": [{"id": 1}, None]})
    assert client(tmp_path, t).work_items([1, 2]) == [{"id": 1}, None]
    assert "errorPolicy=omit" in t.calls[0]["url"]


def test_work_items_empty_makes_no_call(tmp_path):
    t = FakeTransport()
    assert client(tmp_path, t).work_items([]) == []
    assert t.calls == []


def test_add_comment_is_post_new_never_patch(tmp_path):
    t = FakeTransport({"id": 42})
    assert client(tmp_path, t).add_comment(9, "<p>hi</p>") == 42
    c = t.calls[0]
    assert c["method"] == "POST" and "/wit/workItems/9/comments" in c["url"]
    assert "api-version=7.1-preview.4" in c["url"]
    assert json.loads(c["body"]) == {"text": "<p>hi</p>"}


def test_no_field_write_anywhere(tmp_path):
    t = FakeTransport({"id": 1}, {"value": []}, {"value": []}, {"pullRequestId": 3}, {"pullRequestId": 3},
                      {"pullRequestId": 3}, {"value": []}, {"id": 4}, {"workItems": []}, {"value": []})
    c = client(tmp_path, t)
    c.add_comment(1, "x"); c.comments(1); c.iterations()
    c.create_pr("feat/x", "t AB#1", "b", True); c.pr(3); c.publish_pr(3, "r-1"); c.threads(3); c.reply(3, 1, "x")
    c.wiql(); c.work_items([1])
    for call in t.calls:
        assert call["method"] in ("GET", "POST") or (call["method"] == "PATCH" and "/pullrequests/" in call["url"])
        if "/wit/workitems" in call["url"].lower():
            assert call["method"] == "GET" or (call["method"] == "POST" and "/comments?" in call["url"])
    assert not [m for m in dir(DevopsClient) if not m.startswith("_") and ("field" in m or "set_" in m or "update" in m)
                    and m not in ("set_state", "update_item", "updates")]  # own-org only, covered by test_set_state_*


def test_publish_pr_patches_pr_only_draft_false(tmp_path):
    t = FakeTransport({"pullRequestId": 3})
    client(tmp_path, t).publish_pr(3, "r-1")
    c = t.calls[0]
    assert c["method"] == "PATCH" and "/git/repositories/repo-a/pullrequests/3" in c["url"]
    assert json.loads(c["body"]) == {"isDraft": False}


def test_create_pr_and_reply(tmp_path):
    t = FakeTransport({"pullRequestId": 3}, {"id": 8})
    c = client(tmp_path, t)
    c.create_pr("feat/x", "Fix AB#1", "body", True)
    body = json.loads(t.calls[0]["body"])
    assert body["sourceRefName"] == "refs/heads/feat/x" and body["isDraft"] is True
    assert body["targetRefName"] == "refs/heads/main" and body["title"] == "Fix AB#1"
    c.reply(3, 7, "ok")
    assert "/pullrequests/3/threads/7/comments" in t.calls[1]["url"]
    assert json.loads(t.calls[1]["body"])["parentCommentId"] == 1


def test_error_has_no_secret(tmp_path):
    t = FakeTransport((401, f"denied {SECRET} Authorization".encode()))
    with pytest.raises(DevopsError) as e:
        client(tmp_path, t).pr(3)
    text = str(e.value)
    assert "401" in text and "GET" in text
    assert SECRET not in text and "Authorization" not in text and "Bearer" not in text


def test_timeout_retries_twice_then_fails(tmp_path):
    t = FakeTransport(TimeoutError(SECRET), TimeoutError(SECRET), TimeoutError(SECRET), (200, b"{}"))
    with pytest.raises(DevopsError) as e:
        client(tmp_path, t).pr(3)
    assert len(t.calls) == 3 and SECRET not in str(e.value) and "timed out" in str(e.value)


def test_bad_json_is_error_without_retry(tmp_path):
    t = FakeTransport((200, b"<html>"))
    with pytest.raises(DevopsError, match="not valid JSON"):
        client(tmp_path, t).pr(3)
    assert len(t.calls) == 1


def test_429_waits_retry_after_and_retries(tmp_path):
    t = FakeTransport((429, b"5"), (429, b"7"), (200, b'{"a": 1}'))
    sleeps = []
    assert client(tmp_path, t, sleeps).pr(3) == {"a": 1}
    assert sleeps == [5, 7] and len(t.calls) == 3


def test_429_gives_up_after_two_retries(tmp_path):
    t = FakeTransport((429, b"1"), (429, b"1"), (429, b"1"), (200, b"{}"))
    with pytest.raises(DevopsError, match="429"):
        client(tmp_path, t, []).pr(3)
    assert len(t.calls) == 3


def test_pat_uses_basic_header(tmp_path):
    t = FakeTransport({"id": 1})
    client(tmp_path, t, auth="pat").pr(1)
    import base64
    assert t.calls[0]["headers"]["Authorization"] == "Basic " + base64.b64encode(f":{SECRET}".encode()).decode()


def test_iterations_flattens_tree(tmp_path):
    tree = {"name": "proj-a", "path": "\\proj-a\\Iteration", "children": [
        {"name": "1.2.0", "path": "\\proj-a\\Iteration\\1.2.0", "attributes": {"startDate": "2026-01-01"}}]}
    t = FakeTransport(tree)
    got = client(tmp_path, t).iterations()
    assert [i["name"] for i in got] == ["proj-a", "1.2.0"] and "children" not in got[0]


def _serve(handler_cls):
    import http.server, threading
    srv = http.server.HTTPServer(("127.0.0.1", 0), handler_cls)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_urllib_transport_never_follows_redirects():
    import http.server
    seen = []

    class Target(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.headers.get("Authorization"))
            self.send_response(200); self.end_headers(); self.wfile.write(b"{}")
        log_message = lambda *a: None

    target = _serve(Target)

    class Redirect(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{target.server_port}/x")
            self.end_headers()
        log_message = lambda *a: None

    src = _serve(Redirect)
    try:
        status, _ = devops_client.UrllibTransport().request(
            "GET", f"http://127.0.0.1:{src.server_port}/a", {"Authorization": f"Bearer {SECRET}"}, None, 5)
    finally:
        src.shutdown(); target.shutdown()
    assert status == 302 and seen == []


def test_redirect_status_is_error_without_secret(tmp_path):
    t = FakeTransport((302, b""))
    with pytest.raises(DevopsError) as e:
        client(tmp_path, t).pr(3)
    assert "302" in str(e.value) and SECRET not in str(e.value)


@pytest.mark.parametrize("exc", [ConnectionResetError(SECRET), __import__("ssl").SSLError(SECRET)])
def test_other_oserrors_become_devops_error(monkeypatch, exc):
    tr = devops_client.UrllibTransport()
    def boom(*a, **k):
        raise exc
    monkeypatch.setattr(tr._opener, "open", boom)
    with pytest.raises(DevopsError) as e:
        tr.request("GET", "https://dev.azure.com/o/p/_apis/x?api-version=7.1", {}, None, 5)
    assert SECRET not in str(e.value)


def test_timeout_is_not_retried_for_writes(tmp_path):
    for call in (lambda c: c.add_comment(1, "x"), lambda c: c.create_pr("feat/x", "t", "b", True),
                 lambda c: c.reply(3, 1, "x"), lambda c: c.publish_pr(3)):
        t = FakeTransport(TimeoutError(), (200, b"{}"))
        with pytest.raises(DevopsError, match="timed out.*check before retrying"):
            call(client(tmp_path, t))
        assert len(t.calls) == 1


def test_timeout_is_retried_for_get_put_and_wiql(tmp_path):
    t = FakeTransport(TimeoutError(), {"workItems": []})
    assert client(tmp_path, t).wiql() == [] and len(t.calls) == 2
    t = FakeTransport(TimeoutError(), {"id": 1})
    client(tmp_path, t).add_reviewer(3, "r-1")
    assert len(t.calls) == 2


def test_create_pr_sends_work_item_refs(tmp_path):
    t = FakeTransport({"pullRequestId": 3})
    client(tmp_path, t).create_pr("feat/x", "AB#5 t", "b", True, work_item_ids=[5])
    assert json.loads(t.calls[0]["body"])["workItemRefs"] == [{"id": "5"}]
    t = FakeTransport({"pullRequestId": 3})
    client(tmp_path, t).create_pr("feat/x", "t", "b", True)
    assert "workItemRefs" not in json.loads(t.calls[0]["body"])


def own(tmp_path, transport, **kw):
    return client(tmp_path, transport, mode="own-org", **kw)


def test_own_org_query_ohne_tag(tmp_path):
    q = own(tmp_path, FakeTransport(), tag="FLK-x").item_query()
    assert q == ("SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = @project "
                 "AND [System.WorkItemType] IN ('User Story','Bug') ORDER BY [System.Id]")
    assert "Tags" not in q and "FLK-x" not in q


def test_customer_query_unveraendert(tmp_path):
    c = client(tmp_path, FakeTransport())
    assert c.item_query() == c.tag_query()


def test_create_own_item_bug_pfad_und_patch(tmp_path):
    t = FakeTransport({"id": 77})
    assert own(tmp_path, t).create_own_item("bug", "Titel A", "Kunde A") == 77
    c = t.calls[0]
    assert c["method"] == "POST" and "/wit/workitems/$Bug?" in c["url"]
    assert c["headers"]["Content-Type"] == "application/json-patch+json"
    assert json.loads(c["body"]) == [{"op": "add", "path": "/fields/System.Title", "value": "Titel A"},
                                     {"op": "add", "path": "/fields/Custom.Quelle", "value": "Kunde A"}]
    t = FakeTransport({"id": 78})
    assert own(tmp_path, t).create_own_item("feature", "T", None) == 78
    assert "/wit/workitems/$User%20Story?" in t.calls[0]["url"]
    body = json.loads(t.calls[0]["body"])
    assert [o["path"] for o in body] == ["/fields/System.Title"]
    with pytest.raises(ValueError):
        own(tmp_path, FakeTransport()).create_own_item("epic", "T", None)


def test_create_own_item_customer_verweigert(tmp_path):
    t = FakeTransport()
    with pytest.raises(DevopsError):
        client(tmp_path, t).create_own_item("bug", "T", None)
    assert t.calls == []


def test_create_kein_wiederholen_bei_timeout(tmp_path):
    t = FakeTransport(TimeoutError(), (200, b'{"id": 1}'))
    with pytest.raises(DevopsError, match="Anlegen unklar, Board pr\u00fcfen"):
        own(tmp_path, t).create_own_item("bug", "T", None)
    assert len(t.calls) == 1


def test_set_state_nur_zwei_zustaende(tmp_path):
    for bad in ("New", "Planned", "Shipped", "Deferred", "Rejected", "in progress", ""):
        t = FakeTransport()
        with pytest.raises(ValueError):
            own(tmp_path, t).set_state(5, bad)
        assert t.calls == []
    t = FakeTransport()
    with pytest.raises(DevopsError):
        client(tmp_path, t).set_state(5, "In Progress")
    assert t.calls == []
    for ok in ("In Progress", "In Train"):
        t = FakeTransport({"id": 5})
        assert own(tmp_path, t).set_state(5, ok) is None
        assert len(t.calls) == 1


def test_set_state_patch_nur_state(tmp_path):
    t = FakeTransport({"id": 5})
    own(tmp_path, t).set_state(5, "In Train")
    c = t.calls[0]
    assert c["method"] == "PATCH" and "/wit/workitems/5?" in c["url"]
    assert c["headers"]["Content-Type"] == "application/json-patch+json"
    assert json.loads(c["body"]) == [{"op": "add", "path": "/fields/System.State", "value": "In Train"}]
    assert b"IterationPath" not in c["body"]


# --- history and JSON-patch writes (Task 3) ---
def test_create_item_validate_only_query(tmp_path):
    t = FakeTransport({"id": 0})
    ops = [{"op": "add", "path": "/fields/System.Title", "value": "X"}]
    client(tmp_path, t).create_item("Epic", ops, validate_only=True)
    c = t.calls[0]
    assert c["method"] == "POST" and "/wit/workitems/$Epic?" in c["url"] and "validateOnly=true" in c["url"]
    assert c["headers"]["Content-Type"] == "application/json-patch+json"
    assert json.loads(c["body"]) == ops
    t = FakeTransport({"id": 9})
    client(tmp_path, t, auth="azure-cli").create_item("User Story", ops)
    assert "/wit/workitems/$User%20Story?" in t.calls[0]["url"] and "validateOnly" not in t.calls[0]["url"]


def test_update_item_prepends_rev_test(tmp_path):
    t = FakeTransport({"id": 5})
    ops = [{"op": "add", "path": "/fields/System.Title", "value": "X"}]
    client(tmp_path, t).update_item(5, ops, rev=3, validate_only=True)
    c = t.calls[0]
    assert c["method"] == "PATCH" and "/wit/workitems/5?" in c["url"] and "validateOnly=true" in c["url"]
    assert c["headers"]["Content-Type"] == "application/json-patch+json"
    assert json.loads(c["body"]) == [{"op": "test", "path": "/rev", "value": 3}] + ops
    t = FakeTransport({"id": 5})
    client(tmp_path, t, auth="azure-cli").update_item(5, ops, rev=None)
    assert json.loads(t.calls[0]["body"]) == ops


def test_update_item_conflict_raises_revision_conflict(tmp_path):
    t = FakeTransport((412, b'{"message":"TestPatchOperationFailedException: VS403351 value 2 was not equal"}'))
    with pytest.raises(RevisionConflict) as e:
        client(tmp_path, t, auth="azure-cli").update_item(5, [], rev=1)
    assert isinstance(e.value, DevopsError) and "VS403351" not in str(e.value) and SECRET not in str(e.value)
    t = FakeTransport((412, b"other"))
    with pytest.raises(DevopsError) as e:
        client(tmp_path, t, auth="azure-cli").update_item(5, [], rev=1)
    assert not isinstance(e.value, RevisionConflict)


def test_updates_pages(tmp_path):
    page1 = {"value": [{"id": i} for i in range(200)]}
    page2 = {"value": [{"id": i} for i in range(200, 203)]}
    t = FakeTransport(page1, page2)
    got = client(tmp_path, t).updates(7)
    assert len(got) == 203 and len(t.calls) == 2
    assert "/wit/workItems/7/updates?" in t.calls[0]["url"]
    assert "$top=200" in t.calls[0]["url"] and "$skip=0" in t.calls[0]["url"] and "$skip=200" in t.calls[1]["url"]


def test_work_item_not_visible_is_none(tmp_path):
    t = FakeTransport({"value": [None]})
    assert client(tmp_path, t).work_item(9) is None
    assert "errorPolicy=omit" in t.calls[0]["url"] and "$expand=relations" in t.calls[0]["url"]
    t = FakeTransport({"value": [{"id": 9}]})
    assert client(tmp_path, t).work_item(9) == {"id": 9}


def test_create_item_timeout_not_retried(tmp_path):
    t = FakeTransport(TimeoutError(), (200, b'{"id": 1}'))
    with pytest.raises(DevopsError, match="timed out"):
        client(tmp_path, t, auth="azure-cli").create_item("Epic", [])
    assert len(t.calls) == 1


def test_parent_op():
    assert parent_op("kunde-a", 12) == {"op": "add", "path": "/relations/-", "value": {
        "rel": "System.LinkTypes.Hierarchy-Reverse", "url": "https://dev.azure.com/kunde-a/_apis/wit/workItems/12"}}


def test_urllib_transport_returns_body_only_for_412(monkeypatch):
    import io
    import urllib.error
    t = devops_client.UrllibTransport()
    for code, want in ((412, b"VS403351"), (500, b"")):
        def boom(*a, **k):
            raise urllib.error.HTTPError("https://x/", code, "m", {}, io.BytesIO(b"VS403351"))
        monkeypatch.setattr(t._opener, "open", boom)
        assert t.request("PATCH", "https://x/", {}, None, 1) == (code, want)


# --- write guard (final review I2) ---
TITLE_OP = {"op": "add", "path": "/fields/System.Title", "value": "X"}


@pytest.mark.parametrize("op", [
    {"op": "add", "path": "/fields/System.State", "value": "Closed"},
    {"op": "add", "path": "/fields/System.IterationPath", "value": "x"},
    {"op": "remove", "path": "/fields/System.Title"},
    {"op": "replace", "path": "/fields/System.Title", "value": "X"},
    {"op": "add", "path": "/relations/-", "value": {"rel": "System.LinkTypes.Hierarchy-Forward", "url": "u"}},
    {"op": "remove", "path": "/relations/0"},
    {"op": "add", "path": "/fields/Custom.Other", "value": "x"},
])
def test_write_guard_refuses_other_operations(tmp_path, op):
    t = FakeTransport()
    c = client(tmp_path, t, auth="azure-cli")
    for call in (lambda: c.create_item("Epic", [TITLE_OP, op]), lambda: c.update_item(5, [op], 3),
                 lambda: c.update_item(5, [op], 3, validate_only=True)):
        with pytest.raises(DevopsError, match="not allowed"):
            call()
    assert t.calls == []


def test_write_guard_allows_managed_operations(tmp_path):
    t = FakeTransport()
    ops = [TITLE_OP, {"op": "add", "path": "/fields/System.Description", "value": "d"},
           {"op": "add", "path": "/fields/System.Tags", "value": "a"},
           {"op": "add", "path": "/fields/Microsoft.VSTS.Common.AcceptanceCriteria", "value": "c"},
           parent_op("kunde-a", 3)]
    client(tmp_path, t, auth="azure-cli").update_item(5, ops, 3)
    assert len(t.calls) == 1


def test_write_guard_uses_configured_criteria_field(tmp_path):
    t = FakeTransport()
    op = {"op": "add", "path": "/fields/Custom.Kriterien", "value": "c"}
    client(tmp_path, t, auth="azure-cli", criteria_field="Custom.Kriterien").create_item("Epic", [op])
    assert len(t.calls) == 1


@pytest.mark.parametrize("auth", ["pat", "service-principal"])
def test_write_needs_azure_cli_but_dry_run_does_not(tmp_path, auth):
    t = FakeTransport()
    c = client(tmp_path, t, auth=auth)
    with pytest.raises(DevopsError, match="azure-cli"):
        c.create_item("Epic", [TITLE_OP])
    with pytest.raises(DevopsError, match="azure-cli"):
        c.update_item(5, [TITLE_OP], 3)
    assert t.calls == []
    c.create_item("Epic", [TITLE_OP], validate_only=True)
    c.update_item(5, [TITLE_OP], 3, validate_only=True)
    assert len(t.calls) == 2


# --- write guard, hardened (follow-up task 5) ---
@pytest.mark.parametrize("bad", [["x"], [None], [3], [[]]])
def test_guard_rejects_non_dict_op(tmp_path, bad):
    t = FakeTransport()
    c = client(tmp_path, t, auth="azure-cli")
    with pytest.raises(DevopsError, match="not allowed"):
        c.create_item("Epic", bad)
    with pytest.raises(DevopsError, match="not allowed"):
        c.update_item(5, bad, 3, validate_only=True)
    assert t.calls == []


@pytest.mark.parametrize("url", [
    "https://dev.azure.com/kunde-b/_apis/wit/workItems/7",
    "https://dev.azure.com/kunde-a/_apis/wit/workItems/",
    "https://dev.azure.com/kunde-a/_apis/wit/workItems/abc",
    "https://evil.example/kunde-a/_apis/wit/workItems/7",
    "",
    None,
    7,
])
def test_guard_rejects_foreign_relation_url(tmp_path, url):
    t = FakeTransport()
    op = {"op": "add", "path": "/relations/-", "value": {"rel": "System.LinkTypes.Hierarchy-Reverse", "url": url}}
    c = client(tmp_path, t, auth="azure-cli")
    with pytest.raises(DevopsError) as e:
        c.update_item(5, [op], 3)
    assert "not allowed" in str(e.value) and "kunde" not in str(e.value) and "evil" not in str(e.value)
    assert t.calls == []


def test_guard_accepts_parent_op_output(tmp_path):
    t = FakeTransport()
    client(tmp_path, t, auth="azure-cli").update_item(5, [parent_op("kunde-a", 7)], 3)
    assert len(t.calls) == 1


def test_guard_refuses_parent_link_with_extra_keys(tmp_path):
    t = FakeTransport()
    op = parent_op("kunde-a", 7)
    op["value"]["attributes"] = {"comment": "x"}
    with pytest.raises(DevopsError, match="not allowed"):
        client(tmp_path, t, auth="azure-cli").update_item(5, [op], 3)
    assert t.calls == []


def test_guard_with_empty_criteria_field(tmp_path):
    t = FakeTransport()
    op = {"op": "add", "path": "/fields/Microsoft.VSTS.Common.AcceptanceCriteria", "value": "c"}
    with pytest.raises(DevopsError, match="not allowed"):
        client(tmp_path, t, auth="azure-cli", criteria_field="").create_item("Epic", [op])
    assert t.calls == []


def test_error_status_set_on_http_errors(tmp_path):
    assert DevopsError("x").status is None
    for code in (401, 403, 500, 429):
        with pytest.raises(DevopsError) as e:
            client(tmp_path, FakeTransport(*[(code, b"")] * 5)).wiql()
        assert e.value.status == code and f"HTTP {code}" in str(e.value)
    with pytest.raises(DevopsError) as e:
        client(tmp_path, FakeTransport((412, b"VS403351"))).wiql()
    assert e.value.status == 412
