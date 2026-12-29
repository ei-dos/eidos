import test from "node:test";
import assert from "node:assert/strict";
import {axisLitRatios,animalLightIntensity,moonHaloCoverage,moonHaloIntensity,animalAxisMuted,mutedAnimalIntensity} from "../src/moonphase/animal-color.js";
test("ratio counts unique positive displayed cells over the complete axis, independent of visual toggle",()=>{
 const slot=i=>"pdm:v0.7-m4/interest_topics/r"+String(Math.floor(i/100)+1).padStart(2,"0")+"/m"+String(i%100+1).padStart(3,"0");
 const markers=Array.from({length:900},(_,i)=>({slotId:slot(i),brightness:i<180?72:i===180?0:null,emphasized:false}));
 assert.equal(axisLitRatios([...markers,markers[0]]).interest_topics,.2);
});
test("private yellow light uses sqrt coverage with a faint floor and fixed maximum",()=>{
 assert.equal(animalLightIntensity(0),.04);
 assert.ok(Math.abs(animalLightIntensity(.16)-.424)<1e-9);
 assert.ok(animalLightIntensity(.5)>animalLightIntensity(.16));
 assert.equal(animalLightIntensity(1),1);
 assert.equal(animalLightIntensity(2),1);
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

test("private off axes use uniform non-emissive state and full Moonphase restores all",()=>{
 assert.equal(animalAxisMuted([],"interest_topics"),true);
 assert.equal(animalAxisMuted(["interest_topics"],"core_values"),true);
 assert.equal(animalAxisMuted(["interest_topics"],"interest_topics"),false);
 assert.equal(animalAxisMuted(null,"core_values"),false);
});

test("muted animal white intensity is capped at 30 percent of inactive-cell opacity with sqrt coverage",()=>{
 assert.equal(mutedAnimalIntensity(0),0);
 assert.ok(Math.abs(mutedAnimalIntensity(.16)-.57*.3*.4)<1e-10);
 assert.equal(mutedAnimalIntensity(1),.57*.3);
 assert.equal(mutedAnimalIntensity(1,1),.57);
 assert.ok(Math.abs(mutedAnimalIntensity(.16,1)-.57*.4)<1e-10);
});
