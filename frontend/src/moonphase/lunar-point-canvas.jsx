import React,{useLayoutEffect,useMemo,useRef,useState} from "react";
import {rotate} from "./guide-geometry.js";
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
varying float v_white;
void main(){
 vec3 p=u_rotation*a_xyz;
 gl_Position=p.z>0.0?vec4(p.xy*(120.0/140.0),0.0,1.0):vec4(2.0,2.0,0.0,1.0);
 // Decorative animal grains preview the finer 1.08M density without changing real cells.
 gl_PointSize=max(1.0,u_size*(a_on>0.5?(a_decor>0.5?2.0:8.0):0.9)/280.0);
 v_alpha=((a_on>0.5||a_decor>0.5)?a_brightness:0.57)*(a_decor>0.5?clamp(p.z*3.0,0.0,1.0):1.0);
 v_on=a_on;
 v_white=step(1.5,a_decor);
}
`;
const fragment=`
precision mediump float;
varying float v_alpha;
varying float v_on;
varying float v_white;
void main(){
 float r=length(gl_PointCoord-0.5)*2.0;
 if(r>1.0)discard;
 float core=1.0-smoothstep(0.23,0.34,r);
 float glow=0.48*exp(-4.2*r*r)*(1.0-smoothstep(0.68,1.0,r));
 vec3 gold=mix(vec3(1.0,0.72,0.36),vec3(1.0,0.88235,0.50588),core);
 vec3 white=mix(vec3(0.73,0.77,0.83),vec3(0.95,0.96,1.0),core);
 gl_FragColor=vec4(v_on>0.5?mix(gold,white,v_white):vec3(0.64,0.69,0.76),v_alpha*(v_on>0.5?max(core,glow):1.0-smoothstep(0.5,1.0,r)));
}
`;
function compile(gl,type,code){
 const shader=gl.createShader(type);gl.shaderSource(shader,code);gl.compileShader(shader);
 if(!gl.getShaderParameter(shader,gl.COMPILE_STATUS)){gl.deleteShader(shader);return null;}return shader;
}
export default function LunarPointCanvas({rotation,active,points,anchors,onReady,className,interactive=false,onClick,onKeyDown}){
 const [ready,setReady]=useState(false);
 const canvas=useRef(null),renderer=useRef(null),latest=useRef(rotation),data=useRef(null);
 const renderData=useMemo(()=>({points,anchors}),[points,anchors]);
 data.current=renderData;latest.current=rotation;
 useLayoutEffect(()=>{
  if(!active)return;
  const node=canvas.current,gl=node?.getContext("webgl",{alpha:true,premultipliedAlpha:true,antialias:false});
  if(!gl){setReady(false);onReady?.(false);return;}
  const vs=compile(gl,gl.VERTEX_SHADER,vertex),fs=compile(gl,gl.FRAGMENT_SHADER,fragment);
  if(!vs||!fs){if(vs)gl.deleteShader(vs);if(fs)gl.deleteShader(fs);setReady(false);onReady?.(false);return;}
  const program=gl.createProgram();gl.attachShader(program,vs);gl.attachShader(program,fs);gl.linkProgram(program);
  if(!gl.getProgramParameter(program,gl.LINK_STATUS)){gl.deleteProgram(program);gl.deleteShader(vs);gl.deleteShader(fs);setReady(false);onReady?.(false);return;}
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
    anchors.forEach((p,i)=>packed.set([...p.camera,p.light,p.on??1,p.decor??1],i*6));
    points.forEach((p,i)=>packed.set([...p.camera,p.brightness/100,p.emphasized?1:0,0],(i+anchors.length)*6));
    gl.bindBuffer(gl.ARRAY_BUFFER,buffer);gl.bufferData(gl.ARRAY_BUFFER,packed,gl.STATIC_DRAW);
   }
   gl.uniformMatrix3fv(matrix,false,new Float32Array([[1,0,0],[0,1,0],[0,0,1]].flatMap(v=>rotate(latest.current,v))));
   gl.uniform1f(size,w);gl.drawArrays(gl.POINTS,0,count);
  }
  renderer.current=draw;const observer=new ResizeObserver(draw);observer.observe(node);
  const lost=e=>{e.preventDefault();renderer.current=null;setReady(false);onReady?.(false);};
  node.addEventListener("webglcontextlost",lost);
  draw();setReady(true);onReady?.(true);
  return()=>{observer.disconnect();node.removeEventListener("webglcontextlost",lost);renderer.current=null;gl.deleteBuffer(buffer);gl.deleteProgram(program);gl.deleteShader(vs);gl.deleteShader(fs);};
 },[active,onReady]);
 useLayoutEffect(()=>{renderer.current?.();},[rotation,renderData]);
 return <canvas ref={canvas} className={className} width={280} height={280}
 data-ready={ready} data-interactive={interactive} aria-hidden={!interactive||!ready} tabIndex={interactive&&ready?0:-1}
 aria-label={interactive?"3D 월상. 방향키로 빛을 탐색하고 Enter 키로 원문을 확인하세요.":undefined} onClick={onClick} onKeyDown={onKeyDown}/>;
}
