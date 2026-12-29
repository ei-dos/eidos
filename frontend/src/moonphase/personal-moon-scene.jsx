import React,{useEffect,useLayoutEffect,useMemo,useRef,useState} from "react";
import GuideMoonSurface from "./guide-moon-surface.jsx";
import { slotLabelKo } from "../ui-ko.js";
import { axis_centers } from "../../../src/eidos/moonphase/geometry-approved.json";
import { identity, getGalleryRotation, setGalleryRotation, alignAxis, interpolate, axisRotation, quatMultiply, publicSpinAxis, cameraVector, rotate } from "./guide-geometry.js";
import { openCurrentCellEvidence } from "./current-evidence.js";
import { axes, animalParticleSamples } from "./animal-glyph.jsx";
import { animalAnchorPoints } from "./animal-anchor-geometry.js";
import { axisClearance } from "eidos:guide-cells";

// The stored slot coordinates and brightness are inputs, not recomputed.
const vertex=`
attribute vec3 a_xyz;
attribute float a_brightness;
attribute float a_on;
attribute float a_decor;
uniform mat3 u_rotation;
uniform float u_size;
varying float v_alpha;
varying float v_on;
void main(){
 vec3 p=u_rotation*a_xyz;
 gl_Position=p.z>0.0?vec4(p.xy*(120.0/140.0),0.0,1.0):vec4(2.0,2.0,0.0,1.0);
 gl_PointSize=max(1.0,u_size*(a_on>0.5?8.0:0.9)/280.0);
 v_alpha=(a_on>0.5?a_brightness:0.57)*(a_decor>0.5?clamp(p.z*3.0,0.0,1.0):1.0);
 v_on=a_on;
}
`;
const fragment=`
precision mediump float;
varying float v_alpha;
varying float v_on;
void main(){
 float r=length(gl_PointCoord-0.5)*2.0;
 if(r>1.0)discard;
 float core=1.0-smoothstep(0.23,0.34,r);
 float glow=0.48*exp(-4.2*r*r)*(1.0-smoothstep(0.68,1.0,r));
 vec3 gold=mix(vec3(1.0,0.72,0.36),vec3(1.0,0.88235,0.50588),core);
 gl_FragColor=vec4(v_on>0.5?gold:vec3(0.64,0.69,0.76),v_alpha*(v_on>0.5?max(core,glow):1.0-smoothstep(0.5,1.0,r)));
}
`;
function compile(gl,type,code){
 const shader=gl.createShader(type);gl.shaderSource(shader,code);gl.compileShader(shader);
 if(!gl.getShaderParameter(shader,gl.COMPILE_STATUS)){gl.deleteShader(shader);return null;}return shader;
}
export default function PersonalMoonScene({markers,focusRequest,onFrontAxis,active,interactive,onReady,showAnimalAnchors=false,selectedAxis=null}){
 const [rotation,setRotation]=useState(getGalleryRotation),[ready,setReady]=useState(false);
 const canvas=useRef(null),renderer=useRef(null),latest=useRef(getGalleryRotation()),data=useRef(null),keyboard=useRef(null),moving=useRef(false);
 const points=useMemo(()=>markers.filter(p=>Number.isInteger(p.brightness)&&p.brightness>0).map(p=>({...p,camera:cameraVector(p.coordinates)})),[markers]);
 const anchors=useMemo(()=>showAnimalAnchors?axes.flatMap(([id,,,shape])=>{
  const center=axis_centers.find(axis=>axis.axis_id===id),clearance=axisClearance[id];
  if(!center||!clearance)return [];
  return animalAnchorPoints(center.coordinates,clearance.angularRadius,animalParticleSamples(id,shape)).map(p=>({...p,light:Math.min(.84,p.light+(selectedAxis===id ? .12 : 0))}));
 }):[],[showAnimalAnchors,selectedAxis]);
 const renderData=useMemo(()=>({points,anchors}),[points,anchors]);
 data.current=renderData;latest.current=rotation;
 useLayoutEffect(()=>{
  if(!active)return;
  const node=canvas.current,gl=node?.getContext("webgl",{alpha:true,premultipliedAlpha:true,antialias:false});
  if(!gl){setReady(false);onReady(false);return;}
  const vs=compile(gl,gl.VERTEX_SHADER,vertex),fs=compile(gl,gl.FRAGMENT_SHADER,fragment);
  if(!vs||!fs){if(vs)gl.deleteShader(vs);if(fs)gl.deleteShader(fs);setReady(false);onReady(false);return;}
  const program=gl.createProgram();gl.attachShader(program,vs);gl.attachShader(program,fs);gl.linkProgram(program);
  if(!gl.getProgramParameter(program,gl.LINK_STATUS)){gl.deleteProgram(program);gl.deleteShader(vs);gl.deleteShader(fs);setReady(false);onReady(false);return;}
  const buffer=gl.createBuffer();gl.useProgram(program);gl.bindBuffer(gl.ARRAY_BUFFER,buffer);
  for(const [name,size,offset] of [["a_xyz",3,0],["a_brightness",1,12],["a_on",1,16],["a_decor",1,20]]){
   const loc=gl.getAttribLocation(program,name);gl.enableVertexAttribArray(loc);gl.vertexAttribPointer(loc,size,gl.FLOAT,false,24,offset);
  }
  const matrix=gl.getUniformLocation(program,"u_rotation"),size=gl.getUniformLocation(program,"u_size");
  gl.enable(gl.BLEND);gl.blendFuncSeparate(gl.SRC_ALPHA,gl.ONE_MINUS_SRC_ALPHA,gl.ONE,gl.ONE_MINUS_SRC_ALPHA);
  let count=0,stored=null;
  function draw(){
   if(!node.clientWidth||!node.clientHeight)return;
   const dpr=Math.min(1.5,window.devicePixelRatio||1),w=Math.round(node.clientWidth*dpr),h=Math.round(node.clientHeight*dpr);
   if(node.width!==w||node.height!==h){node.width=w;node.height=h;}
   gl.viewport(0,0,w,h);gl.clearColor(0,0,0,0);gl.clear(gl.COLOR_BUFFER_BIT);
   if(stored!==data.current){stored=data.current;
    const {points,anchors}=stored;count=points.length+anchors.length;
    const packed=new Float32Array(count*6);
    anchors.forEach((p,i)=>packed.set([...p.camera,p.light,1,1],i*6));
    points.forEach((p,i)=>packed.set([...p.camera,p.brightness/100,p.emphasized?1:0,0],(i+anchors.length)*6));
    gl.bindBuffer(gl.ARRAY_BUFFER,buffer);gl.bufferData(gl.ARRAY_BUFFER,packed,gl.STATIC_DRAW);keyboard.current=null;
   }
   gl.uniformMatrix3fv(matrix,false,new Float32Array([[1,0,0],[0,1,0],[0,0,1]].flatMap(v=>rotate(latest.current,v))));
   gl.uniform1f(size,w);gl.drawArrays(gl.POINTS,0,count);
  }
  renderer.current=draw;const observer=new ResizeObserver(draw);observer.observe(node);
  const lost=e=>{e.preventDefault();renderer.current=null;setReady(false);onReady(false);};
  node.addEventListener("webglcontextlost",lost);
  draw();setReady(true);onReady(true);
  return()=>{observer.disconnect();node.removeEventListener("webglcontextlost",lost);renderer.current=null;gl.deleteBuffer(buffer);gl.deleteProgram(program);gl.deleteShader(vs);gl.deleteShader(fs);};
 },[active,onReady]);
 useLayoutEffect(()=>{renderer.current?.();},[rotation,renderData]);
 const lastFront=useRef(null);
 useEffect(()=>{
  if(!active||!interactive||!onFrontAxis){lastFront.current=null;return;}
  let best=null,depth=-Infinity;
  for(const axis of axis_centers){const z=rotate(rotation,cameraVector(axis.coordinates))[2];if(z>depth){depth=z;best=axis.axis_id;}}
  if(best!==lastFront.current){lastFront.current=best;onFrontAxis(best);}
 },[rotation,active,interactive,onFrontAxis]);

 useEffect(()=>{
  if(!active||!ready||!interactive||!focusRequest)return;
  const target=axis_centers.find(axis=>axis.axis_id===focusRequest.axisId)?.coordinates;
  if(!target)return;
  const from=latest.current,to=alignAxis(from,target);
  const update=q=>{latest.current=q;setGalleryRotation(q);setRotation(q);};
  if(window.matchMedia("(prefers-reduced-motion: reduce)").matches){update(to);return;}
  moving.current=true;let frame=0,start=performance.now();
  const step=now=>{const t=Math.min(1,(now-start)/650);update(interpolate(from,to,1-Math.pow(1-t,3)));
   if(t<1)frame=requestAnimationFrame(step);else moving.current=false;
  };
  frame=requestAnimationFrame(step);return()=>{cancelAnimationFrame(frame);moving.current=false;};
 },[focusRequest,active,ready,interactive]);
 useEffect(()=>{
  if(!active||!ready)return;
  const reduced=window.matchMedia("(prefers-reduced-motion: reduce)");
  let frame=0,previous=null;
  const tick=now=>{
   if(document.hidden||reduced.matches||moving.current){previous=null;}
   else if(previous===null){previous=now;}
   else if(now-previous>=1000/30){
    const step=Math.min(100,now-previous)*2*Math.PI/60000;previous=now;
    const next=quatMultiply(axisRotation(publicSpinAxis,step),latest.current);latest.current=next;setGalleryRotation(next);setRotation(next);
   }
   frame=requestAnimationFrame(tick);
  };
  frame=requestAnimationFrame(tick);return()=>cancelAnimationFrame(frame);
 },[active,ready]);
 const visible=()=>points.filter(p=>p.emphasized&&rotate(latest.current,p.camera)[2]>0);
 const click=e=>{
  if(!interactive||!ready)return;
  const rect=e.currentTarget.getBoundingClientRect(),x=(e.clientX-rect.left)/rect.width*2-1,y=1-(e.clientY-rect.top)/rect.height*2;
  let nearest=null,distance=(12/rect.width)**2;
  for(const p of visible()){
   const [cx,cy]=rotate(latest.current,p.camera),d=(cx*120/140-x)**2+(cy*120/140-y)**2;
   if(d<distance){distance=d;nearest=p;}
  }
  if(nearest)openCurrentCellEvidence(nearest.slotId);
 };
 const key=e=>{
  if(!interactive||!ready||!["ArrowLeft","ArrowRight","Enter"," "].includes(e.key))return;
  e.preventDefault();const current=visible();if(!current.length)return;
  if(e.key==="Enter"||e.key===" "){
   const selected=points.find(p=>p.slotId===keyboard.current&&p.emphasized)||current[0];
   openCurrentCellEvidence(selected.slotId);return;
  }
  const index=current.findIndex(p=>p.slotId===keyboard.current);
  const next=current[(Math.max(0,index)+(e.key==="ArrowRight"?1:current.length-1))%current.length];
  keyboard.current=next.slotId;
  e.currentTarget.setAttribute("aria-label",slotLabelKo(next.slotId)+" · 밝기 "+next.brightness+" · Enter 키로 원문 확인");
 };
 return <>
  <GuideMoonSurface rotation={active&&ready?rotation:identity} active={active} className="moonphase-sphere personal-moon-surface"/>
  <canvas ref={canvas} className="moonphase-sphere personal-moon-points" width={280} height={280}
   data-ready={ready} data-interactive={interactive} aria-hidden={!interactive||!ready} tabIndex={interactive&&ready?0:-1}
   aria-label="3D 월상. 방향키로 빛을 탐색하고 Enter 키로 원문을 확인하세요." onClick={click} onKeyDown={key}/>
 </>;
}
