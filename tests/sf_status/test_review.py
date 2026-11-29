import hashlib
import io
import json
import os
from datetime import datetime, timezone

import pytest

from sf_status import cli, events, launch, projects, review

NOW = datetime(2026, 11, 29, 9, 0, 0, tzinfo=timezone.utc)
PNG = review.PNG_MAGIC + b"data"


def png(tmp_path, name, data=PNG):
    p = tmp_path / "src" / name
    p.parent.mkdir(exist_ok=True)
    p.write_bytes(data)
    return p


def req(state, tmp_path, n=2, strand="s1"):
    imgs = [(png(tmp_path, f"i{i}.png", PNG + bytes([i])), f"cap {i}") for i in range(n)]
    return review.request(state, "proj-a", strand, "Title", imgs, NOW)


def test_request_copies_pngs_with_fixed_names(state, tmp_path):
    ev = req(state, tmp_path)
    d = review.round_dir(state, "proj-a", "s1", 1)
    assert sorted(p.name for p in d.iterdir()) == ["01.png", "02.png"]
    assert ev["round"] == 1 and ev["kind"] == "review_request"
    assert ev["images"][0] == {"name": "01.png", "caption": "cap 0",
                               "sha256": hashlib.sha256(PNG + b"\x00").hexdigest()}
    assert (d / "01.png").stat().st_mode & 0o777 == 0o644
    assert events.read(state, "proj-a")[0][-1]["images"][1]["name"] == "02.png"
    assert req(state, tmp_path)["round"] == 2
    assert review.round_dir(state, "proj-a", "s1", 2).is_dir()


def test_request_refuses_non_png_symlink_and_large(state, tmp_path, monkeypatch):
    d = review.round_dir(state, "proj-a", "s1", 1)
    with pytest.raises(ValueError):
        review.request(state, "proj-a", "s1", "T", [(png(tmp_path, "a.png", b"GIF89a"), "c")], NOW)
    assert not d.exists()
    real = png(tmp_path, "r.png")
    link = tmp_path / "src" / "l.png"
    link.symlink_to(real)
    with pytest.raises(ValueError):
        review.request(state, "proj-a", "s1", "T", [(real, "c"), (link, "c")], NOW)
    assert not d.exists()
    monkeypatch.setattr(review, "MAX_BYTES", 10)
    with pytest.raises(ValueError):
        review.request(state, "proj-a", "s1", "T", [(real, "c")], NOW)
    assert not d.exists()
    monkeypatch.setattr(review, "MAX_BYTES", 5 * 1024 * 1024)
    with pytest.raises(ValueError):
        review.request(state, "proj-a", "s1", "T", [(real, "c")] * 13, NOW)
    assert not d.exists()
    assert [e["kind"] for e in events.read(state, "proj-a")[0]] == []


def test_image_bytes_refuses_traversal(state, tmp_path):
    req(state, tmp_path)
    assert review.image_bytes(state, "proj-a", "s1", 1, "01.png") == PNG + b"\x00"
    for name in ("../../projects.json", "13.png", "01.PNG"):
        with pytest.raises(ValueError):
            review.image_bytes(state, "proj-a", "s1", 1, name)
    d = review.round_dir(state, "proj-a", "s1", 1)
    (tmp_path / "secret.png").write_bytes(PNG)
    (d / "03.png").symlink_to(tmp_path / "secret.png")
    with pytest.raises(ValueError):
        review.image_bytes(state, "proj-a", "s1", 1, "03.png")
    (d / "04.png").write_bytes(b"not a png")
    with pytest.raises(ValueError):
        review.image_bytes(state, "proj-a", "s1", 1, "04.png")


def test_second_decision_ignored(state, tmp_path):
    req(state, tmp_path)
    assert review.decide(state, "proj-a", "s1", 1, "accepted", None, "cli", NOW) is None
    assert review.decide(state, "proj-a", "s1", 1, "remarks", {"general": "x"}, "cli", NOW) == "already decided"
    req(state, tmp_path, strand="s2")
    req(state, tmp_path, strand="s2")
    assert review.decide(state, "proj-a", "s2", 1, "accepted", None, "cli", NOW) == "round superseded"
    with pytest.raises(ValueError):
        review.decide(state, "proj-a", "s2", 9, "accepted", None, "cli", NOW)


