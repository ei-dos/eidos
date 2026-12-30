import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {buildGalleryOrbit} from "../src/moonphase/gallery-orbit.js";
import {projectAxis} from "../src/moonphase/guide-geometry.js";
const centers=JSON.parse(readFileSync(new URL("../../src/eidos/moonphase/geometry-approved.json",import.meta.url))).axis_centers;
const orbit=buildGalleryOrbit(centers);
test("geometric closed orbit starts with fox and uniquely passes all twelve axes",()=>{
 assert.equal(orbit.ids[0],"inquiry_depth");assert.equal(new Set(orbit.ids).size,12);
 for(let i=0;i<12;i++){
  const q=orbit.rotationAt(i),axis=centers.find(c=>c.axis_id===orbit.ids[i]);
  assert.ok(projectAxis(q,axis.coordinates).depth>.99999);
  assert.equal(orbit.frontAt(q),axis.axis_id);
 }
 const actual=[];
 for(let i=0;i<=7200;i++){const id=orbit.frontAt(orbit.rotationAt(i*12/7200));if(actual.at(-1)!==id)actual.push(id);}
 assert.deepEqual(actual,[...orbit.ids,orbit.ids[0]]);
 assert.deepEqual(buildGalleryOrbit([...centers].reverse()).ids,orbit.ids);
});
test("closed path has continuous rotation and no seam",()=>{
 const distance=(a,b)=>2*Math.acos(Math.min(1,Math.abs(a.reduce((s,x,i)=>s+x*b[i],0))));
 assert.ok(distance(orbit.rotationAt(0),orbit.rotationAt(12))<1e-6);
 for(let i=0;i<720;i++)assert.ok(distance(orbit.rotationAt(i/60),orbit.rotationAt((i+1)/60))<.08);
 for(let i=0;i<12;i++){
  const prev=distance(orbit.rotationAt(i-.001),orbit.rotationAt(i)),next=distance(orbit.rotationAt(i),orbit.rotationAt(i+.001));
  assert.ok(Math.abs(prev-next)<.0001,"angular speed continuous at axis "+i);
 }
});
