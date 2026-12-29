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

// The 12 approved public axis normals are vertices of an icosahedron.
// Connect only nearest-neighbor vertices. The triangular faces and 30 edges
// are presentation geometry, never user evidence or a score.
export function buildIcosahedron(axes) {
  const vertices=axes.map(a=>a.coordinates);
  const distance=(a,b)=>Math.hypot(...a.map((n,i)=>n-b[i]));
  let side=Infinity;
  for(let i=0;i<vertices.length;i++)for(let j=i+1;j<vertices.length;j++)side=Math.min(side,distance(vertices[i],vertices[j]));
  const edges=new Map(),faces=[];
  const key=(i,j)=>i<j?i+":"+j:j+":"+i;
  for(let i=0;i<vertices.length;i++)for(let j=i+1;j<vertices.length;j++){
    if(Math.abs(distance(vertices[i],vertices[j])-side)<1e-8)edges.set(key(i,j),{a:vertices[i],b:vertices[j],faces:[]});
  }
  for(let i=0;i<vertices.length;i++)for(let j=i+1;j<vertices.length;j++)for(let k=j+1;k<vertices.length;k++){
    const triangle=[key(i,j),key(j,k),key(i,k)];
    if(triangle.every(id=>edges.has(id))){
      const normal=unit(vertices[i].map((n,axis)=>n+vertices[j][axis]+vertices[k][axis]));
      faces.push([i,j,k]);
      for(const id of triangle)edges.get(id).faces.push(normal);
    }
  }
  return {vertices,edges:[...edges.values()],faces};
}
// Resting orientation separates the front and back vertices while preserving axes.
export const guideInitial = quatMultiply(axisRotation([1,0,0],-.75),axisRotation([0,1,0],-.05));
