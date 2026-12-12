/**
 * The Python SDK's conformance suite against the TypeScript fixtures.
 * Skipped when plotune-conformance is not installed (pip install plotune-sdk).
 */

import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { dirname, join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const available = spawnSync("plotune-conformance", ["--help"]).status === 0;

function conformance(fixture: string, ...extra: string[]): void {
  const result = spawnSync("plotune-conformance", ["--command", `node ${join("test", "fixtures", fixture)}`, ...extra], {
    cwd: root, encoding: "utf8", timeout: 180_000,
  });
  assert.equal(result.status, 0, result.stdout + result.stderr);
}

test("every feature passes the conformance suite", { skip: !available && "plotune-conformance is not installed" }, () => {
  conformance("extension.ts", "--full");
});

test("panels replay the contract transcript", { skip: !available && "plotune-conformance is not installed" }, () => {
  conformance("panels_bench.ts", "--replay", join(root, "..", "tests", "contract", "panels.ndjson"));
});
