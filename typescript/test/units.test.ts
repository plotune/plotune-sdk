import assert from "node:assert/strict";
import { test } from "node:test";
import { b64urlDecode, isNonce, isToken, newNonce, newToken, proof, proofMatches } from "../src/crypto.ts";
import { downgradeSchema, FormLayout } from "../src/forms.ts";
import { checkValue, indicator, Panel } from "../src/panels.ts";
import { decode, encodeSink } from "../src/protocol.ts";
import { validateDefinition } from "../src/signals.ts";
import { parseArgs } from "../src/runtime.ts";

test("tokens and nonces are base64url of the right length", () => {
  assert.ok(isToken(newToken()));
  assert.ok(isNonce(newNonce()));
  assert.equal(b64urlDecode(newToken()).length, 32);
  assert.ok(!isToken("short"));
});

test("the two proofs differ by role and match themselves", () => {
  const token = newToken();
  const app = proof(token, "app", "AAAAAAAAAAAAAAAAAAAAAA", "BBBBBBBBBBBBBBBBBBBBBB");
  const extension = proof(token, "extension", "AAAAAAAAAAAAAAAAAAAAAA", "BBBBBBBBBBBBBBBBBBBBBB");
  assert.notEqual(app, extension);
  assert.ok(proofMatches(app, app));
  assert.ok(!proofMatches(app, extension));
});

test("a sink frame decodes to what was encoded", () => {
  const frame = decode(encodeSink(7, 3, 1, [{ id: 2, times: [0.5, 1.5], values: [10, NaN] }]));
  assert.equal(frame.sink, 7);
  assert.equal(frame.seq, 3);
  assert.equal(frame.dropped, 1);
  assert.deepEqual(frame.blocks[0].times, [0.5, 1.5]);
  assert.equal(frame.blocks[0].values[0], 10);
  assert.ok(Number.isNaN(frame.blocks[0].values[1]));
});

test("signal definitions are checked", () => {
  assert.deepEqual(validateDefinition("a/b", { group: "x/y" }).group, ["x", "y"]);
  assert.throws(() => validateDefinition(""));
  assert.throws(() => validateDefinition("k", { kind: "text" as never }));
  assert.deepEqual(validateDefinition("g", { kind: "enum", values: { 0: "Off" } }).values, { 0: "Off" });
});

test("an app without panels gets checkbox, number and combobox", () => {
  const form = new FormLayout();
  form.addTab("T").addSwitch("on", "On").addSlider("level", "Level", { min: 0, max: 10 }).addChoice("mode", "Mode", [["a", "A"], ["b", "B"]]);
  const schema = downgradeSchema(form.toSchema());
  assert.equal(schema.fields.on.type, "checkbox");
  assert.equal(schema.fields.level.type, "number");
  assert.deepEqual(schema.fields.mode.options, ["A", "B"]);
});

test("panel values and layouts are checked", () => {
  assert.deepEqual(indicator("good", "Run"), { tone: "good", text: "Run" });
  assert.throws(() => checkValue("x", { tone: "blue", text: "?" }));
  assert.throws(() => checkValue("x", [{ label: "a" }]));
  const panel = new Panel("p-1", "Panel");
  panel.addPage().addNumber("n", "N", { default: 1, min: 0, max: 2 });
  assert.throws(() => panel.addPage().addNumber("n", "Again"));
  assert.deepEqual([...panel.components()].sort(), ["number", "page"]);
});

test("the SDK takes its own options and leaves the rest", () => {
  const options = parseArgs(["--port", "9000", "--allow-origin=http://x", "--verbose", "--new-token"]);
  assert.equal(options.port, 9000);
  assert.deepEqual(options.allowOrigins, ["http://x"]);
  assert.ok(options.newToken);
  assert.deepEqual(options.rest, ["--verbose"]);
});
