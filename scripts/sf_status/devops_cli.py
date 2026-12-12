"""Shared pieces of the `sf-status devops ...` commands (extended by later tasks)."""
import sys


def require_main(cfg) -> None:
    """Devops commands run on the main server only; anything else exits with code 2."""
    if getattr(cfg, "role", "") != "main":
        print("sf-status: devops commands run only on the main server (role main); "
              f"this server has role {getattr(cfg, 'role', '')!r}", file=sys.stderr)
        raise SystemExit(2)
