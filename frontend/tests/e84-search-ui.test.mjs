import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { presentFusionMatch } from "../src/components/evidence-search-result.js";

const explorer = await readFile(new URL("../src/components/evidence-explorer.jsx", import.meta.url), "utf8");
const presentation = await readFile(new URL("../src/components/evidence-search-result.js", import.meta.url), "utf8");

test("E84 submits visible-selection keyword/vector search to the fused API", () => {
  assert.match(explorer, /fetch\([\s\S]*?\/v1\/evidence\/search/);
  assert.match(explorer, /method:\s*["']POST["']/);
  assert.match(explorer, /conversation_choice/);
  assert.match(explorer, /selection_generation/);
  assert.match(explorer, /query_text/);
  assert.match(explorer, /direct_match/);
  assert.match(presentation, /similarity/);
  assert.match(explorer, /brightness/);
  assert.match(presentation, /slot_id == null/);
  assert.match(explorer, /function SearchMatches\(\{ matches, onOpenCell \}\)/);
  assert.match(explorer, /match\.slot_id != null && <button/);
  assert.match(explorer, /onClick=\{\(\) => onOpenCell\(match\.slot_id\)\}/);
  assert.match(explorer, /onOpenCell=\{openCell\}/);
  assert.match(explorer, /fetch\([\s\S]*?\/v1\/moonphase\/current\/cells/);
  assert.match(explorer, /Reveal reason and exact approved source spans/);
  assert.match(explorer, /Search results do not create or update Moonphase cells or PDM observations/);
  assert.match(explorer, /\[401, 403, 404\]\.includes\(searchError\.status\)/);
});

test("fusion result presentation keeps direct, candidate, and unassigned states distinct", () => {
  assert.deepEqual(presentFusionMatch({ direct_match: true, slot_id: "fixture:preferences", similarity: 0.67, brightness: 67 }), {
    label: "Direct match", cellLabel: "Assigned Moonphase cell", brightness: 67,
    brightnessLabel: "Search brightness 67 / 100",
  });
  assert.deepEqual(presentFusionMatch({ direct_match: false, slot_id: null, similarity: 0.45, brightness: 45 }), {
    label: "Candidate", cellLabel: "Unassigned · no Moonphase cell", brightness: 45,
    brightnessLabel: "Search brightness 45 / 100",
  });
  assert.equal(presentFusionMatch({ direct_match: true, slot_id: "fixture:preferences", similarity: 0, brightness: 0 }).brightnessLabel, "Unlit");
  assert.equal(presentFusionMatch({ direct_match: false, slot_id: null, similarity: Number.NaN, brightness: 100 }).brightnessLabel, "Unlit · valid similarity unavailable");
  assert.equal(presentFusionMatch({ direct_match: false, slot_id: null, similarity: 0.4, brightness: 101 }).brightness, null);
});
