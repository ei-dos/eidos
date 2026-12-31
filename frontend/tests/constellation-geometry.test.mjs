import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {constellations,constellationSamples} from "../src/moonphase/constellation-model.js";
import {buildConstellationAddressLayout} from "../src/moonphase/constellation-address-layout.js";
import {expressionCameraPositions} from "../src/moonphase/expression-sphere.js";
const dir=new URL("../../src/eidos/moonphase/",import.meta.url);
const {axis_centers}=JSON.parse(readFileSync(new URL("geometry-approved.json",dir),"utf8"));
const manifest=JSON.parse(readFileSync(new URL("expression-layout-draft.json",dir),"utf8"));
const packed=readFileSync(new URL("expression-layout-draft.bin",dir));
const mapping=packed.buffer.slice(packed.byteOffset,packed.byteOffset+packed.byteLength);
test("all decorative stars and lines use distinct existing fixed cell addresses in their own value axis",()=>{
 const layout=buildConstellationAddressLayout(axis_centers,manifest,mapping),positions=expressionCameraPositions(),meaning=new Uint16Array(mapping,0,manifest.count);
 assert.equal(Object.keys(layout).length,12);const all=new Set();
 for(const [id,{stars,lines}] of Object.entries(layout)){
  assert.equal(stars.length,constellations[id].stars.reduce((sum,p)=>sum+[1,7,31][p[2]-1],0));assert.ok(lines.length>0);
  const axis=manifest.axes.findIndex(a=>a.axis_id===id);
  for(const point of [...stars,...lines]){assert.ok(Number.isInteger(point.address));assert.ok(!all.has(point.address));all.add(point.address);assert.equal(Math.floor(meaning[point.address]/900),axis);assert.deepEqual(point.camera,Array.from(positions.subarray(point.address*3,point.address*3+3)));assert.equal(point.screenOffset,undefined);assert.equal(point.evidenceId,undefined);}
  assert.ok(stars.every(p=>p.kind==="star"));assert.ok(lines.every(p=>p.kind==="line"));
 }
});
test("selection alone adds connecting samples",()=>{for(const id of Object.keys(constellations)){assert.ok(constellationSamples(id).every(p=>p.kind==="star"));assert.ok(constellationSamples(id,true).some(p=>p.kind==="line"));}});
