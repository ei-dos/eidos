import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const source = await readFile(new URL("../src/moonphase/panel.jsx", import.meta.url), "utf8");
const html = await readFile(new URL("../src/index.html", import.meta.url), "utf8");
const explorer = await readFile(new URL("../src/components/evidence-explorer.jsx", import.meta.url), "utf8");

test("ordinary account uses the saved current Moonphase, not a manual synthetic projection", () => {
  assert.doesNotMatch(explorer, /fetch\(["']\/v1\/snapshots\/project|projectVisibleSelection|projectStartDate|projectEndDate/);
  assert.match(explorer, /fetch\(`\/v1\/moonphase\/current\?/);
  assert.match(explorer, /scopeParams\(scope\)/);
  assert.match(explorer, /credentials:\s*["']same-origin["']/);
  assert.doesNotMatch(explorer, /request_id\s*:|item_order\s*:/);
  assert.match(explorer, /publishVisibleMoonphase\(\{\.\.\.snapshot,journey_choice:scope\.choice\}\)/);
});

test("E92 offers visible selection and keeps unsupported and stale results clear", () => {
  assert.match(html, /id="account-root"/);
  assert.match(explorer, /decision === "abstain"/);
  assert.match(explorer, /selection_generation/);
  assert.match(explorer, /clearSelection\(/);
  assert.match(source, /brightness/);
  assert.match(explorer, /내 기록 검색/);
  assert.match(explorer, /requestError\.status === 404/);
  assert.match(explorer, /clearVisibleMoonphase\(\)/);
  assert.match(explorer, /status === "unobserved"/);
  assert.doesNotMatch(explorer, /semantic-unavailable/);
});
