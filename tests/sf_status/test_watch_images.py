import os
import subprocess
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from sf_status.review import PNG_MAGIC
from sf_status.watch import images
from sf_status.watch.config import Server, WatchConfig, WatchProject

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
PNG = PNG_MAGIC + b"data"


def _cfg(tmp_path):
    return WatchConfig(servers=(Server("server-a", "user@server-a"),),
                       projects=(WatchProject("proj-a", "server-a", None),), state_dir=tmp_path / "state")


def _item(**kw):
    ref = {"server": "server-a", "project": "proj-a", "strand": "s1", "round": 2, "names": ["01.png", "02.png"]}
    ref.update(kw)
    return {"key": "server-a/proj-a/review/s1/2", "kind": "review", "ref": ref}


class Fake:
    def __init__(self, stdout=PNG, rc=0, stderr=b""):
        self.calls, self.stdout, self.rc, self.stderr = [], stdout, rc, stderr

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        return SimpleNamespace(returncode=self.rc, stdout=self.stdout, stderr=self.stderr)


def test_fetch_uses_cache_and_checks_png(tmp_path):
    cfg, f = _cfg(tmp_path), Fake()
    res = images.fetch(cfg, _item(), "01.png", NOW, f)
    path = cfg.state_dir / "reviews" / "server-a" / "proj-a" / "s1" / "2" / "01.png"
    assert res == {"ok": True, "path": str(path)} and path.read_bytes() == PNG
    argv, kw = f.calls[0]
    assert argv[-1] == "sf-status review image --project proj-a --strand s1 --round 2 --name 01.png"
    assert kw["timeout"] == 60 and kw["capture_output"] is True and "encoding" not in kw
    assert images.fetch(cfg, _item(), "01.png", NOW, f)["ok"] and len(f.calls) == 1


def test_fetch_refuses_non_png_and_caches_nothing(tmp_path):
    cfg = _cfg(tmp_path)
    res = images.fetch(cfg, _item(), "01.png", NOW, Fake(stdout=b"<html>nope"))
    assert res["ok"] is False and res["message"]
    assert not (cfg.state_dir / "reviews" / "server-a" / "proj-a" / "s1" / "2").exists() or \
        not list((cfg.state_dir / "reviews").rglob("*.png"))
    big = images.fetch(cfg, _item(), "01.png", NOW, Fake(stdout=PNG_MAGIC + b"x" * (5 * 1024 * 1024)))
    assert big["ok"] is False
    # a broken cache file is fetched again
    p = cfg.state_dir / "reviews" / "server-a" / "proj-a" / "s1" / "2"
    p.mkdir(parents=True, exist_ok=True)
    (p / "01.png").write_bytes(b"junk")
    f = Fake()
    assert images.fetch(cfg, _item(), "01.png", NOW, f)["ok"] and len(f.calls) == 1


def test_fetch_refuses_unknown_name_and_failed_ssh(tmp_path):
    cfg, f = _cfg(tmp_path), Fake()
    for name in ("03.png", "../01.png", "01.png/x"):
        assert images.fetch(cfg, _item(), name, NOW, f)["ok"] is False
    assert images.fetch(cfg, _item(project="../x"), "01.png", NOW, f)["ok"] is False
    assert f.calls == []
    res = images.fetch(cfg, _item(), "01.png", NOW, Fake(stdout=b"", rc=1, stderr=b"sf-status: no such image\n"))
    assert res == {"ok": False, "message": "Server: sf-status: no such image"}

    def boom(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 60)
    assert images.fetch(cfg, _item(), "01.png", NOW, boom)["ok"] is False


def test_prune_removes_closed_rounds_and_old_files(tmp_path):
    cfg = _cfg(tmp_path)
    root = cfg.state_dir / "reviews" / "server-a" / "proj-a"
    for strand, rnd in (("s1", "2"), ("s1", "1"), ("s2", "1")):
        d = root / strand / rnd
        d.mkdir(parents=True)
        (d / "01.png").write_bytes(PNG)
        (d / "02.png").write_bytes(PNG)
    old = (NOW - timedelta(days=15)).timestamp()
    os.utime(root / "s1" / "2" / "02.png", (old, old))
    images.prune(cfg, {"server-a/proj-a/review/s1/2"}, NOW)
    assert (root / "s1" / "2" / "01.png").exists() and not (root / "s1" / "2" / "02.png").exists()
    assert not (root / "s1" / "1").exists() and not (root / "s2").exists()
    images.prune(cfg, set(), NOW)
    assert not (cfg.state_dir / "reviews" / "server-a").exists()
    images.prune(cfg, set(), NOW)  # nothing left, must not raise
