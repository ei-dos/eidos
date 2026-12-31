import test from "node:test";
import assert from "node:assert/strict";
import {recordViewState} from "../src/components/record-view-state.js";
const identity={kind:"pilot"};
test("an unavailable snapshot or failed read never becomes a new record prompt",()=>{
 assert.equal(recordViewState({identity,phase:"ready",loadingSnapshot:true}),"loading");
 assert.equal(recordViewState({identity,phase:"ready",loadingSnapshot:true,slow:true}),"slow");
 assert.equal(recordViewState({identity,phase:"ready",snapshotError:true}),"error");
 assert.equal(recordViewState({identity,phase:"error"}),"error");
 assert.equal(recordViewState({identity,phase:"ready"}),"error");
 assert.equal(recordViewState({identity,phase:"empty"}),"empty");
 assert.equal(recordViewState({identity,phase:"ready",currentSnapshot:{status:"empty"}}),null);
 assert.equal(recordViewState({identity:null,phase:"empty"}),null);
});
