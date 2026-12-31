import assert from "node:assert/strict";
import test from "node:test";
import { importProgressState } from "../src/components/import-progress-state.js";

test("committed but incomplete items are labelled partial, without calling a final snapshot partial", () => {
  assert.deepEqual(importProgressState({ state: "running", items_completed: 50, items_total: 158 }), {
    partial: true, label: "Partial import · committed items only",
  });
  assert.equal(importProgressState({ state: "completed", items_completed: 158, items_total: 158 }).partial, false);
  assert.equal(importProgressState({ state: "failed", items_completed: 0, items_total: 158 }).partial, false);
});

test("import progress no longer substitutes a center-cell moon",async()=>{
 const source=await (await import("node:fs/promises")).readFile(new URL("../src/components/pilot-import-progress.jsx",import.meta.url),"utf8");
 assert.doesNotMatch(source, /committedPreviewMarkers|<svg|import-progress\/\$\{encodeURIComponent/);
});

test("loading atlas does not invent progress and fills only completed twelfths", async()=>{
  const {loadingAtlasState}=await import("../src/components/import-progress-state.js");
  assert.deepEqual(loadingAtlasState(null,null),{determinate:false,lit:0});
  assert.deepEqual(loadingAtlasState(6,12),{determinate:true,lit:6});
  assert.deepEqual(loadingAtlasState(1,100),{determinate:true,lit:0});
  assert.deepEqual(loadingAtlasState(100,100),{determinate:true,lit:12});
  assert.deepEqual(loadingAtlasState(101,100),{determinate:false,lit:0});
});
