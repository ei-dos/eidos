import {axis_centers} from "../../../src/eidos/moonphase/geometry-approved.json";
import {axes,animalParticleSamples} from "./animal-glyph.jsx";
import {animalAnchorPoints} from "./animal-anchor-geometry.js";
import {axisClearance} from "eidos:guide-cells";
export function buildAnimalAnchorParticles(selectedAxis=null,highlightOnly=false){
 return axes.flatMap(([id,,,shape])=>{
  const center=axis_centers.find(axis=>axis.axis_id===id),clearance=axisClearance[id];
  if(!center||!clearance)return [];
  return animalAnchorPoints(center.coordinates,clearance.angularRadius,animalParticleSamples(id,shape),2).map(p=>({...p,light:Math.min(.84,p.light+(selectedAxis===id ? .12 : 0)),decor:highlightOnly&&selectedAxis!==id?2:1}));
 });
}
