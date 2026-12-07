#!/usr/bin/env bash
# Runs one heavy command (full test run, build, end-to-end run) while holding
# one of N slots, so only N heavy runs go at the same time on a shared machine.
# Slots are lock files <state>/heavy/slot-<n>.lock, taken with flock -n on fd 9.
# N = server.heavy_slots, <state> = server.state_dir (both from `sf-status config`).
# Waits until a slot is free and enough memory is available (MemAvailable of
# SF_MEMINFO, default /proc/meminfo, at least server.min_free_gb), and reports
# the first reason once on stderr. An unreadable meminfo does not block.
# Exit code: that of the command; 2 for usage errors or when flock is missing.
set -u

if [ "$#" -eq 0 ]; then
  echo "usage: heavy-run.sh <command> [args...]" >&2
  exit 2
fi
if ! command -v flock >/dev/null 2>&1; then
  echo "heavy-run.sh: flock not found (macOS: install util-linux, e.g. brew install util-linux)" >&2
  exit 2
fi

SELF="$(readlink -f "$0" 2>/dev/null || echo "$0")"
SF_STATUS="$(dirname "$SELF")/bin/sf-status"

slots="$("$SF_STATUS" config heavy_slots 2>/dev/null)"
state="$("$SF_STATUS" config state_dir 2>/dev/null)"
min_free="$("$SF_STATUS" config min_free_gb 2>/dev/null)"
case "$slots" in ''|*[!0-9]*|0) slots=2 ;; esac
case "$min_free" in ''|*[!0-9]*) min_free=8 ;; esac
meminfo="${SF_MEMINFO:-/proc/meminfo}"

# True when MemAvailable is at least min_free GB, or cannot be read.
mem_ok() {
  [ -r "$meminfo" ] || return 0
  awk -v need="$((min_free * 1048576))" '
    /^MemAvailable:/ { found = 1; ok = ($2 + 0 >= need) }
    END { exit (found && !ok) ? 1 : 0 }' "$meminfo" 2>/dev/null
}
[ -n "$state" ] || state="$HOME/.claude/software-factory/server"
poll="${SF_HEAVY_POLL:-20}"

mkdir -p "$state/heavy" || { echo "heavy-run.sh: cannot create $state/heavy" >&2; exit 2; }

announced=0
while true; do
  if ! mem_ok; then
    if [ "$announced" -eq 0 ]; then
      echo "waiting for free memory" >&2
      announced=1
    fi
    sleep "$poll"
    continue
  fi
  n=1
  while [ "$n" -le "$slots" ]; do
    exec 9>"$state/heavy/slot-$n.lock"
    if flock -n 9; then
      # Traps first, so a signal during the fork is not lost; the handlers
      # tolerate a pid that is not set yet. INT and TERM are forwarded as
      # themselves; the slot is released (script exit) only after the child
      # has really ended.
      pid=
      trap '[ -n "$pid" ] && kill -TERM "$pid" 2>/dev/null' TERM
      trap '[ -n "$pid" ] && kill -INT "$pid" 2>/dev/null' INT
      # 9>&- keeps the lock out of the child: the slot is tied to this script
      # process alone, so a background process left behind by the command
      # cannot hold it after the command has ended. trap - INT QUIT undoes
      # the "ignore" bash sets for background jobs, so Ctrl-C reaches the
      # command and its children as usual.
      ( trap - INT QUIT; exec "$@" ) 9>&- <&0 &
      pid=$!
      status=0
      while true; do
        wait "$pid"
        status=$?
        kill -0 "$pid" 2>/dev/null || break
      done
      exit "$status"
    fi
    exec 9>&-
    n=$((n + 1))
  done
  if [ "$announced" -eq 0 ]; then
    echo "waiting for a heavy-run slot" >&2
    announced=1
  fi
  sleep "$poll"
done
