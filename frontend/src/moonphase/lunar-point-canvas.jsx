import {LUNAR_GOLD_GLSL,LUNAR_WHITE_GLSL,LUNAR_DIM_GLSL} from "./lunar-light-palette.js";
import React,{useLayoutEffect,useMemo,useRef,useState} from "react";
import {MOON_RADIUS_SCALE,MOON_GRAIN_DIAMETER} from "./projection-style.js";
import {createExpressionQuadRenderer} from "./expression-quad-renderer.js";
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
uniform float u_grain_diameter;
uniform float u_zoom;
uniform float u_radius;
uniform float u_point_scale;
uniform float u_expression;
varying float v_alpha;
varying float v_on;
varying float v_white;
varying float v_radius_scale;
varying float v_expression;
void main(){
 vec3 p=u_rotation*a_xyz;
 gl_Position=p.z>0.0?vec4(p.xy*u_radius*u_zoom,0.0,1.0):vec4(2.0,2.0,0.0,1.0);
 float on=mod(a_flags,2.0);
 float decor=floor(a_flags/2.0);
 // Every luminous grain (real or animal, white or gold) shares one
 // reference diameter; only non-emitting address placeholders are subdued.
 float sizeScale=(a_brightness>0.0||decor>0.5)?1.0:u_point_scale;
 float basePointSize=mix(u_size*u_grain_diameter/280.0,u_size*u_radius*0.5*0.003411089*1.48,u_expression);
 gl_PointSize=max(1.0,basePointSize*sizeScale);
 // Presentation gamma keeps a faint eligible light visible without changing
 // its stored 0-100 intensity or its fixed screen position and size.
 v_alpha=((on>0.5||decor>0.5)?mix(sqrt(a_brightness/100.0),a_brightness/100.0,u_expression*(1.0-step(0.5,decor))):(a_brightness>0.0?0.03:0.0))*(decor>0.5?clamp(p.z*3.0,0.0,1.0):1.0);
 v_on=on;
 v_expression=u_expression;
 v_white=max(step(1.5,decor),step(.5,decor)*(1.0-on));
 v_radius_scale=sizeScale*basePointSize/gl_PointSize;
}
`;
const fragment=`
#ifdef GL_FRAGMENT_PRECISION_HIGH
precision highp float;
#else
precision mediump float;
#endif
varying float v_alpha;
varying float v_on;
varying float v_white;
varying float v_radius_scale;
varying float v_expression;
void main(){
 if(v_expression>0.5){
   float r0=length(gl_PointCoord-.5)*2.0;
   float edge=1.0-smoothstep(.48,1.0,r0);
   float core=1.0-smoothstep(.23,.34,r0);
   if(edge<=0.0||v_alpha<=0.0)discard;
   vec3 white=${LUNAR_WHITE_GLSL};
   gl_FragColor=vec4(mix(${LUNAR_GOLD_GLSL},white,v_white),edge*v_alpha);
   return;
 }
 float r=length(gl_PointCoord-0.5)*2.0/max(v_radius_scale,0.001);
 if(r>1.0)discard;
 float core=1.0-smoothstep(0.23,0.34,r);
 float glow=0.48*exp(-4.2*r*r)*(1.0-smoothstep(0.68,1.0,r));
 vec3 gold=${LUNAR_GOLD_GLSL};
 vec3 white=${LUNAR_WHITE_GLSL};
 // WebGL rasterizes at least one pixel. Preserve area for subpixel grains.
 float coverage=min(1.0,v_radius_scale*v_radius_scale);
 gl_FragColor=vec4(v_on>0.5?mix(gold,white,v_white):${LUNAR_DIM_GLSL},coverage*v_alpha*(v_on>0.5?max(core,glow):1.0-smoothstep(0.5,1.0,r)));
}
`;
function compile(gl,type,code){
 const shader=gl.createShader(type);gl.shaderSource(shader,code);gl.compileShader(shader);
 if(!gl.getShaderParameter(shader,gl.COMPILE_STATUS)){gl.deleteShader(shader);return null;}return shader;
}
export default function LunarPointCanvas({rotation,zoom=1,active,points,anchors,expressionState=null,expressionUpdate=null,onReady,className}){
 const [ready,setReady]=useState(false),[contextEpoch,setContextEpoch]=useState(0);
 const canvas=useRef(null),renderer=useRef(null),latest=useRef(rotation),latestZoom=useRef(zoom),data=useRef(null);
 const renderData=useMemo(()=>({points,anchors,expressionState,expressionUpdate}),[points,anchors,expressionState,expressionUpdate]);
 data.current=renderData;latest.current=rotation;latestZoom.current=zoom;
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
  const expressionMode=gl.getUniformLocation(program,"u_expression");
  const matrix=gl.getUniformLocation(program,"u_rotation"),size=gl.getUniformLocation(program,"u_size"),zoomLevel=gl.getUniformLocation(program,"u_zoom"),pointScale=gl.getUniformLocation(program,"u_point_scale"),radius=gl.getUniformLocation(program,"u_radius");
  gl.uniform1f(radius,MOON_RADIUS_SCALE);
  gl.uniform1f(gl.getUniformLocation(program,"u_grain_diameter"),MOON_GRAIN_DIAMETER);
  gl.enable(gl.BLEND);gl.blendFuncSeparate(gl.SRC_ALPHA,gl.ONE_MINUS_SRC_ALPHA,gl.ONE,gl.ONE_MINUS_SRC_ALPHA);
  let count=0,stored=null,expressionUploaded=null,uploadedAnchors=null,anchorCount=0,densityScale=1,lost=false,presentationUpdate=null;
  function bindPoints(p,a){
   gl.enableVertexAttribArray(xyz);gl.enableVertexAttribArray(brightness);gl.enableVertexAttribArray(flags);
   gl.bindBuffer(gl.ARRAY_BUFFER,p);gl.vertexAttribPointer(xyz,3,gl.FLOAT,false,12,0);
   gl.bindBuffer(gl.ARRAY_BUFFER,a);gl.vertexAttribPointer(brightness,1,gl.UNSIGNED_BYTE,false,2,0);gl.vertexAttribPointer(flags,1,gl.UNSIGNED_BYTE,false,2,1);
  }
  function draw(){
   if(lost||gl.isContextLost()||!node.clientWidth||!node.clientHeight)return;
   const nativeDpr=window.devicePixelRatio||1,expression=Boolean(data.current?.expressionState);
   const requested=expression?Math.min(3,Math.max(2,nativeDpr)*1.25):Math.min(1.5,nativeDpr);
   const dpr=Math.min(requested,Math.sqrt(4_200_000/Math.max(1,node.clientWidth*node.clientHeight)));
   const w=Math.round(node.clientWidth*dpr),h=Math.round(node.clientHeight*dpr);
   if(node.width!==w||node.height!==h){node.width=w;node.height=h;}
   gl.viewport(0,0,w,h);gl.clearColor(0,0,0,0);gl.clear(gl.COLOR_BUFFER_BIT);
   if(stored!==data.current){stored=data.current;
    if(stored.expressionState){
     const state=stored.expressionState;count=state.positionCount;
     densityScale=Math.min(1,Math.sqrt(10_800/Math.max(10_800,count)));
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
     // The animal overlay shares the renderer and point shader. Its small
     // buffer never replaces or reuploads the immutable million positions.
     if(uploadedAnchors!==stored.anchors){
      uploadedAnchors=stored.anchors;const packed=packLunarPointBuffer([],stored.anchors);
      anchorCount=stored.anchors.length;
      quads?.updateAnchors(stored.anchors);
      gl.bindBuffer(gl.ARRAY_BUFFER,anchorPositions);gl.bufferData(gl.ARRAY_BUFFER,packed.positions,gl.DYNAMIC_DRAW);
      gl.bindBuffer(gl.ARRAY_BUFFER,anchorAttributes);gl.bufferData(gl.ARRAY_BUFFER,packed.attributes,gl.DYNAMIC_DRAW);
     }
    }else{
     const {points,anchors}=stored;count=points.length+anchors.length;
     const packed=packLunarPointBuffer(points,anchors);
     densityScale=Math.min(1,Math.sqrt(10_800/Math.max(10_800,points.length)));
     gl.bindBuffer(gl.ARRAY_BUFFER,positionBuffer);gl.vertexAttribPointer(xyz,3,gl.FLOAT,false,12,0);gl.bufferData(gl.ARRAY_BUFFER,packed.positions,gl.STATIC_DRAW);
     gl.bindBuffer(gl.ARRAY_BUFFER,attributeBuffer);gl.vertexAttribPointer(brightness,1,gl.UNSIGNED_BYTE,false,2,0);gl.vertexAttribPointer(flags,1,gl.UNSIGNED_BYTE,false,2,1);gl.bufferData(gl.ARRAY_BUFFER,packed.attributes,gl.STATIC_DRAW);
     expressionUploaded=null;anchorCount=0;uploadedAnchors=null;
    }
   }
   const rotationMatrix=new Float32Array([[1,0,0],[0,1,0],[0,0,1]].flatMap(v=>rotate(latest.current,v)));
   const zoomValue=Math.max(0.5,Math.min(2,Number(latestZoom.current)||1));
   let instanceCount=0;
   if(expressionUploaded&&quads){instanceCount=quads.draw({rotationMatrix,w,h,radius:MOON_RADIUS_SCALE,zoom:zoomValue});}
   gl.useProgram(program);
   gl.uniformMatrix3fv(matrix,false,rotationMatrix);
   gl.uniform1f(expressionMode,expressionUploaded?1:0);
   gl.uniform1f(size,w);gl.uniform1f(zoomLevel,zoomValue);gl.uniform1f(pointScale,densityScale);
   if(!expressionUploaded||!quads){bindPoints(positionBuffer,attributeBuffer);gl.drawArrays(gl.POINTS,0,count);}
   if(expressionUploaded&&anchorCount&&!quads){bindPoints(anchorPositions,anchorAttributes);gl.drawArrays(gl.POINTS,0,anchorCount);}
   node.dataset.expressionRenderer=expressionUploaded&&quads?"subpixel-quads":"point-fallback";
   node.dataset.expressionInstances=String(instanceCount);
   node.dataset.positionCount=String(count);
   node.dataset.expression=String(Boolean(expressionUploaded));
   node.dataset.renderDpr=dpr.toFixed(2);
   node.dataset.layoutVersion=expressionUploaded?.layoutVersion||"";
   node.dataset.litCount=String(stored?.expressionUpdate?.activeCount||0);
   node.dataset.visibleCount=String(stored?.expressionUpdate?.visibleCount||0);
   node.dataset.enabledCount=String(stored?.expressionUpdate?.enabledCount||0);
   node.dataset.animalCount=String(expressionUploaded?anchorCount:stored?.anchors?.length||0);
   node.dataset.brightnessProfile=stored?.expressionUpdate?.displayProfile||"";
   node.dataset.minDisplayBrightness=String(stored?.expressionUpdate?.minBrightness||0);
   node.dataset.maxDisplayBrightness=String(stored?.expressionUpdate?.maxBrightness||0);
   node.dataset.animalRenderer=expressionUploaded&&quads?"subpixel-quads":"point-fallback";
   node.dataset.animalInstances=String(expressionUploaded&&quads?quads.anchorCount:0);
  }
  renderer.current=draw;const observer=new ResizeObserver(draw);observer.observe(node);
  const detach=bindWebGLContext(node,()=>{lost=true;renderer.current=null;setReady(false);onReady?.(false);},()=>setContextEpoch(value=>value+1));
  draw();setReady(true);onReady?.(true);
  return()=>{observer.disconnect();detach();renderer.current=null;if(!lost){quads?.dispose();gl.deleteBuffer(positionBuffer);gl.deleteBuffer(attributeBuffer);gl.deleteBuffer(anchorPositions);gl.deleteBuffer(anchorAttributes);gl.deleteProgram(program);gl.deleteShader(vs);gl.deleteShader(fs);}};
 },[active,onReady,contextEpoch]);
 useLayoutEffect(()=>{renderer.current?.();},[rotation,zoom,renderData]);
 return <canvas ref={canvas} className={className} width={280} height={280}
 data-ready={ready} aria-hidden="true"/>;
}
