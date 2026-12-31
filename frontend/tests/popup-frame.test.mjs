import { readStyleSource } from "../style-source.mjs";
import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
const read = file => readFile(new URL("../src/" + file, import.meta.url), "utf8");
const [frame, account, explorer, html, styles, files] = await Promise.all(
  ["components/popup-frame.jsx","components/account-shell.jsx","components/evidence-explorer.jsx","index.html","styles.css","components/record-files-panel.jsx"].map(path=>path==="styles.css"?readStyleSource():read(path))
);
test("all account variants share one React popup frame and keep authorized records mounted",()=>{
  assert.match(account,/<PopupFrame open=\{open\} title=\{title\}/);
  assert.match(account,/size=\{identity && !showRegistration \? "wide" : "compact"\}/);
  assert.match(account,/id="account-records" hidden=\{!identity \|\| showRegistration\}/);
  assert.match(account,/<RecordRegistrationGuide\/>/);
  assert.match(explorer,/<AccountShell identity=\{identity\}/);
  assert.match(html,/id="account-root"/);
  assert.doesNotMatch(html,/id="account-dialog"/);
  assert.doesNotMatch(files,/records-file-empty|records-file-table|전체 기록 삭제/);
});
test("shared popup preserves focus, background isolation, close controls and responsive body",()=>{
  assert.match(frame,/role="dialog" aria-modal=\{open \? true : undefined\}/);
  assert.match(frame,/aria-labelledby=\{`\$\{id\}-dialog-title`\}/);
  assert.match(frame,/node.inert = true/);
  assert.match(frame,/node.inert = oldInert\[index\]/);
  assert.match(frame,/event.key === "Escape"/);
  assert.match(frame,/event.key !== "Tab"/);
  assert.match(frame,/previouslyFocused.focus/);
  assert.match(frame,/closeRef.current\(\)/);
  assert.match(frame,/\}, \[open\]\);/);
  assert.match(styles,/\.popup-overlay\[hidden\],\.popup-frame \[hidden\]/);
  assert.match(styles,/\.popup-frame\[data-size="wide"\] \.popup-body \{grid-template-columns:minmax\(0,1fr\)/);
});

test("login and signup share a stable auth popup height at each viewport",()=>{
  assert.match(account,/variant=\{!identity \? "auth" : "default"\}/);
  assert.match(frame,/data-variant=\{variant\}/);
  assert.match(styles,/\.popup-frame\[data-variant="auth"\] \{height:min\(450px,calc\(100svh - var\(--popup-screen-inset\)\)\)/);
  assert.match(styles,/\.popup-frame \{--popup-screen-inset:28px;\}/);
});

test("login success routes immediately to Moonphase before loading account options",()=>{
  assert.match(explorer,/setSessionTransition\(true\)/);
  assert.match(explorer,/navigateTo\("#moonphase"\);\s*await loadIdentityOptions/);
  assert.match(explorer,/<AccountShell identity=\{identity\}/);
  assert.match(account,/disabled=\{pending\}/);
});
