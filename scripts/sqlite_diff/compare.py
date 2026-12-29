#!/usr/bin/env python3
# Compares the engine with SQLite on random queries, each run with and without indexes.
# Usage, from the repository root: python3 scripts/sqlite_diff/compare.py [SEED] [QUERIES]
# Needs `blood` on PATH. Prints every mismatch and exits 1 if there is one.
"""Both sides get the same tables and queries. Where SQLite and the engine differ on purpose, the queries
stay clear of it: text is never compared with a number, used as one or as a condition, and ORDER BY and
GROUP BY never hold a lone number.

Overflow is the exception. The engine fails, and SQLite turns the result into a real. So when the engine
overflows, a second look decides whether it had a reason to: the parts of the query are evaluated on every
combination of rows, with arithmetic that raises.
"""

import math
import random
import sqlite3
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field

MAX, MIN = 2**63 - 1, -(2**63)
SMALL = [-3, -1, 0, 1, 2, 3, 4, 5, 7, 9, 20]
LARGE = [MAX, MAX - 1, MIN, MIN + 1, 2**62, 3037000500]
REALS = ["-1.5", "0.0", "0.5", "1.0", "2.0", "2.5", "4.0", "1e3"]
TEXTS = ["", "a", "A", "ab", "b", "Ba", "é", "x%"]
PATTERNS = ["a%", "%b", "_", "_%", "A", "%", "", "x%"]
TABLES = ["t", "u"]
COLUMNS = ["a", "b", "r", "s"]


# An expression is a pair of texts: plain SQL, and the same with arithmetic as calls to Python functions
# that raise on overflow.
def same(text):
    return text, text


def join(separator, parts):
    parts = list(parts)
    return separator.join(p[0] for p in parts), separator.join(p[1] for p in parts)


def wrap(template, *parts):
    return template % tuple(p[0] for p in parts), template % tuple(p[1] for p in parts)


def arithmetic(op, left, right):
    return "(%s %s %s)" % (left[0], op, right[0]), "strict('%s', %s, %s)" % (op, left[1], right[1])


@dataclass
class Query:
    tables: list
    joins: list
    where: tuple | None = None
    keys: list = field(default_factory=list)
    items: list = field(default_factory=list)
    order: list = field(default_factory=list)
    limit: str = ""
    # What aggregates are computed from.
    arguments: list = field(default_factory=list)

    def sql(self, side=0):
        out = "SELECT " + ", ".join(i[side] for i in self.items) + " FROM %s %s" % self.tables[0]
        for (table, name), on in zip(self.tables[1:], self.joins):
            out += " JOIN %s %s ON %s" % (table, name, on[side])
        if self.where:
            out += " WHERE " + self.where[side]
        if self.keys:
            out += " GROUP BY " + ", ".join(k[side] for k in self.keys)
        if self.order:
            out += " ORDER BY " + ", ".join(o[side] for o in self.order)
        return out + self.limit

    def every_part(self):
        """Each condition and value of the query, evaluated on all combinations of rows."""
        parts = self.joins + ([self.where] if self.where else []) + self.keys
        parts += self.arguments or self.items
        parts += [(o[0], o[1].removesuffix(" DESC")) for o in self.order]
        return ["SELECT %s FROM %s" % (p[1], ", ".join("%s %s" % t for t in self.tables)) for p in parts]


