#!/usr/bin/env python3
"""Findings store of the security check (stdlib only, Python >= 3.10).

Usage: findings.py <subcommand> --dir <security-dir> ...
  add --id ID --module M --severity S --title T --evidence E
  set --id ID --status fixed|deferred|open [--note T] [--until YYYY-MM-DD] [--decided-by T]
  run-save --version V
  compare --version V [--exceptions ID,ID]
  summary [--lang de|en]

Files: <dir>/findings.jsonl (one finding per line), <dir>/runs/<version>.json.
Exit 0 ok, 1 refused or broken store (reason on stderr, nothing written),
2 usage error, 3 compare found an open critical/high finding not in --exceptions.
The summary never contains `evidence`.
"""
import argparse
import json
import os
import re
import sys
import tempfile
from datetime import datetime
from pathlib import Path

SEVERITIES = ("critical", "high", "medium", "low", "info")
STATUSES = ("open", "fixed", "deferred")
BLOCKING = ("critical", "high")
FIELDS = ("id", "module", "severity", "title", "evidence", "status", "note",
          "until", "decided_by", "first_run", "last_run")
VERSION_RE = re.compile(r"\d+(\.\d+)*(-[A-Za-z0-9._-]+)?")
HEADERS = {
    "en": ("ID", "Module", "Severity", "Title", "Status", "Note"),
    "de": ("ID", "Modul", "Schwere", "Titel", "Status", "Hinweis"),
}


class Refused(Exception):
    pass


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def load(directory: Path) -> "list[dict]":
    path = directory / "findings.jsonl"
    if not path.exists():
        return []
    findings, seen = [], set()
    # Split on "\n" only: str.splitlines() also splits on U+2028/2029/0085,
    # which json.dumps(ensure_ascii=False) leaves unescaped.
    text = path.read_text(encoding="utf-8")
    for no, line in enumerate(text.split("\n"), 1):
        line = line.rstrip("\r")
        if not line.strip():
            continue
        where = f"findings.jsonl:{no}"
        try:
            row = json.loads(line)
        except ValueError:
            raise Refused(f"{where}: not valid JSON")
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"]:
            raise Refused(f"{where}: missing id")
        if row.get("severity") not in SEVERITIES:
            raise Refused(f"{where}: unknown severity")
        if row.get("status") not in STATUSES:
            raise Refused(f"{where}: unknown status")
        if row["id"] in seen:
            raise Refused(f"{where}: duplicate id {row['id']}")
        seen.add(row["id"])
        findings.append(row)
    return findings


def save(directory: Path, findings: "list[dict]") -> None:
    text = "".join(json.dumps(f, ensure_ascii=False) + "\n" for f in findings)
    atomic_write(directory / "findings.jsonl", text)


def cell(value) -> str:
    text = " ".join(str(value or "").split())
    return text.replace("\\", "\\\\").replace("|", "\\|")


def check_version(version: str) -> str:
    if not VERSION_RE.fullmatch(version):
        raise Refused(f"bad version {version!r}")
    return version


def version_key(version: str):
    base, sep, suffix = version.partition("-")
    return tuple(int(p) for p in base.split(".")), sep + suffix


def cmd_add(a, directory: Path) -> int:
    if a.severity not in SEVERITIES:
        raise Refused(f"unknown severity {a.severity!r} (one of {', '.join(SEVERITIES)})")
    findings = load(directory)
    if any(f["id"] == a.id for f in findings):
        raise Refused(f"duplicate id {a.id}")
    row = dict.fromkeys(FIELDS, None)
    row.update(id=a.id, module=a.module, severity=a.severity, title=a.title,
               evidence=a.evidence, status="open")
    findings.append(row)
    save(directory, findings)
    return 0


def cmd_set(a, directory: Path) -> int:
    if a.status not in STATUSES:
        raise Refused(f"unknown status {a.status!r} (one of {', '.join(STATUSES)})")
    if a.until is not None:
        try:
            datetime.strptime(a.until, "%Y-%m-%d")
        except ValueError:
            raise Refused(f"--until must be YYYY-MM-DD, got {a.until!r}")
    findings = load(directory)
    row = next((f for f in findings if f["id"] == a.id), None)
    if row is None:
        raise Refused(f"unknown id {a.id}")
    if a.status == "deferred":
        for name, value in (("--note", a.note), ("--until", a.until),
                            ("--decided-by", a.decided_by)):
            if not value:
                raise Refused(f"deferred needs {name}")
    row["status"] = a.status
    if a.note is not None:
        row["note"] = a.note
    if a.until is not None:
        row["until"] = a.until
    if a.decided_by is not None:
        row["decided_by"] = a.decided_by
    save(directory, findings)
    return 0


