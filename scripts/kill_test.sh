#!/bin/sh
# Kills the client at a random moment while it inserts orders, 20 times, and checks what is left in the file.
# Usage, from the repository root: sh scripts/kill_test.sh
# Needs `blood` and `python3` on PATH. The database is in $TMPDIR, so point that at the disk to test.
#
# The operating system outlives the client here, so this shows that a process may die at any point. Losing
# power, and with it every write that was not synced, is simulated in `engine/pager_tests.blood`.
set -eu

ROUNDS=20
dir=$(mktemp -d)
pid=
trap '[ -z "$pid" ] || kill -9 "$pid" 2>/dev/null || :; rm -rf "$dir"' EXIT
trap 'exit 1' HUP INT TERM

fail() { echo "error: round $round: $1" >&2; exit 1; }

# The rows that SQL gives as CSV, without the header.
rows() { "$dir/bloodgame" --csv "$db" "$1" > "$dir/rows" || fail "cannot run: $1"; tail -n +2 "$dir/rows"; }

# expect SQL ANSWER
expect() { got=$(rows "$1"); [ "$got" = "$2" ] || fail "$1 gives $got, not $2"; }

blood build bloodgame.main -o "$dir/bloodgame"
python3 scripts/gen_e2e.py schema > "$dir/schema.sql"
# More than any client inserts before it is killed.
python3 scripts/gen_e2e.py orders 1000 > "$dir/orders.sql"

# `+ 0` keeps the planner from using the index.
by_index="SELECT COUNT(*), SUM(amount) FROM orders WHERE customer_id > 0"
by_scan="SELECT COUNT(*), SUM(amount) FROM orders WHERE customer_id + 0 > 0"

round=1
max=2
while [ "$round" -le "$ROUNDS" ]; do
    db="$dir/$round.db"
    "$dir/bloodgame" "$db" -f "$dir/schema.sql" > "$dir/out"
    if [ "$round" -eq 1 ]; then
        expect "EXPLAIN $by_index" "SEARCH orders USING INDEX orders_customer (customer_id > ?)
GROUP"
        expect "EXPLAIN $by_scan" "SCAN orders
FILTER
GROUP"
    fi

    # Standard input is run as it is read, so commits start at once.
    delay=$(python3 -c "import random; print('%.2f' % random.uniform($max / 10, $max))")
    "$dir/bloodgame" "$db" < "$dir/orders.sql" > "$dir/out" &
    pid=$!
    sleep "$delay"
    kill -9 "$pid" 2>/dev/null || :
    code=0
    wait "$pid" 2>/dev/null || code=$?
    pid=
    if [ "$code" -eq 0 ]; then
        # It was done before the kill, so this round says nothing. Do it again with less time.
        max=$(python3 -c "print($max / 2)")
        rm "$db"*
        continue
    fi
    [ "$code" -eq 137 ] || fail "the client stopped with code $code before it was killed"

    # Every batch prints `ok` for BEGIN, its rows, and `ok` for COMMIT. The kill may land after a commit but
    # before its `ok`, so there can be one batch more than was reported, and never one less.
    reported=$(awk '/rows changed/ { inserted = 1; next } inserted { n++; inserted = 0 } END { print n + 0 }' "$dir/out")
    count=$(rows "SELECT COUNT(*) FROM orders")
    batches=$((count / 1000))
    [ $((count % 1000)) -eq 0 ] || fail "$count orders is part of a batch"
    [ "$batches" -eq "$reported" ] || [ "$batches" -eq $((reported + 1)) ] || fail "$reported batches were reported, and $batches are there"

    # Batch b adds 1000 orders of b + c, for c from 1 to 1000.
    sum=
    [ "$count" -eq 0 ] || sum=$((1000 * batches * (batches + 1) / 2 + batches * 500500))
    expect "$by_scan" "$count,$sum"
    expect "$by_index" "$count,$sum"
    expect "SELECT COUNT(*) FROM orders WHERE id > $((count - 1000)) AND id <= $count" "$((count == 0 ? 0 : 1000))"

    "$dir/bloodgame" "$db" "INSERT INTO orders VALUES ($((count + 1)), 1, 1, 'after')" > "$dir/out" || fail "a new order is refused"
    expect "SELECT COUNT(*), MAX(id) FROM orders WHERE customer_id > 0" "$((count + 1)),$((count + 1))"
    echo "round $round: killed after $delay s, $reported batches reported, $batches found"
    rm "$db"*
    round=$((round + 1))
done
echo "$ROUNDS of $ROUNDS rounds passed"
