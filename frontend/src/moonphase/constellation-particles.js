import layouts from "eidos:constellation-layout";
import {constellationIds} from "./constellation-model.js";
import {constellationLightIntensity,constellationAxisMuted,mutedConstellationIntensity} from "./constellation-light.js";
export function buildConstellationParticles(selectedAxis=null,publicGuide=false,ratios=null,activeAxes=null){
 return constellationIds.flatMap(id=>{
  const muted=constellationAxisMuted(activeAxes,id),selected=selectedAxis===id;
  const {stars,lines}=layouts[id],points=selected&&!muted?[...stars,...lines]:stars;
  const intensity=publicGuide?1:constellationLightIntensity(ratios?.[id]??0);
  return points.map(p=>({...p,light:muted?mutedConstellationIntensity(publicGuide?1:ratios?.[id]??0)*p.light:p.light*intensity,on:muted?0:1,decor:muted||!selected?2:1}));
 });
}