def cmd_run_save(a, directory: Path) -> int:
    version = check_version(a.version)
    findings = load(directory)
    for f in findings:
        f["first_run"] = f.get("first_run") or version
        f["last_run"] = version
    snapshot = {"version": version,
                "findings": [{k: f[k] for k in ("id", "severity", "status")} for f in findings]}
    # Run file first: if the store write fails, the next run-save repeats both.
    atomic_write(directory / "runs" / f"{version}.json",
                 json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n")
    save(directory, findings)
    return 0


def read_run(directory: Path, version: str) -> "list[dict]":
    path = directory / "runs" / f"{version}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return list(data["findings"])
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise Refused(f"cannot read run {version} ({path.name}): {e.__class__.__name__}")


def previous_version(directory: Path, version: str) -> "str | None":
    best = None
    own = version_key(version)
    for p in (directory / "runs").glob("*.json"):
        v = p.stem
        # deep runs are side snapshots; only release runs are compared
        if v == version or not VERSION_RE.fullmatch(v) or "-deep." in v:
            continue
        k = version_key(v)
        if k < own and (best is None or k > best[0]):
            best = (k, v)
    return best[1] if best else None


def cmd_compare(a, directory: Path) -> int:
    version = check_version(a.version)
    current = read_run(directory, version)
    prev = previous_version(directory, version)
    old_open = set()
    if prev:
        old_open = {f["id"] for f in read_run(directory, prev) if f.get("status") == "open"}
    now_open = {f["id"]: f for f in current if f.get("status") == "open"}
    new = [i for i in now_open if i not in old_open]
    gone = [i for i in old_open if i not in now_open]
    rank = {s: n for n, s in enumerate(SEVERITIES)}
    top = min((now_open[i]["severity"] for i in now_open), key=lambda s: rank.get(s, 99),
              default="none")
    line = f"security: {len(new)} new, {len(gone)} gone, {len(now_open)} open ({top})"
    if not prev:
        line += " - no previous run"
    print(line)
    for i in new:
        print(f"new: {i} ({now_open[i]['severity']})")
    excepted = {x.strip() for x in (a.exceptions or "").split(",") if x.strip()}
    blocked = [i for i, f in now_open.items()
               if f["severity"] in BLOCKING and i not in excepted]
    return 3 if blocked else 0


def cmd_summary(a, directory: Path) -> int:
    head = HEADERS[a.lang]
    lines = ["| " + " | ".join(head) + " |", "|" + " --- |" * len(head)]
    for f in load(directory):
        cells = [f.get(k) for k in ("id", "module", "severity", "title", "status", "note")]
        lines.append("| " + " | ".join(cell(c) for c in cells) + " |")
    print("\n".join(lines))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="findings.py")
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp):
        sp.add_argument("--dir", required=True)
        return sp

    s = common(sub.add_parser("add"))
    for name in ("id", "module", "severity", "title", "evidence"):
        s.add_argument(f"--{name}", required=True)
    s = common(sub.add_parser("set"))
    s.add_argument("--id", required=True)
    s.add_argument("--status", required=True)
    s.add_argument("--note")
    s.add_argument("--until")
    s.add_argument("--decided-by", dest="decided_by")
    s = common(sub.add_parser("run-save"))
    s.add_argument("--version", required=True)
    s = common(sub.add_parser("compare"))
    s.add_argument("--version", required=True)
    s.add_argument("--exceptions")
    s = common(sub.add_parser("summary"))
    s.add_argument("--lang", choices=("de", "en"), default="en")
    return p


COMMANDS = {"add": cmd_add, "set": cmd_set, "run-save": cmd_run_save,
            "compare": cmd_compare, "summary": cmd_summary}


def main(argv: "list[str]") -> int:
    args = build_parser().parse_args(argv)
    try:
        return COMMANDS[args.cmd](args, Path(args.dir))
    except Refused as e:
        print(f"findings: {e}", file=sys.stderr)
        return 1
    except OSError as e:
        print(f"findings: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
