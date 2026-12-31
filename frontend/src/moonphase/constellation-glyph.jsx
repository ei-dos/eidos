import React from "react";
import {constellations,constellationIds} from "./constellation-model.js";
import {values} from "./guide-values.js";
export const axes=constellationIds.map(id=>[id,values[id].label]);
const xy=([x,y])=>[42+x*32,32-y*29];
export const ConstellationGlyph=React.memo(function ConstellationGlyph({id,selected=false}){
 const shape=constellations[id];if(!shape)return null;
 return <svg className="axis-glyph" viewBox="0 0 84 64" aria-hidden="true" focusable="false">
  {selected&&shape.edges.map(([a,b],i)=>{const [x,y]=xy(shape.stars[a]),[xx,yy]=xy(shape.stars[b]);return <path key={i} d={`M${x},${y}L${xx},${yy}`} fill="none" stroke="currentColor" strokeWidth=".75" opacity=".42"/>;})}
  {shape.stars.map((star,i)=>{const [x,y]=xy(star);return <circle key={i} cx={x} cy={y} r={star[2]===3?3.1:star[2]===2?2.1:1.25} opacity={star[2]===3?1:star[2]===2?.82:.58} fill="currentColor" stroke="currentColor" strokeWidth=".15"/>;})}
 </svg>;
});
