import test from "node:test";
import assert from "node:assert/strict";
import {axisLitRatios,goldParticleIndices} from "../src/moonphase/animal-color.js";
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
