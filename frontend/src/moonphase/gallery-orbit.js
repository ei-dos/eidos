// One fixed, tilted rotation axis for the public and personal gallery.
// Axis names follow meridian crossings; the moon never turns to chase them.
import {guideInitial,alignAxis,axisRotation,quatMultiply,cameraVector,rotate,publicSpinAxis,setGalleryRotation} from "./guide-geometry.js";

const START="inquiry_depth";
const REVOLUTION_MS=60000;
const TAU=2*Math.PI;
const dot=(a,b)=>a.reduce((sum,v,i)=>sum+v*b[i],0);
const cross=(a,b)=>[a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]];
const wrap=(x)=>(x%TAU+TAU)%TAU;
const signedAngle=x=>wrap(x+Math.PI)-Math.PI;
const unit=v=>{const n=Math.hypot(...v);return v.map(x=>x/n);};
const FRONT=[0,0,1];

// Select a body axis from the approved geometry, maximizing separation of
// meridian crossings while keeping each animal well inside the visible disc.
// The fox stays within 14 degrees of the center. The same axis is used for
// the entire revolution; no per-animal camera corrections are necessary.
function chooseSpin(vectors){
 let best=null;
 for(let j=-12;j<=12;j++){
  const z=j/50,r=Math.sqrt(1-z*z);
  for(let i=0;i<360;i++){
   const theta=i*TAU/360,c=Math.cos(theta),s=Math.sin(theta);
   const axis=[r*c,r*s,z],forward=[-z*c,-z*s,r],right=[s,-c,0];
   const projected=vectors.map(({id,v})=>{
    const x=dot(v,right),depth=dot(v,forward);
    return {id,phase:id===START?0:wrap(-Math.atan2(x,depth)),visibility:Math.hypot(x,depth)};
   }).sort((a,b)=>a.phase-b.phase);
   const visibility=Math.min(...projected.map(p=>p.visibility));
   if(visibility<.4)continue;
   const separation=Math.min(...projected.map((p,k)=>wrap(projected[(k+1)%projected.length].phase-p.phase)));
   const score=visibility*separation;
   if(!best||score>best.score+1e-10)best={axis,forward,projected,score};
  }
 }
 if(!best)throw new Error("No sufficiently visible twelve-axis spin");
 return best;
}

export function buildGalleryOrbit(centers){
 const sorted=[...centers].sort((a,b)=>a.axis_id.localeCompare(b.axis_id));
 const fox=sorted.find(a=>a.axis_id===START);
 if(sorted.length!==12||!fox)throw new Error("Expected twelve approved viewing axes");
 const foxView=alignAxis(guideInitial,fox.coordinates);
 const vectors=sorted.map(a=>({id:a.axis_id,v:rotate(foxView,cameraVector(a.coordinates))}));
 const {axis,forward,projected}=chooseSpin(vectors);
 const tiltCorrection=Math.acos(Math.max(-1,Math.min(1,dot(forward,FRONT))));
 const centered=tiltCorrection<1e-8?[1,0,0,0]:axisRotation(cross(forward,FRONT),tiltCorrection);
 const correctedAxis=rotate(centered,axis);
 const screenTwist=Math.atan2(publicSpinAxis[1],publicSpinAxis[0])-Math.atan2(correctedAxis[1],correctedAxis[0]);
 const initial=quatMultiply(axisRotation(FRONT,screenTwist),quatMultiply(centered,foxView));
 const phaseById=new Map(projected.map(p=>[p.id,p.phase]));
 const rotationAt=angle=>quatMultiply(axisRotation(publicSpinAxis,wrap(angle)),initial);
 const screenRight=unit(cross(publicSpinAxis,FRONT));
 // Compare longitude, not raw depth: even high-latitude animals reach their
 // own front meridian, so all twelve are explored without wobbling the sphere.
 function frontAt(q){
  let best=null,score=-Infinity;
  for(const a of sorted){
   const v=rotate(q,cameraVector(a.coordinates)),x=dot(v,screenRight);
   const longitudeScore=v[2]/Math.hypot(x,v[2]);
   if(longitudeScore>score){score=longitudeScore;best=a.axis_id;}
  }
  return best;
 }
 return Object.freeze({ids:Object.freeze(projected.map(p=>p.id)),rotationAt,frontAt,phaseFor:id=>phaseById.get(id)});
}

let shared=null,phase=0;
export function sharedGalleryOrbit(centers){
 if(!shared){shared=buildGalleryOrbit(centers);setGalleryOrbitPhase(0);}
 return shared;
}
export const getGalleryOrbitPhase=()=>phase;
export function setGalleryOrbitPhase(value){
 phase=wrap(value);
 const q=shared.rotationAt(phase);
 setGalleryRotation(q);
 return q;
}
export function createGalleryOrbitStepper(){
 // No camera rejoin interpolation. Angle and orientation have one owner,
 // including the first frame, interrupted focus and route transitions.
 return delta=>setGalleryOrbitPhase(phase+delta*TAU/REVOLUTION_MS);
}
export function createGalleryFocus(orbit,id){
 const target=orbit.phaseFor(id);
 if(target===undefined)return null;
 const start=phase,delta=signedAngle(target-start);
 return progress=>setGalleryOrbitPhase(start+delta*(1-Math.pow(1-progress,3)));
}

// Render at most 60 Hz using display timestamps, not a coarse 30 Hz threshold.
// A small tolerance accommodates 59.94 Hz and timestamp jitter; elapsed time
// drives rotation, never a fixed angular step. Resume without a catch-up jump.
export function createGalleryFrameClock(){
 const interval=1000/60,tolerance=1;
 let last=null;
 return {reset(){last=null;},sample(now){
  if(last===null){last=now;return null;}
  const elapsed=now-last;
  if(elapsed<interval-tolerance)return null;
  last=now;return Math.min(100,elapsed);
 }};
}
