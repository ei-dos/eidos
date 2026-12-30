import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { packLunarPointBuffer } from "../src/moonphase/lunar-point-buffer.js";

const canvasSource = readFileSync(new URL("../src/moonphase/lunar-point-canvas.jsx", import.meta.url), "utf8");
const profileSource = readFileSync(new URL("../perf/v09-renderer-gate.mjs", import.meta.url), "utf8");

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
  assert.equal(packed.activeCount, 2);
});

test("inactive evidence stays zero-brightness and anchors preserve compact flags", () => {
  const packed = packLunarPointBuffer([
    { camera: [0, 0, -1], brightness: 0, emphasized: false },
  ], [
    { camera: [0, -1, 0], light: 0, on: 0, decor: 1 },
  ]);
  assert.deepEqual([...packed.attributes], [0, 2, 0, 0]);
  assert.equal(packed.activeCount, 0);
});

test("zoom transforms the shared GPU view without changing active brightness or glow radius", () => {
  const vertex = canvasSource.match(/const vertex=`([\s\S]*?)`;/)?.[1];
  const fragment = canvasSource.match(/const fragment=`([\s\S]*?)`;/)?.[1];
  assert.ok(vertex);
  assert.ok(fragment);
  assert.match(vertex, /uniform float u_zoom;/);
  assert.match(vertex, /p\.xy\*\(120\.0\/140\.0\)\*u_zoom/);
  assert.match(vertex, /gl_PointSize=max\(1\.0,basePointSize\*sizeScale\)/);
  assert.match(vertex, /sqrt\(a_brightness\/99\.0\):0\.03/);
  assert.match(fragment, /0\.48\*exp\(-4\.2\*r\*r\)/);
  assert.match(fragment, /length\(gl_PointCoord-0\.5\)\*2\.0\/max\(v_radius_scale/);
  assert.match(vertex, /v_radius_scale=sizeScale\*basePointSize\/gl_PointSize/);
  assert.doesNotMatch(fragment, /u_zoom/);
  assert.match(canvasSource, /u_point_scale/);
  assert.doesNotMatch(canvasSource, /u_active_scale|activeDensityScale/);
  assert.match(vertex, /float sizeScale=\(on>0\.5\|\|decor>0\.5\)\?1\.0:u_point_scale/);
  assert.match(vertex, /float basePointSize=u_size\/280\.0/);
  assert.match(fragment, /coverage=min\(1\.0,v_radius_scale\*v_radius_scale\)/);
  assert.match(canvasSource, /Math\.sqrt\(10_800\/Math\.max\(10_800,points\.length\)\)/);
  assert.doesNotMatch(canvasSource,/packed\.activeCount/);
});

test("Chrome gate varies zoom during rotation and captures paired glow frames", () => {
  assert.match(profileSource, /const nextZoom=1\.125\+0\.125\*Math\.sin\(n\*2\*Math\.PI\/sampleFrames\)/);
  assert.match(profileSource, /zoomSamples\.push\(nextZoom\);setZoom\(nextZoom\)/);
  assert.match(profileSource, /capture\("baseline",1,0\)/);
  assert.match(profileSource, /capture\("zoom-rotation",1\.25,1\.1\)/);
  assert.match(profileSource, /fragmentShaderSha256:glowShaderSha256/);
  assert.match(profileSource, /centralSpacing/);
  assert.match(profileSource, /activeSpacing/);
  assert.match(profileSource, /requestedActivePointDiameterPx=1/);
  assert.match(profileSource, /ALIASED_POINT_SIZE_RANGE/);
  assert.match(profileSource, /requestedDiameterOverSpacing/);
  assert.match(profileSource, /Math\.floor\(i\s*\*\s*activeCount\s*\/\s*count\)\s*>\s*Math\.floor\(\(i-1\)\s*\*\s*activeCount\s*\/\s*count\)/);
});

test("sparse stress addresses are selected deterministically across the sphere", () => {
  const select = (count, activeCount) => Array.from({ length: count }, (_, i) => i)
    .filter(i => activeCount > 0 && (i === 0 || Math.floor(i * activeCount / count) > Math.floor((i - 1) * activeCount / count)));
  const selected = select(1_000, 10);
  assert.deepEqual(selected, [0, 100, 200, 300, 400, 500, 600, 700, 800, 900]);
  assert.equal(select(1_000, 1_000).length, 1_000);
  assert.equal(select(1_000, 0).length, 0);
});
