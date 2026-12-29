import test from "node:test";
import assert from "node:assert/strict";
import {axisLitRatios,goldParticleIndices,moonHaloCoverage,moonHaloIntensity} from "../src/moonphase/animal-color.js";
test("ratio counts unique positive displayed cells over the complete axis, independent of visual toggle",()=>{
 const slot=i=>"pdm:v0.7-m4/interest_topics/r"+String(Math.floor(i/100)+1).padStart(2,"0")+"/m"+String(i%100+1).padStart(3,"0");
 const markers=Array.from({length:900},(_,i)=>({slotId:slot(i),brightness:i<180?72:i===180?0:null,emphasized:false}));
 assert.equal(axisLitRatios([...markers,markers[0]]).interest_topics,.2);
});
test("exact gold fraction is deterministic, 0 and 100 percent are all white or gold",()=>{
 for(const ratio of [0,.2,.537,1]){
  const colors=goldParticleIndices(247,ratio);
  assert.equal(colors.filter(Boolean).length,Math.round(247*ratio));
  assert.deepEqual(colors,goldParticleIndices(247,ratio));
 }
});

test("halo is proportional to enabled positive cells over the full catalog, not selected-axis denominator",()=>{
 const markers=[{slotId:"pdm:v0.7-m4/interest_topics/r01/m001",brightness:70,emphasized:true},{slotId:"pdm:v0.7-m4/interest_topics/r01/m002",brightness:null,emphasized:true},{slotId:"pdm:v0.7-m4/core_values/r01/m001",brightness:90,emphasized:false},{slotId:"pdm:v0.7-m4/core_values/r01/m002",brightness:0,emphasized:true}];
 assert.equal(moonHaloCoverage([...markers,markers[0]]),.25);
 assert.equal(moonHaloIntensity([...markers,markers[0]]),.5);
 assert.equal(moonHaloCoverage(markers.map(p=>({...p,emphasized:true}))),.5);
 assert.equal(moonHaloCoverage(markers.map(p=>({...p,emphasized:false}))),0);
 assert.equal(moonHaloCoverage([]),0);
 assert.equal(moonHaloIntensity([]),0);
 assert.equal(moonHaloIntensity(markers.map(p=>({...p,emphasized:true,brightness:99}))),1);
});
