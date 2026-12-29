#!/bin/sh
# Runs every check of this repository and prints a table of what passed.
# Usage, from the repository root: sh scripts/check.sh
# Needs `blood`, `python3`, `node` and `wasm-ld` on PATH. Exits 1 if anything failed.
set -u

table=
status=0

# run NAME COMMAND...
run() {
    name=$1
    shift
    printf '\n== %s\n' "$name"
    if "$@"; then result=pass; else result=FAIL status=1; fi
    table="$table$result  $name
"
}

# The engine may ask for no capability of its own. What it needs from the host comes in as a service.
no_caps() { grep -n '^ *caps: \[\]$' engine/package.blood; }

# Outside tests, only engine/disk_live.blood may name the host's files or foreign code. Prints every line that
# breaks this. Comments may name them.
no_io() {
    ! find engine -name '*.blood' | grep -vE '(/disk_live|_tests)\.blood$' | xargs grep -nE 'std\.sys|std\.os|extern' |
        grep -vE '^[^:]+:[0-9]+: *//'
}

run "blood check" blood check
run "blood lint" blood lint
run "blood test" blood test
run "engine has caps: []" no_caps
run "only disk_live.blood names the host" no_io
run "same answers as SQLite" python3 scripts/sqlite_diff/compare.py 1 1000
run "end to end" sh scripts/e2e.sh
run "kill -9" sh scripts/kill_test.sh
run "wasm32-unknown-unknown" sh scripts/wasm_check.sh

printf '\n%s' "$table"
exit "$status"
