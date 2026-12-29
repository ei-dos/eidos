import assert from "node:assert/strict";
import test from "node:test";
import { emptySlotPath, allAxisIds, toggleAxisSelection, toggleAllAxes, axisIdForSlot, isSlotOnAxis, buildMoonphaseMarkers, updateKnownSlotCoordinates } from "../src/moonphase/view.js";
import { readApiJson, readEvidenceJson, scopeParams } from "../src/api/client.js";

test("approved and predecessor slot IDs use the same axis selection", () => {
  const approved = "pdm:v0.7-m4/preferences/r01/m001";
  const legacy = "pdm:slot:fixture:preferences:music";
  const other = "pdm:v0.7-m4/goals_aspirations/r01/m001";
  assert.equal(axisIdForSlot(approved), "preferences");
  assert.equal(axisIdForSlot(legacy), "preferences");
  assert.equal(axisIdForSlot("pdm:v0.7-m4/unknown/r01/m001"), null);
  assert.equal(isSlotOnAxis(other, "preferences"), false);
  const known = new Map();
  const cells = [{slot_id: approved, coordinates: [0, 0, 1], brightness: 0.5, display_brightness: 50},
    {slot_id: other, coordinates: [1, 0, 0], brightness: 0.2, display_brightness: 20}];
  const version = updateKnownSlotCoordinates(known, null, {geometry_version:"v1",cell_states:cells});
  const selected = buildMoonphaseMarkers(known, cells, "preferences");
  assert.equal(selected.markers.length, 2);
  const selectedMarker = selected.markers.find(marker => marker.slotId === approved);
  const otherMarker = selected.markers.find(marker => marker.slotId === other);
  assert.equal(selectedMarker.label, "Preferences cell");
  assert.equal(selectedMarker.emphasized, true);
  const overviewMarker = buildMoonphaseMarkers(known, cells, null).markers.find(marker => marker.slotId === approved);
  assert.deepEqual([selectedMarker.cx, selectedMarker.cy], [overviewMarker.cx, overviewMarker.cy]);
  assert.equal(selectedMarker.brightness, 50);
  assert.equal(selectedMarker.radius, 2.5);
  assert.equal(otherMarker.emphasized, false);
  assert.ok(otherMarker.opacity < selectedMarker.opacity);
  updateKnownSlotCoordinates(known, version, {geometry_version:"v2",cell_states:[]});
  assert.equal(known.size, 0);
});

test("shared API decoder preserves HTTP status and bounded selection params", async () => {
  const denied = {ok:false,status:403,json:()=>{throw new Error("must not decode denied body");}};
  await assert.rejects(readEvidenceJson(denied), err => err.status === 403 && /no longer available/.test(err.message));
  await assert.rejects(readApiJson(denied,"projection"), err => err.status === 403 && err.message === "projection");
  assert.deepEqual(await readApiJson({ok:true,json:async()=>({ok:true})},"projection"),{ok:true});
  assert.equal(scopeParams({choice:1,selectionGeneration:2,startUtc:"A",endUtc:"B"}).toString(),
    "conversation_choice=1&selection_generation=2&start_utc=A&end_utc=B");
});

test("multiple animals switch visible light only; all-off and all-on are reversible", () => {
  const a="pdm:v0.7-m4/preferences/r01/m001", b="pdm:v0.7-m4/goals_aspirations/r01/m001", c="pdm:v0.7-m4/core_values/r01/m001";
  const known=new Map([[a,[0,0,1]],[b,[1,0,0]],[c,[0,1,0]]]);
  const cells=[{slot_id:a,display_brightness:99},{slot_id:b,display_brightness:50},{slot_id:c,display_brightness:20}];
  let axes=toggleAllAxes(allAxisIds());
  assert.deepEqual(axes,[]);
  assert.ok(buildMoonphaseMarkers(known,cells,axes).markers.every(m=>!m.emphasized && m.opacity===0));
  axes=toggleAxisSelection(toggleAxisSelection(axes,"preferences"),"goals_aspirations");
  const selected=buildMoonphaseMarkers(known,cells,axes).markers;
  assert.deepEqual(selected.map(m=>m.emphasized),[true,true,false]);
  assert.deepEqual(selected.map(m=>m.brightness),[99,50,20]);
  assert.deepEqual(selected.map(m=>m.opacity),[.99,.5,0]);
  assert.deepEqual(toggleAxisSelection(axes,"preferences"),["goals_aspirations"]);
  assert.deepEqual(toggleAllAxes(axes),allAxisIds());
});

test("all-off dots include only actually luminous evidence-backed positions, never blank candidates", () => {
  const a="pdm:v0.7-m4/preferences/r01/m001",b="pdm:v0.7-m4/goals_aspirations/r01/m001",c="pdm:v0.7-m4/core_values/r01/m001";
  const known=new Map([[a,[0,0,1]],[b,[1,0,0]],[c,[0,1,0]]]);
  const markers=buildMoonphaseMarkers(known,[{slot_id:a,display_brightness:50},{slot_id:b,display_brightness:0}],[]).markers;
  assert.equal(markers.length,3);
  const m=markers[0];
  assert.equal(emptySlotPath(markers),`M${(m.cx-.36).toFixed(2)} ${m.cy.toFixed(2)}a.36 .36 0 1 0 .72 0a.36 .36 0 1 0 -.72 0Z`);
  assert.equal(emptySlotPath(markers.slice(1)),"");
  assert.equal(emptySlotPath([]),"");
  assert.ok(markers.every(m=>!m.emphasized && m.opacity===0));
});

test("partial selection keeps only other evidence-backed lights as dormant dots", () => {
  const a="pdm:v0.7-m4/preferences/r01/m001",b="pdm:v0.7-m4/goals_aspirations/r01/m001",c="pdm:v0.7-m4/core_values/r01/m001";
  const known=new Map([[a,[0,0,1]],[b,[1,0,0]],[c,[0,1,0]]]);
  const markers=buildMoonphaseMarkers(known,[{slot_id:a,display_brightness:50},{slot_id:b,display_brightness:40}],["preferences"]).markers;
  assert.equal(emptySlotPath(markers),emptySlotPath([markers[1]]));
  assert.equal(emptySlotPath([markers[0],markers[2]]),"");
});
