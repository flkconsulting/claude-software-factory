#!/usr/bin/env python3
"""Check a scan target against the `## Targets` section of a project profile.

Usage: target_check.py <profile.md> <target>
Exit 0 = allowed, 1 = refused, 2 = usage or profile error. No DNS lookups.
"""
import ipaddress
import re
import sys
import unicodedata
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


_ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff"))
_KEYWORDS = ("forbid", "verbot", "exclud", "ausgeschlossen", "deny", "denied", "block")
_FORBIDDEN_HEADING = "## Forbidden targets"


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text).translate(_ZERO_WIDTH).casefold()


def _suspicious(text: str) -> bool:
    """Zero-width characters or Cyrillic/Greek letters (homoglyph risk)."""
    for ch in text:
        if ord(ch) in _ZERO_WIDTH:
            return True
        if ord(ch) > 127 and unicodedata.name(ch, "").startswith(("CYRILLIC", "GREEK")):
            return True
    return False


def _looks_like_host(token: str) -> bool:
    t = token.strip("[]")
    try:
        ipaddress.ip_address(t)
        return True
    except ValueError:
        pass
    m = re.fullmatch(r"(.+?)(:\d+)?", token)
    h = m.group(1) if m else token
    try:
        ipaddress.ip_address(h.strip("[]"))
        return True
    except ValueError:
        pass
    return h.lower() == "localhost" or re.fullmatch(r"[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)+", h) is not None


def _bad(msg: str):
    raise ValueError(msg + f" (expected structure: '## Targets' and '{_FORBIDDEN_HEADING}', entries as '- host')")


def parse_targets(text: str, section: str = "Targets") -> "list[Target]":
    """Parse one section; the whole profile must follow the fixed structure."""
    want = section.lower()
    targets = []
    kind = None  # "targets", "forbidden" or None (other section)
    seen_entry = False
    for line in text.splitlines():
        s = line.strip()
        if "<!--" in s or "-->" in s or s.startswith(("```", "~~~")):
            _bad(f"comment or code fence not allowed: {s!r}")
        if re.fullmatch(r"(-{3,}|={3,})", s):
            _bad(f"setext heading or rule line not allowed: {s!r}")
        if s.startswith("#"):
            m = re.fullmatch(r"#{1,6}[ \t]+(.*)", s)
            if not m:
                _bad(f"malformed heading {s!r}")
            if re.fullmatch(r"##\s+forbidden targets\s*", s, re.I | re.A):
                kind = "forbidden"
            elif re.fullmatch(r"##\s+targets\s*", s, re.I | re.A):
                kind = "targets"
            else:
                kind = None
                if "forbidden" in s.lower() or "forbidden" in _fold(s) or (
                        not s.isascii() and _suspicious(s)):
                    _bad(f"heading {s!r} looks like a forbidden-targets section: use exactly '{_FORBIDDEN_HEADING}'")
            seen_entry = False
            continue
        if s.startswith(">") and s.lstrip("> \t").startswith("#"):
            _bad(f"heading inside a block quote: {s!r}")
        if kind is None or not s:
            continue
        if re.match(r"([*+>|<]|\d+[.)])", s):
            _bad(f"wrong list or markup form {s!r}; use '- host'")
        if s.startswith("- "):
            seen_entry = True
            entry, pipe, rest = s[2:].partition("|")
            entry = entry.strip()
            if not entry:
                continue
            if not entry.isascii():
                _bad(f"non-ASCII host {entry!r}")
            m = re.fullmatch(r'\s*approved:\s*"(.*)"\s*', rest)
            if kind == "forbidden" and pipe:
                _bad(f"unexpected text after '|' in forbidden entry {s!r}")
            if kind == "targets" and pipe and rest.strip() and not m:
                _bad(f"unexpected text after '|' in target entry {s!r}")
            host, port = host_of(entry)
            approved = m.group(1).strip() if m and m.group(1).strip() else None
            if kind == want_kind(want):
                targets.append(Target(host, port, approved))
            continue
        if s.startswith("-"):
            _bad(f"malformed list marker {s!r}; use '- host'")
        if seen_entry:
            _bad(f"text between or after entries: {s!r}")
        if not (s[0].isascii() and s[0].isalpha()) and s[0] not in "(\"'":
            _bad(f"prose line must start with an ASCII letter, '(' or a quote: {s!r}")
        if _looks_like_host(s.split()[0]):
            _bad(f"host-like text outside a '- host' entry: {s!r}")
        if kind == "targets":
            f = _fold(s)
            if _suspicious(s) or any(k in f for k in _KEYWORDS):
                _bad("'Forbidden targets' wording inside '## Targets': use its own section "
                     f"'{_FORBIDDEN_HEADING}'")
        if kind == "forbidden":
            for raw in s.split():
                for chars in ("\"'()[],:;<>", "\"'()[],;<>"):
                    tok = re.sub(r"^[^/]*://", "", raw.strip(chars)).split("/")[0].strip(chars)
                    if tok and _looks_like_host(tok):
                        _bad(f"host-like token {tok!r} in '## Forbidden targets' prose: list hosts as '- host'")
    return targets


def want_kind(want: str) -> str:
    return "forbidden" if want == "forbidden targets" else "targets"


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
