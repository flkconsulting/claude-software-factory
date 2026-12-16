import json
from types import SimpleNamespace

import pytest

from sf_status import devops_cli, devops_pr, projects
from sf_status.devops_client import DevopsClient
from sf_status.devops_settings import DevopsSettings

from test_devops_client import FakeTransport

OWNER = "u-1"
CUSTOMER = "r-9"


def settings(tmp_path, **kw):
    base = dict(org="kunde-a", project="proj-a", repo="repo-a", auth="pat", credential=tmp_path / "k",
                tenant="", client_id="", owner_id=OWNER, customer_reviewer=CUSTOMER, language="de",
                tag="FLK-bewerten", interval_minutes=10, pat_expires=None)
    base.update(kw)
    return DevopsSettings(**base)


class RoutedTransport(FakeTransport):
    """Answers by method and path; records every call."""

    def __init__(self, routes):
        super().__init__()
        self.routes = routes

    def request(self, method, url, headers, body, timeout):
        self.calls.append({"method": method, "url": url, "headers": headers, "body": body, "timeout": timeout})
        for (m, part), answer in self.routes.items():
            if m == method and part in url:
                return 200, json.dumps(answer).encode()
        return 200, b"{}"

    def writes(self):
        return [c for c in self.calls if c["method"] != "GET"]


def make(tmp_path, routes, **kw):
    t = RoutedTransport(routes)
    return DevopsClient(settings(tmp_path, **kw), lambda: "tok", t, sleep=lambda s: None), t


def pr_with(votes, draft=True):
    return {"pullRequestId": 7, "isDraft": draft, "status": "active", "title": "AB#1 Fix", "description": "text",
            "reviewers": [{"id": i, "vote": v} for i, v in votes.items()]}


def project(tmp_path):
    return SimpleNamespace(name="proj-a", folder=str(tmp_path))


def body_file(tmp_path, text="Fixes the export."):
    f = tmp_path / "pr.md"
    f.write_text(text, encoding="utf-8")
    return f


def test_create_is_draft_to_main_with_ab_link(tmp_path):
    c, t = make(tmp_path, {("POST", "pullrequests"): {"pullRequestId": 7}})
    got = devops_pr.create(project(tmp_path), c, "feature/export-fix", "T-123", "Fix export", body_file(tmp_path))
    assert got["pullRequestId"] == 7
    sent = json.loads(t.writes()[0]["body"])
    assert sent["isDraft"] is True and sent["targetRefName"] == "refs/heads/main"
    assert sent["title"].startswith("AB#123 ") and "reviewers" not in sent
    assert len(t.writes()) == 1
    assert sent["workItemRefs"] == [{"id": "123"}]


@pytest.mark.parametrize("title,text,branch", [
    ("Fix D-12", "ok", "feature/x"), ("Fix", "see planning/TICKETS.md", "feature/x"),
    ("Fix", "ok", "feature/D-12-x")])
def test_create_refuses_internals(tmp_path, title, text, branch):
    c, t = make(tmp_path, {})
    with pytest.raises(devops_pr.PrError) as e:
        devops_pr.create(project(tmp_path), c, branch, "T-1", title, body_file(tmp_path, text))
    assert e.value.code == 1 and t.calls == []


@pytest.mark.parametrize("vote", [10, 5])
def test_publish_needs_owner_vote(tmp_path, vote):
    c, t = make(tmp_path, {("GET", "pullrequests/7?"): pr_with({OWNER: vote})})
    devops_pr.publish(project(tmp_path), c, 7)
    methods = [(x["method"], x["url"]) for x in t.writes()]
    assert any(m == "PUT" and f"reviewers/{CUSTOMER}" in u for m, u in methods)
    assert any(m == "PATCH" and json.loads(x["body"]) == {"isDraft": False}
               for (m, u), x in zip(methods, t.writes()))


@pytest.mark.parametrize("votes,word", [
    ({OWNER: 0}, "reset"), ({OWNER: -5}, "waiting"), ({OWNER: -10}, "rejected"),
    ({"other": 10}, "identity"), ({}, "no vote")])
