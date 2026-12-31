// Place each original asterism in the nearest-center spherical cap. All twelve
// caps extend across the globe while fixed analysis cell addresses stay intact.
import {cameraVector} from "./guide-geometry.js";
const unit=v=>{const m=Math.hypot(...v);return v.map(x=>x/m);};
const dot=(a,b)=>a.reduce((sum,x,i)=>sum+x*b[i],0);
const cross=([x,y,z],[a,b,c])=>[y*c-z*b,z*a-x*c,x*b-y*a];
export function constellationCap(axis,centers){
 const n=unit(cameraVector(axis.coordinates));
 return Math.min(...centers.filter(c=>c.axis_id!==axis.axis_id).map(c=>Math.acos(Math.max(-1,Math.min(1,dot(n,unit(cameraVector(c.coordinates))))))))*.49;
}
export function constellationAnchorPoints(coordinates,angularRadius,samples){
 const n=unit(cameraVector(coordinates)),ref=Math.abs(n[1])>.96?[0,0,1]:[0,1,0],u=unit(cross(ref,n)),v=cross(n,u),cap=Math.sin(angularRadius);
 return samples.filter(p=>p.x*p.x+p.y*p.y<=1).map(({x,y,light,kind,white,center})=>{const [cx,cy]=center??[x,y];const a=cx*cap,b=cy*cap,h=Math.sqrt(1-a*a-b*b);return {camera:n.map((t,i)=>t*h+u[i]*a+v[i]*b),screenOffset:[(x-cx)*cap,(y-cy)*cap],light,kind,white};});
}
