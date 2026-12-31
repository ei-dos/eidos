import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {constellations,constellationSamples} from "../src/moonphase/constellation-model.js";
import {constellationAnchorPoints,constellationCap} from "../src/moonphase/constellation-geometry.js";
import {cameraVector} from "../src/moonphase/guide-geometry.js";
const {axis_centers}=JSON.parse(readFileSync(new URL("../../src/eidos/moonphase/geometry-approved.json",import.meta.url),"utf8"));
test("twelve distinct value asterisms cover disjoint caps; stars cluster and lines exist only on selection",()=>{
 assert.equal(Object.keys(constellations).length,12);
 for(const axis of axis_centers){const id=axis.axis_id,shape=constellations[id],cap=constellationCap(axis,axis_centers),stars=constellationSamples(id),selected=constellationSamples(id,true);
 assert.ok(shape.stars.every(p=>Math.hypot(p[0],p[1])<.95));assert.ok(stars.length>shape.stars.length);assert.ok(selected.length>stars.length&&selected.some(p=>p.kind==="line"));assert.ok(stars.every(p=>p.kind==="star"));assert.ok(cap>.35);
 for(const p of constellationAnchorPoints(axis.coordinates,cap,selected)){assert.ok(Math.abs(Math.hypot(...p.camera)-1)<1e-9);assert.ok(p.camera.reduce((a,v,i)=>a+v*cameraVector(axis.coordinates)[i],0)>=Math.cos(cap)-1e-9);assert.equal(p.evidenceId,undefined);}
 }
});
