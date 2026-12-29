import assert from "node:assert/strict";
import test from "node:test";
import { screenForHash, installNavigation } from "../src/navigation.js";

test("Moonphase and Records route independently without rewriting evidence scope", () => {
  assert.equal(screenForHash(""), "moonphase");
  assert.equal(screenForHash("#moonphase"), "moonphase");
  for (const hash of ["#main", "#axis-nav", "#axis-detail", "#sphere-heading"]) assert.equal(screenForHash(hash), "moon");
  for (const hash of ["#evidence-explorer", "#e83-heading", "#e83-query"]) assert.equal(screenForHash(hash), "account");
  assert.equal(screenForHash("#account-app"), "account");
  assert.equal(screenForHash("#admin-app"), "account");
  assert.equal(screenForHash("#developer-tools"), "account");
  const events = new Map();
  const win = { location: { hash: "" }, addEventListener: (name, callback) => events.set(name, callback), requestAnimationFrame: (callback) => callback() };
  const doc = { documentElement: {dataset:{}}, querySelectorAll:()=>[], addEventListener: (name, callback) => events.set(name, callback), getElementById:()=>null };
  installNavigation(doc, win);
  assert.equal(doc.documentElement.dataset.screen, "moonphase");
  assert.equal(doc.documentElement.dataset.publicScreen, "moonphase");
  events.get("eidos:open-current-cell")({detail:{slotId:"original-id"}});
  assert.equal(win.location.hash, "#evidence-explorer");
  assert.equal(doc.documentElement.dataset.screen, "account");
  win.location.hash="#main"; events.get("hashchange")();
  assert.equal(doc.documentElement.dataset.screen, "moon");
  doc.documentElement.dataset.auth = "signed-in";
  events.get("eidos:open-current-cell")({detail:{slotId:"original-id"}});
  assert.equal(win.location.hash, "#evidence-explorer");
  assert.equal(doc.documentElement.dataset.screen, "account");
  assert.equal(doc.documentElement.dataset.publicScreen, "moon");
  delete doc.documentElement.dataset.publicScreen;
  events.get("hashchange")();
  assert.equal(doc.documentElement.dataset.publicScreen, "moonphase");

});
