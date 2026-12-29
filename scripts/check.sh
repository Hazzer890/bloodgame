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

# Outside tests, only `Disk.Live` may name the host's files or foreign code. Prints every line that breaks this.
no_io() {
    awk '
        FNR == 1 { live = 0 }
        FILENAME == "engine/disk.blood" && /^\/\/ Disk\.Live$/ { live = 1 }
        /^\/\/ Disk\.Memory$/ { live = 0 }
        live || FILENAME ~ /_tests\.blood$/ || /^ *\/\// { next }
        /std\.sys|std\.os|extern/ { print FILENAME ":" FNR ": " $0; found = 1 }
        END { exit found }
    ' engine/*.blood
}

run "blood check" blood check
run "blood lint" blood lint
run "blood test" blood test
run "engine has caps: []" no_caps
run "engine does I/O only in Disk.Live" no_io
run "end to end" sh scripts/e2e.sh
run "kill -9" sh scripts/kill_test.sh
run "wasm32-unknown-unknown" sh scripts/wasm_check.sh

printf '\n%s' "$table"
exit "$status"
