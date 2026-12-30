import test from "node:test";
import assert from "node:assert/strict";
import { packLunarPointBuffer } from "../src/moonphase/lunar-point-buffer.js";

test("shared GPU packing separates static XYZ from compact brightness and flags", () => {
  const packed = packLunarPointBuffer([
    { camera: [1, 0, 0], brightness: 99, emphasized: true },
    { camera: [0, 1, 0], brightness: 37, emphasized: false },
  ], [
    { camera: [0, 0, 1], light: 0.8, on: 1, decor: 2 },
  ]);
  assert.ok(packed.positions instanceof Float32Array);
  assert.ok(packed.attributes instanceof Uint8Array);
  assert.equal(packed.positions.byteLength, 3 * 3 * Float32Array.BYTES_PER_ELEMENT);
  assert.equal(packed.attributes.byteLength, 3 * 2 * Uint8Array.BYTES_PER_ELEMENT);
  assert.deepEqual([...packed.positions], [0, 0, 1, 1, 0, 0, 0, 1, 0]);
  assert.deepEqual([...packed.attributes], [80, 5, 99, 1, 37, 0]);
});

test("inactive evidence stays zero-brightness and anchors preserve compact flags", () => {
  const packed = packLunarPointBuffer([
    { camera: [0, 0, -1], brightness: 0, emphasized: false },
  ], [
    { camera: [0, -1, 0], light: 0, on: 0, decor: 1 },
  ]);
  assert.deepEqual([...packed.attributes], [0, 2, 0, 0]);
});
