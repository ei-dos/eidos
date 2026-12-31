import {axis_centers} from "../../../src/eidos/moonphase/geometry-approved.json";
import {axes,animalParticleSamples} from "./animal-glyph.jsx";
import {animalAnchorPoints} from "./animal-anchor-geometry.js";
import {axisClearance} from "eidos:guide-cells";
import {animalLightIntensity,animalAxisMuted,mutedAnimalIntensity} from "./animal-color.js";
export function buildAnimalAnchorParticles(selectedAxis=null,highlightOnly=false,ratios=null,activeAxes=null){
 return axes.flatMap(([id,,,shape])=>{
  const center=axis_centers.find(axis=>axis.axis_id===id),clearance=axisClearance[id];
  if(!center||!clearance)return [];
  const particles=animalAnchorPoints(center.coordinates,clearance.angularRadius,animalParticleSamples(id,shape),2);
  const intensity=ratios?animalLightIntensity(ratios[id]??0):null;
  const muted=animalAxisMuted(activeAxes,id);
  return particles.map(p=>({...p,light:muted ? mutedAnimalIntensity(ratios?ratios[id]??0:1) : intensity===null?Math.min(.84,p.light+(selectedAxis===id ? .12 : 0)):p.light*intensity,on:muted?0:1,decor:!muted&&highlightOnly&&selectedAxis!==id?2:1}));
 });
}
