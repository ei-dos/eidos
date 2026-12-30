import assert from "node:assert/strict";
import test from "node:test";
import {readFile} from "node:fs/promises";
import {identity,cameraVector,rotate,alignAxis,dragRotation,projectAxis,interpolate,guideInitial,axisRotation,quatMultiply,publicSpinAxis} from "../src/moonphase/guide-geometry.js";
const source=JSON.parse(await readFile(new URL("../../src/eidos/moonphase/geometry-approved.json",import.meta.url)));
test("public animal guide reuses all twelve approved axes with unchanged starting projection",()=>{
 assert.equal(source.axis_centers.length,12);
 for (const {coordinates:c} of source.axis_centers) {
  const [x,y]=cameraVector(c),p=projectAxis(identity,c);
  assert.ok(Math.abs(p.x-(50+x*42.857))<1e-8);
  assert.ok(Math.abs(p.y-(50-y*42.857))<1e-8);
  const q=alignAxis(identity,c),v=rotate(q,cameraVector(c));
  assert.ok(Math.abs(v[0])<1e-7&&Math.abs(v[1])<1e-7&&v[2]>.999999);
 }
});
test("drag and selected-axis alignment retain unit directions and finite interpolation",()=>{
 const q=dragRotation(identity,65,-31);
 for (const {coordinates:c} of source.axis_centers){
  const end=alignAxis(q,c);
  const mid=interpolate(q,end,.5);
  assert.ok(Math.abs(Math.hypot(...mid)-1)<1e-8);
  assert.ok(projectAxis(end,c).depth>.999999);
 }
});

test("approved guide catalog retains precisely 10,800 unit coordinate positions",()=>{
 assert.equal(source.rows.length,10800);
 assert.equal(new Set(source.rows.map(row=>row.production_id)).size,10800);
 assert.ok(source.rows.every(row=>row.coordinates.length===3&&row.coordinates.every(Number.isFinite)&&Math.abs(Math.hypot(...row.coordinates)-1)<1e-8));
});

test("tilted public rotation reveals all twelve animals on the front hemisphere",()=>{
 for(const {coordinates} of source.axis_centers){
  let peak=-1;
  for(let deg=0;deg<360;deg++)peak=Math.max(peak,projectAxis(quatMultiply(axisRotation(publicSpinAxis,deg*Math.PI/180),guideInitial),coordinates).depth);
  assert.ok(peak>.5,"each animal reaches comfortably visible front depth");
 }
});
