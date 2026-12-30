// One geometric, closed twelve-axis viewing path, shared by public and
// personal presentation. No rank scores or personal data influence the path.
import {guideInitial,alignAxis,axisRotation,quatMultiply,interpolate,projectAxis,cameraVector,rotate,publicSpinAxis,getGalleryRotation,setGalleryRotation} from "./guide-geometry.js";

const START="inquiry_depth";
const REVOLUTION_MS=60000;
const dot=(a,b)=>a.reduce((sum,v,i)=>sum+v*b[i],0);
const unit=v=>{const n=Math.hypot(...v);return v.map(x=>x/n);};
const cross=(a,b)=>[a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]];
const tangent=(origin,next)=>unit(next.map((v,i)=>v-dot(origin,next)*origin[i]));
const inverse=([w,x,y,z])=>[w,-x,-y,-z];
const near=(a,b)=>dot(a,b)<0?b.map(x=>-x):b;
const qLog=([w,...v])=>{const n=Math.hypot(...v);return n<1e-10?[0,0,0]:v.map(x=>x*Math.atan2(n,w)/n);};
const qExp=v=>{const n=Math.hypot(...v);return n<1e-10?[1,0,0,0]:[Math.cos(n),...v.map(x=>x*Math.sin(n)/n)];};
const wrap=(x,n)=>((x%n)+n)%n;

export function frontAxisAt(rotation,centers){
 let front=null,depth=-Infinity;
 for(const axis of centers){const z=projectAxis(rotation,axis.coordinates).depth;if(z>depth){front=axis.axis_id;depth=z;}}
 return front;
}

// Neighbor edges are derived from the approved axis centers. A Hamiltonian
// cycle minimizes heading changes; the existing tilted spin determines the
// initial direction among equally smooth candidates.
export function buildGalleryOrbit(centers,startId=START){
 const sorted=[...centers].sort((a,b)=>a.axis_id.localeCompare(b.axis_id));
 const vectors=sorted.map(a=>unit(cameraVector(a.coordinates)));
 const n=sorted.length,start=sorted.findIndex(a=>a.axis_id===startId);
 if(n!==12||start<0)throw new Error("Expected twelve approved viewing axes");
 const neighbor=vectors.map((v,i)=>{
  const ds=vectors.map((w,j)=>j===i?-Infinity:dot(v,w)),max=Math.max(...ds);
  return ds.flatMap((d,j)=>Math.abs(d-max)<1e-8?[j]:[]);
 });
 const initial=alignAxis(guideInitial,sorted[start].coordinates);
 const spinPreference=unit(cross(rotate(inverse(initial),publicSpinAxis).map(v=>-v),vectors[start]));
 const turn=(a,b,c)=>1+dot(tangent(vectors[b],vectors[a]),tangent(vectors[b],vectors[c]));
 let best=null,score=Infinity;
 function walk(path,used,cost){
  const last=path.at(-1);
  if(cost>score+1e-10)return;
  if(path.length===n){
   if(!neighbor[last].includes(start))return;
   const total=cost+turn(path[n-2],last,start)+turn(last,start,path[1]);
   // Small preference only breaks ties, not the smoothness optimum.
   const tie=total-.0001*dot(tangent(vectors[start],vectors[path[1]]),spinPreference);
   if(tie<score-1e-10){score=tie;best=[...path];}
   return;
  }
  for(const next of neighbor[last])if(!used.has(next)){
   used.add(next);path.push(next);
   walk(path,used,cost+(path.length>2?turn(path.at(-3),last,next):0));
   path.pop();used.delete(next);
  }
 }
 walk([start],new Set([start]),0);
 if(!best)throw new Error("Approved axes have no closed neighbor cycle");
 const ordered=best.map(i=>sorted[i]);
 // Parallel-transport each orientation along the path. Distribute the closed
 // loop's screen-normal twist across the entire cycle, avoiding a seam.
 const keys=[initial];
 for(let i=1;i<=n;i++)keys.push(near(keys[i-1],alignAxis(keys[i-1],ordered[i%n].coordinates)));
 const closure=quatMultiply(initial,inverse(keys[n]));
 const signedTwist=wrap(2*Math.atan2(closure[3],closure[0])+Math.PI,2*Math.PI)-Math.PI;
 const rotations=keys.slice(0,n).map((q,i)=>quatMultiply(axisRotation([0,0,1],signedTwist*i/n),q));
 // Spherical cubic interpolation keeps angular direction continuous across
 // keyframes and crosses the exact front of every animal, without stopping.
 const controls=rotations.map((q,i)=>{
  const prev=qLog(quatMultiply(inverse(q),near(q,rotations[(i+n-1)%n])));
  const next=qLog(quatMultiply(inverse(q),near(q,rotations[(i+1)%n])));
  return quatMultiply(q,qExp(prev.map((x,j)=>-(x+next[j])/4)));
 });
 function rotationAt(phase){
  const p=wrap(phase,n),i=Math.floor(p),j=(i+1)%n,t=p-i;
  return interpolate(interpolate(rotations[i],rotations[j],t),
                     interpolate(controls[i],controls[j],t),2*t*(1-t));
 }
 return Object.freeze({ids:Object.freeze(ordered.map(a=>a.axis_id)),rotationAt,frontAt:q=>frontAxisAt(q,ordered)});
}

let shared=null,phase=0;
export function sharedGalleryOrbit(centers){
 if(!shared){shared=buildGalleryOrbit(centers);phase=0;setGalleryRotation(shared.rotationAt(0));}
 return shared;
}
export const getGalleryOrbitPhase=()=>phase;
export function setGalleryOrbitPhase(value){phase=wrap(value,shared.ids.length);}
export function createGalleryOrbitStepper(orbit,current=getGalleryRotation()){
 const initial=current,canonical=orbit.rotationAt(phase);
 // If an interrupted manual focus left an off-path orientation, join the
 // moving orbit gently instead of resetting the camera on route change.
 let remaining=Math.abs(dot(initial,canonical))>.999999?0:650;
 return (delta)=>{
  setGalleryOrbitPhase(phase+delta*orbit.ids.length/REVOLUTION_MS);
  const target=orbit.rotationAt(phase);
  if(remaining>0){remaining=Math.max(0,remaining-delta);const t=1-remaining/650;return interpolate(initial,target,t*t*(3-2*t));}
  return target;
 };
}
