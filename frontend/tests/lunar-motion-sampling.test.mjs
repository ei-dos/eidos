import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {createGalleryFrameClock} from "../src/moonphase/gallery-orbit.js";

test("rotation follows elapsed time at 60/120Hz and never jumps after suspension",()=>{
 for(const hz of [60,120,30]){
  const clock=createGalleryFrameClock();let total=0,frames=0;
  for(let i=0;i<=hz;i++){const delta=clock.sample(i*1000/hz);if(delta!==null){total+=delta;frames++;}}
  assert.ok(Math.abs(total-1000)<1e-6);assert.equal(frames,Math.min(60,hz));
  clock.reset();assert.equal(clock.sample(10000),null);assert.equal(clock.sample(10017),17);assert.equal(clock.sample(12000),100);
 }
});
const smooth=(a,b,x)=>{const t=Math.max(0,Math.min(1,(x-a)/(b-a)));return t*t*(3-2*t)};
const radial=(x,y,d)=>1-smooth(.48,1,2*Math.hypot(x,y)/d);
const energy=(phase,d,filtered,phaseY=phase)=>{let total=0;for(let y=-5;y<=5;y++)for(let x=-5;x<=5;x++){
 if(filtered){for(const dx of [-.25,.25])for(const dy of [-.25,.25])total+=radial(x-phase+dx,y-phaseY+dy,d)/4;}
 else total+=radial(x-phase,y-phaseY,d);
 }return total;};
test("pixel integration reduces luminosity modulation without adding or removing light energy",()=>{
 for(const d of [1,1.5,2,2.5,3]){
 const a=Array.from({length:100},(_,i)=>energy(i/100,d,false));const b=Array.from({length:100},(_,i)=>energy(i/100,d,true));
 const range=v=>Math.max(...v)-Math.min(...v);assert.ok(range(b)<range(a),`diameter ${d}`);
 let unfiltered=0,filtered=0;
 for(let i=0;i<20;i++)for(let j=0;j<20;j++){unfiltered+=energy(i/20,d,false,j/20);filtered+=energy(i/20,d,true,j/20);}
 assert.ok(Math.abs(unfiltered-filtered)/unfiltered<.001,`mean light energy at diameter ${d}`);
 }
 const source=readFileSync(new URL("../src/moonphase/expression-quad-renderer.js",import.meta.url),"utf8");assert.match(source,/coverage=1.0-smoothstep\(\.48,1.0,r\)/);assert.match(source,/u_diameter\+1.0/);
});