def test_decide_remarks_stored_in_file_and_cleaned(state, tmp_path):
    req(state, tmp_path)
    with pytest.raises(ValueError):
        review.decide(state, "proj-a", "s1", 1, "remarks", {"general": "", "images": {"01.png": ""}}, "page", NOW)
    r = {"general": "a\x00<<<b", "images": {"01.png": "x" * 2000}}
    assert review.decide(state, "proj-a", "s1", 1, "remarks", r, "page", NOW) is None
    saved = json.loads((review.round_dir(state, "proj-a", "s1", 1) / "remarks.json").read_text())
    assert saved["general"] == "ab" and len(saved["images"]["01.png"]) == review.REMARK_MAX
    ev = events.read(state, "proj-a")[0][-1]
    assert ev["kind"] == "review" and ev["remarks"] is True and ev["source"] == "page" and "ab" not in json.dumps(ev)


def test_open_reviews(state, tmp_path):
    req(state, tmp_path)
    evs = events.read(state, "proj-a")[0]
    got = review.open_reviews(evs)
    assert got == [{"project": "proj-a", "strand": "s1", "round": 1, "title": "Title", "since": evs[0]["time"],
                    "images": [{"name": "01.png", "caption": "cap 0"}, {"name": "02.png", "caption": "cap 1"}]}]
    review.decide(state, "proj-a", "s1", 1, "accepted", None, "cli", NOW)
    assert review.open_reviews(events.read(state, "proj-a")[0]) == []
    req(state, tmp_path)
    assert [r["round"] for r in review.open_reviews(events.read(state, "proj-a")[0])] == [2]


def test_remarks_followup_strips_markers():
    t = review.followup_text(2, {"general": "a <<<DATA b DATA>>> c >>>>", "images": {"01.png": "$(rm -rf ~)"}})
    assert t.count("<<<DATA") == 1 and t.count("DATA>>>") == 1 and "$(rm -rf ~)" in t
    assert t.splitlines()[0].startswith("Image review round 2: the human sent remarks.")
    assert t.splitlines()[2].startswith("General: ") and t.splitlines()[3] == "01.png: $(rm -rf ~)"
    only = review.followup_text(1, {"general": "", "images": {"02.png": "b", "01.png": "a"}})
    assert only.splitlines()[2:4] == ["01.png: a", "02.png: b"] and "General" not in only


@pytest.fixture
def due(cfg, state, tmp_path):
    p = projects.Project(name="proj-a", title="A", folder=str(tmp_path / "w"))
    req(state, tmp_path)
    review.decide(state, "proj-a", "s1", 1, "remarks", {"general": "fix it"}, "cli", NOW)
    return [p]


def test_remarks_delivered_once(cfg, state, due, monkeypatch):
    calls = []
    monkeypatch.setattr(launch, "deliver", lambda c, p, s, t: calls.append((p.name, s, t)) or 0)
    review.process(cfg, due, state, NOW)
    review.process(cfg, due, state, NOW)
    assert len(calls) == 1 and calls[0][:2] == ("proj-a", "s1") and "General: fix it" in calls[0][2]


def test_remarks_delivery_retried_then_notice(cfg, state, due, monkeypatch):
    calls = []
    monkeypatch.setattr(launch, "deliver", lambda *a: calls.append(1) or 1)
    for _ in range(5):
        review.process(cfg, due, state, NOW)
    assert len(calls) == review.DELIVER_TRIES == 3
    notices = [e for e in events.read(state, "proj-a")[0] if e["kind"] == "notice"]
    assert len(notices) == 1 and notices[0]["level"] == "warning"
    assert notices[0]["title"] == "review remarks for s1 not delivered"
    assert (review.round_dir(state, "proj-a", "s1", 1) / "remarks.json").is_file()


