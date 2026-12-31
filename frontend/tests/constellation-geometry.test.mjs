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
 assert.ok(shape.stars.every(p=>Math.hypot(p[0],p[1])<.95));assert.ok(stars.length>shape.stars.length);assert.ok(selected.length>stars.length&&selected.some(p=>p.kind==="line"));assert.ok(stars.every(p=>p.kind==="star"));assert.ok(stars.some(p=>p.center&&Math.hypot(p.x-p.center[0],p.y-p.center[1])>0));assert.ok(cap>.35);
 for(const p of constellationAnchorPoints(axis.coordinates,cap,selected)){assert.ok(Math.abs(Math.hypot(...p.camera)-1)<1e-9);assert.ok(p.camera.reduce((a,v,i)=>a+v*cameraVector(axis.coordinates)[i],0)>=Math.cos(cap)-1e-9);assert.equal(p.evidenceId,undefined);assert.ok(p.screenOffset.every(Number.isFinite));}
 }
});

test("each optical halo shares its star center; projected grain offsets are independent of sphere foreshortening",()=>{
 const axis=axis_centers[0],cap=constellationCap(axis,axis_centers),samples=constellationSamples(axis.axis_id);
 const center=samples[0].center;const group=samples.filter(p=>p.center?.every((v,i)=>v===center[i]));assert.ok(group.length>1);
 const points=constellationAnchorPoints(axis.coordinates,cap,group);assert.ok(points.every(p=>p.camera.every((v,i)=>v===points[0].camera[i])));
 assert.ok(points.some(p=>Math.hypot(...p.screenOffset)>0));assert.deepEqual(points[0].screenOffset,[0,0]);
});
