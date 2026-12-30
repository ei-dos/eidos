import test from "node:test";
import assert from "node:assert/strict";
import {cityLightBrightness} from "../src/moonphase/urban-brightness.js";
test("approved urban affine curve is equivalent across one million input pairs",()=>{
 for(let B=0;B<=100;B++)for(let i=0;i<=10000;i++){
  const d=i/10000,t=Math.max(0,Math.min(1,(d-.04)/.30)),s=t*t*(3-2*t);
  const old=B===0?0:Math.max(1,Math.min(100,Math.round(B*(.55+.45*s)+(100-B)*.60*s)));
  assert.equal(cityLightBrightness(B,d),old);
 }
});
test("zero stays off and positive values are monotonic in density",()=>{
 for(let B=0;B<=100;B++){
  let old=0;
  for(let i=0;i<=100;i++){
   const v=cityLightBrightness(B,i/100);
   assert.ok(v>=old&&v<=100);old=v;
  }
 }
});
