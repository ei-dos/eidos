import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { centerClearance } from "../src/moonphase/center-clearance.js";
import { animalAnchorPoints } from "../src/moonphase/animal-anchor-geometry.js";
import { cameraVector } from "../src/moonphase/guide-geometry.js";
test("all animal decorative points are unit vectors inside measured caps, with no evidence IDs",()=>{
 const {axis_centers,rows}=JSON.parse(readFileSync(new URL("../../src/eidos/moonphase/geometry-approved.json",import.meta.url),"utf8"));
 const clearance=centerClearance(axis_centers,rows);
 const samples=[{x:42,y:32,light:.62},{x:43,y:32,light:.4},{x:81,y:32,light:.22},{x:0,y:0,light:.22}];
 for(const axis of axis_centers){
  const radius=clearance[axis.axis_id].angularRadius;
  const points=animalAnchorPoints(axis.coordinates,radius,samples);
  assert.equal(points.length,2);
  const direction=cameraVector(axis.coordinates),length=Math.hypot(...direction);
  for(const p of points){
   assert.ok(Math.abs(Math.hypot(...p.camera)-1)<1e-9);
   const dot=p.camera.reduce((sum,v,i)=>sum+v*direction[i]/length,0);
   assert.ok(dot>=Math.cos(radius*.8)-1e-9);
   assert.equal(p.slotId,undefined);assert.equal(p.evidenceId,undefined);
  }
 }
});
