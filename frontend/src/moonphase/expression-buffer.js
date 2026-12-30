import {urbanDisplayBrightness,URBAN_BRIGHTNESS_PROFILE} from "./urban-brightness.js";
import {fibonacciSphere,CELL_COUNT} from "./expression-sphere.js";
import approvedGeometry from "../../../src/eidos/moonphase/geometry-approved.json" with {type:"json"};
const axisIds=approvedGeometry.axis_centers.map(a=>a.axis_id);
export function createExpressionBuffer(mapping){
 if(!(mapping instanceof ArrayBuffer)||mapping.byteLength!==CELL_COUNT*3)throw new Error("invalid expression layout");
 const positions=fibonacciSphere();const sqrt2=Math.SQRT2,sqrt6=Math.sqrt(6),sqrt3=Math.sqrt(3);
 for(let i=0;i<positions.length;i+=3){const x=positions[i],y=positions[i+1],z=positions[i+2];positions[i]=(x-y)/sqrt2;positions[i+1]=(x+y-2*z)/sqrt6;positions[i+2]=(x+y+z)/sqrt3}
 return {positions,meaning:new Uint16Array(mapping,0,CELL_COUNT),rank:new Uint8Array(mapping,CELL_COUNT*2,CELL_COUNT),active:new Uint8Array(CELL_COUNT*2),positionCount:CELL_COUNT,layoutVersion:"expression-layout:v0.9:urban-v4"};
}
export function updateExpressionBuffer(state,values,selectedAxes=null,displayProfile=null){
 if(values.length!==10800||values.some(v=>!Array.isArray(v)||v.length!==2||v.some(n=>!Number.isInteger(n)||n<0||n>100)))throw new Error("invalid expression intensity");
 const override=displayProfile===URBAN_BRIGHTNESS_PROFILE?urbanDisplayBrightness(state,values):null;
 let activeCount=0,visibleCount=0,enabledCount=0,minBrightness=100,maxBrightness=0;
 for(let i=0;i<CELL_COUNT;i++){
   const m=state.meaning[i],v=values[m],active=state.rank[i]<v[0],enabled=active&&(!selectedAxes||selectedAxes.includes(axisIds[Math.floor(m/900)]));
   state.active[i*2]=enabled?(override?override[i]:v[1]):0;state.active[i*2+1]=enabled?1:0;
   if(active)activeCount++;if(active&&v[1]>0)visibleCount++;if(enabled&&v[1]>0){enabledCount++;minBrightness=Math.min(minBrightness,state.active[i*2]);maxBrightness=Math.max(maxBrightness,state.active[i*2]);}
 }
 return {activeCount,visibleCount,enabledCount,displayProfile:override?URBAN_BRIGHTNESS_PROFILE:"similarity",minBrightness:enabledCount?minBrightness:0,maxBrightness,dirtyRanges:[{offset:0,length:state.active.length}]};
}
export function expressionSummary(values,selectedAxes=null){
 const counts=Object.fromEntries(axisIds.map(id=>[id,0]));let lit=0,enabled=0;
 for(let m=0;m<values.length;m++){const [count,b]=values[m],axis=axisIds[Math.floor(m/900)];if(b<=0)continue;counts[axis]+=count;lit+=count;if(!selectedAxes||selectedAxes.includes(axis))enabled+=count;}
 return {counts,lit,enabled,positionCount:CELL_COUNT,halo:Math.sqrt(enabled/CELL_COUNT),ratios:Object.fromEntries(axisIds.map(id=>[id,counts[id]/90000]))};
}
