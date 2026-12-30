import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {buildGalleryOrbit,sharedGalleryOrbit,createGalleryOrbitStepper,createGalleryFocus,setGalleryOrbitPhase,getGalleryOrbitPhase} from "../src/moonphase/gallery-orbit.js";
import {axisRotation,quatMultiply,projectAxis,publicSpinAxis,getGalleryRotation} from "../src/moonphase/guide-geometry.js";
const centers=JSON.parse(readFileSync(new URL("../../src/eidos/moonphase/geometry-approved.json",import.meta.url))).axis_centers;
const orbit=buildGalleryOrbit(centers),tau=2*Math.PI;
const distance=(a,b)=>2*Math.acos(Math.min(1,Math.abs(a.reduce((s,x,i)=>s+x*b[i],0))));
test("fixed spin starts with fox and gives all twelve their front meridian",()=>{
 assert.equal(orbit.ids[0],"inquiry_depth");assert.equal(new Set(orbit.ids).size,12);
 for(const id of orbit.ids){
  const q=orbit.rotationAt(orbit.phaseFor(id)),axis=centers.find(c=>c.axis_id===id);
  assert.ok(projectAxis(q,axis.coordinates).depth>=.4-1e-8);
  assert.equal(orbit.frontAt(q),axis.axis_id);
 }
 const actual=[];
 for(let i=0;i<=7200;i++){const id=orbit.frontAt(orbit.rotationAt(i*tau/7200));if(actual.at(-1)!==id)actual.push(id);}
 assert.deepEqual(actual,[...orbit.ids,orbit.ids[0]]);
 assert.deepEqual(buildGalleryOrbit([...centers].reverse()).ids,orbit.ids);
});
test("rotation never changes direction or speed, even at the seam",()=>{
 const step=tau/7200;
 assert.ok(distance(orbit.rotationAt(0),orbit.rotationAt(tau))<1e-6);
 for(let i=0;i<7200;i++){
  const a=orbit.rotationAt(i*step),b=orbit.rotationAt((i+1)*step);
  assert.ok(distance(quatMultiply(axisRotation(publicSpinAxis,step),a),b)<1e-6);
  assert.ok(Math.abs(distance(a,b)-step)<1e-7);
 }
});
test("refresh and interrupted focus resume directly along the same fixed axis",()=>{
 const shared=sharedGalleryOrbit(centers),step=createGalleryOrbitStepper();
 const initial=setGalleryOrbitPhase(0);
 assert.equal(shared.frontAt(initial),"inquiry_depth");
 assert.ok(distance(quatMultiply(axisRotation(publicSpinAxis,tau*33/60000),initial),step(33))<1e-6);
 const focus=createGalleryFocus(shared,shared.ids[5]);
 const partial=focus(.45);
 assert.ok(distance(shared.rotationAt(getGalleryOrbitPhase()),partial)<1e-6);
 assert.ok(distance(getGalleryRotation(),partial)<1e-6);
 assert.ok(distance(quatMultiply(axisRotation(publicSpinAxis,tau*33/60000),partial),createGalleryOrbitStepper()(33))<1e-6);
});
