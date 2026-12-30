import test from "node:test";
import assert from "node:assert/strict";
import {axisMotionPlan} from "../src/moonphase/axis-motion.js";
test("fixed wheel viewport shifts surviving content and carries exiting and incoming items",()=>{
 const old=new Map([["a",{x:0,y:0}],["b",{x:0,y:48}],["c",{x:0,y:96}]]);
 const next=new Map([["b",{x:0,y:0}],["c",{x:0,y:48}],["d",{x:0,y:96}]]);
 const vertical=axisMotionPlan(old,next);
 assert.deepEqual(vertical.shift,{x:0,y:48});
 assert.deepEqual(vertical.entering,["d"]);assert.deepEqual(vertical.exiting,[["a",{x:0,y:0}]]);
 const horizontal=axisMotionPlan(new Map([["b",{x:84,y:0}]]),new Map([["b",{x:0,y:0}]]));
 assert.deepEqual(horizontal.shift,{x:84,y:0});
 assert.equal(axisMotionPlan(old,old).shift,null);
});
