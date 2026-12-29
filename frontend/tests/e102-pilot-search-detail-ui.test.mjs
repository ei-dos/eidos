import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const explorer = await readFile(new URL("../src/components/evidence-explorer.jsx", import.meta.url), "utf8");
const panel = await readFile(new URL("../src/moonphase/panel.jsx", import.meta.url), "utf8");
const styles = await readFile(new URL("../src/styles.css", import.meta.url), "utf8");

test("pilot My records search uses the authorized hybrid endpoint with all-record and optional scope", () => {
  assert.match(explorer, /identity\.kind === "pilot" && <form className="e83-query-form e102-pilot-search"/);
  assert.match(explorer, /My records search/);
  assert.match(explorer, /fetch\(["']\/v1\/evidence\/search/);
  assert.match(explorer, /conversation_choice/);
  assert.match(explorer, /selection_generation/);
  assert.match(explorer, /query_text/);
  assert.match(explorer, /credentials:\s*["']same-origin["']/);
  assert.match(explorer, /direct_match/);
  assert.match(explorer, /Candidate/);
  assert.match(explorer, /const searchGeneration = pilotSearch \? selectionGeneration : currentScope\?\.selectionGeneration/);
  assert.match(explorer, /if \(currentConversation && conversationChoice !== "all"\) body\.conversation_choice = currentConversation\.choice/);
  assert.match(explorer, /disabled=\{searching \|\| selectionGeneration == null \|\| !query\.trim\(\)\}/);
  assert.match(explorer, /direct matches and semantic candidates/);
  assert.doesNotMatch(explorer, /developer[_ -]?token/i);
});

test("selected animal detail is fetched only on request and shows API claims, period, uncertainty, and references", () => {
  assert.match(panel, /Request optional animal detail/);
  assert.match(panel, /eidos:request-animal-detail/);
  assert.match(explorer, /eidos:request-animal-detail/);
  assert.match(explorer, /\/v1\/moonphase\/current\/animals\/\$\{encodeURIComponent\(axisId\)\}\/detail/);
  assert.match(explorer, /eidos:animal-detail-result/);
  assert.match(panel, /animalDetail\.response\.summary/);
  assert.match(panel, /animalDetail\.response\.claims/);
  assert.match(panel, /animalDetail\.response\.period/);
  assert.match(panel, /animalDetail\.response\.uncertainty/);
  assert.match(panel, /evidence_id/);
});

test("animal detail clears on selection changes and remains responsive", () => {
  assert.match(explorer, /clearAnimalDetail/);
  assert.match(explorer, /\[401, 403, 404\]\.includes\(detailError\.status\)/);
  assert.match(styles, /\.animal-detail-result/);
  assert.match(styles, /@media \(max-width: 680px\)[\s\S]*?\.animal-detail-result/);
});

test("pilot search reveal reauthorizes from its stored request without requiring Moonphase scope", () => {
  const disclosure = explorer.slice(explorer.indexOf("function CurrentEvidenceDisclosure"), explorer.indexOf("export default function EvidenceExplorer"));
  assert.match(disclosure, /const canRevealSearch = result\.kind === "search" && result\.searchRequest/);
  assert.match(disclosure, /if \(\(!scope && !canRevealSearch\) \|\| !\["cell", "search"\]\.includes\(result\.kind\)\)/);
  assert.match(disclosure, /fetch\("\/v1\/evidence\/search"/);
  assert.match(disclosure, /body: JSON\.stringify\(result\.searchRequest\)/);
  assert.match(disclosure, /credentials: "same-origin"/);
  assert.match(disclosure, /\[401, 403, 404\]\.includes\(error\.status\)/);
  assert.match(disclosure, /onAccessLost\(error\)/);
});
