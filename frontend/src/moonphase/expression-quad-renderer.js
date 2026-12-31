import {LUNAR_GOLD_GLSL,LUNAR_WHITE_GLSL} from "./lunar-light-palette.js";
import {lunarGrainDiameterPx} from "./projection-style.js";
// Continuous subpixel placement; draw only actual enabled expression cells.
// GL_POINTS can round raster centers, causing rotating high-density moire.
export function createExpressionQuadRenderer(gl){
 const inst=gl.getExtension("ANGLE_instanced_arrays");
 if(!inst)return null;
 const vs=`
 attribute vec2 a_corner;
 attribute vec3 a_position;
 attribute float a_intensity;
 attribute float a_white;
 attribute vec2 a_offset;
 uniform float u_anchor;
 uniform mat3 u_rotation;
 uniform vec2 u_viewport;
 uniform float u_radius;
 uniform float u_zoom;
 uniform mediump float u_diameter;
 varying vec2 v_corner;
 varying float v_intensity;
 varying float v_white;
 void main(){
  vec3 p=u_rotation*a_position;
  vec2 center=(p.xy+a_offset*u_anchor)*u_radius*u_zoom;
  vec2 offset=a_corner*(u_diameter+1.0)/u_viewport;
  gl_Position=p.z>0.0?vec4(center+offset,0.0,1.0):vec4(2.0,2.0,0.0,1.0);
  v_corner=a_corner*(u_diameter+1.0)/u_diameter;
  v_intensity=a_intensity/100.0*mix(1.0,clamp(p.z*3.0,0.0,1.0),u_anchor);
  v_white=a_white;
 }
 `;
 const fs=`
 #ifdef GL_FRAGMENT_PRECISION_HIGH
 precision highp float;
 #else
 precision mediump float;
 #endif
 uniform mediump float u_diameter;
 varying vec2 v_corner;
 varying float v_intensity;
 varying float v_white;
 void main(){
  // Average the four quarter-pixel positions of the unchanged radial kernel.
  // A pixel's area stays continuous when a rotating grain crosses its boundary.
  float d=.5/u_diameter;
  vec4 r=vec4(length(v_corner+vec2(-d,-d)),length(v_corner+vec2(d,-d)),length(v_corner+vec2(-d,d)),length(v_corner+vec2(d,d)));
  vec4 coverage=1.0-smoothstep(.48,1.0,r);
  float edge=dot(coverage,vec4(.25));
  if(edge<=0.0)discard;
  float core=dot(coverage*(1.0-smoothstep(.23,.34,r)),vec4(.25))/edge;
  vec3 white=${LUNAR_WHITE_GLSL};
  gl_FragColor=vec4(mix(${LUNAR_GOLD_GLSL},white,v_white),v_intensity*edge);
 }
 `;
 function compile(type,source){
  let s=gl.createShader(type);gl.shaderSource(s,source);gl.compileShader(s);
  if(!gl.getShaderParameter(s,gl.COMPILE_STATUS)){gl.deleteShader(s);return null;}return s;
 }
 const vertex=compile(gl.VERTEX_SHADER,vs),fragment=compile(gl.FRAGMENT_SHADER,fs);
 if(!vertex||!fragment){if(vertex)gl.deleteShader(vertex);if(fragment)gl.deleteShader(fragment);return null;}
 const program=gl.createProgram();gl.attachShader(program,vertex);gl.attachShader(program,fragment);gl.linkProgram(program);
 if(!gl.getProgramParameter(program,gl.LINK_STATUS)){gl.deleteProgram(program);gl.deleteShader(vertex);gl.deleteShader(fragment);return null;}
 const cornerBuffer=gl.createBuffer(),xyz=gl.createBuffer(),intensity=gl.createBuffer(),anchorXYZ=gl.createBuffer(),anchorIntensity=gl.createBuffer(),anchorWhite=gl.createBuffer(),anchorOffset=gl.createBuffer();
 gl.bindBuffer(gl.ARRAY_BUFFER,cornerBuffer);gl.bufferData(gl.ARRAY_BUFFER,new Float32Array([-1,-1,1,-1,-1,1,-1,1,1,-1,1,1]),gl.STATIC_DRAW);
 const corner=gl.getAttribLocation(program,"a_corner"),position=gl.getAttribLocation(program,"a_position"),light=gl.getAttribLocation(program,"a_intensity"),whiteMode=gl.getAttribLocation(program,"a_white"),anchorMode=gl.getUniformLocation(program,"u_anchor"),offsetMode=gl.getAttribLocation(program,"a_offset");
 const rotation=gl.getUniformLocation(program,"u_rotation"),viewport=gl.getUniformLocation(program,"u_viewport"),rad=gl.getUniformLocation(program,"u_radius"),zoomLevel=gl.getUniformLocation(program,"u_zoom"),diameter=gl.getUniformLocation(program,"u_diameter");
 let count=0,anchorCount=0;
 function update(state){
  count=0;
  for(let i=0;i<state.positionCount;i++)if(state.active[i*2]>0&&(state.active[i*2+1]&1))count++;
  const p=new Float32Array(count*3),b=new Uint8Array(count);
  let j=0;
  for(let i=0;i<state.positionCount;i++)if(state.active[i*2]>0&&(state.active[i*2+1]&1)){
   p[j*3]=state.positions[i*3];p[j*3+1]=state.positions[i*3+1];p[j*3+2]=state.positions[i*3+2];b[j]=state.active[i*2];j++;
  }
  gl.bindBuffer(gl.ARRAY_BUFFER,xyz);gl.bufferData(gl.ARRAY_BUFFER,p,gl.DYNAMIC_DRAW);
  gl.bindBuffer(gl.ARRAY_BUFFER,intensity);gl.bufferData(gl.ARRAY_BUFFER,b,gl.DYNAMIC_DRAW);
 }
 function clearExpressions(){count=0;}
 function updateAnchors(anchors){
  anchorCount=anchors.length;
  const p=new Float32Array(anchorCount*3),b=new Uint8Array(anchorCount),white=new Uint8Array(anchorCount),offset=new Float32Array(anchorCount*2);
  for(let i=0;i<anchorCount;i++){
   const a=anchors[i];p.set(a.camera,i*3);offset.set(a.screenOffset??[0,0],i*2);
   // Preserve the previously approved animal opacity transfer, while using
   // exactly the same grain geometry and radial coverage as expression cells.
   const alpha=Math.max(0,Math.min(1,a.light));
   b[i]=Math.round(100*(a.on===0?alpha:Math.sqrt(alpha)));
   white[i]=(a.on===0||a.decor===2)?1:0;
  }
  for(const [buffer,data] of [[anchorXYZ,p],[anchorIntensity,b],[anchorWhite,white],[anchorOffset,offset]]){
   gl.bindBuffer(gl.ARRAY_BUFFER,buffer);gl.bufferData(gl.ARRAY_BUFFER,data,gl.DYNAMIC_DRAW);
  }
 }
 function bind(loc,buffer,size,type,divisor){
  gl.enableVertexAttribArray(loc);gl.bindBuffer(gl.ARRAY_BUFFER,buffer);gl.vertexAttribPointer(loc,size,type,false,0,0);inst.vertexAttribDivisorANGLE(loc,divisor);
 }
 function draw({rotationMatrix,w,h,radius,zoom}){
  gl.useProgram(program);
  bind(corner,cornerBuffer,2,gl.FLOAT,0);
  gl.uniformMatrix3fv(rotation,false,rotationMatrix);gl.uniform2f(viewport,w,h);gl.uniform1f(rad,radius);gl.uniform1f(zoomLevel,zoom);
  gl.uniform1f(diameter,lunarGrainDiameterPx(w,radius));
  gl.disableVertexAttribArray(whiteMode);gl.vertexAttrib1f(whiteMode,0);
  gl.disableVertexAttribArray(offsetMode);gl.vertexAttrib2f(offsetMode,0,0);
  gl.uniform1f(anchorMode,0);
  if(count){bind(position,xyz,3,gl.FLOAT,1);bind(light,intensity,1,gl.UNSIGNED_BYTE,1);inst.drawArraysInstancedANGLE(gl.TRIANGLES,0,6,count);}
  if(anchorCount){
   bind(position,anchorXYZ,3,gl.FLOAT,1);bind(light,anchorIntensity,1,gl.UNSIGNED_BYTE,1);bind(whiteMode,anchorWhite,1,gl.UNSIGNED_BYTE,1);bind(offsetMode,anchorOffset,2,gl.FLOAT,1);
   gl.uniform1f(anchorMode,1);inst.drawArraysInstancedANGLE(gl.TRIANGLES,0,6,anchorCount);
  }
  for(const loc of [corner,position,light,whiteMode,offsetMode]){inst.vertexAttribDivisorANGLE(loc,0);gl.disableVertexAttribArray(loc);}
  return count;
 }
 function dispose(){gl.deleteBuffer(cornerBuffer);gl.deleteBuffer(xyz);gl.deleteBuffer(intensity);gl.deleteBuffer(anchorXYZ);gl.deleteBuffer(anchorIntensity);gl.deleteBuffer(anchorWhite);gl.deleteBuffer(anchorOffset);gl.deleteProgram(program);gl.deleteShader(vertex);gl.deleteShader(fragment);}
 return {update,clearExpressions,updateAnchors,draw,dispose,get anchorCount(){return anchorCount;}};
}
