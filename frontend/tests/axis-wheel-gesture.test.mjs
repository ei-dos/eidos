import test from "node:test";
import assert from "node:assert/strict";
import { createAxisWheelGesture, AXIS_WHEEL_IDLE_MS } from "../src/moonphase/axis-wheel-gesture.js";
test("a single trackpad flick and its long momentum never advance twice",()=>{
 const step=createAxisWheelGesture();
 const events=[30,64,120,104,82,56,43,22,11,8,4,2];
 assert.deepEqual(events.map((delta,i)=>step(delta,i*45)).filter(Boolean),[1]);
});
test("a new gesture after quiet advances exactly one more animal",()=>{
 const step=createAxisWheelGesture();
 assert.equal(step(120,0),1);
 assert.equal(step(85,150),0);
 assert.equal(step(120,150+AXIS_WHEEL_IDLE_MS),1);
 assert.equal(step(120,150+AXIS_WHEEL_IDLE_MS+10),0);
});
test("small incidental motion and reversal before threshold do not advance",()=>{
 const step=createAxisWheelGesture();
 assert.deepEqual([20,20,20,-20,-25,-20].map((delta,i)=>step(delta,i*18)),[0,0,0,0,0,0]);
 assert.equal(step(-100,120),-1);
 assert.equal(step(120,150),0);
});
