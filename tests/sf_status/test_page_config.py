import json
from pathlib import Path

import pytest

from sf_status.cli import main
from sf_status.page.config import PageConfig, load_page_config, page_dir

SLUG = "0a1b2c3d-4e5f-6789-abcd-ef0123456789"


def write_settings(home: Path, content) -> None:
    d = home / ".claude"
    d.mkdir(parents=True, exist_ok=True)
    (d / "software-factory.json").write_text(json.dumps(content))


def test_default_is_off(tmp_path):
    cfg = load_page_config(tmp_path)
    assert cfg == PageConfig() and cfg.enabled is False
    assert (cfg.write_minutes, cfg.read_minutes, cfg.model) == (20, 10, "haiku")


def test_section_is_read(tmp_path):
    write_settings(tmp_path, {"page": {"slug": SLUG, "write_minutes": 5, "read_minutes": 2, "model": "sonnet"}})
    cfg = load_page_config(tmp_path)
    assert (cfg.slug, cfg.write_minutes, cfg.read_minutes, cfg.model) == (SLUG, 5, 2, "sonnet")
    assert cfg.enabled is True


@pytest.mark.parametrize("content", ["not json", [], {"page": []}, {"page": "x"}, {"server": {}}])
def test_unreadable_or_wrong_shape_is_off(tmp_path, content):
    d = tmp_path / ".claude"
    d.mkdir()
    (d / "software-factory.json").write_text(content if isinstance(content, str) else json.dumps(content))
    assert load_page_config(tmp_path) == PageConfig()


@pytest.mark.parametrize("bad", [{"slug": 5}, {"slug": ""}, {"slug": "not-a-uuid"},
                                 {"slug": SLUG.upper()}, {"slug": SLUG + "\n"}])
def test_invalid_slug_means_off(tmp_path, bad):
    write_settings(tmp_path, {"page": bad})
    assert load_page_config(tmp_path).enabled is False


@pytest.mark.parametrize("key,bad", [("write_minutes", 0), ("write_minutes", -3), ("write_minutes", "5"),
                                     ("read_minutes", True), ("read_minutes", 1.5), ("model", "gpt"), ("model", 3)])
def test_invalid_values_fall_back_per_key(tmp_path, key, bad):
    write_settings(tmp_path, {"page": {"slug": SLUG, key: bad}})
    cfg = load_page_config(tmp_path)
    assert cfg.slug == SLUG and cfg.enabled is True
    assert getattr(cfg, key) == getattr(PageConfig(), key)


def test_page_dir_is_not_created(tmp_path):
    assert page_dir(tmp_path) == tmp_path / "page"
    assert not (tmp_path / "page").exists()


def test_loading_creates_nothing(tmp_path):
    load_page_config(tmp_path)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("sub", ["init", "baseline"])
def test_page_commands_not_implemented_yet(sub, capsys):
    assert main(["page", sub]) == 2
    err = capsys.readouterr().err
    assert err == "sf-status: not implemented yet\n"
