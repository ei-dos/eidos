import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdtemp,readFile,writeFile,rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {pathToFileURL} from 'node:url';
import {execFile} from 'node:child_process';
import {promisify} from 'node:util';
import {LUNAR_GOLD_GLSL,LUNAR_WHITE_GLSL,LUNAR_DIM_GLSL} from '../src/moonphase/lunar-light-palette.js';
import {lunarGrainDiameterPx} from '../src/moonphase/projection-style.js';
const run=promisify(execFile);
test('approved expression shader compiles, draws and preserves smooth subpixel energy', {skip:process.env.EIDOS_LUNAR_WEBGL_TEST!=='1'}, async()=>{
 const dir=await mkdtemp(join(tmpdir(),'eidos-lunar-webgl-'));
 try{
  const source=await readFile(new URL('../src/moonphase/expression-quad-renderer.js',import.meta.url),'utf8');
  const palette=Object.entries({LUNAR_GOLD_GLSL,LUNAR_WHITE_GLSL,LUNAR_DIM_GLSL}).map(([key,value])=>`const ${key}=${JSON.stringify(value)};`).join('\n');
  const fallbackSource=await readFile(new URL("../src/moonphase/lunar-point-canvas.jsx",import.meta.url),"utf8");
  const fallbackShaders=[...fallbackSource.matchAll(/const (vertex|fragment)=`([\s\S]*?)`;/g)].map(m=>m[2].replaceAll("${LUNAR_GOLD_GLSL}",LUNAR_GOLD_GLSL).replaceAll("${LUNAR_WHITE_GLSL}",LUNAR_WHITE_GLSL));
  const program=palette+'\n'+lunarGrainDiameterPx.toString()+'\n'+source.replace(/^import[^\n]*\n/gm,'').replace('export function','function');
  const html=`<!doctype html><canvas id="moon" width="1024" height="1024"></canvas><pre id="result">pending</pre><script>${program}
  try {
   const canvas=document.querySelector('canvas'),gl=canvas.getContext('webgl',{alpha:true,preserveDrawingBuffer:true});
   if(!gl)throw Error('WebGL unavailable');
   const fallback=gl.createProgram();const fallbackShaders=${JSON.stringify(fallbackShaders)};
   for(const [index,code] of fallbackShaders.entries()){const shader=gl.createShader(index===0?gl.VERTEX_SHADER:gl.FRAGMENT_SHADER);gl.shaderSource(shader,code);gl.compileShader(shader);if(!gl.getShaderParameter(shader,gl.COMPILE_STATUS))throw Error('Fallback compile: '+gl.getShaderInfoLog(shader));gl.attachShader(fallback,shader);}
   gl.linkProgram(fallback);if(!gl.getProgramParameter(fallback,gl.LINK_STATUS))throw Error('Fallback link: '+gl.getProgramInfoLog(fallback));gl.deleteProgram(fallback);
   const renderer=createExpressionQuadRenderer(gl);if(!renderer)throw Error('expression shader or instancing unavailable');
   const w=canvas.width,h=canvas.height,pixels=new Uint8Array(12*12*4),values=[];
   gl.viewport(0,0,w,h);gl.enable(gl.BLEND);gl.blendFuncSeparate(gl.SRC_ALPHA,gl.ONE_MINUS_SRC_ALPHA,gl.ONE,gl.ONE_MINUS_SRC_ALPHA);
   const rotationMatrix=new Float32Array([1,0,0,0,1,0,0,0,1]);
   for(let i=0;i<12;i++){
    const x=i/12*2/w;
    renderer.update({positionCount:1,positions:new Float32Array([x,x,1]),active:new Uint8Array([100,1])});
    gl.clearColor(0,0,0,0);gl.clear(gl.COLOR_BUFFER_BIT);
    if(renderer.draw({rotationMatrix,w,h,radius:1,zoom:1})!==1)throw Error('instance count');
    gl.readPixels(w/2-6,h/2-6,12,12,gl.RGBA,gl.UNSIGNED_BYTE,pixels);
    let energy=0;for(let j=3;j<pixels.length;j+=4)energy+=pixels[j];values.push(energy);
    if(gl.getError()!==gl.NO_ERROR)throw Error('WebGL draw error');
   }
   renderer.clearExpressions();
   renderer.updateAnchors([{camera:[0,0,1],light:1,on:1,decor:1}]);
   const anchorEnergy=()=>{gl.clear(gl.COLOR_BUFFER_BIT);if(renderer.draw({rotationMatrix,w,h,radius:1,zoom:1})!==0||renderer.anchorCount!==1)throw Error('anchor-only instance count');gl.readPixels(w/2-6,h/2-6,12,12,gl.RGBA,gl.UNSIGNED_BYTE,pixels);let e=0;for(let j=3;j<pixels.length;j+=4)e+=pixels[j];if(gl.getError()!==gl.NO_ERROR)throw Error('anchor-only draw error');return e;};
   const animal=anchorEnergy();
   renderer.updateAnchors([{camera:[0,0,1],light:.17,on:0,decor:1}]);const muted=anchorEnergy();
   renderer.dispose();document.querySelector('#result').textContent=JSON.stringify({ok:true,values,animal,muted});
  }catch(e){document.querySelector('#result').textContent=JSON.stringify({ok:false,error:String(e)});}
  </script>`;
  const file=join(dir,'test.html');await writeFile(file,html);
  const chrome=process.env.CHROME_PATH||'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
  const {stdout}=await run(chrome,['--headless','--disable-background-networking','--no-first-run','--use-angle=swiftshader','--enable-unsafe-swiftshader','--user-data-dir='+join(dir,'profile'),'--dump-dom',pathToFileURL(file).href],{timeout:25000,maxBuffer:2_000_000});
  const raw=stdout.match(/<pre id="result">([^<]+)<\/pre>/)?.[1];assert.ok(raw,'shader result');const result=JSON.parse(raw);assert.equal(result.ok,true,result.error);
  assert.ok(result.values.every(v=>v>0));assert.ok(Math.abs(result.animal-result.values[0])<=1,JSON.stringify(result));assert.ok(result.muted>0&&result.muted<result.animal,JSON.stringify(result));const average=result.values.reduce((a,b)=>a+b,0)/result.values.length;
  assert.ok((Math.max(...result.values)-Math.min(...result.values))/average<.15,JSON.stringify(result));
  console.log('Subpixel energy',result.values);
 }finally{await rm(dir,{recursive:true,force:true});}
});
