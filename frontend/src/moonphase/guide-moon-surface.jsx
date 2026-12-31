import {LUNAR_TERRAIN_LOW_GLSL,LUNAR_TERRAIN_HIGH_GLSL} from "./lunar-light-palette.js";
import React,{useLayoutEffect,useRef,useState} from "react";
import {bindWebGLContext} from "./webgl-context.js";
import moonMap from "../assets/lroc_color_2k.jpg";
import {MOON_RADIUS_SCALE} from "./projection-style.js";
import {cameraVector,rotate} from "./guide-geometry.js";
import {resolveRenderDpr} from "./display-quality.js";

// Orthographic, texture-mapped 3D sphere. The NASA/LROC albedo map is a
// decorative shared lunar backdrop; no user content or evidence values.
const vertex = `
attribute vec2 a_pos;
varying vec2 v_pos;
void main(){v_pos=a_pos;gl_Position=vec4(a_pos,0.0,1.0);}
`;
const fragment=`
#ifdef GL_FRAGMENT_PRECISION_HIGH
precision highp float;
#else
precision mediump float;
#endif
varying vec2 v_pos;
uniform sampler2D u_map;
uniform float u_radius;
uniform float u_zoom;
uniform vec3 u_basisX;
uniform vec3 u_basisY;
uniform vec3 u_basisZ;
void main(){
 vec2 p=v_pos/(u_radius*u_zoom);
 float r2=dot(p,p);
 if(r2>=1.0){gl_FragColor=vec4(0.0);return;}
 float z=sqrt(max(0.0,1.0-r2));
 vec3 n=vec3(p,z);
 vec3 world=normalize(vec3(dot(n,u_basisX),dot(n,u_basisY),dot(n,u_basisZ)));
 vec2 uv=vec2(atan(world.y,world.x)/6.2831853+0.5,asin(clamp(world.z,-1.0,1.0))/3.14159265+0.5);
 vec3 tex=texture2D(u_map,uv).rgb;
 float albedo=dot(tex,vec3(0.299,0.587,0.114));
 float relief=smoothstep(0.08,0.83,albedo);
 float shade=0.35+0.65*max(dot(n,normalize(vec3(-0.42,0.45,1.0))),0.0);
 vec3 color=mix(${LUNAR_TERRAIN_LOW_GLSL},${LUNAR_TERRAIN_HIGH_GLSL},relief)*shade;
 float edge=smoothstep(0.01,0.28,z);
 gl_FragColor=vec4(color,0.24*edge);
}
`;
function shader(gl,type,source){
 const s=gl.createShader(type);gl.shaderSource(s,source);gl.compileShader(s);
 if(!gl.getShaderParameter(s,gl.COMPILE_STATUS)){gl.deleteShader(s);return null;}return s;
}
export default function GuideMoonSurface({rotation,active,radius=MOON_RADIUS_SCALE,zoom=1,quality="auto",className=""}){
 const canvas=useRef(null),latest=useRef(rotation),latestZoom=useRef(zoom),latestQuality=useRef(quality),draw=useRef(null);
 const [contextEpoch,setContextEpoch]=useState(0);
 latest.current=rotation;latestZoom.current=zoom;latestQuality.current=quality;
 useLayoutEffect(()=>{
  if(!active||!canvas.current)return;
  const node=canvas.current,gl=node.getContext("webgl",{alpha:true,premultipliedAlpha:false,antialias:false});
  if(!gl)return; // No fake terrain fallback. The public dots remain available.
  let alive=true,loaded=false,lost=false;
  const vs=shader(gl,gl.VERTEX_SHADER,vertex),fs=shader(gl,gl.FRAGMENT_SHADER,fragment);
  if(!vs||!fs){if(vs)gl.deleteShader(vs);if(fs)gl.deleteShader(fs);return;}
  const program=gl.createProgram();gl.attachShader(program,vs);gl.attachShader(program,fs);gl.linkProgram(program);
  if(!gl.getProgramParameter(program,gl.LINK_STATUS)){gl.deleteProgram(program);gl.deleteShader(vs);gl.deleteShader(fs);return;}
  const buffer=gl.createBuffer(),texture=gl.createTexture();
  gl.bindBuffer(gl.ARRAY_BUFFER,buffer);gl.bufferData(gl.ARRAY_BUFFER,new Float32Array([-1,-1,1,-1,-1,1,1,1]),gl.STATIC_DRAW);
  gl.useProgram(program);const pos=gl.getAttribLocation(program,"a_pos");gl.enableVertexAttribArray(pos);gl.vertexAttribPointer(pos,2,gl.FLOAT,false,0,0);
  const uniforms=["u_basisX","u_basisY","u_basisZ"].map(n=>gl.getUniformLocation(program,n));
  const zoomUniform=gl.getUniformLocation(program,"u_zoom");
  gl.activeTexture(gl.TEXTURE0);gl.uniform1i(gl.getUniformLocation(program,"u_map"),0);
  gl.uniform1f(gl.getUniformLocation(program,"u_radius"),radius);
  gl.bindTexture(gl.TEXTURE_2D,texture);gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MIN_FILTER,gl.LINEAR);gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MAG_FILTER,gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_S,gl.CLAMP_TO_EDGE);gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_T,gl.CLAMP_TO_EDGE);
  function render(){
   if(!alive||lost||gl.isContextLost()||!loaded||!node.clientWidth||!node.clientHeight)return;
   const limits=gl.getParameter(gl.MAX_VIEWPORT_DIMS);
   const profile=resolveRenderDpr({quality:latestQuality.current,nativeDpr:window.devicePixelRatio||1,
    width:node.clientWidth,height:node.clientHeight,maxViewportWidth:limits?.[0],maxViewportHeight:limits?.[1]});
   const dpr=profile.dpr,w=Math.round(node.clientWidth*dpr),h=Math.round(node.clientHeight*dpr);
   if(node.width!==w||node.height!==h){node.width=w;node.height=h;}
   node.dataset.renderQuality=profile.quality;node.dataset.renderDpr=dpr.toFixed(2);
   gl.viewport(0,0,w,h);gl.clearColor(0,0,0,0);gl.clear(gl.COLOR_BUFFER_BIT);
   gl.uniform1f(zoomUniform,Math.max(1,Math.min(2,latestZoom.current||1)));
   [[1,0,0],[0,1,0],[0,0,1]].forEach((v,i)=>gl.uniform3fv(uniforms[i],rotate(latest.current,cameraVector(v))));
   gl.drawArrays(gl.TRIANGLE_STRIP,0,4);
  }
  draw.current=render;
  const image=new Image();
  image.onload=()=>{
   if(!alive||lost||gl.isContextLost())return;
   gl.bindTexture(gl.TEXTURE_2D,texture);gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL,true);
   gl.texImage2D(gl.TEXTURE_2D,0,gl.RGB,gl.RGB,gl.UNSIGNED_BYTE,image);
   const pot=n=>n>0&&(n&(n-1))===0;
   if(pot(image.width)&&pot(image.height)){
    gl.generateMipmap(gl.TEXTURE_2D);
    gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MIN_FILTER,gl.LINEAR_MIPMAP_LINEAR);
   }
   loaded=true;render();
  };
  image.src=moonMap;
  const observer=new ResizeObserver(render);observer.observe(node);
  const detach=bindWebGLContext(node,()=>{lost=true;draw.current=null;},()=>setContextEpoch(value=>value+1));
  return()=>{alive=false;observer.disconnect();detach();image.onload=null;draw.current=null;
   if(!lost){gl.deleteTexture(texture);gl.deleteBuffer(buffer);gl.deleteProgram(program);gl.deleteShader(vs);gl.deleteShader(fs);}};
 },[active,radius,contextEpoch]);
 useLayoutEffect(()=>{draw.current?.();},[rotation,active,zoom,quality]);
 return <canvas ref={canvas} width={280} height={280} className={`guide-moon-surface ${className}`} aria-hidden="true" />;
}