def test_publish_refuses_without_owner_approval(tmp_path, votes, word):
    c, t = make(tmp_path, {("GET", "pullrequests/7?"): pr_with(votes)})
    with pytest.raises(devops_pr.PrError) as e:
        devops_pr.publish(project(tmp_path), c, 7)
    assert e.value.code == 1 and word in str(e.value) and t.writes() == []


def test_publish_after_new_push_needs_new_vote(tmp_path):
    c, t = make(tmp_path, {("GET", "pullrequests/7?"): pr_with({OWNER: 0})})  # Azure resets votes to 0 on push
    with pytest.raises(devops_pr.PrError):
        devops_pr.publish(project(tmp_path), c, 7)
    assert t.writes() == []


def test_publish_never_completes_pr(tmp_path):
    c, t = make(tmp_path, {("GET", "pullrequests/7?"): pr_with({OWNER: 10})})
    devops_pr.publish(project(tmp_path), c, 7)
    assert not [m for m in dir(c) if "complete" in m or "merge" in m]
    assert all(b"completed" not in (x["body"] or b"") for x in t.calls)


def test_status_reports_votes_threads_pipeline(tmp_path):
    threads = {"value": [{"id": 3, "status": "active", "comments": [{"commentType": "text"}]},
                         {"id": 4, "status": "closed", "comments": [{"commentType": "text"}]},
                         {"id": 5, "status": "active", "comments": [{"commentType": "system"}]}]}
    statuses = {"value": [{"id": 1, "state": "failed", "context": {"name": "ci", "genre": "g"}},
                          {"id": 2, "state": "succeeded", "context": {"name": "ci", "genre": "g"}},
                          {"id": 3, "state": "pending", "context": {"name": "lint", "genre": "g"}}]}
    c, _ = make(tmp_path, {("GET", "pullrequests/7?"): pr_with({OWNER: 10}), ("GET", "/threads"): threads,
                           ("GET", "/statuses"): statuses})
    st = devops_pr.status(c, 7)
    assert st.votes == {OWNER: 10} and st.open_threads == [3] and st.pipeline == "pending"


def test_status_pipeline_none_and_failed(tmp_path):
    c, _ = make(tmp_path, {("GET", "pullrequests/7?"): pr_with({})})
    assert devops_pr.status(c, 7).pipeline == "none"
    c, _ = make(tmp_path, {("GET", "pullrequests/7?"): pr_with({}),
                           ("GET", "/statuses"): {"value": [{"id": 1, "state": "error", "context": {"name": "a"}}]}})
    assert devops_pr.status(c, 7).pipeline == "failed"


def test_reply_blocks_internals_and_unknown_thread(tmp_path):
    c, t = make(tmp_path, {("GET", "/threads"): {"value": [{"id": 3}]}})
    with pytest.raises(devops_pr.PrError) as e:
        devops_pr.reply(c, 7, 3, body_file(tmp_path, "see D-12"))
    assert e.value.code == 1
    with pytest.raises(devops_pr.PrError) as e:
        devops_pr.reply(c, 7, 99, body_file(tmp_path, "fine"))
    assert e.value.code == 2 and t.writes() == []
    devops_pr.reply(c, 7, 3, body_file(tmp_path, "fine"))
    assert len(t.writes()) == 1


def test_pr_events_since():
    now = devops_pr.PrStatus(votes={}, open_threads=[3, 4], pipeline="failed")
    assert devops_pr.new_events({"open_threads": [3], "pipeline": "pending"}, now) == ["thread:4", "pipeline-failed"]
    assert devops_pr.new_events({"open_threads": [3, 4], "pipeline": "failed"}, now) == []
    assert devops_pr.new_events({}, devops_pr.PrStatus({}, [], "succeeded")) == []


class CliClient:
    def __init__(self):
        self.created = []

    def create_pr(self, source, title, body, draft, target="main", work_item_ids=None):
        self.created.append((source, title, draft))
        return {"pullRequestId": 7}


