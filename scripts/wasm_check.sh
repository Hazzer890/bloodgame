#!/bin/sh
# Builds the engine for wasm32-unknown-unknown and runs a database under Node, through a simulated power loss.
# Usage, from the repository root: sh scripts/wasm_check.sh
# Needs `blood`, `wasm-ld` and `node` on PATH. Prints the size of the wasm file, raw and gzipped.
set -eu

dir=$(mktemp -d)
trap 'rm -rf "$dir"' EXIT
trap 'exit 1' HUP INT TERM

# The engine exports no C symbols, so on its own it gives no wasm library. This package exports one.
mkdir "$dir/probe"
cp -R engine package.lock "$dir"
sed 's/members:.*/members: ["engine", "probe"]/' workspace.blood > "$dir/workspace.blood"
cat > "$dir/probe/package.blood" <<'END'
Package {
    name: "probe"
    deps: [Dep { name: "engine" }]
    caps: []
    ffi: Ffi { symbols: ["probe"] }
}
END
cat > "$dir/probe/probe.blood" <<'END'
namespace probe

/// The sum that is left after a power loss, or -1 if anything fails.
@export("probe")
pub fn probe() -> i64 {
    provide { engine.disk.Disk.Memory } { try { sum_after_crash()? } catch { _ => -1 } }
}

priv fn sum_after_crash() -> i64 needs { engine.disk.Disk, engine.disk.MemoryControl } fails { engine.database.Error } {
    let db = engine.database.Database.open("a.db")?
    let _ = db.run("CREATE TABLE t (id INTEGER PRIMARY KEY, n INTEGER); INSERT INTO t (n) VALUES (40), (2)")?
    let _ = db.run("BEGIN; INSERT INTO t (n) VALUES (1000)")?
    engine.disk.MemoryControl.crash()
    let again = engine.database.Database.open("a.db")?
    let outcomes = again.run("SELECT SUM(n) FROM t")?
    if outcomes[0] is .Rows(found) && found.rows[0][0] is .Int(sum) { sum } else { -1 }
}
END

wasm="$dir/probe.wasm"
(cd "$dir" && blood build probe --emit cdylib --target wasm32-unknown-unknown -o "$wasm")

# 40 + 2 were committed, and the 1000 was not. The empty object says that the engine asks the host for nothing.
node -e '
const bytes = require("fs").readFileSync(process.argv[1])
const sum = new WebAssembly.Instance(new WebAssembly.Module(bytes), {}).exports.probe()
if (sum !== 42n) { console.error(`error: the sum after a power loss is ${sum}, not 42`); process.exit(1) }
console.log(`wasm: ${bytes.length} bytes, ${require("zlib").gzipSync(bytes).length} gzipped`)
' "$wasm"
