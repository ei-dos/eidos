import test from "node:test";
import assert from "node:assert/strict";
import {representativeContexts} from "../src/moonphase/representative-contexts.js";
test("representative contexts use observed positive current meanings, highest raw cell brightness first, one meaning by default",()=>{
 const labels={interest_topics:["자연 탐색","기술 탐색","예술 탐색","무관찰"]};
 const mk=(i,n,b)=>({slot_id:"pdm:v0.7-m4/interest_topics/r01/m00"+i,observation_count:n,display_brightness:b});
 assert.deepEqual(representativeContexts([mk(1,1,99),mk(2,3,68),mk(3,3,82),mk(4,0,99)],labels),["자연 탐색"]);
 assert.deepEqual(representativeContexts([mk(1,1,0),mk(2,0,99)],labels),[]);
 assert.deepEqual(representativeContexts([{...mk(1,1,80),brightness:.801},{...mk(2,9,80),brightness:.809}],labels),["기술 탐색"]);
});

import { conciseObservationDetail } from "../src/moonphase/representative-contexts.js";
test("explicit observation shows authorized claims, never counters or more than three distinct claims", () => {
  assert.deepEqual(conciseObservationDetail({status:"fallback",summary:"counter",claims:[{text:"Observed meaning: 탐색"},{text:"Observed meaning: 탐색"},{text:"Observed meaning: 관찰"},{text:"Observed meaning: 관심"},{text:"Observed meaning: 추론"}]}), ["‘탐색’에 가까운 표현이 관찰되었습니다.","‘관찰’에 가까운 표현이 관찰되었습니다.","‘관심’에 가까운 표현이 관찰되었습니다."]);
  assert.deepEqual(conciseObservationDetail({status:"generated",summary:"counter",claims:[{text:"실제 관찰입니다."}]}), ["실제 관찰입니다."]);
  assert.deepEqual(conciseObservationDetail({status:"insufficient_evidence",summary:"counter",claims:[]}), []);
});
