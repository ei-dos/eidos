import React from "react";
import {axis_centers} from "../../../src/eidos/moonphase/geometry-approved.json";
import {constellationCap} from "./constellation-geometry.js";
import {MOON_RADIUS_SCALE} from "./projection-style.js";
import {projectAxis} from "./guide-geometry.js";
import {axisName} from "./guide-values.js";

const targets=axis_centers.map(axis=>({
 id:axis.axis_id,coordinates:axis.coordinates,width:100*MOON_RADIUS_SCALE*Math.sin(constellationCap(axis,axis_centers)),
}));
export default function ConstellationTargets({rotation,selected,onSelect,zoom=1}) {
 return targets.map(target=>({...target,...projectAxis(rotation,target.coordinates)})).sort((a,b)=>a.depth-b.depth).map(({id,x,y,depth,width})=>{
  const left=50+(x-50)*zoom,top=50+(y-50)*zoom;
  const reachable=depth>=0&&left>=0&&left<=100&&top>=0&&top<=100;
  return <button key={id} type="button" className="guide-constellation" data-axis-id={id} tabIndex={reachable?0:-1} aria-hidden={!reachable||undefined} aria-pressed={selected===id} aria-label={axisName(id)} title={axisName(id)} style={{left:left+"%",top:top+"%",width:width*zoom+"%",padding:0,zIndex:Math.round((depth+1)*100)+1,visibility:reachable?"visible":"hidden",pointerEvents:reachable?"auto":"none"}} onClick={()=>onSelect(id)}/>;
 });
}
