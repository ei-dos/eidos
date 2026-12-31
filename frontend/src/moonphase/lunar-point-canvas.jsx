import {LUNAR_GOLD_GLSL,LUNAR_WHITE_GLSL} from "./lunar-light-palette.js";
import React,{useLayoutEffect,useMemo,useRef,useState} from "react";
import {MOON_RADIUS_SCALE,lunarGrainDiameterPx} from "./projection-style.js";
import {createExpressionQuadRenderer} from "./expression-quad-renderer.js";
import {rotate} from "./guide-geometry.js";
import {bindWebGLContext} from "./webgl-context.js";
import {packLunarPointBuffer} from "./lunar-point-buffer.js";
import {createAutoQualityController,resolveRenderDpr} from "./display-quality.js";
// The stored slot coordinates and brightness are inputs, not recomputed.
const vertex=`
attribute vec3 a_xyz;
attribute float a_brightness;
attribute float a_flags;
uniform mat3 u_rotation;
uniform float u_diameter;
uniform float u_zoom;
uniform float u_radius;
varying float v_alpha;
varying float v_white;
void main(){
 vec3 p=u_rotation*a_xyz;
 gl_Position=p.z>0.0?vec4(p.xy*u_radius*u_zoom,0.0,1.0):vec4(2.0,2.0,0.0,1.0);
 float on=mod(a_flags,2.0);
 float decor=floor(a_flags/2.0);
 float brightness=clamp(a_brightness/100.0,0.0,1.0);
 float anchor=step(.5,decor);
 // Same transfer as the instanced anchor buffer; inactive expression cells stay dark.
 v_alpha=mix(brightness*on,mix(brightness,sqrt(brightness),on)*clamp(p.z*3.0,0.0,1.0),anchor);
 v_white=max(step(1.5,decor),anchor*(1.0-on));
 gl_PointSize=u_diameter;
}
`;
const fragment=`
#ifdef GL_FRAGMENT_PRECISION_HIGH
precision highp float;
#else
precision mediump float;
#endif
varying float v_alpha;
varying float v_white;
void main(){
 float r=length(gl_PointCoord-.5)*2.0;
 float edge=1.0-smoothstep(.48,1.0,r);
 float core=1.0-smoothstep(.23,.34,r);
 if(edge<=0.0||v_alpha<=0.0)discard;
 gl_FragColor=vec4(mix(${LUNAR_GOLD_GLSL},${LUNAR_WHITE_GLSL},v_white),edge*v_alpha);
}
`;
function compile(gl,type,code){
 const shader=gl.createShader(type);gl.shaderSource(shader,code);gl.compileShader(shader);
 if(!gl.getShaderParameter(shader,gl.COMPILE_STATUS)){gl.deleteShader(shader);return null;}return shader;
}
export default function LunarPointCanvas({rotation,zoom=1,quality="auto",active,anchors,expressionState=null,expressionUpdate=null,onReady,className}){
 const [ready,setReady]=useState(false),[contextEpoch,setContextEpoch]=useState(0);
 const canvas=useRef(null),renderer=useRef(null),latest=useRef(rotation),latestZoom=useRef(zoom),latestQuality=useRef(quality),data=useRef(null);
 const renderData=useMemo(()=>({anchors,expressionState,expressionUpdate}),[anchors,expressionState,expressionUpdate]);
 data.current=renderData;latest.current=rotation;latestZoom.current=zoom;latestQuality.current=quality;
 useLayoutEffect(()=>{
  if(!active)return;
  const node=canvas.current,gl=node?.getContext("webgl",{alpha:true,premultipliedAlpha:true,antialias:false});
  if(!gl){setReady(false);onReady?.(false);return;}
  const vs=compile(gl,gl.VERTEX_SHADER,vertex),fs=compile(gl,gl.FRAGMENT_SHADER,fragment);
  if(!vs||!fs){if(vs)gl.deleteShader(vs);if(fs)gl.deleteShader(fs);setReady(false);onReady?.(false);return;}
  const program=gl.createProgram();gl.attachShader(program,vs);gl.attachShader(program,fs);gl.linkProgram(program);
  if(!gl.getProgramParameter(program,gl.LINK_STATUS)){gl.deleteProgram(program);gl.deleteShader(vs);gl.deleteShader(fs);setReady(false);onReady?.(false);return;}
  const quads=createExpressionQuadRenderer(gl);
  const positionBuffer=gl.createBuffer(),attributeBuffer=gl.createBuffer(),anchorPositions=gl.createBuffer(),anchorAttributes=gl.createBuffer();gl.useProgram(program);
  const xyz=gl.getAttribLocation(program,"a_xyz");gl.enableVertexAttribArray(xyz);
  const brightness=gl.getAttribLocation(program,"a_brightness");gl.enableVertexAttribArray(brightness);
  const flags=gl.getAttribLocation(program,"a_flags");gl.enableVertexAttribArray(flags);
  const matrix=gl.getUniformLocation(program,"u_rotation"),diameter=gl.getUniformLocation(program,"u_diameter"),zoomLevel=gl.getUniformLocation(program,"u_zoom"),radius=gl.getUniformLocation(program,"u_radius");
  gl.uniform1f(radius,MOON_RADIUS_SCALE);
  gl.enable(gl.BLEND);gl.blendFuncSeparate(gl.SRC_ALPHA,gl.ONE_MINUS_SRC_ALPHA,gl.ONE,gl.ONE_MINUS_SRC_ALPHA);
  let count=0,stored=null,expressionUploaded=null,uploadedAnchors=null,anchorCount=0,lost=false,presentationUpdate=null,lastFrameAt=0,lastFrameInterval=0;
  const qualityGovernor=createAutoQualityController();
  function bindPoints(p,a){
   gl.enableVertexAttribArray(xyz);gl.enableVertexAttribArray(brightness);gl.enableVertexAttribArray(flags);
   gl.bindBuffer(gl.ARRAY_BUFFER,p);gl.vertexAttribPointer(xyz,3,gl.FLOAT,false,12,0);
   gl.bindBuffer(gl.ARRAY_BUFFER,a);gl.vertexAttribPointer(brightness,1,gl.UNSIGNED_BYTE,false,2,0);gl.vertexAttribPointer(flags,1,gl.UNSIGNED_BYTE,false,2,1);
  }
  function draw(){
   if(lost||gl.isContextLost()||!node.clientWidth||!node.clientHeight)return;
   const now=performance.now();
   if(lastFrameAt){lastFrameInterval=now-lastFrameAt;qualityGovernor.observeFrameInterval(lastFrameInterval,latestQuality.current);}
   else qualityGovernor.observeFrameInterval(0,latestQuality.current);
   lastFrameAt=now;
   const limits=gl.getParameter(gl.MAX_VIEWPORT_DIMS),hasParticles=Boolean(data.current?.expressionState||data.current?.anchors?.length);
   const profile=resolveRenderDpr({quality:latestQuality.current,nativeDpr:window.devicePixelRatio||1,
    width:node.clientWidth,height:node.clientHeight,hasParticles,autoScale:qualityGovernor.scale,
    maxViewportWidth:limits?.[0],maxViewportHeight:limits?.[1]});
   const dpr=profile.dpr;
   const w=Math.round(node.clientWidth*dpr),h=Math.round(node.clientHeight*dpr);
   if(node.width!==w||node.height!==h){node.width=w;node.height=h;}
   gl.viewport(0,0,w,h);gl.clearColor(0,0,0,0);gl.clear(gl.COLOR_BUFFER_BIT);
   if(stored!==data.current){stored=data.current;
    if(stored.expressionState){
     const state=stored.expressionState;count=state.positionCount;
     if(expressionUploaded!==state){
      gl.bindBuffer(gl.ARRAY_BUFFER,positionBuffer);gl.bufferData(gl.ARRAY_BUFFER,state.positions,gl.STATIC_DRAW);
      gl.bindBuffer(gl.ARRAY_BUFFER,attributeBuffer);gl.bufferData(gl.ARRAY_BUFFER,state.active,gl.DYNAMIC_DRAW);
      presentationUpdate=stored.expressionUpdate;
      quads?.update(state);
      expressionUploaded=state;
     }else if(presentationUpdate!==stored.expressionUpdate){
      presentationUpdate=stored.expressionUpdate;
      // Update the compact activation/brightness buffer after authorized evidence changes.
      if(stored.expressionUpdate?.dirtyRanges.length){
       gl.bindBuffer(gl.ARRAY_BUFFER,attributeBuffer);
       gl.bufferSubData(gl.ARRAY_BUFFER,0,state.active);
       quads?.update(state);
      }
     }
    }else if(expressionUploaded){
     expressionUploaded=null;presentationUpdate=null;count=0;
     quads?.clearExpressions();
    }
    // The same anchor buffer is used with or without personal expression data.
    // Never substitute a public point shader for the shared particle renderer.
    if(uploadedAnchors!==stored.anchors){
     uploadedAnchors=stored.anchors;const packed=packLunarPointBuffer([],stored.anchors);
     anchorCount=stored.anchors.length;
     quads?.updateAnchors(stored.anchors);
     gl.bindBuffer(gl.ARRAY_BUFFER,anchorPositions);gl.bufferData(gl.ARRAY_BUFFER,packed.positions,gl.DYNAMIC_DRAW);
     gl.bindBuffer(gl.ARRAY_BUFFER,anchorAttributes);gl.bufferData(gl.ARRAY_BUFFER,packed.attributes,gl.DYNAMIC_DRAW);
    }
   }
   const rotationMatrix=new Float32Array([[1,0,0],[0,1,0],[0,0,1]].flatMap(v=>rotate(latest.current,v)));
   const zoomValue=Math.max(0.5,Math.min(2,Number(latestZoom.current)||1));
   let instanceCount=0,renderDrawCalls=0;
   const renderSubmitStart=performance.now();
   if(quads){instanceCount=quads.draw({rotationMatrix,w,h,radius:MOON_RADIUS_SCALE,zoom:zoomValue});renderDrawCalls=(instanceCount>0?1:0)+(anchorCount>0?1:0);}
   else{
    // Shared point fallback only when hardware lacks instanced rendering.
    gl.useProgram(program);
    gl.uniformMatrix3fv(matrix,false,rotationMatrix);
    gl.uniform1f(diameter,lunarGrainDiameterPx(w,MOON_RADIUS_SCALE));gl.uniform1f(zoomLevel,zoomValue);
    if(expressionUploaded&&count){bindPoints(positionBuffer,attributeBuffer);gl.drawArrays(gl.POINTS,0,count);renderDrawCalls++;}
    if(anchorCount){bindPoints(anchorPositions,anchorAttributes);gl.drawArrays(gl.POINTS,0,anchorCount);renderDrawCalls++;}
   }
   const renderSubmitMs=performance.now()-renderSubmitStart;
   node.dataset.expressionRenderer=quads?"subpixel-quads":"point-fallback";
   node.dataset.expressionInstances=String(instanceCount);
   node.dataset.positionCount=String(count);
   node.dataset.expression=String(Boolean(expressionUploaded));
   node.dataset.renderDpr=dpr.toFixed(2);
   node.dataset.renderQuality=profile.quality;
   node.dataset.autoResolutionScale=profile.autoScale.toFixed(2);
   node.dataset.renderFrameMs=lastFrameInterval>0&&lastFrameInterval<100?lastFrameInterval.toFixed(2):"";
   node.dataset.renderDrawCalls=String(renderDrawCalls);
   node.dataset.renderSubmitMs=renderSubmitMs.toFixed(4);
   node.dataset.renderBudgetLimited=String(profile.budgetLimited);
   node.dataset.layoutVersion=expressionUploaded?.layoutVersion||"";
   node.dataset.litCount=String(stored?.expressionUpdate?.activeCount||0);
   node.dataset.visibleCount=String(stored?.expressionUpdate?.visibleCount||0);
   node.dataset.enabledCount=String(stored?.expressionUpdate?.enabledCount||0);
   node.dataset.constellationCount=String(anchorCount);
   node.dataset.brightnessProfile=stored?.expressionUpdate?.displayProfile||"";
   node.dataset.minDisplayBrightness=String(stored?.expressionUpdate?.minBrightness||0);
   node.dataset.maxDisplayBrightness=String(stored?.expressionUpdate?.maxBrightness||0);
   node.dataset.constellationRenderer=quads?"subpixel-quads":"point-fallback";
   node.dataset.constellationInstances=String(quads?quads.anchorCount:0);
  }
  renderer.current=draw;const observer=new ResizeObserver(draw);observer.observe(node);
  const detach=bindWebGLContext(node,()=>{lost=true;renderer.current=null;setReady(false);onReady?.(false);},()=>setContextEpoch(value=>value+1));
  draw();setReady(true);onReady?.(true);
  return()=>{observer.disconnect();detach();renderer.current=null;if(!lost){quads?.dispose();gl.deleteBuffer(positionBuffer);gl.deleteBuffer(attributeBuffer);gl.deleteBuffer(anchorPositions);gl.deleteBuffer(anchorAttributes);gl.deleteProgram(program);gl.deleteShader(vs);gl.deleteShader(fs);}};
 },[active,onReady,contextEpoch]);
 useLayoutEffect(()=>{renderer.current?.();},[rotation,zoom,quality,renderData]);
 return <canvas ref={canvas} className={className} width={280} height={280}
 data-ready={ready} aria-hidden="true"/>;
}
