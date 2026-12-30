import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const bufferModule = await import("../src/moonphase/lunar-point-buffer.js");
const canvasSource = readFileSync(new URL("../src/moonphase/lunar-point-canvas.jsx", import.meta.url), "utf8");
const sceneSource = readFileSync(new URL("../src/moonphase/personal-moon-scene.jsx", import.meta.url), "utf8");

const indexManifest = {
  address_version: "moonphase-direction-address:v0.9-m1:v1",
  layout_version: "moonphase-direction-layout:v0.9-m1:v1",
  position_count: 3,
  meanings: [{
    meaning_id: "meaning-1",
    center_index: 0,
    spoke_axes: [{ axis_id: "preferences", first_index: 1, last_index: 2 }],
  }],
};

test("sparse directional updates write only active bytes and clear prior lights", () => {
  assert.equal(typeof bufferModule.createDirectionalBufferState, "function");
  assert.equal(typeof bufferModule.updateDirectionalActiveBuffer, "function");
  const positions = new Float32Array([0, 0, 1, 1, 0, 0, 0, 1, 0]);
  const state = bufferModule.createDirectionalBufferState(positions, indexManifest);
  const staticPositions = state.positions;
  const originalCoordinates = [...positions];
  const prefix = `${indexManifest.address_version}|meaning-1|`;

  const first = bufferModule.updateDirectionalActiveBuffer(state, [
    { address_id: `${prefix}center`, display_brightness: 67 },
    { address_id: `${prefix}preferences:d2`, display_brightness: 42 },
  ]);
  assert.strictEqual(state.positions, staticPositions);
  assert.deepEqual([...state.positions], originalCoordinates);
  assert.deepEqual([...state.active], [67, 1, 0, 0, 42, 1]);
  assert.equal(first.activeCount, 2);
  assert.deepEqual(first.dirtyRanges, [{ offset: 0, length: 2 }, { offset: 4, length: 2 }]);

  const cleared = bufferModule.updateDirectionalActiveBuffer(state, []);
  assert.strictEqual(state.positions, staticPositions);
  assert.deepEqual([...state.positions], originalCoordinates);
  assert.deepEqual([...state.active], [0, 0, 0, 0, 0, 0]);
  assert.equal(cleared.activeCount, 0);
  assert.deepEqual(cleared.dirtyRanges, [{ offset: 0, length: 2 }, { offset: 4, length: 2 }]);
});

test("the WebGL renderer initializes geometry once and subupdates only active attributes", () => {
  assert.match(canvasSource, /if\(directionalUploaded!==state\)[\s\S]*?bufferData\(gl\.ARRAY_BUFFER,state\.positions,gl\.STATIC_DRAW\)/);
  assert.match(canvasSource, /bufferSubData\(gl\.ARRAY_BUFFER,range\.offset,state\.active\.subarray/);
});

test("unavailable directional data keeps snapshot lights, ready data uses sparse buffers, and clear removes them", () => {
  assert.equal(typeof bufferModule.hasUsableDirectionalResult, "function");
  assert.equal(typeof bufferModule.mergeSnapshotCellsIntoDirectionalLights, "function");
  const positions = new Float32Array([0, 0, 1, 1, 0, 0, 0, 1, 0]);
  const state = bufferModule.createDirectionalBufferState(positions, indexManifest);
  const expectedGeneration = 8;
  const snapshotCells = [{ slot_id: "meaning-1", observation_count: 1, display_brightness: 67 }];

  assert.equal(bufferModule.hasUsableDirectionalResult(state, { status: "unavailable", selection_generation: 8, lights: [] }, expectedGeneration), false);
  const ready = { status: "ready", selection_generation: 8, lights: [{ address_id: `${indexManifest.address_version}|meaning-1|preferences:d2`, display_brightness: 42 }] };
  assert.equal(bufferModule.hasUsableDirectionalResult(state, ready, expectedGeneration), true);
  assert.equal(bufferModule.hasUsableDirectionalResult(state, { status: "empty", selection_generation: 8, lights: [] }, expectedGeneration), true);
  assert.equal(bufferModule.hasUsableDirectionalResult(state, { status: "empty", selection_generation: null, lights: [] }, null), false);
  assert.equal(bufferModule.hasUsableDirectionalResult(state, { status: "ready", selection_generation: 7, lights: [] }, expectedGeneration), false);
  const combined = bufferModule.mergeSnapshotCellsIntoDirectionalLights(state, ready.lights, snapshotCells);
  assert.deepEqual(combined, [
    { address_id: `${indexManifest.address_version}|meaning-1|preferences:d2`, display_brightness: 42 },
    { address_id: `${indexManifest.address_version}|meaning-1|center`, display_brightness: 67 },
  ]);
  assert.match(sceneSource, /directionalReady\?\[\]:markers\.filter/);
  assert.match(sceneSource, /mergeSnapshotCellsIntoDirectionalLights\(directionalState,directionalCurrent\?\.lights \|\| \[\],snapshotCells\)/);
  assert.equal(bufferModule.updateDirectionalActiveBuffer(state, combined).activeCount, 2);
  assert.deepEqual([...state.active], [67, 1, 0, 0, 42, 1]);
  const emptyCombined = bufferModule.mergeSnapshotCellsIntoDirectionalLights(state, [], snapshotCells);
  assert.equal(bufferModule.updateDirectionalActiveBuffer(state, emptyCombined).activeCount, 1);
  assert.deepEqual([...state.active], [67, 1, 0, 0, 0, 0]);
  assert.equal(bufferModule.updateDirectionalActiveBuffer(state, []).activeCount, 0);
  assert.deepEqual([...state.active], [0, 0, 0, 0, 0, 0]);
});
