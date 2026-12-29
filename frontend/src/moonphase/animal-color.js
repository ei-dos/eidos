import {axisIdForSlot} from "./view.js";
// The complete approved catalog is the denominator; no ranking or model score.
export function axisLitRatios(markers){
 const totals={},lit={},seen=new Set();
 for(const marker of markers){
  const id=axisIdForSlot(marker.slotId);
  if(!id||seen.has(marker.slotId))continue;
  seen.add(marker.slotId);
  totals[id]=(totals[id]||0)+1;
  if(Number.isInteger(marker.brightness)&&marker.brightness>0)lit[id]=(lit[id]||0)+1;
 }
 return Object.fromEntries(Object.entries(totals).map(([id,total])=>[id,(lit[id]||0)/total]));
}
// Deterministic and spatially distributed over the settled sample order.
// Exactly round(N * ratio) decorative particles are gold.
export function goldParticleIndices(count,ratio){
 const gold=Math.round(count*Math.max(0,Math.min(1,Number.isFinite(ratio)?ratio:0)));
 return Array.from({length:count},(_,i)=>Math.floor((i+1)*gold/count)>Math.floor(i*gold/count));
}

// Full moon catalog is the denominator, including cells on toggled-off axes.
export function moonHaloCoverage(markers){
 const seen=new Set();let lit=0;
 for(const marker of markers){
  if(!axisIdForSlot(marker.slotId)||seen.has(marker.slotId))continue;
  seen.add(marker.slotId);
  if(marker.emphasized&&Number.isInteger(marker.brightness)&&marker.brightness>0)lit++;
 }
 return seen.size?lit/seen.size:0;
}

// Perceptual rim light: preserve 0/100%, lift sparse coverage.
export function moonHaloIntensity(markers){return Math.sqrt(moonHaloCoverage(markers));}
