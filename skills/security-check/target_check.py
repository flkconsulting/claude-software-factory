#!/usr/bin/env python3
"""Check a scan target against the `## Targets` section of a project profile.

Usage: target_check.py <profile.md> <target>
Exit 0 = allowed, 1 = refused, 2 = usage or profile error. No DNS lookups.
"""
import ipaddress
import re
import sys
from typing import NamedTuple
from urllib.parse import urlsplit

DEFAULT_PORTS = {"http": 80, "https": 443}


class Target(NamedTuple):
    host: str
    port: "int | None"
    approved: "str | None"


def _norm(host: str) -> str:
    return host.strip().lower().rstrip(".")


def _split(target: str):
    """Return (host, port, scheme) from a URL, host:port or bare host."""
    if re.search(r"[@\\\s\x00-\x1f\x7f]", target) or not target:
        raise ValueError(f"ambiguous target {target!r}")
    t = target
    if "," in t:
        raise ValueError(f"list of targets not allowed: {target!r}")
    if "://" not in t and "/" in t:
        raise ValueError(f"path or network range without scheme not allowed: {target!r}")
    try:
        ip = ipaddress.ip_address(t.strip("[]"))
        return _norm(str(ip)), None, ""
    except ValueError:
        pass
    has_scheme = "://" in t
    parts = urlsplit(t if has_scheme else "//" + t)
    host = parts.hostname
    if not host:
        raise ValueError(f"no host in {target!r}")
    if not has_scheme and re.fullmatch(r"[\d.]+-[\d.-]*", host):
        raise ValueError(f"address range not allowed: {target!r}")
    return _norm(host), parts.port, parts.scheme.lower() if has_scheme else ""


def host_of(target: str) -> "tuple[str, int | None]":
    host, port, _ = _split(target)
    return host, port


def parse_targets(text: str, section: str = "Targets") -> "list[Target]":
    targets = []
    in_section = False
    for line in text.splitlines():
        s = line.strip()
        if re.match(r"#+\s", s):
            if "forbidden" in s.lower() and not re.fullmatch(r"##\s+forbidden targets\s*", s, re.I):
                raise ValueError(f"heading {s!r} looks like a forbidden-targets section: use exactly '## Forbidden targets'")
            in_section = re.fullmatch(r"##\s+" + re.escape(section) + r"\s*", s, re.I) is not None
            continue
        if s.startswith("#"):
            continue
        if in_section and section == "Targets" and re.match(r"forbidden", s.lstrip("-*_> \t"), re.I):
            raise ValueError("'Forbidden targets' line inside '## Targets': use its own section '## Forbidden targets'")
        if not in_section or not s.startswith("-"):
            continue
        entry, _, rest = s[1:].partition("|")
        entry = entry.strip()
        if not entry:
            continue
        host, port = host_of(entry)
        m = re.match(r'\s*approved:\s*"(.*)"\s*$', rest)
        approved = m.group(1).strip() if m and m.group(1).strip() else None
        targets.append(Target(host, port, approved))
    return targets


def _is_local(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private


def check(targets: "list[Target]", target: str,
          forbidden: "list[Target] | None" = None) -> "tuple[bool, str]":
    host, port, scheme = _split(target)
    for f in forbidden or []:
        if f.host == host and (f.port is None or f.port == port or port is None):
            return False, "listed under '## Forbidden targets'; forbidden"
    if port is None:
        # Intended: without scheme and port the port is unknown, so a profile
        # line with a port does not match (refuse rather than guess).
        port = DEFAULT_PORTS.get(scheme)
    entries = [t for t in targets if t.host == host]
    if not entries:
        return False, "host not listed in profile"
    port_ok = [t for t in entries if t.port is None or t.port == port]
    if not port_ok:
        return False, f"port {port} not listed for host"
    for t in port_ok:
        if _is_local(host) or t.approved:
            return True, "ok"
    return False, "public host needs approved: in its profile line"


def main(argv: "list[str]") -> int:
    if len(argv) != 2:
        print("usage: target_check.py <profile.md> <target>", file=sys.stderr)
        return 2
    try:
        with open(argv[0], encoding="utf-8") as f:
            text = f.read()
        targets = parse_targets(text)
        forbidden = parse_targets(text, "Forbidden targets")
    except (OSError, ValueError) as e:
        print(f"target_check: profile error: {e}", file=sys.stderr)
        return 2
    if not targets:
        print("target_check: no entries in section '## Targets'", file=sys.stderr)
        return 2
    try:
        host, _ = host_of(argv[1])
        ok, reason = check(targets, argv[1], forbidden)
    except ValueError as e:
        print(f"target_check: bad target: {e}", file=sys.stderr)
        return 2
    if ok:
        print(f"allowed: {host}")
        return 0
    print(f"target_check: refused {host}: {reason}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
