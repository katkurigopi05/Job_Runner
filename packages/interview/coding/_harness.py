"""Standalone programs sent to the language runtimes on each sandbox run."""

PYTHON = r"""
import contextlib
import json
import os
import sys
import tempfile

payload = json.load(sys.stdin)
if "cases" not in payload:
    with tempfile.TemporaryFile(dir=".") as stdin:
        stdin.write(payload["stdin"].encode())
        stdin.seek(0)
        os.dup2(stdin.fileno(), 0)
        os.execv(sys.executable, [sys.executable, "-I", "-S", "-c", payload["code"]])


class Discard:
    def write(self, text):
        return len(text)

    def flush(self):
        pass


results = []
for args in payload["cases"]:
    try:
        with contextlib.redirect_stdout(Discard()), contextlib.redirect_stderr(Discard()):
            namespace = {"__name__": "__submission__"}
            exec(compile(payload["code"], "<submission>", "exec"), namespace)
            result = namespace[payload["entrypoint"]](*args)
            encoded = json.dumps({"value": result}, allow_nan=False)
        results.append(encoded)
    except (Exception, SystemExit):
        results.append("{}")
sys.stdout.write("[" + ",".join(results) + "]\n")
"""

JAVASCRIPT = r"""
const fs = require("node:fs");
const payload = JSON.parse(fs.readFileSync(0, "utf8"));

async function run() {
    if (!("cases" in payload)) {
        const { spawnSync } = require("node:child_process");
        const child = spawnSync(process.execPath, ["-e", payload.code], {
            input: payload.stdin,
            stdio: ["pipe", "inherit", "inherit"],
        });
        if (child.error) throw child.error;
        process.exitCode = child.status ?? 1;
        return;
    }

    const stdout = process.stdout.write.bind(process.stdout);
    const stderr = process.stderr.write.bind(process.stderr);
    const results = [];
    try {
        process.stdout.write = process.stderr.write = () => true;
        for (const args of payload.cases) {
            try {
                const source = payload.code + "\n;return " + payload.entrypoint;
                const load = new Function("require", source);
                const value = await load(require)(...args);
                results.push(JSON.stringify({ value }, (_, item) => {
                    if (typeof item === "number" && !Number.isFinite(item)) throw new Error();
                    return item;
                }));
            } catch {
                results.push("{}");
            }
        }
    } finally {
        process.stdout.write = stdout;
        process.stderr.write = stderr;
    }
    stdout("[" + results.join(",") + "]\n");
}

run().catch(() => {
    process.exitCode = 1;
});
"""
