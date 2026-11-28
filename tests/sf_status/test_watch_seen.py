import json

from sf_status.watch.seen import mark


def _item(key):
    return {"key": key, "project": "p", "group": "yours", "kind": "x", "title": "t",
            "detail": "", "since": None, "source": "s"}


def _snap(*keys, reminders=()):
    return {"projects": [{"name": "p", "running": [_item("r/1")], "yours": [_item(k) for k in keys],
                          "done": [_item("d/1")]}],
            "reminders": [_item(k) for k in reminders], "new": []}


def test_first_run_all_new(tmp_path):
    out = mark(_snap("a", "b", reminders=("r",)), tmp_path / "seen.json")
    assert out["new"] == ["a", "b", "r"]


def test_second_run_nothing_new(tmp_path):
    path = tmp_path / "seen.json"
    mark(_snap("a"), path)
    assert mark(_snap("a"), path)["new"] == []
    assert json.loads(path.read_text(encoding="utf-8")) == {"keys": ["a"]}


def test_state_change_is_new_and_pruned(tmp_path):
    path = tmp_path / "seen.json"
    mark(_snap("s/p/strand/a/waiting"), path)
    out = mark(_snap("s/p/strand/a/blocked"), path)
    assert out["new"] == ["s/p/strand/a/blocked"]
    assert json.loads(path.read_text(encoding="utf-8")) == {"keys": ["s/p/strand/a/blocked"]}


def test_no_save_keeps_file(tmp_path):
    path = tmp_path / "seen.json"
    mark(_snap("a"), path, save=False)
    assert not path.exists()
    mark(_snap("a"), path)
    before = path.read_text(encoding="utf-8")
    assert mark(_snap("a", "b"), path, save=False)["new"] == ["b"]
    assert path.read_text(encoding="utf-8") == before


def test_broken_file_counts_as_empty(tmp_path):
    path = tmp_path / "seen.json"
    for bad in ("{not json", '["x"]', '{"keys": 5}'):
        path.write_text(bad, encoding="utf-8")
        assert mark(_snap("a"), path, save=False)["new"] == ["a"]


def test_pending_never_new(tmp_path):
    snap = _snap("a", "b")
    snap["projects"][0]["yours"][0]["pending"] = True
    assert mark(snap, tmp_path / "seen.json")["new"] == ["b"]