def test_cli_pr_create_and_exit_codes(tmp_path, monkeypatch, capsys):
    state = tmp_path / "state"
    state.mkdir()
    projects._save(state, [projects.Project(name="proj-a", title="A", folder=str(tmp_path / "repo"), ticket_source="azure-devops",
                      wave_plan=str(tmp_path / "plan" / "wave-plan.md"))])
    cl = CliClient()
    monkeypatch.setattr(devops_cli, "_load_server", lambda: SimpleNamespace(role="main", state_dir=state))
    monkeypatch.setattr(devops_cli, "_settings_of", lambda p: settings(tmp_path))
    monkeypatch.setattr(devops_cli, "_client_for", lambda s: cl)
    args = SimpleNamespace(devops_command="pr", pr_command="create", project="proj-a", source="feature/x",
                           ticket="T-5", title="Fix", body_file=str(body_file(tmp_path)))
    assert devops_cli.run(args) == 0 and cl.created == [("feature/x", "AB#5 Fix", True)]
    args.title = "Fix D-12"
    assert devops_cli.run(args) == 1 and len(cl.created) == 1
    args.body_file = str(tmp_path / "missing.md")
    assert devops_cli.run(args) == 2


def test_create_own_org_passes_d_numbers_and_goes_to_version_branch(tmp_path):
    c, t = make(tmp_path, {("POST", "pullrequests"): {"pullRequestId": 7}}, mode="own-org")
    devops_pr.create(project(tmp_path), c, "feature/D-12-x", "T-123", "Fix D-12",
                     body_file(tmp_path, "see planning/TICKETS.md and Q-3"), target="feature/v3.0")
    sent = json.loads(t.writes()[0]["body"])
    assert sent["targetRefName"] == "refs/heads/feature/v3.0" and sent["sourceRefName"] == "refs/heads/feature/D-12-x"
    assert sent["title"] == "AB#123 Fix D-12" and sent["description"] == "see planning/TICKETS.md and Q-3"
    assert sent["isDraft"] is True and "reviewers" not in sent and sent["workItemRefs"] == [{"id": "123"}]


def test_create_own_org_without_ticket_has_plain_title_and_no_work_item(tmp_path):
    c, t = make(tmp_path, {("POST", "pullrequests"): {"pullRequestId": 7}}, mode="own-org")
    devops_pr.create(project(tmp_path), c, "feature/x", None, "Fix", body_file(tmp_path), target="feature/v3.0")
    sent = json.loads(t.writes()[0]["body"])
    assert sent["title"] == "Fix" and "workItemRefs" not in sent


@pytest.mark.parametrize("target", [None, "main", "release/1.0", "feature/v3.0.1", "feature/v3", "feature/D-12",
                                    "refs/heads/feature/v3.0", "feature/v3.0\n"])
def test_create_own_org_target_required_and_pattern(tmp_path, target):
    c, t = make(tmp_path, {}, mode="own-org")
    with pytest.raises(devops_pr.PrError) as e:
        devops_pr.create(project(tmp_path), c, "feature/x", "T-1", "Fix", body_file(tmp_path), target=target)
    assert e.value.code == 2 and t.calls == []


def test_create_own_org_bad_ticket_exit_2(tmp_path):
    c, t = make(tmp_path, {}, mode="own-org")
    with pytest.raises(devops_pr.PrError) as e:
        devops_pr.create(project(tmp_path), c, "feature/x", "x1", "Fix", body_file(tmp_path), target="feature/v3.0")
    assert e.value.code == 2 and t.calls == []


@pytest.mark.parametrize("ticket,target", [("T-1", "feature/v3.0"), (None, None)])
def test_create_customer_refuses_target_and_missing_ticket(tmp_path, ticket, target):
    c, t = make(tmp_path, {})
    with pytest.raises(devops_pr.PrError) as e:
        devops_pr.create(project(tmp_path), c, "feature/x", ticket, "Fix", body_file(tmp_path), target=target)
    assert e.value.code == 2 and t.calls == []


class TargetClient(CliClient):
    def create_pr(self, source, title, body, draft, target="main", work_item_ids=None):
        self.created.append((source, title, target, work_item_ids))
        return {"pullRequestId": 7}


