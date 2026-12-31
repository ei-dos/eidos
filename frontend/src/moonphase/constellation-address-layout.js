// Build-time only: snap every decorative star/line grain to an existing
// expression-cell address of the same value axis, without creating evidence.
import {CELL_COUNT,expressionCameraPositions} from "./expression-sphere.js";
import {constellationIds,constellationSamples} from "./constellation-model.js";
import {constellationCap,constellationAnchorPoints} from "./constellation-geometry.js";
const STEP=.025,BINS=81;
const key=(x,y,z,axis)=>(((x*BINS+y)*BINS+z)*12+axis);
const bin=x=>Math.min(BINS-1,Math.max(0,Math.floor((x+1)/STEP)));
export function buildConstellationAddressLayout(centers,manifest,mapping){
 if(manifest.count!==CELL_COUNT||!(mapping instanceof ArrayBuffer)||mapping.byteLength!==CELL_COUNT*3)throw Error("Invalid constellation cell map");
 const meaning=new Uint16Array(mapping,0,CELL_COUNT),positions=expressionCameraPositions(),grid=new Map(),axisById=new Map(manifest.axes.map((a,i)=>[a.axis_id,i]));
 for(let i=0;i<CELL_COUNT;i++){
  const axis=Math.floor(meaning[i]/900),x=positions[3*i],y=positions[3*i+1],z=positions[3*i+2];
  const k=key(bin(x),bin(y),bin(z),axis),data=grid.get(k);if(data)data.push(i);else grid.set(k,[i]);
 }
 const camera=i=>Array.from(positions.subarray(i*3,i*3+3));
 function nearest(target,axis,count,excluded){
  const [x,y,z]=target,bx=bin(x),by=bin(y),bz=bin(z);
  const distance=i=>(positions[i*3]-x)**2+(positions[i*3+1]-y)**2+(positions[i*3+2]-z)**2;
  let candidates=[];
  for(let radius=1;radius<=5;radius++){
   candidates=[];
   const x0=Math.max(0,bx-radius),x1=Math.min(BINS-1,bx+radius),y0=Math.max(0,by-radius),y1=Math.min(BINS-1,by+radius),z0=Math.max(0,bz-radius),z1=Math.min(BINS-1,bz+radius);
   for(let ix=x0;ix<=x1;ix++)for(let iy=y0;iy<=y1;iy++)for(let iz=z0;iz<=z1;iz++)for(const i of grid.get(key(ix,iy,iz,axis))??[])if(!excluded.has(i))candidates.push([distance(i),i]);
   candidates.sort((a,b)=>a[0]-b[0]||a[1]-b[1]);
   const margin=Math.min(x0===0?Infinity:x-(-1+x0*STEP),x1===BINS-1?Infinity:-1+(x1+1)*STEP-x,y0===0?Infinity:y-(-1+y0*STEP),y1===BINS-1?Infinity:-1+(y1+1)*STEP-y,z0===0?Infinity:z-(-1+z0*STEP),z1===BINS-1?Infinity:-1+(z1+1)*STEP-z);
   if(candidates.length>=count&&candidates[count-1][0]<=margin*margin)return candidates.slice(0,count).map(a=>a[1]);
  }
  // Rare cross-axis edges: guarantee the true nearest available cell.
  candidates=[];for(let i=0;i<CELL_COUNT;i++)if(Math.floor(meaning[i]/900)===axis&&!excluded.has(i))candidates.push([distance(i),i]);
  candidates.sort((a,b)=>a[0]-b[0]||a[1]-b[1]);if(candidates.length<count)throw Error("Incomplete stellar addresses");return candidates.slice(0,count).map(a=>a[1]);
 }
 const result={};
 for(const id of constellationIds){
  const axis=centers.find(c=>c.axis_id===id),axisIndex=axisById.get(id),cap=constellationCap(axis,centers),used=new Set(),stars=[],lines=[];
  if(axisIndex===undefined)throw Error("Missing approved value axis");
  const targets=constellationAnchorPoints(axis.coordinates,cap,constellationSamples(id,true));
  for(const p of targets.filter(p=>p.kind==="star")){
   const ids=nearest(p.camera,axisIndex,[1,7,31][p.size-1],used);
   ids.forEach((address,i)=>{used.add(address);stars.push({address,camera:camera(address),light:p.light*(i===0?1:.8),kind:"star"});});
  }
  for(const p of targets.filter(p=>p.kind==="line")){
   const [address]=nearest(p.camera,axisIndex,1,new Set());if(used.has(address))continue;
   used.add(address);lines.push({address,camera:camera(address),light:p.light,kind:"line"});
  }
  result[id]={stars,lines};
 }
 return result;
}
