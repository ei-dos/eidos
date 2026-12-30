import React,{useLayoutEffect,useMemo,useRef,useState} from "react";
import {rotate} from "./guide-geometry.js";
import {bindWebGLContext} from "./webgl-context.js";
import {packLunarPointBuffer} from "./lunar-point-buffer.js";
// The stored slot coordinates and brightness are inputs, not recomputed.
const vertex=`
attribute vec3 a_xyz;
attribute float a_brightness;
attribute float a_flags;
uniform mat3 u_rotation;
uniform float u_size;
uniform float u_zoom;
uniform float u_point_scale;
uniform float u_active_scale;
varying float v_alpha;
varying float v_on;
varying float v_white;
varying float v_radius_scale;
void main(){
 vec3 p=u_rotation*a_xyz;
 gl_Position=p.z>0.0?vec4(p.xy*(120.0/140.0)*u_zoom,0.0,1.0):vec4(2.0,2.0,0.0,1.0);
 float on=mod(a_flags,2.0);
 float decor=floor(a_flags/2.0);
 // Decorative animal grains preview the finer 1.08M density without changing real cells.
 float sizeScale=on>0.5?u_active_scale:u_point_scale;
 float basePointSize=u_size*(on>0.5?(decor>0.5?2.0:8.0):0.9)/280.0;
 gl_PointSize=max(1.0,basePointSize*sizeScale);
 // Presentation gamma keeps a faint eligible light visible without changing
 // its stored 0-99 brightness or its fixed screen position and size.
 v_alpha=((on>0.5||decor>0.5)?sqrt(a_brightness/99.0):0.03)*(decor>0.5?clamp(p.z*3.0,0.0,1.0):1.0);
 v_on=on;
 v_white=step(1.5,decor);
 v_radius_scale=sizeScale*basePointSize/gl_PointSize;
}
`;
const fragment=`
precision mediump float;
varying float v_alpha;
varying float v_on;
varying float v_white;
varying float v_radius_scale;
void main(){
 float r=length(gl_PointCoord-0.5)*2.0/max(v_radius_scale,0.001);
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
export default function LunarPointCanvas({rotation,zoom=1,active,points,anchors,directionalState=null,directionalUpdate=null,onReady,className}){
 const [ready,setReady]=useState(false),[contextEpoch,setContextEpoch]=useState(0);
 const canvas=useRef(null),renderer=useRef(null),latest=useRef(rotation),latestZoom=useRef(zoom),data=useRef(null);
 const renderData=useMemo(()=>({points,anchors,directionalState,directionalUpdate}),[points,anchors,directionalState,directionalUpdate]);
 data.current=renderData;latest.current=rotation;latestZoom.current=zoom;
 useLayoutEffect(()=>{
  if(!active)return;
  const node=canvas.current,gl=node?.getContext("webgl",{alpha:true,premultipliedAlpha:true,antialias:false});
  if(!gl){setReady(false);onReady?.(false);return;}
  const vs=compile(gl,gl.VERTEX_SHADER,vertex),fs=compile(gl,gl.FRAGMENT_SHADER,fragment);
  if(!vs||!fs){if(vs)gl.deleteShader(vs);if(fs)gl.deleteShader(fs);setReady(false);onReady?.(false);return;}
  const program=gl.createProgram();gl.attachShader(program,vs);gl.attachShader(program,fs);gl.linkProgram(program);
  if(!gl.getProgramParameter(program,gl.LINK_STATUS)){gl.deleteProgram(program);gl.deleteShader(vs);gl.deleteShader(fs);setReady(false);onReady?.(false);return;}
  const positionBuffer=gl.createBuffer(),attributeBuffer=gl.createBuffer();gl.useProgram(program);
  const xyz=gl.getAttribLocation(program,"a_xyz");gl.enableVertexAttribArray(xyz);
  const brightness=gl.getAttribLocation(program,"a_brightness");gl.enableVertexAttribArray(brightness);
  const flags=gl.getAttribLocation(program,"a_flags");gl.enableVertexAttribArray(flags);
  const matrix=gl.getUniformLocation(program,"u_rotation"),size=gl.getUniformLocation(program,"u_size"),zoomLevel=gl.getUniformLocation(program,"u_zoom"),pointScale=gl.getUniformLocation(program,"u_point_scale"),activePointScale=gl.getUniformLocation(program,"u_active_scale");
  gl.enable(gl.BLEND);gl.blendFuncSeparate(gl.SRC_ALPHA,gl.ONE_MINUS_SRC_ALPHA,gl.ONE,gl.ONE_MINUS_SRC_ALPHA);
  let count=0,stored=null,directionalUploaded=null,densityScale=1,activeScale=1,lost=false;
  function draw(){
   if(lost||gl.isContextLost()||!node.clientWidth||!node.clientHeight)return;
   const dpr=Math.min(1.5,window.devicePixelRatio||1),w=Math.round(node.clientWidth*dpr),h=Math.round(node.clientHeight*dpr);
   if(node.width!==w||node.height!==h){node.width=w;node.height=h;}
   gl.viewport(0,0,w,h);gl.clearColor(0,0,0,0);gl.clear(gl.COLOR_BUFFER_BIT);
   if(stored!==data.current){stored=data.current;
    if(stored.directionalState){
     const state=stored.directionalState;count=state.positionCount;
     densityScale=Math.min(1,Math.sqrt(10_800/Math.max(10_800,count)));
     // Keep genuine lights legible when the approved map grows to 1.08M
     // positions; only their presentation size changes, never their values.
     activeScale=Math.max(densityScale,0.6);
     gl.bindBuffer(gl.ARRAY_BUFFER,positionBuffer);gl.vertexAttribPointer(xyz,3,gl.FLOAT,false,12,0);
     gl.bindBuffer(gl.ARRAY_BUFFER,attributeBuffer);gl.vertexAttribPointer(brightness,1,gl.UNSIGNED_BYTE,false,2,0);gl.vertexAttribPointer(flags,1,gl.UNSIGNED_BYTE,false,2,1);
     if(directionalUploaded!==state){
      gl.bindBuffer(gl.ARRAY_BUFFER,positionBuffer);gl.bufferData(gl.ARRAY_BUFFER,state.positions,gl.STATIC_DRAW);
      gl.bindBuffer(gl.ARRAY_BUFFER,attributeBuffer);gl.bufferData(gl.ARRAY_BUFFER,state.active,gl.DYNAMIC_DRAW);
      directionalUploaded=state;
     }else if(stored.directionalUpdate){
      gl.bindBuffer(gl.ARRAY_BUFFER,attributeBuffer);
      for(const range of stored.directionalUpdate.dirtyRanges){
       gl.bufferSubData(gl.ARRAY_BUFFER,range.offset,state.active.subarray(range.offset,range.offset+range.length));
      }
     }
    }else{
     const {points,anchors}=stored;count=points.length+anchors.length;
     const packed=packLunarPointBuffer(points,anchors);
     densityScale=Math.min(1,Math.sqrt(10_800/Math.max(10_800,points.length)));
     const activeDensityScale=Math.min(1,Math.sqrt(10_800/Math.max(10_800,packed.activeCount)));
     activeScale=Math.sqrt(densityScale*activeDensityScale);
     gl.bindBuffer(gl.ARRAY_BUFFER,positionBuffer);gl.vertexAttribPointer(xyz,3,gl.FLOAT,false,12,0);gl.bufferData(gl.ARRAY_BUFFER,packed.positions,gl.STATIC_DRAW);
     gl.bindBuffer(gl.ARRAY_BUFFER,attributeBuffer);gl.vertexAttribPointer(brightness,1,gl.UNSIGNED_BYTE,false,2,0);gl.vertexAttribPointer(flags,1,gl.UNSIGNED_BYTE,false,2,1);gl.bufferData(gl.ARRAY_BUFFER,packed.attributes,gl.STATIC_DRAW);
     directionalUploaded=null;
    }
   }
   gl.uniformMatrix3fv(matrix,false,new Float32Array([[1,0,0],[0,1,0],[0,0,1]].flatMap(v=>rotate(latest.current,v))));
   gl.uniform1f(size,w);gl.uniform1f(zoomLevel,Math.max(0.5,Math.min(2,Number(latestZoom.current)||1)));gl.uniform1f(pointScale,densityScale);gl.uniform1f(activePointScale,activeScale);gl.drawArrays(gl.POINTS,0,count);
  }
  renderer.current=draw;const observer=new ResizeObserver(draw);observer.observe(node);
  const detach=bindWebGLContext(node,()=>{lost=true;renderer.current=null;setReady(false);onReady?.(false);},()=>setContextEpoch(value=>value+1));
  draw();setReady(true);onReady?.(true);
  return()=>{observer.disconnect();detach();renderer.current=null;if(!lost){gl.deleteBuffer(positionBuffer);gl.deleteBuffer(attributeBuffer);gl.deleteProgram(program);gl.deleteShader(vs);gl.deleteShader(fs);}};
 },[active,onReady,contextEpoch]);
 useLayoutEffect(()=>{renderer.current?.();},[rotation,zoom,renderData]);
 return <canvas ref={canvas} className={className} width={280} height={280}
 data-ready={ready} aria-hidden="true"/>;
}
