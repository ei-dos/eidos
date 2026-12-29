import test from "node:test";
import assert from "node:assert/strict";
import {bindWebGLContext} from "../src/moonphase/webgl-context.js";

test("context loss preserves restorability and detaching removes both callbacks",()=>{
 const node=new EventTarget(),events=[];
 const detach=bindWebGLContext(node,()=>events.push("lost"),()=>events.push("restored"));
 const loss=new Event("webglcontextlost",{cancelable:true});
 assert.equal(node.dispatchEvent(loss),false);
 assert.equal(loss.defaultPrevented,true);
 node.dispatchEvent(new Event("webglcontextrestored"));
 assert.deepEqual(events,["lost","restored"]);
 detach();
 node.dispatchEvent(new Event("webglcontextlost",{cancelable:true}));
 node.dispatchEvent(new Event("webglcontextrestored"));
 assert.deepEqual(events,["lost","restored"]);
});
