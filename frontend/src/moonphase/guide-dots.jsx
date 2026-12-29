import React,{useLayoutEffect,useRef} from "react";
import points from "eidos:guide-cells";
import {cameraVector,rotate} from "./guide-geometry.js";

// Subtle procedural lunar relief: fixed decorative world positions only.
// No image, personal scores, cell assignments or data-dependent texture.
const craterSites=Array.from({length:19},(_,i)=>{
 const y=1-2*(i+.5)/19,theta=i*2.399963229728653,r=Math.sqrt(1-y*y);
 return {point:[r*Math.cos(theta),y,r*Math.sin(theta)],radius:.065+((i*47)%13)*.010};
});
function paintSurface(ctx,rotation,midX,midY,scale){
 ctx.save();ctx.beginPath();ctx.arc(midX,midY,scale,0,Math.PI*2);ctx.clip();
 const surface=ctx.createRadialGradient(midX-scale*.24,midY-scale*.3,scale*.02,midX,midY,scale);
 surface.addColorStop(0,"rgba(164,177,194,.085)");
 surface.addColorStop(.48,"rgba(137,150,171,.052)");
 surface.addColorStop(.82,"rgba(125,141,162,.026)");
 surface.addColorStop(1,"rgba(100,120,140,0)");
 ctx.fillStyle=surface;ctx.fillRect(midX-scale,midY-scale,2*scale,2*scale);
 for(const {point,radius} of craterSites){
  const [x,y,z]=rotate(rotation,cameraVector(point));
  if(z<=.09)continue;
  const px=midX+x*scale,py=midY-y*scale,r=radius*scale;
  ctx.save();ctx.translate(px,py);ctx.rotate(Math.atan2(py-midY,px-midX)+Math.PI/2);ctx.scale(1,Math.max(.18,z));
  const crater=ctx.createRadialGradient(-r*.1,-r*.1,0,0,0,r);
  crater.addColorStop(0,"rgba(0,0,0,.17)");
  crater.addColorStop(.58,"rgba(0,0,0,.10)");
  crater.addColorStop(.76,"rgba(189,194,205,.035)");
  crater.addColorStop(.89,"rgba(189,194,205,.014)");
  crater.addColorStop(1,"rgba(189,194,205,0)");
  ctx.fillStyle=crater;ctx.beginPath();ctx.arc(0,0,r,0,Math.PI*2);ctx.fill();
  ctx.restore();
 }
 ctx.restore();
}
// The guide uses only public catalog coordinates, and never requests a user
// snapshot. Paint as uniform non-emissive depth bands, not 10,800 DOM nodes.
export default function GuideDots({ rotation, active }){
 const canvas=useRef(null),latest=useRef(rotation);
 latest.current=rotation;
 const paint=()=>{
  const node=canvas.current;if(!node||!active)return;
  const width=node.clientWidth,height=node.clientHeight;if(!width||!height)return;
  const dpr=Math.min(1.5,window.devicePixelRatio||1);
  const w=Math.round(width*dpr),h=Math.round(height*dpr);
  if(node.width!==w||node.height!==h){node.width=w;node.height=h;}
  const ctx=node.getContext("2d");if(!ctx)return;
  ctx.setTransform(dpr,0,0,dpr,0,0);ctx.clearRect(0,0,width,height);
  const basis=[[1,0,0],[0,1,0],[0,0,1]].map(v=>rotate(latest.current,cameraVector(v)));
  const [a,b,c]=basis,scale=Math.min(width,height)*.42857,midX=width*.5,midY=height*.5;
  paintSurface(ctx,latest.current,midX,midY,scale);
  const inner=new Path2D(),middle=new Path2D(),rim=new Path2D(),back=new Path2D(),r=Math.max(.26,Math.min(.58,scale*.002));
  for(let i=0;i<points.length;i+=3){
   const x=points[i],y=points[i+1],z=points[i+2];
   const px=midX+(a[0]*x+b[0]*y+c[0]*z)*scale,py=midY-(a[1]*x+b[1]*y+c[1]*z)*scale;
   const depth=a[2]*x+b[2]*y+c[2]*z;
   const path=depth<0?back:depth<.22?rim:depth<.65?middle:inner;
   path.moveTo(px+r,py);path.arc(px,py,r,0,Math.PI*2);
  }
  ctx.fillStyle="rgba(164,173,189,.035)";ctx.fill(back);
  ctx.fillStyle="rgba(164,173,189,.065)";ctx.fill(rim);
  ctx.fillStyle="rgba(164,173,189,.155)";ctx.fill(middle);
  ctx.fillStyle="rgba(164,173,189,.24)";ctx.fill(inner);
 };
 useLayoutEffect(()=>{paint();},[rotation,active]);
 useLayoutEffect(()=>{
  if(!active||!canvas.current)return;
  const observer=new ResizeObserver(paint);observer.observe(canvas.current);
  return()=>observer.disconnect();
 },[active]);
 return <canvas ref={canvas} className="guide-dots" aria-hidden="true" data-public-cell-count={points.length/3}/>;
}
