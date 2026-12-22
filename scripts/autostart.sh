#!/usr/bin/env bash
# Replaces ~/scripts/pinterest.sh: download new pins, hide what was sorted into ai/delete
# sections, rebuild the pixBoards site. Safe to start at login; never deletes images.
#   PINARCHIVE_DRY=1   only show the steps
set -uo pipefail

cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." || exit 1
export PATH="$HOME/.local/bin:$PATH" # pixboards (pipx)

state="${XDG_STATE_HOME:-$HOME/.local/state}/pinarchive"
mkdir -p "$state"
exec > >(tee -a "$state/autostart.log") 2>&1

say() { echo "$(date '+%F %T') $*"; }
fail() {
    say "FAILED: $*"
    notify-send "pinarchive" "$*. See $state/autostart.log" 2>/dev/null
    failed=1
}
run() {
    say "pinarchive $*"
    [[ -n "${PINARCHIVE_DRY:-}" ]] || .venv/bin/pinarchive "$@"
}
wait_for() { # NAME COMMAND...: up to 5 minutes
    local name=$1 i
    shift
    for ((i = 0; i < 60; i++)); do
        "$@" >/dev/null 2>&1 && return
        sleep 5
    done
    fail "$name is not available"
    exit 1
}

exec 9>"$state/autostart.lock"
flock -n 9 || { say "already running"; exit 0; }

failed=0
wait_for "Pinterest" curl -sf --max-time 5 -o /dev/null https://www.pinterest.com/robots.txt
wait_for "PostgreSQL" pg_isready -h localhost

run sync || fail "some boards were not synced"
run tidy --apply || fail "tidy did not finish"
run violations || fail "the list of pins taken down was not updated"
run find-larger --per-day 30 || fail "the search for larger copies stopped" # free: 1000 a month
run build-html || fail "the site was not built"
say "done"
exit "$failed"
