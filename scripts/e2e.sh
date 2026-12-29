#!/bin/sh
# Loads 1,000 customers and 100,000 orders through the client, then checks and times queries and changes.
# Usage, from the repository root: sh scripts/e2e.sh
# Needs `blood` and `python3` on PATH. The database is in $TMPDIR, so point that at the disk to measure.
set -eu

dir=$(mktemp -d)
trap 'rm -rf "$dir"' EXIT
trap 'exit 1' HUP INT TERM
db="$dir/e2e.db"

# Runs the client on the database, and leaves its output in $dir/out and the milliseconds it took in $dir/ms.
client() {
    python3 -c '
import subprocess, sys, time
start = time.perf_counter()
code = subprocess.call(sys.argv[2:])
open(sys.argv[1], "w").write("%.0f" % ((time.perf_counter() - start) * 1000))
sys.exit(code)' "$dir/ms" "$dir/bloodgame" "$@" > "$dir/out"
}

# check SQL ANSWER: ANSWER is the rows as CSV without the header, or what the client says of a change. Each
# statement gets a client of its own, so it sees only what the ones before it left in the file.
check() {
    case $1 in
        SELECT* | EXPLAIN*)
            client --csv "$db" "$1"
            got=$(tail -n +2 "$dir/out")
            ;;
        *)
            client "$db" "$1"
            got=$(cat "$dir/out")
            ;;
    esac
    if [ "$got" != "$2" ]; then
        printf 'error: %s\nwant:\n%s\ngot:\n%s\n' "$1" "$2" "$got" >&2
        exit 1
    fi
    printf '%6s ms  %s\n' "$(cat "$dir/ms")" "$1"
}

blood build bloodgame.main -o "$dir/bloodgame"
python3 scripts/gen_e2e.py schema > "$dir/schema.sql"
python3 scripts/gen_e2e.py orders 100 > "$dir/orders.sql"
client "$db" -f "$dir/schema.sql"
client "$db" -f "$dir/orders.sql"
printf '%6s ms  100 transactions of 1,000 orders, on %s\n' "$(cat "$dir/ms")" "$(df -P "$dir" | awk 'NR == 2 { print $1 }')"
echo "$(wc -c < "$db") bytes in the database file"

# Customer c has 100 orders, one per batch b, of b + c each. The sum of 1..100 is 5050, so that makes 100c + 5050.
# All customers: 100 * (1 + .. + 1000) + 1000 * 5050 = 50,050,000 + 5,050,000.
check "SELECT COUNT(*), SUM(amount) FROM orders" "100000,55100000"

# Customer 7: 100 * 7 + 5050.
indexed="SELECT COUNT(*), SUM(amount) FROM orders WHERE customer_id = 7"
check "EXPLAIN $indexed" "SEARCH orders USING INDEX orders_customer (customer_id = ?)
GROUP"
check "$indexed" "100,5750"

# Customer 7 is in region 7 % 4 = 3, west. Its order in batch b has the id 1000 * (b - 1) + 7.
join="SELECT o.id, c.name, c.region, o.amount FROM customers c JOIN orders o ON o.customer_id = c.id WHERE c.id = 7 ORDER BY o.id DESC LIMIT 2"
check "EXPLAIN $join" "SEARCH customers USING PRIMARY KEY (= ?)
  SEARCH orders USING INDEX orders_customer (customer_id = ?)
SORT
LIMIT"
check "$join" "99007,customer 7,west,107
98007,customer 7,west,106"

# Each region has 250 customers. The ids in the north are 4 + 8 + .. + 1000 = 125,500, so its orders add up to
# 100 * 125,500 + 250 * 5050. The ids in the east (c % 4 = 1) are 750 less in total, in the south 500, in the west 250.
check "SELECT c.region, COUNT(*), SUM(o.amount) FROM orders o JOIN customers c ON c.id = o.customer_id GROUP BY c.region ORDER BY c.region" \
    "east,25000,13737500
north,25000,13812500
south,25000,13762500
west,25000,13787500"

# Customer 7 loses its orders to customer 8, who had 100 * 8 + 5050. Each of the 100 grows by 1000.
check "UPDATE orders SET customer_id = 8, amount = amount + 1000 WHERE customer_id = 7" "100 rows changed"
check "$indexed" "0,"
check "SELECT COUNT(*), SUM(amount) FROM orders WHERE customer_id = 8" "200,111600"

# Batches 1 to 50.
check "UPDATE orders SET status = 'shipped' WHERE id <= 50000" "50000 rows changed"

# 100 customers. Their ids add up to 95,050, so their orders do to 100 * 95,050 + 100 * 5050 = 10,010,000.
check "DELETE FROM orders WHERE customer_id > 900" "10000 rows changed"
check "SELECT status, COUNT(*) FROM orders GROUP BY status ORDER BY status" "new,45000
shipped,45000"

# 55,100,000 + 100 * 1000 - 10,010,000, whether the rows are found by a scan or by the index.
check "SELECT COUNT(*), SUM(amount) FROM orders" "90000,45190000"
check "EXPLAIN SELECT COUNT(*), SUM(amount) FROM orders WHERE customer_id > 0" "SEARCH orders USING INDEX orders_customer (customer_id > ?)
GROUP"
check "SELECT COUNT(*), SUM(amount) FROM orders WHERE customer_id > 0" "90000,45190000"
echo "every answer is right"
