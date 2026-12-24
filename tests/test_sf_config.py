import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "hooks"))

import sf_config  # noqa: E402
from sf_config import ChatsConfig, Config, StrandViewConfig, load_config  # noqa: E402

DEFAULT_THRESHOLDS = (150000, 300000)


def write_cfg(home: Path, content, raw: bool = False) -> None:
    d = home / ".claude"
    d.mkdir(parents=True, exist_ok=True)
    p = d / "software-factory.json"
    if raw:
        p.write_bytes(content)
    else:
        p.write_text(json.dumps(content) if not isinstance(content, str) else content)


def test_defaults_without_file(tmp_path):
    cfg = load_config(tmp_path)
    assert cfg.mode == "block"
    assert cfg.thresholds == DEFAULT_THRESHOLDS
    assert cfg.state_dir == tmp_path / ".claude" / "software-factory" / "state"
    assert not (tmp_path / ".claude").exists()


def test_default_home_is_path_home(monkeypatch, tmp_path):
    monkeypatch.setattr(sf_config.Path, "home", classmethod(lambda cls: tmp_path))
    assert load_config().state_dir == tmp_path / ".claude" / "software-factory" / "state"


def test_reads_warn_and_thresholds(tmp_path):
    write_cfg(tmp_path, {"mode": "warn", "context_thresholds": [1000, 2000]})
    cfg = load_config(tmp_path)
    assert cfg == Config(
        "warn",
        (1000, 2000),
        tmp_path / ".claude" / "software-factory" / "state",
        tmp_path / ".claude" / "reminders.md",
    )


def test_invalid_json_gives_defaults(tmp_path):
    write_cfg(tmp_path, "{not json")
    cfg = load_config(tmp_path)
    assert (cfg.mode, cfg.thresholds) == ("block", DEFAULT_THRESHOLDS)


def test_non_object_json_gives_defaults(tmp_path):
    for content in ("[1, 2]", "42", "null", '"warn"'):
        write_cfg(tmp_path, content)
        cfg = load_config(tmp_path)
        assert (cfg.mode, cfg.thresholds) == ("block", DEFAULT_THRESHOLDS)


def test_bad_encoding_gives_defaults(tmp_path):
    write_cfg(tmp_path, b"\xff\xfe\x00{", raw=True)
    cfg = load_config(tmp_path)
    assert (cfg.mode, cfg.thresholds) == ("block", DEFAULT_THRESHOLDS)


def test_unreadable_path_gives_defaults(tmp_path):
    (tmp_path / ".claude" / "software-factory.json").mkdir(parents=True)
    cfg = load_config(tmp_path)
    assert (cfg.mode, cfg.thresholds) == ("block", DEFAULT_THRESHOLDS)


def test_unknown_mode_gives_default(tmp_path):
    for mode in ("off", "WARN", 3, None, ["warn"]):
        write_cfg(tmp_path, {"mode": mode})
        assert load_config(tmp_path).mode == "block"


def test_bad_thresholds_give_default(tmp_path):
    bad = [
        [150000],
        [300000, 150000],
        [1000, 1000],
        [-5, 100],
        [0, 100],
        ["a", "b"],
        [1.5, 2.5],
        [True, 5],
        [1, 2, 3],
        "1000,2000",
        {"a": 1},
        None,
    ]
    for value in bad:
        write_cfg(tmp_path, {"mode": "warn", "context_thresholds": value})
        cfg = load_config(tmp_path)
        assert cfg.thresholds == DEFAULT_THRESHOLDS, value
        assert cfg.mode == "warn", value


def test_valid_thresholds_with_bad_mode_keeps_thresholds(tmp_path):
    write_cfg(tmp_path, {"mode": "nope", "context_thresholds": [10, 20]})
    cfg = load_config(tmp_path)
    assert cfg.mode == "block"
    assert cfg.thresholds == (10, 20)


def test_reminders_file_default(tmp_path):
    cfg = load_config(tmp_path)
    assert cfg.reminders_file == tmp_path / ".claude" / "reminders.md"


def test_reminders_file_override(tmp_path):
    write_cfg(tmp_path, {"reminders_file": "~/x/r.md"})
    cfg = load_config(tmp_path)
    assert cfg.reminders_file == tmp_path / "x" / "r.md"


def test_reminders_file_bad_value_gives_default(tmp_path):
    for value in (5, ""):
        write_cfg(tmp_path, {"reminders_file": value})
        cfg = load_config(tmp_path)
        assert cfg.reminders_file == tmp_path / ".claude" / "reminders.md", value


def test_chats_defaults(tmp_path):
    assert load_config(tmp_path).chats == ChatsConfig(False, True, 10, "auto")


def test_chats_reads_values(tmp_path):
    write_cfg(
        tmp_path,
        {"chats": {"enabled": True, "notify": False, "silent_minutes": 3, "editor": "vscode"}},
    )
    assert load_config(tmp_path).chats == ChatsConfig(True, False, 3, "vscode")


def test_chats_invalid_fields_fall_back_per_field(tmp_path):
    default = ChatsConfig(False, True, 10, "auto")
    write_cfg(
        tmp_path,
        {"chats": {"enabled": "yes", "notify": 1, "silent_minutes": 0, "editor": "vim"}},
    )
    assert load_config(tmp_path).chats == default
    for bad in (-5, True, "10"):
        write_cfg(tmp_path, {"chats": {"silent_minutes": bad}})
        assert load_config(tmp_path).chats == default
    write_cfg(tmp_path, {"chats": []})
    assert load_config(tmp_path).chats == default


def test_chats_questions(tmp_path):
    assert load_config(tmp_path).chats.questions is False
    write_cfg(tmp_path, {"chats": {"enabled": True, "questions": True}})
    assert load_config(tmp_path).chats.questions is True
    for bad in ("yes", 1, None):
        write_cfg(tmp_path, {"chats": {"questions": bad}})
        assert load_config(tmp_path).chats.questions is False


def test_strand_view_default_off(tmp_path):
    assert load_config(tmp_path).strand_view == StrandViewConfig(enabled=False)


def test_strand_view_on(tmp_path):
    write_cfg(tmp_path, {"strand_view": {"enabled": True}})
    assert load_config(tmp_path).strand_view.enabled is True


def test_strand_view_invalid(tmp_path):
    for bad in ({"enabled": "yes"}, [], "on", {"enabled": 1}):
        write_cfg(tmp_path, {"strand_view": bad})
        assert load_config(tmp_path).strand_view.enabled is False
