import json
from datetime import datetime, timedelta, timezone

from sf_status import budget, events
from sf_status.projects import Project

NOW = datetime(2026, 11, 22, 12, tzinfo=timezone.utc)
USAGE = {"by_project": {"proj-a": {"usd": 7.5}}}


def proj(**kw):
    return Project(name="proj-a", title="A", folder="/home/user/proj-a", **kw)


def notices(state):
    return [e for e in events.read(state, "proj-a")[0] if e["kind"] == "notice"]


def test_budget_notice_once_per_day(state):
    items = [proj(budget_usd_day=5.0)]
    budget.check(state, items, USAGE, NOW)
    budget.check(state, items, USAGE, NOW + timedelta(hours=1))
    got = notices(state)
    assert [e["title"] for e in got] == ["cost budget exceeded"]
    assert got[0]["level"] == "warning" and got[0]["strand"] == "server"
    assert "7.50" in got[0]["text"] and "5.00" in got[0]["text"]
    assert json.loads((state / "markers" / "budget.json").read_text()) == {"proj-a": "2026-11-22"}
    budget.check(state, items, USAGE, NOW + timedelta(days=1))
    assert len(notices(state)) == 2


def test_budget_no_notice_cases(state):
    budget.check(state, [proj()], USAGE, NOW)  # no budget
    budget.check(state, [proj(budget_usd_day=5.0)], None, NOW)  # no usage
    budget.check(state, [proj(budget_usd_day=7.5)], USAGE, NOW)  # not above
    budget.check(state, [proj(budget_usd_day=5.0)], {"by_project": {"proj-a": {"usd": None}}}, NOW)
    assert notices(state) == []


def test_budget_never_raises(state, monkeypatch):
    def boom(*a, **k):
        raise OSError("disk full\nsecond line")
    monkeypatch.setattr(events, "append", boom)
    budget.check(state, [proj(budget_usd_day=5.0)], USAGE, NOW)
    assert "budget check failed" in (state / "run.log").read_text()
    assert not (state / "markers" / "budget.json").exists()
