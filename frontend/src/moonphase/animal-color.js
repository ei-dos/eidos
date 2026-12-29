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
// Same yellow hue for every private animal; a faint unlit floor, then sqrt coverage.
export function animalLightIntensity(ratio){
 const value=Math.max(0,Math.min(1,Number.isFinite(ratio)?ratio:0));
 return .04+.96*Math.sqrt(value);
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

// Null denotes the full Moonphase; an empty selection mutes all axes.
export function animalAxisMuted(activeAxes,id){return Array.isArray(activeAxes)&&!activeAxes.includes(id);}

// Muted shapes are a subtle white trace: 30% of inactive-cell opacity at full coverage.
export function mutedAnimalIntensity(ratio,cap=.30){return .57*cap*Math.sqrt(Math.max(0,Math.min(1,Number.isFinite(ratio)?ratio:0)));}
