import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "scripts"))

from sf_status.config import ServerConfig  # noqa: E402


@pytest.fixture(autouse=True)
def strand_view_off(monkeypatch):
    """The switch is read from the real ~/.claude/software-factory.json; tests must not depend on the machine."""
    from sf_status import collect
    monkeypatch.setattr(collect, "strand_view_enabled", lambda: False)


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


@pytest.fixture(autouse=True)
def _no_real_ssh(monkeypatch):
    """No test may start the real `ssh`, `scp` or `docker`; use fake_ssh or replace the effect."""
    import subprocess
    real_run, real_popen = subprocess.run, subprocess.Popen

    def blocked(argv) -> bool:
        first = argv if isinstance(argv, (str, bytes, Path)) else (argv[0] if argv else "")
        return Path(str(first)).name in ("ssh", "scp", "docker")

    def run_guard(argv, *args, **kwargs):
        if blocked(argv):
            raise AssertionError(f"test reached subprocess for {argv[0]!r}; use fake_ssh or replace the effect")
        return real_run(argv, *args, **kwargs)

    class PopenGuard(real_popen):
        def __init__(self, argv, *args, **kwargs):
            if blocked(argv):
                raise AssertionError(f"test reached subprocess for {argv[0]!r}; use fake_ssh or replace the effect")
            super().__init__(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run_guard)
    monkeypatch.setattr(subprocess, "Popen", PopenGuard)


class FakeSsh:
    """Recorder replacing effects.ssh/scp/remote_tmux_sessions.

    `routes[target]` is called as route(command, stdin) and returns (exit code, stdout, stderr) or None
    (timeout); a target without a route behaves like a timeout. `calls` holds every call as a tuple
    (kind, target, ...): ("ssh", target, command, stdin), ("scp", target, local, remote_path),
    ("tmux", target)."""

    def __init__(self):
        self.routes: dict = {}
        self.calls: list[tuple] = []
        self.sessions: dict[str, list[tuple[str, str]] | None] = {}  # target -> remote_tmux_sessions result

    def ssh(self, target, command, timeout=30, stdin=None):
        self.calls.append(("ssh", target, command, stdin))
        route = self.routes.get(target)
        return route(command, stdin) if route else None

    def scp(self, target, local, remote_path, timeout=30):
        self.calls.append(("scp", target, local, remote_path))
        route = self.routes.get(target)
        if route is None:
            return False
        result = route(f"scp {remote_path}", None)
        return result is not None and result[0] == 0

    def remote_tmux_sessions(self, target):
        self.calls.append(("tmux", target))
        return self.sessions.get(target)


@pytest.fixture
def fake_ssh(monkeypatch) -> FakeSsh:
    from sf_status import effects
    fake = FakeSsh()
    monkeypatch.setattr(effects, "ssh", fake.ssh)
    monkeypatch.setattr(effects, "scp", fake.scp)
    monkeypatch.setattr(effects, "remote_tmux_sessions", fake.remote_tmux_sessions)
    return fake


@pytest.fixture(autouse=True)
def _no_docker(monkeypatch):
    """By default there is no docker: cleanup finds nothing. Tests of cleanup replace effects.docker_*."""
    from sf_status import effects
    monkeypatch.setattr(effects, "docker_ps", lambda host=None: None)
    monkeypatch.setattr(effects, "docker_rm", lambda ids, host=None: False)
    monkeypatch.setattr(effects, "docker_images", lambda host=None: None)
    monkeypatch.setattr(effects, "docker_rmi", lambda refs, host=None: False)
    monkeypatch.setattr(effects, "docker_image_prune", lambda host=None: False)
    monkeypatch.setattr(effects, "docker_builder_prune", lambda host=None: None)
    monkeypatch.setattr(effects, "docker_root_dir", lambda: None)