class Generator:
    def __init__(self, seed):
        self.random = random.Random(seed)
        self.pick = self.random.choice

    def chance(self, p):
        return self.random.random() < p

    def constant(self, large=True):
        if large and self.chance(0.1):
            return same(str(self.pick(LARGE)))
        return same(self.pick([str(self.pick(SMALL)), str(self.pick(SMALL)), self.pick(REALS), "NULL"]))

    def number(self, names, depth, large=True):
        """`b` is the column that holds large integers. Without `large` neither it nor they appear."""
        kind = self.random.random()
        if depth == 0 or kind < 0.5:
            if self.chance(0.65):
                return same("%s.%s" % (self.pick(names), self.pick(["id", "a", "a", "r"] + ["b"] * large)))
            return self.constant(large)
        if kind < 0.9:
            return arithmetic(self.pick("+-*/"), self.number(names, depth - 1, large), self.number(names, depth - 1, large))
        if kind < 0.95:
            operand = self.number(names, depth - 1, large)
            return "-(%s)" % operand[0], "strict('-', 0, %s)" % operand[1]
        return wrap("(%s)", self.condition(names, depth - 1, large))

    def condition(self, names, depth, large=True):
        kind = self.random.random()
        if depth == 0 or kind < 0.45:
            op = self.pick(["=", "=", "<", "<=", ">", ">=", "<>"])
            if self.chance(0.2):
                sides = [same(self.pick(names) + ".s"), same("'%s'" % self.pick(TEXTS))]
            elif self.chance(0.5):
                sides = [same("%s.%s" % (self.pick(names), self.pick(["id", "a", "r"] + ["b"] * large)))]
                sides.append(self.constant(large) if self.chance(0.8) else self.number([self.pick(names)], 1, large))
            else:
                sides = [self.number(names, 1, large), self.number(names, 1, large)]
            if self.chance(0.3):
                sides.reverse()
            return join(" %s " % op, sides)
        if kind < 0.6:
            return join(" AND ", [self.condition(names, depth - 1, large) for _ in range(2)])
        if kind < 0.7:
            return wrap("(%s)", join(" OR ", [self.condition(names, depth - 1, large) for _ in range(2)]))
        if kind < 0.78:
            return wrap("NOT (%s)", self.condition(names, depth - 1, large))
        if kind < 0.86:
            return same("%s.%s IS %sNULL" % (self.pick(names), self.pick("ars"), self.pick(["", "NOT "])))
        if kind < 0.95:
            return same("%s.s %sLIKE '%s'" % (self.pick(names), self.pick(["", "NOT "]), self.pick(PATTERNS)))
        return self.number(names, 1, large)

    def on(self, earlier, name):
        if self.chance(0.1):
            return self.condition(earlier + [name], 1)
        column = self.pick(["id", "a", "b", "r", "s"])
        if column == "s":
            sides = [same(name + ".s"), same(self.pick(earlier) + ".s")]
        else:
            sides = [same("%s.%s" % (name, column)), self.number(earlier, self.pick([0, 1]))]
        if self.chance(0.3):
            sides.reverse()
        terms = [join(" = ", sides)]
        if self.chance(0.4):
            terms.insert(self.pick([0, 1]), self.condition(earlier + [name], 1))
        return join(" AND ", terms)

    def aggregate(self, names):
        """An aggregate and its argument. Sums that involve reals stay small, since SQLite rounds less."""
        f = self.pick(["COUNT", "MIN", "MAX", "SUM", "SUM", "AVG"])
        if f in ("SUM", "AVG"):
            argument = self.number(names, 1, large=False)
            if f == "SUM" and self.chance(0.3):
                argument = same(self.pick(names) + ".b")
        else:
            argument = self.number(names, 1) if self.chance(0.7) else same(self.pick(names) + ".s")
        plain = "%s(%s)" % (f, argument[0])
        strict = "%s(%s)" % ("strict_sum" if f == "SUM" else f, argument[1])
        return (plain, strict), argument

    def query(self):
        names = ["x", "y", "z"][: self.pick([1, 1, 1, 2, 2, 3])]
        q = Query([(self.pick(TABLES), n) for n in names], [self.on(names[:i], names[i]) for i in range(1, len(names))])
        if self.chance(0.8):
            q.where = self.condition(names, 3)
        if self.chance(0.3):
            keys = [self.number(names, 1) if self.chance(0.4) else same("%s.%s" % (self.pick(names), self.pick(COLUMNS)))
                    for _ in range(self.pick([0, 1, 1, 2]))]
            q.keys = [k for k in keys if "." in k[0] and k[0][0] in "xyz("]
            aggregates = [self.aggregate(names) for _ in range(2)]
            q.items = q.keys + [a[0] for a in aggregates] + [same("COUNT(*)")]
            q.arguments = [a[1] for a in aggregates]
            return q
        q.items = [self.pick([self.number(names, 2), same(self.pick(names) + ".s"), self.condition(names, 1)])
                   for _ in range(self.pick([1, 2, 3]))]
        if self.chance(0.4):
            # The ids at the end leave no ties, so a limit has one right answer.
            keys = [arithmetic("+", same("%s.%s" % (self.pick(names), self.pick(["id", "a", "r"]))), self.constant(False)),
                    same("%s.%s" % (self.pick(names), self.pick(COLUMNS)))]
            q.order = [wrap("%s DESC", k) if self.chance(0.5) else k for k in keys] + [same(n + ".id") for n in names]
            if self.chance(0.5):
                q.limit = " LIMIT %d%s" % (self.pick([-1, 0, 1, 2, 5]), self.pick(["", " OFFSET 1", " OFFSET 3"]))
        return q

    def setup(self):
        """Statements that fill the tables."""
        for table in TABLES:
            yield "CREATE TABLE %s (id INTEGER PRIMARY KEY, a INTEGER, b INTEGER, r REAL, s TEXT)" % table
            for row_id in self.random.sample(range(-3, 25), 16):
                row = [self.pick(SMALL), self.pick(SMALL + LARGE), self.pick(REALS), "'%s'" % self.pick(TEXTS)]
                values = ["NULL" if self.chance(0.15) else str(v) for v in row]
                yield "INSERT INTO %s VALUES (%d, %s)" % (table, row_id, ", ".join(values))


class Overflow(Exception):
    pass


def in_range(n):
    if isinstance(n, int) and not MIN <= n <= MAX:
        raise Overflow
    return n


