import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const explorer = await readFile(new URL("../src/components/evidence-explorer.jsx", import.meta.url), "utf8");
const account = await readFile(new URL("../src/components/account-shell.jsx", import.meta.url), "utf8");
const styles = await readFile(new URL("../src/styles.css", import.meta.url), "utf8");

test("E99 exposes job controls only after server-confirmed Admin access", () => {
  assert.match(explorer, /function AdminJobConsole/);
  assert.match(explorer, /adminContent=\{<AdminJobConsole/);
  assert.match(account, /fetch\("\/v1\/session\/me"/);
  assert.match(account, /verifiedSession\.can_admin === true/);
  assert.match(account, /canAdmin && <div className="account-links"><a className="account-link" href="#admin-app"/);
  assert.match(account, /canAdmin \? <section className="admin-page/);
  assert.match(explorer, /\/v1\/admin\/jobs/);
  assert.match(explorer, /setAllowed\(true\)/);
  assert.match(explorer, /allowed && loadedTarget === targetUserId\.trim\(\)/);
  assert.match(explorer, /Job controls remain hidden until the server confirms Admin access/);
});

test("E99 Admin console registers an approved local file and renders durable job state", () => {
  assert.match(explorer, /type=\"file\"/);
  assert.match(explorer, /target_user_id/);
  assert.match(explorer, /content_base64/);
  assert.match(explorer, /crypto\.subtle\.digest\("SHA-256", keyedFile\)/);
  assert.match(explorer, /idempotency_key: idempotencyKey/);
  assert.match(explorer, /items_completed/);
  assert.match(explorer, /failure_code/);
  assert.doesNotMatch(explorer, /tenant_id\s*:/);
});

test("E99 exposes retry, cancel, recovery, and delete through same-origin Admin routes", () => {
  for (const action of ["retry", "cancel", "recover", "delete"]) assert.ok(explorer.includes(`"${action}"`), `missing ${action}`);
  assert.match(explorer, /\$\{action === "delete" \? "" : `\/\$\{action\}`\}/);
  assert.match(explorer, /method: action === "delete" \? "DELETE" : "POST"/);
  assert.match(explorer, /credentials:\s*[\"']same-origin[\"']/);
  assert.match(explorer, /job\.state === \"failed\"/);
  assert.match(explorer, /\[\"pending\", \"failed\"\]\.includes\(job\.state\)/);
  assert.match(explorer, /Job \$\{job\.state\}/);
});

test("E99 keeps Admin job controls within narrow layouts", () => {
  assert.match(styles, /\.e99-admin-jobs[^}]*min-width:\s*0/);
  assert.match(styles, /@media \(max-width: 680px\)[\s\S]*?\.e99-target-form, \.e99-register-form \{ grid-template-columns: minmax\(0, 1fr\); \}/);
  assert.match(styles, /\.e99-job-fields \{ display: grid; min-width: 0; grid-template-columns: repeat\(3, minmax\(0, 1fr\)\);/);
});
