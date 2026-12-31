import test from "node:test";
import assert from "node:assert/strict";
import {animalLightIntensity,animalAxisMuted,mutedAnimalIntensity} from "../src/moonphase/animal-color.js";
test("private yellow light uses sqrt coverage with a faint floor and fixed maximum",()=>{
 assert.equal(animalLightIntensity(0),.04);
 assert.ok(Math.abs(animalLightIntensity(.16)-.424)<1e-9);
 assert.ok(animalLightIntensity(.5)>animalLightIntensity(.16));
 assert.equal(animalLightIntensity(1),1);
 assert.equal(animalLightIntensity(2),1);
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
