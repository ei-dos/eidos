import assert from "node:assert/strict";
import test from "node:test";
import { allAxisIds, adjacentAxis, axisWindow, pairedAxisWindow, toggleAllAxes, revealExploredAxis, axisIdForSlot, isSlotOnAxis, updateKnownSlotCoordinates } from "../src/moonphase/view.js";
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
  assert.equal(known.size,2);assert.deepEqual(known.get(approved),[0,0,1]);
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

test("whole moon selection and cyclic movement do not modify data",()=>{
 const axes=allAxisIds();assert.deepEqual(toggleAllAxes(axes),[]);assert.deepEqual(toggleAllAxes([]),axes);assert.equal(adjacentAxis(axes,axes.at(-1),1),axes[0]);assert.equal(adjacentAxis(axes,axes[0],-1),axes.at(-1));assert.equal(adjacentAxis([],null,1),null);
});

test("concealed moon reveals exactly the explored axis; full moon remains fully lit", () => {
  const full = allAxisIds();
  const off = toggleAllAxes(full);
  const first = revealExploredAxis(off, "preferences");
  assert.deepEqual(first, ["preferences"]);
  const second = revealExploredAxis(first, "goals_aspirations");
  assert.deepEqual(second, ["goals_aspirations"]);
  assert.equal(revealExploredAxis(full, "preferences"), full);
  assert.equal(revealExploredAxis(second, "invalid"), second);
  assert.deepEqual(toggleAllAxes(second), full);

});

test("six-axis cyclic window keeps selected anchor across wrap and narrow layout", () => {
 const ids=allAxisIds();
 assert.deepEqual(axisWindow(ids,ids[0],1),[ids[11],ids[0],ids[1],ids[2],ids[3],ids[4]]);
 assert.deepEqual(axisWindow(ids,ids[11],2),[ids[9],ids[10],ids[11],ids[0],ids[1],ids[2]]);
 for(const id of ids) {
  const window=axisWindow(ids,id,1);
  assert.equal(window.length,6);
  assert.equal(window[1],id);
  assert.equal(new Set(window).size,6);
 }
 assert.deepEqual(axisWindow([],null),[]);
});

test("compact paired window preserves odd/even rows across all twelve, stepping vertically first",()=>{
 const ids=allAxisIds();
 assert.deepEqual(pairedAxisWindow(ids,ids[0]),[ids[10],ids[11],ids[0],ids[1],ids[2],ids[3]]);
 assert.deepEqual(pairedAxisWindow(ids,ids[0]),pairedAxisWindow(ids,ids[1]));
 for(let i=0;i<ids.length;i++){
  const visible=pairedAxisWindow(ids,ids[i]);
  assert.equal(visible.length,6);assert.equal(new Set(visible).size,6);
  assert.equal(visible[2+i%2],ids[i]);
  visible.forEach((id,k)=>assert.equal(ids.indexOf(id)%2,k%2));
  assert.equal(adjacentAxis(ids,ids[i],1),ids[(i+1)%ids.length]);
 }
 assert.deepEqual(pairedAxisWindow([],null),[]);
 assert.deepEqual(pairedAxisWindow(["a","b","c"],"c"),["a","b","c",null]);
});
