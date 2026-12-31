import test from "node:test";
import assert from "node:assert/strict";
import {constellationLightIntensity,constellationAxisMuted,mutedConstellationIntensity} from "../src/moonphase/constellation-light.js";
test("private yellow light uses sqrt coverage with a faint floor and fixed maximum",()=>{
 assert.equal(constellationLightIntensity(0),.28);
 assert.ok(Math.abs(constellationLightIntensity(.16)-.568)<1e-9);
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

test("muted reference stars remain visible with zero observational coverage",()=>{
 assert.equal(mutedConstellationIntensity(0),.06);
 assert.ok(Math.abs(mutedConstellationIntensity(.16)-.076)<1e-10);
 assert.ok(Math.abs(mutedConstellationIntensity(1)-.10)<1e-10);
});