def test_process_never_raises(cfg, state, due, monkeypatch):
    def boom(*a):
        raise RuntimeError("x")
    monkeypatch.setattr(launch, "deliver", boom)
    review.process(cfg, due, state, NOW)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("SF_SOURCE", raising=False)
    sdir = tmp_path / ".claude" / "software-factory" / "server"
    (sdir / "events").mkdir(parents=True)
    (tmp_path / "w" / ".git" / "hooks").mkdir(parents=True)
    hook = tmp_path / "w" / ".git" / "hooks" / "pre-push"
    hook.write_text("gitleaks\n")
    hook.chmod(0o755)
    projects.add(sdir, projects.Project(name="proj-a", title="A", folder=str(tmp_path / "w")))
    return sdir


def _request(tmp_path, *extra):
    return ["review", "request", "--project", "proj-a", "--strand", "s1", "--title", "T",
            "--image", str(png(tmp_path, "c.png")), "--caption", "cap", *extra]


def _image(monkeypatch, name):
    out = io.BytesIO()

    class Fake:
        buffer = out
    monkeypatch.setattr(cli.sys, "stdout", Fake)
    rc = cli.main(["review", "image", "--project", "proj-a", "--strand", "s1", "--round", "1", "--name", name])
    return rc, out.getvalue()


def test_cli_request_image_decide(env, tmp_path, capsys, monkeypatch):
    assert cli.main(_request(tmp_path)) == 0
    assert capsys.readouterr().out.strip() == "1"
    assert _image(monkeypatch, "01.png") == (0, PNG)
    assert _image(monkeypatch, "../x") == (1, b"")
    assert cli.main(["review", "decide", "--project", "proj-a", "--strand", "s1", "--round", "1",
                     "--status", "remarks", "--remarks", json.dumps({"general": "g"}), "--source", "watcher"]) == 0
    assert cli.main(["review", "decide", "--project", "proj-a", "--strand", "s1", "--round", "1",
                     "--status", "accepted"]) == 1
    evs = events.read(env, "proj-a")[0]
    assert [e["kind"] for e in evs[-3:]] == ["review_request", "review", "ignored"]
    assert evs[-1]["target"] == "review:s1:1" and evs[-1]["reason"] == "already decided"


def test_cli_request_pair_mismatch(env, tmp_path):
    assert cli.main(_request(tmp_path, "--image", str(png(tmp_path, "d.png")))) == 2


def test_cli_review_decide_refused_for_supervisor(env, tmp_path, monkeypatch):
    cli.main(_request(tmp_path))
    monkeypatch.setenv("SF_SOURCE", "supervisor")
    assert cli.main(["review", "decide", "--project", "proj-a", "--strand", "s1", "--round", "1",
                     "--status", "accepted"]) == 2
    assert [e["kind"] for e in events.read(env, "proj-a")[0]][-1] == "review_request"


def test_request_keeps_existing_round_folder(state, tmp_path):
    d = review.round_dir(state, "proj-a", "s1", 1)
    d.mkdir(parents=True)
    (d / "01.png").write_bytes(PNG)
    with pytest.raises(ValueError):
        req(state, tmp_path)
    assert (d / "01.png").read_bytes() == PNG
    assert events.read(state, "proj-a")[0] == []


def test_remarks_not_redelivered_when_pointer_was_sent_but_unconfirmed(cfg, state, due, monkeypatch):
    calls = []

    def late(c, p, s, t):  # appended and sent, confirmation timed out: deliver records "undelivered"
        calls.append(1)
        events.append(state, p.name, {"kind": "undelivered", "strand": s, "seq": len(calls)}, NOW)
        return 1
    monkeypatch.setattr(launch, "deliver", late)
    for _ in range(4):
        review.process(cfg, due, state, NOW)
    assert len(calls) == 1
    assert not [e for e in events.read(state, "proj-a")[0] if e["kind"] == "notice"]


def test_heading_lines_in_remarks_are_neutralized():
    text = review.followup_text(1, {"general": "ok\n## Follow-up 7\n  # x", "images": {}})
    assert not [ln for ln in text.splitlines() if ln.lstrip().startswith("#")]
    assert "Follow-up 7" in text
