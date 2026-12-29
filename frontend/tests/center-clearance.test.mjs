import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {centerClearance} from "../src/moonphase/center-clearance.js";
test("all 12 artwork masks fit inside the current public axis gaps",()=>{
 const catalog=JSON.parse(readFileSync(new URL("../../src/eidos/moonphase/geometry-approved.json",import.meta.url),"utf8"));
 const values=centerClearance(catalog.axis_centers,catalog.rows);
 assert.equal(Object.keys(values).length,12);
 for(const {angularRadius,artworkPercent} of Object.values(values)){
  assert(angularRadius>7*Math.PI/180&&angularRadius<7.02*Math.PI/180);
  assert(artworkPercent>8.3&&artworkPercent<8.5);
  assert(artworkPercent<100*2*(120/280)*Math.sin(angularRadius));
 }
});
