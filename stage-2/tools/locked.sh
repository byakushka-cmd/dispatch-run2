#!/bin/sh
# Run one heavy check while holding the band's check lock.
#   stage-2/tools/locked.sh <check output root> <command> [args...]
# The lock is <check output root>/.lock; if another run holds it, exit 1 without running.
root="$1"; shift
mkdir "$root/.lock" || exit 1
"$@"
status=$?
rmdir "$root/.lock"
exit $status
