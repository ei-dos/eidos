import test from "node:test";
import assert from "node:assert/strict";
import { createAxisWheelGesture, AXIS_WHEEL_STEP_MS } from "../src/moonphase/axis-wheel-gesture.js";
test("small motion and decaying momentum do not advance a second axis",()=>{
 const step=createAxisWheelGesture();
 const events=[30,64,120,104,82,56,43,22,11,8,4,2];
 assert.deepEqual(events.map((delta,i)=>step(delta,i*45)).filter(Boolean),[1]);
});
test("continuous deliberate movement advances one axis per full new travel",()=>{
 const step=createAxisWheelGesture();
 assert.equal(step(220,0),1);
 for(let t=50;t<AXIS_WHEEL_STEP_MS;t+=50)assert.equal(step(120,t),0);
 assert.equal(step(120,400),0);
 assert.equal(step(120,480),1);
 assert.equal(step(1000,500),0);
});
test("a new gesture discards the previous stroke's incomplete movement",()=>{
 const step=createAxisWheelGesture();
 assert.equal(step(100,0),0);
 assert.equal(step(100,200),0);
 assert.equal(step(100,230),1);
 assert.equal(step(200,250),0);
});
test("small motion and reversal before threshold do not advance",()=>{
 const step=createAxisWheelGesture();
 assert.deepEqual([20,20,20,-20,-25,-20].map((delta,i)=>step(delta,i*18)),[0,0,0,0,0,0]);
 assert.equal(step(-120,110),-1);
});