def strict(op, a, b):
    if a is None or b is None or op == "/" and b == 0:
        return None
    if op == "/":
        if isinstance(a, int) and isinstance(b, int):
            return in_range(abs(a) // abs(b) * (1 if (a < 0) == (b < 0) else -1))
        return a / b
    return in_range({"+": lambda: a + b, "-": lambda: a - b, "*": lambda: a * b}[op]())


class StrictSum:
    """Raises if the rows could overflow in any order, since the engine may add them in another."""

    def __init__(self):
        self.values = []

    def step(self, value):
        if value is not None:
            self.values.append(value)

    def finalize(self):
        for part in ([v for v in self.values if v > 0], [v for v in self.values if v < 0]):
            in_range(sum(part))
        return sum(self.values) if self.values else None


def may_overflow(db, query):
    for sql in query.every_part() + [query.sql(side=1)]:
        try:
            db.execute(sql).fetchall()
        except sqlite3.OperationalError as e:
            if "user-defined" not in str(e):
                raise
            return True
    return False


def parse_rows(line):
    def value(text):
        if text == "NULL":
            return None
        if text[0] == "'":
            return text[1:-1]
        return float(text[1:]) if text[0] == "R" else int(text)

    return [tuple(value(v) for v in row.split("|")) for row in line.split("/")] if line else []


def equal_values(a, b):
    if type(a) is not type(b):
        return False
    return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9) if isinstance(a, float) else a == b


def equal_rows(ours, theirs, ordered):
    def key(row):
        return [(str(type(v)), "%.6g" % (v + 0.0) if isinstance(v, float) else str(v)) for v in row]

    if not ordered:
        ours, theirs = sorted(ours, key=key), sorted(theirs, key=key)
    return len(ours) == len(theirs) and all(all(map(equal_values, a, b)) for a, b in zip(ours, theirs))


def main():
    seed = int(sys.argv[1]) if len(sys.argv) > 1 else 1
    count = int(sys.argv[2]) if len(sys.argv) > 2 else 3000
    generator = Generator(seed)
    setup = list(generator.setup())
    queries = [generator.query() for _ in range(count)]
    indexes = [(t, c) for t in TABLES for c in COLUMNS]
    script = setup + [q.sql() for q in queries]
    script += ["CREATE INDEX %s_%s ON %s (%s)" % (t, c, t, c) for t, c in indexes] + [q.sql() for q in queries]

    with tempfile.TemporaryDirectory() as folder:
        engine = folder + "/engine"
        subprocess.run(["blood", "build", "sqlite_diff.main", "-o", engine], check=True, stdout=subprocess.DEVNULL)
        run = subprocess.run([engine], input="\n".join(script), capture_output=True, text=True)
    answers = run.stdout.split("\n")[:-1]
    if run.returncode or len(answers) != len(script):
        place = "at: " + script[len(answers)] if len(answers) < len(script) else "after the last line"
        sys.exit("the engine stopped with status %d %s\n%s" % (run.returncode, place, run.stderr))
    for statement, answer in zip(script, answers):
        if not statement.startswith("SELECT") and answer != "ok":
            sys.exit("%s\n  %s" % (statement, answer))

    db = sqlite3.connect(":memory:")
    db.create_function("strict", 3, strict)
    db.create_aggregate("strict_sum", 1, StrictSum)
    for statement in setup:
        db.execute(statement)

    bad = matched = with_rows = overflowed = one_sided = 0
    scanned = answers[len(setup):][:count]
    searched = answers[-count:]
    for query, without, with_index in zip(queries, scanned, searched):
        problems = []
        try:
            want = db.execute(query.sql()).fetchall()
        except sqlite3.OperationalError as e:
            if str(e) != "integer overflow":
                raise
            want = None
        for name, answer in [("without indexes", without), ("with indexes", with_index)]:
            if answer == "overflow":
                overflowed += 1
                if not may_overflow(db, query):
                    problems.append("%s: overflow without a reason" % name)
            elif answer.startswith("error"):
                problems.append("%s: %s" % (name, answer))
            elif want is None:
                # SQLite's SUM overflowed. Ours may add in an order that does not.
                if not may_overflow(db, query):
                    problems.append("%s: SQLite overflows" % name)
            elif not equal_rows(parse_rows(answer), want, bool(query.order)):
                problems.append("%s: %s\n  SQLite: %s" % (name, parse_rows(answer)[:5], want[:5]))
            else:
                matched += 1
                with_rows += bool(want)
        if (without == "overflow") != (with_index == "overflow"):
            # An index may skip the row that overflows. Only a sum, which then adds in another order, may
            # start to fail.
            if with_index == "overflow" and "SUM" not in query.sql():
                problems.append("overflows only with indexes")
            else:
                one_sided += 1
        if problems:
            bad += 1
            print(query.sql(), *problems, sep="\n  ")
    print("seed %d: %d queries, %d answers matched (%d with rows), %d overflows, %d queries differ"
          % (seed, count, matched, with_rows, overflowed, bad))
    print("%d queries overflowed in only one of the two runs (allowed)" % one_sided)
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
