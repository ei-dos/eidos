import test from "node:test";
import assert from "node:assert/strict";
import {diagnosticText} from "../src/components/diagnostic-info.js";
import {readFileSync} from "node:fs";
const explorer=readFileSync(new URL("../src/components/evidence-explorer.jsx",import.meta.url),"utf8");
test("diagnostic copy contains only non-identifying UI environment",()=>{
 const report=diagnosticText({screen:"moon",version:"abc123",viewport:"393×852",user_id:"secret",query:"private text",token:"secret"});
 assert.equal(report,"EIDOS 환경 정보\n화면: Lumen\n빌드: abc123\n화면 크기: 393×852");
 assert.doesNotMatch(report,/secret|private text/);
});
test("session restores only via server me; interrupted logout is rechecked",()=>{
 assert.match(explorer,/fetch\("\/v1\/session\/me", \{credentials:"same-origin"/);
 assert.match(explorer,/account\?\.role !== "user"/);
 assert.match(explorer,/if\(pendingLogout\(\)\)\{[\s\S]*?fetch\("\/v1\/session\/logout"/);
 assert.match(explorer,/savePendingLogout\(true\)/);
 assert.match(explorer,/savePendingLogout\(false\)/);
});
test("filter handlers never mutate the current snapshot",()=>{
 const filters=explorer.slice(explorer.indexOf("const onChoiceChange"),explorer.indexOf("const cellResult"));
 assert.doesNotMatch(filters,/loadCurrentSnapshot|clearSelection|setCurrentSnapshot/);
 assert.match(filters,/clearEvidence\(\)/);
});
