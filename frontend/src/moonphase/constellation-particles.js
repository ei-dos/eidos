import {axis_centers} from "../../../src/eidos/moonphase/geometry-approved.json";
import {constellationIds,constellationSamples} from "./constellation-model.js";
import {constellationCap,constellationAnchorPoints} from "./constellation-geometry.js";
import {constellationLightIntensity,constellationAxisMuted,mutedConstellationIntensity} from "./constellation-light.js";
const centers=new Map(axis_centers.map(axis=>[axis.axis_id,axis]));
const layouts=new Map(constellationIds.map(id=>{const axis=centers.get(id),cap=constellationCap(axis,axis_centers);return [id,[false,true].map(connected=>constellationAnchorPoints(axis.coordinates,cap,constellationSamples(id,connected)))];}));
export function buildConstellationParticles(selectedAxis=null,highlightOnly=false,ratios=null,activeAxes=null){
 return constellationIds.flatMap(id=>{
  const muted=constellationAxisMuted(activeAxes,id),selected=selectedAxis===id;
  const points=layouts.get(id)[selected&&!muted?1:0];
  const intensity=ratios?constellationLightIntensity(ratios[id]??0):1;
  return points.map(p=>({...p,light:muted?mutedConstellationIntensity(ratios?ratios[id]??0:1)*p.light:p.light*intensity,on:muted?0:1,decor:p.white||(!muted&&highlightOnly&&!selected)?2:1}));
 });
}
