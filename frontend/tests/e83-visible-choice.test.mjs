import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const html = await readFile(new URL("../src/index.html", import.meta.url), "utf8");
const app = await readFile(new URL("../src/components/evidence-explorer.jsx", import.meta.url), "utf8").catch(() => "");
const mount = await readFile(new URL("../src/main.jsx", import.meta.url), "utf8");
const panel = await readFile(new URL("../src/moonphase/panel.jsx", import.meta.url), "utf8");
const react = panel;
const shared = await readFile(new URL("../src/moonphase/current-evidence.js", import.meta.url), "utf8");

test("E83 exposes visible evidence choices without developer identifiers", () => {
  assert.ok(html.includes('id="account-root"'), "the explorer is reachable in the rendered UI");
  assert.match(app, /\/v1\/session/);
  assert.match(app, /\/v1\/evidence\/options/);
  assert.match(app, /\/v1\/evidence\/search/);
  assert.match(app, /conversation_choice/);
  assert.match(app, /selection_generation/);
  assert.match(app, /start_utc/);
  assert.match(app, /대화 기록을 불러오는 중/);
  assert.match(app, /아직 살펴볼 수 있는 대화 기록이 없습니다/);
  assert.match(app, /일치 결과 없음/);
  assert.match(app, /판별 사유와 원문 보기/);
  assert.doesNotMatch(app, /의미 검색 · 지원 예정/);
  assert.match(app, /\/v1\/moonphase\/current\?/);
  assert.match(app, /\/v1\/moonphase\/current\/cells/);
  assert.match(app, /timeIndex===""\?null:timeOptions\[Number\(timeIndex\)\]/);
  assert.match(app, /requestGeneration\.current\s*(?:\+\+|\+=\s*1)/);
  assert.match(app, /(?:controller|controllerRef\.current)\??\.abort\(\)/);
  assert.match(shared, /openCurrentCellEvidence\(slotId\)/);
  assert.match(panel, /openCurrentCellEvidence\(cell\.slot_id\)/);
  assert.doesNotMatch(react, /openCurrentCellEvidence\(point\.slotId\)/);
  assert.doesNotMatch(app, /name=["'](?:request_id|item_order|source_id|source_revision|source_sha256|result_id)["']/);
  assert.doesNotMatch(app, /name=["'](?:api-token|dev-token|bearer-token)["']/);
});


test("product UI has no duplicate manual snapshot/token display path", () => {
  assert.doesNotMatch(html, /snapshot-form|api-token|stored-snapshot-id|evidence-search-form/);
  assert.doesNotMatch(mount, /legacy\//);
  assert.match(panel, /eidos:visible-moonphase/);
  assert.match(panel, /eidos:clear-visible-moonphase/);
  assert.doesNotMatch(panel, /fetch\(/);
  assert.match(panel, /openCurrentCellEvidence\(cell\.slot_id\)/);
});


test("the Account cell list stays lazy while the moon is in view",()=>{
  assert.match(panel,/accountOpen && signedIn && snapshot && createPortal/);
  assert.match(panel,/expanded && <div id="cells"/);
  assert.match(panel,/onToggle=\{event=>setExpanded\(event.currentTarget.open\)\}/);
  assert.match(panel,/openCurrentCellEvidence\(cell\.slot_id\)/);
});
