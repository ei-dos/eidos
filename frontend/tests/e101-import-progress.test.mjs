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
