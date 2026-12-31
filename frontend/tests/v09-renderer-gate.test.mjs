import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { packLunarPointBuffer } from "../src/moonphase/lunar-point-buffer.js";

const canvasSource = readFileSync(new URL("../src/moonphase/lunar-point-canvas.jsx", import.meta.url), "utf8");
const profileSource = readFileSync(new URL("../perf/v09-renderer-gate.mjs", import.meta.url), "utf8");
const entrySource = readFileSync(new URL("../perf/v09-renderer-entry.jsx", import.meta.url), "utf8");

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

test("subpixel renderer uses common fixed diameter and continuous radial coverage",()=>{
 const quad=readFileSync(new URL("../src/moonphase/expression-quad-renderer.js",import.meta.url),"utf8");
 assert.match(quad,/uniform mediump float u_diameter/);
 assert.match(quad,/p\.xy\*u_radius\*u_zoom/);
 assert.match(quad,/a_corner\*\(u_diameter\+1\.0\)\/u_viewport/);
 assert.match(quad,/smoothstep\(\.48,1\.0,r\)/);
 assert.match(quad,/drawArraysInstancedANGLE/);
 assert.match(quad,/anchorCount\)\{/);
 assert.match(canvasSource,/quads\.draw/);
 assert.match(canvasSource,/if\(quads\)\{instanceCount=quads\.draw/);
 assert.match(canvasSource,/else\{[\s\S]*if\(anchorCount\)\{bindPoints/);
 assert.match(canvasSource,/lunarGrainDiameterPx\(w,MOON_RADIUS_SCALE\)/);
 assert.match(quad,/lunarGrainDiameterPx\(w,radius\)/);
 assert.match(canvasSource,/hasParticles=Boolean\(data.current\?\.expressionState\|\|data.current\?\.anchors\?\.length\)/);
 assert.doesNotMatch(canvasSource,/u_expression|densityScale|emptyEvidencePoints/);
 assert.doesNotMatch(quad,/u_active_scale|activeDensityScale/);
});
test("Chrome gate varies zoom during rotation and captures paired glow frames", () => {
  assert.match(entrySource, /const nextZoom=1\.125\+0\.125\*Math\.sin\(n\*2\*Math\.PI\/sampleFrames\)/);
  assert.match(entrySource, /zoomSamples\.push\(nextZoom\);setZoom\(nextZoom\)/);
  assert.match(profileSource, /capture\("baseline",1,0\)/);
  assert.match(profileSource, /capture\("zoom-rotation",1\.25,1\.1\)/);
  assert.match(entrySource, /glowShaderSha256/);
  assert.match(entrySource, /frameP50Ms/);
  assert.match(entrySource, /frameP95Ms/);
  assert.match(entrySource, /submitP50Ms/);
  assert.match(entrySource, /submitP95Ms/);
  assert.match(entrySource, /uploadedBufferBytes/);
  assert.match(entrySource, /expressionState=\{expressionState\}/);
  assert.match(entrySource, /expressionUpdate=\{expressionUpdate\}/);
  assert.match(profileSource, /qualityModes=process\.env\.E105_PROFILE_MODE/);
  assert.match(profileSource, /deviceScaleFactor/);
  assert.doesNotMatch(profileSource+entrySource,/LunarPointCanvas\([^)]*\bpoints\b/);
});

test("sparse stress addresses are selected deterministically across the sphere", () => {
  const select = (count, activeCount) => Array.from({ length: count }, (_, i) => i)
    .filter(i => activeCount > 0 && (i === 0 || Math.floor(i * activeCount / count) > Math.floor((i - 1) * activeCount / count)));
  const selected = select(1_000, 10);
  assert.deepEqual(selected, [0, 100, 200, 300, 400, 500, 600, 700, 800, 900]);
  assert.equal(select(1_000, 1_000).length, 1_000);
  assert.equal(select(1_000, 0).length, 0);
});