def _cli_pr_setup(tmp_path, monkeypatch, mode):
    state = tmp_path / "state"
    state.mkdir()
    projects._save(state, [projects.Project(name="proj-a", title="A", folder=str(tmp_path / "repo"),
                                            ticket_source="azure-devops",
                                            wave_plan=str(tmp_path / "plan" / "wave-plan.md"))])
    cl = TargetClient()
    cl.s = settings(tmp_path, mode=mode)
    monkeypatch.setattr(devops_cli, "_load_server", lambda: SimpleNamespace(role="main", state_dir=state))
    monkeypatch.setattr(devops_cli, "_settings_of", lambda p: cl.s)
    monkeypatch.setattr(devops_cli, "_client_for", lambda s: cl)
    return cl


def test_cli_pr_create_own_org_target_and_exit_codes(tmp_path, monkeypatch):
    cl = _cli_pr_setup(tmp_path, monkeypatch, "own-org")
    args = SimpleNamespace(devops_command="pr", pr_command="create", project="proj-a", source="feature/x",
                           ticket=None, title="Fix D-12", body_file=str(body_file(tmp_path)), target="feature/v3.0")
    assert devops_cli.run(args) == 0
    assert cl.created == [("feature/x", "Fix D-12", "feature/v3.0", None)]
    for bad in (None, "main"):
        args.target = bad
        assert devops_cli.run(args) == 2
    assert len(cl.created) == 1


def test_cli_pr_create_customer_target_exit_2(tmp_path, monkeypatch):
    cl = _cli_pr_setup(tmp_path, monkeypatch, "customer")
    args = SimpleNamespace(devops_command="pr", pr_command="create", project="proj-a", source="feature/x",
                           ticket="T-5", title="Fix", body_file=str(body_file(tmp_path)), target="feature/v3.0")
    assert devops_cli.run(args) == 2 and cl.created == []


def test_pr_create_parser_ticket_optional_target_added():
    import argparse
    ap = argparse.ArgumentParser()
    devops_cli.add_parser(ap.add_subparsers(dest="cmd"))
    a = ap.parse_args(["devops", "pr", "create", "--source", "s", "--title", "t", "--body-file", "b",
                       "--project", "p", "--target", "feature/v1.0"])
    assert a.ticket is None and a.target == "feature/v1.0"


def _pr_d(votes):
    return {**pr_with(votes), "title": "AB#1 Fix D-12", "description": "see planning/TICKETS.md"}


def test_publish_own_org_ignores_customer_reviewer_and_internals(tmp_path):
    c, t = make(tmp_path, {("GET", "pullrequests/7?"): _pr_d({OWNER: 10})}, mode="own-org")
    assert c.s.customer_reviewer == CUSTOMER  # set, and still not used
    devops_pr.publish(project(tmp_path), c, 7)
    assert [(x["method"], json.loads(x["body"])) for x in t.writes()] == [("PATCH", {"isDraft": False})]


@pytest.mark.parametrize("votes", [{OWNER: 0}, {}])
def test_publish_own_org_still_needs_owner_vote(tmp_path, votes):
    c, t = make(tmp_path, {("GET", "pullrequests/7?"): _pr_d(votes)}, mode="own-org")
    with pytest.raises(devops_pr.PrError) as e:
        devops_pr.publish(project(tmp_path), c, 7)
    assert e.value.code == 1 and t.writes() == []


def test_publish_customer_still_refuses_internals(tmp_path):
    c, t = make(tmp_path, {("GET", "pullrequests/7?"): _pr_d({OWNER: 10})})
    with pytest.raises(devops_pr.PrError) as e:
        devops_pr.publish(project(tmp_path), c, 7)
    assert e.value.code == 1 and "internal" in str(e.value) and t.writes() == []


def test_reply_own_org_passes_d_number_customer_refuses(tmp_path):
    routes = {("GET", "/threads"): {"value": [{"id": 3}]}}
    c, t = make(tmp_path, routes, mode="own-org")
    devops_pr.reply(c, 7, 3, body_file(tmp_path, "see D-12 and Q-3"))
    assert len(t.writes()) == 1
    c, t = make(tmp_path, routes)
    with pytest.raises(devops_pr.PrError) as e:
        devops_pr.reply(c, 7, 3, body_file(tmp_path, "see D-12 and Q-3"))
    assert e.value.code == 1 and t.writes() == []
