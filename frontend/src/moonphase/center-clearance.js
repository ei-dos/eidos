import {MOON_RADIUS,MOON_REFERENCE_SIZE} from "./projection-style.js";
// Angular radius of the largest empty spherical cap at each approved axis.
// Use 80% radius for artwork, leaving clearance from evidence-bearing slots.
export function centerClearance(centers, rows, margin=0.8){
 const result={};
 for(const axis of centers){
  let closest=-1;
  for(const {coordinates:v} of rows){
   const [x,y,z]=axis.coordinates;
   const dot=(x*v[0]+y*v[1]+z*v[2])/(Math.hypot(x,y,z)*Math.hypot(...v));
   if(dot>closest)closest=dot;
  }
  const angularRadius=Math.acos(Math.max(-1,Math.min(1,closest)));
  result[axis.axis_id]={angularRadius,artworkPercent:100*2*(MOON_RADIUS/MOON_REFERENCE_SIZE)*Math.sin(angularRadius*margin)};
 }
 return result;
}
