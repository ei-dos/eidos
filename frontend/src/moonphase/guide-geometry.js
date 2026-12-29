// Presentation-only rotation of public approved axis centers. No personal data.
const dot = (a,b) => a.reduce((sum,n,i)=>sum+n*b[i],0);
const cross = (a,b) => [a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]];
const unit = a => { const l=Math.hypot(...a); return l>1e-10?a.map(n=>n/l):[0,0,1]; };
export const identity = [1,0,0,0];
export function quatMultiply([w,x,y,z],[v,a,b,c]) {
  return [w*v-x*a-y*b-z*c,w*a+x*v+y*c-z*b,w*b-x*c+y*v+z*a,w*c+x*b-y*a+z*v];
}
export function axisRotation(axis,radians) {
  const s=Math.sin(radians/2); return [Math.cos(radians/2),...unit(axis).map(n=>n*s)];
}
export function cameraVector([x,y,z]) {
  return [(x-y)/Math.SQRT2,(x+y-2*z)/Math.sqrt(6),(x+y+z)/Math.sqrt(3)];
}
export function rotate(q,v) {
  const [w,x,y,z]=q;
  return quatMultiply(quatMultiply(q,[0,...v]),[w,-x,-y,-z]).slice(1);
}
export function alignAxis(q,coordinates) {
  const v=unit(rotate(q,cameraVector(coordinates))), target=[0,0,1];
  const d=Math.max(-1,Math.min(1,dot(v,target)));
  if(d>1-1e-8)return q;
  const axis=d< -1+1e-8 ? [1,0,0] : cross(v,target);
  return quatMultiply(axisRotation(axis,Math.acos(d)),q);
}
export function dragRotation(q,dx,dy) {
  return quatMultiply(axisRotation([1,0,0],dy*.008),quatMultiply(axisRotation([0,1,0],dx*.008),q));
}
export function interpolate(a,b,t) {
  let end=b; let c=dot(a,b);
  if(c<0){end=b.map(n=>-n);c=-c;}
  const result=c>.9995?a.map((n,i)=>n+(end[i]-n)*t):a.map((n,i)=>{const theta=Math.acos(Math.min(1,c));return (n*Math.sin((1-t)*theta)+end[i]*Math.sin(t*theta))/Math.sin(theta);});
  const l=Math.hypot(...result);return result.map(n=>n/l);
}
export function projectAxis(q,coordinates) {
  const [x,y,z]=rotate(q,cameraVector(coordinates));
  return {x:50+x*42.857,y:50-y*42.857,depth:z};
}

// The approved spherical Voronoi faces are the dual of the icosahedral
// axis normals. Their 20 shared vertices form a regular dodecahedron.
export function buildDodecahedron(cells) {
  const vertices=new Map(), edges=new Map(), centers=new Map();
  const key=v=>v.map(n=>(Math.abs(n)<1e-9?0:n).toFixed(9)).join(",");
  for(const {axis_id,vertices:face} of cells){
    const center=face[0].map((_,i)=>face.reduce((sum,v)=>sum+v[i],0)/face.length);
    centers.set(axis_id,center);
    for(let i=0;i<face.length;i++){
      const a=face[i],b=face[(i+1)%face.length],ka=key(a),kb=key(b);
      vertices.set(ka,a); vertices.set(kb,b);
      const id=[ka,kb].sort().join("|");
      if(!edges.has(id))edges.set(id,{a,b,faces:[]});
      edges.get(id).faces.push(axis_id);
    }
  }
  return {vertices:[...vertices.values()],edges:[...edges.values()],centers};
}
// Resting viewing angle separates overlapping front/back faces without moving the axes.
export const guideInitial = quatMultiply(axisRotation([1,0,0],-.75),axisRotation([0,1,0],-.05));
