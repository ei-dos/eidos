import test from "node:test";
import assert from "node:assert/strict";
import {constellationLightIntensity,constellationAxisMuted,mutedConstellationIntensity} from "../src/moonphase/constellation-light.js";
test("private yellow light uses sqrt coverage with a faint floor and fixed maximum",()=>{
 assert.equal(constellationLightIntensity(0),.04);
 assert.ok(Math.abs(constellationLightIntensity(.16)-.424)<1e-9);
 assert.ok(constellationLightIntensity(.5)>constellationLightIntensity(.16));
 assert.equal(constellationLightIntensity(1),1);
 assert.equal(constellationLightIntensity(2),1);
});
test("private off axes use uniform non-emissive state and full Moonphase restores all",()=>{
 assert.equal(constellationAxisMuted([],"interest_topics"),true);
 assert.equal(constellationAxisMuted(["interest_topics"],"core_values"),true);
 assert.equal(constellationAxisMuted(["interest_topics"],"interest_topics"),false);
 assert.equal(constellationAxisMuted(null,"core_values"),false);
});

test("muted constellation white intensity is capped at 30 percent of inactive-cell opacity with sqrt coverage",()=>{
 assert.equal(mutedConstellationIntensity(0),0);
 assert.ok(Math.abs(mutedConstellationIntensity(.16)-.57*.3*.4)<1e-10);
 assert.equal(mutedConstellationIntensity(1),.57*.3);
 assert.equal(mutedConstellationIntensity(1,1),.57);
 assert.ok(Math.abs(mutedConstellationIntensity(.16,1)-.57*.4)<1e-10);
});
