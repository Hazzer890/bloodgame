#!/usr/bin/env python3
# Prints the SQL that fills the database of e2e.sh and kill_test.sh.
# Usage, from the repository root: python3 scripts/gen_e2e.py schema, or: python3 scripts/gen_e2e.py orders BATCHES
# `schema` makes the tables, the index and 1,000 customers. `orders` adds 1,000 orders per batch to them.
"""Every value follows from the row's number, so the answer to a query can be worked out by hand:

    customer c, from 1 to 1000    name 'customer <c>', region REGIONS[c % 4]
    batch b, from 1               one order for each customer c: id 1000 * (b - 1) + c, amount b + c, status 'new'

A batch is one transaction with one INSERT. It is durable as a whole either way, and one statement of 1,000
rows is less to parse than 1,000 statements.
"""

import sys

CUSTOMERS = 1000
REGIONS = ["north", "east", "south", "west"]


def insert(table, rows):
    return "INSERT INTO %s VALUES\n%s;" % (table, ",\n".join(rows))


def schema():
    print("CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT NOT NULL, region TEXT NOT NULL);")
    print("CREATE TABLE orders (id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL, amount INTEGER NOT NULL, status TEXT NOT NULL);")
    print("CREATE INDEX orders_customer ON orders (customer_id);")
    print(insert("customers", ("(%d, 'customer %d', '%s')" % (c, c, REGIONS[c % 4]) for c in range(1, CUSTOMERS + 1))))


def orders(batches):
    for b in range(1, batches + 1):
        rows = ("(%d, %d, %d, 'new')" % (CUSTOMERS * (b - 1) + c, c, b + c) for c in range(1, CUSTOMERS + 1))
        print("BEGIN;\n%s\nCOMMIT;" % insert("orders", rows))


if sys.argv[1:] == ["schema"]:
    schema()
elif len(sys.argv) == 3 and sys.argv[1] == "orders":
    orders(int(sys.argv[2]))
else:
    sys.exit("usage: gen_e2e.py schema | orders BATCHES")
