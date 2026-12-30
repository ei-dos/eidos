import test from "node:test";
import assert from "node:assert/strict";
import {journeySteps} from "../src/moonphase/expression-journey.js";
const ids=Array.from({length:10800},(_,i)=>"meaning-"+i),manifest={version:"urban-v4",meaning_ids:ids};
const a={meaning_id:ids[0],active_count:25,brightness:50,evidence_count:1},b={...a,active_count:58,evidence_count:2};
const start="2026-01-01T00:00:00Z",end="2026-01-16T00:00:00Z";
const snapshot={selection_generation:7,start_utc:start,end_utc:end,expression:{layout_version:manifest.version,current:[b]}};
const response={selection_generation:7,start_utc:start,end_utc:end,expression:{layout_version:manifest.version,frames:[{source_time_utc:"2026-01-04T00:00:00Z",current:[a],final:false},{source_time_utc:null,current:[b],final:true}]}};
test("15-second calendar replay begins unlit, honors event timing and unknown evidence only at final",()=>{
 const steps=journeySteps(response,snapshot,manifest);assert.equal(steps.length,16);
 assert.deepEqual(steps[0][0],[0,0]);assert.deepEqual(steps[2][0],[0,0]);assert.deepEqual(steps[3][0],[25,50]);assert.deepEqual(steps[14][0],[25,50]);assert.deepEqual(steps[15][0],[58,50]);
});
test("reject stale selection, period, layout and mismatched terminal state",()=>{
 assert.equal(journeySteps({...response,selection_generation:6},snapshot,manifest),null);
 assert.equal(journeySteps({...response,end_utc:"2026-01-17T00:00:00Z"},snapshot,manifest),null);
 assert.equal(journeySteps({...response,expression:{...response.expression,layout_version:"old"}},snapshot,manifest),null);
 assert.equal(journeySteps(response,{...snapshot,expression:{layout_version:manifest.version,current:[a]}},manifest),null);
});
