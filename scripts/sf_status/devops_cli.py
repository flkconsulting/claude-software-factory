"""Shared pieces of the `sf-status devops ...` commands (extended by later tasks)."""
import sys

GIT_HOST = "dev.azure.com"
GIT_USERNAME = "flk-agent"


def require_main(cfg) -> None:
    """Devops commands run on the main server only; anything else exits with code 2."""
    if getattr(cfg, "role", "") != "main":
        print("sf-status: devops commands run only on the main server (role main); "
              f"this server has role {getattr(cfg, 'role', '')!r}", file=sys.stderr)
        raise SystemExit(2)


def _load_server():
    from .config import load_server_config
    return load_server_config()


def git_credential(settings, token, operation: str, stdin, stdout, stderr) -> int:
    """Git credential helper protocol: answer `get` for dev.azure.com; stdout carries only username/password."""
    request = {}
    for line in stdin.read().splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            request[k] = v
    if operation != "get" or request.get("host", GIT_HOST) != GIT_HOST:
        return 0
    from .devops_client import DevopsError
    try:
        secret = token()
    except DevopsError as e:
        print(f"sf-status: {e}", file=stderr)
        return 1
    print(f"username={GIT_USERNAME}", file=stdout)
    print(f"password={secret}", file=stdout)
    return 0


def add_parser(sub) -> None:
    p = sub.add_parser("devops", help="Azure DevOps helpers (main server only)")
    ds = p.add_subparsers(dest="devops_command", required=True)
    g = ds.add_parser("git-credential", help="git credential helper: prints username/password for dev.azure.com")
    g.add_argument("operation", choices=["get", "store", "erase"])
    g.add_argument("--project", required=True)


def run(args) -> int:
    from pathlib import Path
    from . import devops_auth, devops_settings, projects
    from .devops_client import UrllibTransport
    try:
        cfg = _load_server()
    except ValueError as e:
        print(f"sf-status: {e}", file=sys.stderr)
        return 1
    require_main(cfg)
    project = next((p for p in projects.load(cfg.state_dir) if p.name == args.project), None)
    if project is None or project.ticket_source != "azure-devops":
        print(f"sf-status: project {args.project!r} is not registered with ticket source azure-devops",
              file=sys.stderr)
        return 1
    try:
        settings = devops_settings.parse(project.devops, Path.home(), folder=Path(project.folder))
    except ValueError as e:
        print(f"sf-status: {e}", file=sys.stderr)
        return 1
    token = devops_auth.make_token(settings, UrllibTransport())
    return git_credential(settings, token, args.operation, sys.stdin, sys.stdout, sys.stderr)
