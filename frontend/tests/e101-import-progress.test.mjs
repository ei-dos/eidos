import assert from "node:assert/strict";
import test from "node:test";
import { committedPreviewMarkers, importProgressState } from "../src/components/import-progress-state.js";

test("committed but incomplete items are labelled partial, without calling a final snapshot partial", () => {
  assert.deepEqual(importProgressState({ state: "running", items_completed: 50, items_total: 158 }), {
    partial: true, label: "Partial import · committed items only",
  });
  assert.equal(importProgressState({ state: "completed", items_completed: 158, items_total: 158 }).partial, false);
  assert.equal(importProgressState({ state: "failed", items_completed: 0, items_total: 158 }).partial, false);
});

test("partial preview contains only API derived active cells with no decorative or evidence targets", () => {
  const preview = { status: "partial", active_cell_count: 1, cell_states: [{
    slot_id: "synthetic-slot", coordinates: [0, 0, 1],
    display_brightness: 80, observation_count: 1,
  }] };
  assert.deepEqual(committedPreviewMarkers(preview), [
    { slotId: "synthetic-slot", cx: 140, cy: 140 + 240 / Math.sqrt(6), opacity: 0.8 },
  ]);
  assert.deepEqual(committedPreviewMarkers({ ...preview, active_cell_count: 2 }), []);
  assert.deepEqual(committedPreviewMarkers({ ...preview, cell_states: [{
    ...preview.cell_states[0], display_brightness: 0,
  }] }), []);
});


test("loading atlas does not invent progress and fills only completed twelfths", async()=>{
  const {loadingAtlasState}=await import("../src/components/import-progress-state.js");
  assert.deepEqual(loadingAtlasState(null,null),{determinate:false,lit:0});
  assert.deepEqual(loadingAtlasState(6,12),{determinate:true,lit:6});
  assert.deepEqual(loadingAtlasState(1,100),{determinate:true,lit:0});
  assert.deepEqual(loadingAtlasState(100,100),{determinate:true,lit:12});
  assert.deepEqual(loadingAtlasState(101,100),{determinate:false,lit:0});
});
