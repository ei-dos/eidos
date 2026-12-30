import { readStyleSource } from "../style-source.mjs";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const html = await readFile(new URL("../src/index.html", import.meta.url), "utf8");
const explorer = await readFile(new URL("../src/components/evidence-explorer.jsx", import.meta.url), "utf8");
const styles = await readStyleSource();

test("E98 pilot login loads only server-scoped choices and logout clears the view", () => {
  assert.match(explorer, /\/v1\/session\/login/);
  assert.match(explorer, /user_id\s*:/);
  assert.match(explorer, /password\s*:/);
  assert.match(explorer, /\/v1\/evidence\/options/);
  assert.match(explorer, /credentials:\s*["']same-origin["']/);
  assert.match(explorer, /\/v1\/session\/logout/);
  assert.match(explorer, /clearIdentityState\(/);
  assert.doesNotMatch(explorer, /테스트 계정으로 시작/);
  assert.doesNotMatch(html, /name=["'](?:request_id|item_order|source_id|source_revision|source_sha256|dev-token|api-token|bearer-token)["']/);
});

test("only explicit account login is available, with no demo session", () => {
  const pilotLogin = explorer.slice(explorer.indexOf('fetch("/v1/session/login"'), explorer.indexOf("if (!response.ok)", explorer.indexOf('fetch("/v1/session/login"')));
  assert.match(pilotLogin, /method:\s*["']POST["']/);
  assert.match(pilotLogin, /credentials:\s*["']same-origin["']/);
  assert.match(explorer, /JSON\.stringify\(\{ user_id: credentials\.user_id, password: credentials\.password \}\)/);
  assert.doesNotMatch(explorer, /fetch\(["']\/v1\/session["']/);
  assert.doesNotMatch(explorer, /beginSession\(["']demo["']/);
  assert.match(explorer, /autoComplete=["']username["']/);
  assert.match(explorer, /autoComplete=["']current-password["']/);
  assert.doesNotMatch(explorer, /useEffect\(\(\) => \{[\s\S]{0,1000}fetch\(["']\/v1\/session["']/);
  const sessionFlow = explorer.slice(explorer.indexOf("async function beginSession"), explorer.indexOf("async function signIn"));
  const sessionSuccess = sessionFlow.indexOf("if (!response.ok)");
  const identitySet = sessionFlow.indexOf("setIdentity({ kind: \"pilot\", userId:", sessionSuccess);
  const optionsLoad = sessionFlow.indexOf("await loadIdentityOptions(generation)", identitySet);
  assert.ok(sessionSuccess >= 0 && identitySet > sessionSuccess && optionsLoad > identitySet,
    "server-scoped choices load only after successful session creation");
  const optionsStart = explorer.indexOf('fetch("/v1/evidence/options"');
  const optionsRequest = explorer.slice(optionsStart, explorer.indexOf("}));", optionsStart));
  assert.match(optionsRequest, /credentials:\s*["']same-origin["']/);
  assert.doesNotMatch(optionsRequest, /user_id|tenant|conversation_choice|selection_generation/);
});

test("logout invalidates requests and clears account-scoped selection and evidence", () => {
  const clear = explorer.slice(explorer.indexOf("function clearIdentityState"), explorer.indexOf("async function loadIdentityOptions"));
  for (const state of [
    "identityGeneration.current += 1", "requestGeneration.current += 1", "optionsController.current?.abort()",
    "snapshotController.current?.abort()", "evidenceController.current?.abort()", "setConversations([])",
    "setSelectionGeneration(null)", "setConversationChoice(\"\")", "setCurrentScope(null)",
    "setCurrentSnapshot(null)", "setResult(null)", "setQuery(\"\")", "clearVisibleMoonphase(message, false)",
  ]) assert.ok(clear.includes(state), `clearIdentityState must include ${state}`);
  assert.match(explorer, /setLogoutUnconfirmed\(true\)/);
  assert.match(explorer, /disabled=\{logoutUnconfirmed \|\| !userId\.trim\(\) \|\| !password\}/);
});

test("product has no synthetic manual projection or separate search UI", () => {
  assert.doesNotMatch(explorer, /projectVisibleSelection|e83-project-form|identity\.kind === "demo"|semantic-unavailable/);
  assert.match(explorer, /e102-pilot-search/);
  assert.match(explorer, /저장된 월상을 살펴보세요/);
});

test("narrow layout lets navigation and account labels wrap within the viewport", () => {
  assert.match(styles, /\.top-nav \{[\s\S]*?grid-template-columns:minmax\(0,1fr\) auto minmax\(0,1fr\)/);
  assert.match(styles, /\.e98-session \.pill \{[^}]*white-space: normal;[^}]*overflow-wrap: anywhere;/);
  assert.match(styles, /\.e83-form, \.e83-field, \.e83-query-form \{ min-width: 0; max-width: 100%; \}/);
});

test("pilot sign-in automatically requests the authorized aggregate", () => {
  assert.match(explorer, /const anchor = wholeMoonphaseAnchor\(options\)/);
  assert.match(explorer, /loadCurrentSnapshot\(anchor.choice, anchor.time, anchor.selectionGeneration, true\)/);
  assert.match(explorer, /whole && !isWholeMoonphase\(snapshot, requestedGeneration\)/);
});
