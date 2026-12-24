import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const source = await readFile(new URL("../src/legacy/controller.js", import.meta.url), "utf8");
const html = await readFile(new URL("../src/index.html", import.meta.url), "utf8");
const explorer = await readFile(new URL("../src/components/evidence-explorer.jsx", import.meta.url), "utf8");

test("E92 projects the visible native conversation through the cookie session API", () => {
  assert.match(explorer, /fetch\(["']\/v1\/snapshots\/project/);
  assert.match(explorer, /conversation_choice:\s*currentScope\.choice/);
  assert.match(explorer, /selection_generation:\s*currentScope\.selectionGeneration/);
  assert.match(explorer, /credentials:\s*["']same-origin["']/);
  assert.doesNotMatch(explorer, /request_id\s*:|item_order\s*:/);
  assert.match(explorer, /start_date:\s*projectStartDate/);
  assert.match(explorer, /end_date:\s*projectEndDate/);
  assert.match(explorer, /publishVisibleMoonphase\(snapshot\)/);
  assert.doesNotMatch(explorer.slice(explorer.indexOf("async function projectVisibleSelection"), explorer.indexOf("async function openCell")), /publishVisibleMoonphase/);
});

test("E92 offers visible selection and keeps unsupported and stale results clear", () => {
  assert.match(html, /id="evidence-explorer"/);
  assert.match(explorer, /decision === "abstain"/);
  assert.match(explorer, /selection_generation/);
  assert.match(explorer, /clearSelection\(/);
  assert.match(source, /brightness/);
  assert.match(explorer, /Request direct evidence/);
  assert.match(explorer, /requestError\.status === 404/);
  assert.match(explorer, /clearVisibleMoonphase\(\)/);
  assert.match(explorer, /status === "unobserved"/);
  assert.match(explorer, /semantic-unavailable/);
});
