// Non-evidence presentation points on the same unit sphere as the stored cells.
import { cameraVector } from "./guide-geometry.js";
const unit=v=>{const m=Math.hypot(...v);return v.map(x=>x/m);};
const cross=([x,y,z],[a,b,c])=>[y*c-z*b,z*a-x*c,x*b-y*a];
export function animalAnchorPoints(coordinates,angularRadius,samples,spacing=8){
 const n=unit(cameraVector(coordinates)),ref=Math.abs(n[1])>.96?[0,0,1]:[0,1,0];
 const u=unit(cross(ref,n)),v=cross(n,u);
 const cap=Math.sin(angularRadius*.8),chosen=[];
 for(const sample of samples){
  const dx=(sample.x-42)/42,dy=(32-sample.y)/42;
  if(dx*dx+dy*dy>1||chosen.some(p=>Math.hypot(p.x-sample.x,p.y-sample.y)<spacing))continue;
  chosen.push(sample);
 }
 return chosen.map(({x,y,light})=>{
  const a=(x-42)/42*cap,b=(32-y)/42*cap,h=Math.sqrt(Math.max(0,1-a*a-b*b));
  return {camera:n.map((t,i)=>t*h+u[i]*a+v[i]*b),light};
 });
}
