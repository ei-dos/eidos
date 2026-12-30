import test from "node:test";
import assert from "node:assert/strict";
import {createGalleryChromeIdle,GALLERY_CHROME_IDLE_MS} from "../src/moonphase/gallery-chrome.js";
test("one idle timer hides both bars, wakes and holds during protected interaction",()=>{
 let timer, blocked=false;const changes=[];
 const c=createGalleryChromeIdle({schedule:(fn,ms)=>{assert.equal(ms,GALLERY_CHROME_IDLE_MS);timer=fn;return 1;},cancel:()=>{timer=null;},held:()=>blocked,setVisible:v=>changes.push(v)});
 c.activity();const first=timer;c.activity();assert.notEqual(timer,first);
 timer();assert.equal(c.visible,false);assert.deepEqual(changes,[false]);
 c.activity();assert.equal(c.visible,true);
 blocked=true;c.sync();assert.equal(timer,null);assert.equal(c.visible,true);
 blocked=false;c.sync();assert.ok(timer);timer();assert.equal(c.visible,false);
 blocked=true;c.sync();assert.equal(c.visible,true);c.dispose();
 assert.deepEqual(changes,[false,true,false,true]);
});
