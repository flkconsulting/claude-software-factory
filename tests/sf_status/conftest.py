import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "scripts"))

from sf_status.config import ServerConfig  # noqa: E402


@pytest.fixture
def state(tmp_path) -> Path:
    return tmp_path


@pytest.fixture
def cfg(tmp_path) -> ServerConfig:
    return ServerConfig(enabled=True, state_dir=tmp_path, usage_report=False)


class FakeClaude:
    """Recorder replacing `page.claude.invoke`; `calls` holds (mode, prompt, schema), `read_files` per call."""

    def __init__(self):
        self.calls: list[tuple] = []
        self.read_files: list[tuple] = []
        self.cwds: list = []
        self.contents: list[dict] = []  # read_files content at call time (staged copies vanish afterwards)
        self._queue: list = []

    def queue(self, *results) -> None:
        self._queue.extend(results)

    def __call__(self, prompt, *, mode, model, schema, cwd, read_files=()):
        from sf_status.page.claude import Result
        self.calls.append((mode, prompt, schema))
        self.read_files.append(tuple(read_files))
        self.cwds.append(cwd)
        from pathlib import Path
        self.contents.append({f: Path(f).read_bytes() for f in read_files if Path(f).is_file()})
        return self._queue.pop(0) if self._queue else Result(None, 0)


@pytest.fixture
def fake_claude(monkeypatch) -> FakeClaude:
    fake = FakeClaude()
    monkeypatch.setattr("sf_status.page.claude.invoke", fake)
    return fake


@pytest.fixture(autouse=True)
def _no_real_claude(request, monkeypatch):
    """Page tests must never start the real `claude` process."""
    if not request.module.__name__.rsplit(".", 1)[-1].startswith("test_page"):
        return
    import subprocess
    real_run = subprocess.run

    def guard(argv, *args, **kwargs):
        if argv and Path(str(argv[0])).name == "claude":
            raise AssertionError("test reached subprocess for `claude`; use fake_claude")
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr("sf_status.page.claude.subprocess.run", guard)
