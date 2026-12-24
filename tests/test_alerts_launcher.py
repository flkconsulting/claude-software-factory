import json
import subprocess
import sys
from pathlib import Path

import pytest

LAUNCHER = Path(__file__).resolve().parent.parent / "hooks" / "alerts_launcher.py"
sys.path.insert(0, str(LAUNCHER.parent))
from alerts_launcher import find_plugin  # noqa: E402


def register(home, plugins, raw=None):
    d = home / ".claude" / "plugins"
    d.mkdir(parents=True)
    (d / "installed_plugins.json").write_text(
        raw if raw is not None else json.dumps({"version": 2, "plugins": plugins}), encoding="utf-8")


def plugin(home, script):
    hooks = home / "plugin" / "hooks"
    hooks.mkdir(parents=True)
    (hooks / "chat_remind.py").write_text(script, encoding="utf-8")
    return home / "plugin"


def launch(home):
    return subprocess.run([sys.executable, str(LAUNCHER)], capture_output=True, text=True,
                          env={"HOME": str(home), "PATH": "/usr/bin:/bin"}, timeout=30)


def test_runs_the_installed_version(tmp_path):
    root = plugin(tmp_path, "import sys, pathlib\n"
                            "pathlib.Path(__file__).with_name('ran').write_text(sys.executable + ' '.join(sys.argv[1:]))\n")
    register(tmp_path, {"other@x": [{"installPath": "/nowhere"}],
                        "software-factory@market": [{"scope": "user", "installPath": str(root)}]})
    assert find_plugin(tmp_path) == root
    assert launch(tmp_path).returncode == 0
    assert (root / "hooks" / "ran").read_text() == sys.executable + "--tick"


@pytest.mark.parametrize("plugins,raw", [
    (None, None), ({}, None), (None, "{"), (None, "[]"), (None, '{"plugins": []}'),
    ({"software-factory@m": [{"installPath": "/nowhere/at/all"}]}, None),
    ({"software-factory@m": [{}]}, None), ({"software-factory@m": 5}, None),
    ({"software-factory@m": [{"installPath": 5}]}, None)])
def test_no_plugin_is_quiet(tmp_path, plugins, raw):
    if plugins is not None or raw is not None:
        register(tmp_path, plugins, raw)
    assert find_plugin(tmp_path) is None
    r = launch(tmp_path)
    assert (r.returncode, r.stdout) == (0, "")


def test_passes_commands_on(tmp_path):
    root = plugin(tmp_path, "import sys\nprint(sys.argv[1:])\nsys.exit(1)\n")
    register(tmp_path, {"software-factory@m": [{"installPath": str(root)}]})
    r = subprocess.run([sys.executable, str(LAUNCHER), "--dismiss", "proj-a"], capture_output=True,
                       text=True, env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}, timeout=30)
    assert (r.returncode, r.stdout) == (1, "['--dismiss', 'proj-a']\n")
