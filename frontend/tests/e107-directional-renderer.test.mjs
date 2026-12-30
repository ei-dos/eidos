import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const bufferModule = await import("../src/moonphase/lunar-point-buffer.js");
const canvasSource = readFileSync(new URL("../src/moonphase/lunar-point-canvas.jsx", import.meta.url), "utf8");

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
