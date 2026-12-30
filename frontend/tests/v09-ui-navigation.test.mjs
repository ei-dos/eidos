import assert from "node:assert/strict";
import test from "node:test";
import {readFile} from "node:fs/promises";
const [panel,guide,styles,registration,account] = await Promise.all(["moonphase/panel.jsx","components/welcome-guide.jsx","styles.css","components/record-registration-guide.jsx","components/account-shell.jsx"].map(path=>readFile(new URL("../src/"+path,import.meta.url),"utf8")));
test("public and personal views share compact axis navigation with no independent lighting toggle",()=>{
  assert.match(panel,/<AxisStepper ids=\{profileAxisIds\}/);
  assert.match(guide,/<AxisStepper ids=\{axes\.map/);
  assert.doesNotMatch(panel,/axis-light-toggle|toggleAxisSelection|data-axis-toggle/);
  assert.match(panel,/onClick=\{selectAll\}/);
  assert.match(styles,/@media\(max-width:940px\)[\s\S]*?\.axis-stepper \{display:flex;\}/);
  assert.match(panel,/AccountCoverage snapshot=\{snapshot\} cells=\{observedCells\}/);
});
test("public moon no longer renders decorative catalog boundaries, preserving animal GPU anchor and real evidence",()=>{
  assert.doesNotMatch(guide,/GuideDots/);
  assert.match(guide,/LunarPointCanvas/);
  assert.match(panel,/PersonalMoonScene markers=\{markers\}/);
  assert.match(panel,/emptySlotPath\(markers\)/);
});
test("record guide does not accept or send unsupported participant data",()=>{
  assert.match(panel,/recordState==="empty"&&!snapshot/);
  assert.match(account,/RecordRegistrationGuide/);
  assert.match(registration,/파일을 선택하거나 전송하지 않습니다/);
  assert.doesNotMatch(registration,/type="file"|fetch\(|localStorage|FormData/);
});
