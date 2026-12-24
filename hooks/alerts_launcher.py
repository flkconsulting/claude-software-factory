#!/usr/bin/env python3
"""Started by launchd every 30 seconds: runs chat_remind.py of the installed plugin.

Only this file is copied to ~/.claude/software-factory/bin/. It looks the plugin folder
up each time, so an update of the plugin takes effect at once. Without the plugin it ends
quietly; the overview page then shows that nobody reminds. Arguments (--list,
--dismiss <project>, --test-phone) are passed on, without any it is one run (--tick).
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

RUN_TIMEOUT = 120  # launchd starts no second run while one hangs


def find_plugin(home: Path) -> Path | None:
    try:
        data = json.loads((home / ".claude" / "plugins" / "installed_plugins.json")
                          .read_text(encoding="utf-8"))
        for name, entries in data["plugins"].items():
            if name.startswith("software-factory@"):
                for entry in entries:
                    path = Path(entry["installPath"])
                    if (path / "hooks" / "chat_remind.py").is_file():
                        return path
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


def main(argv: list[str]) -> int:
    plugin = find_plugin(Path.home())
    if plugin is not None:
        try:
            done = subprocess.run([sys.executable, str(plugin / "hooks" / "chat_remind.py"),
                                   *(argv or ["--tick"])], timeout=RUN_TIMEOUT)
            return done.returncode
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"alerts_launcher: {type(exc).__name__}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
