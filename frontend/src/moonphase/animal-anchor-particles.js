import {axis_centers} from "../../../src/eidos/moonphase/geometry-approved.json";
import {axes,animalParticleSamples} from "./animal-glyph.jsx";
import {animalAnchorPoints} from "./animal-anchor-geometry.js";
import {axisClearance} from "eidos:guide-cells";
import {animalLightIntensity} from "./animal-color.js";
export function buildAnimalAnchorParticles(selectedAxis=null,highlightOnly=false,ratios=null){
 return axes.flatMap(([id,,,shape])=>{
  const center=axis_centers.find(axis=>axis.axis_id===id),clearance=axisClearance[id];
  if(!center||!clearance)return [];
  const particles=animalAnchorPoints(center.coordinates,clearance.angularRadius,animalParticleSamples(id,shape),2);
  const intensity=ratios?animalLightIntensity(ratios[id]??0):null;
  return particles.map(p=>({...p,light:intensity===null?Math.min(.84,p.light+(selectedAxis===id ? .12 : 0)):p.light*intensity,decor:highlightOnly&&selectedAxis!==id?2:1}));
 });
}
