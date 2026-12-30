import { build } from "esbuild";
import { spawn, spawnSync } from "node:child_process";
import { mkdtemp, mkdir, readFile, rm, writeFile } from "node:fs/promises";
import { existsSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { createHash } from "node:crypto";

const frontend = resolve(fileURLToPath(new URL("..", import.meta.url)));
const chrome = process.env.CHROME_BINARY || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
if (!existsSync(chrome)) throw new Error(`Chrome binary not found: ${chrome}`);
const canvasSource = await readFile(join(frontend, "src/moonphase/lunar-point-canvas.jsx"), "utf8");
const fragmentShader = canvasSource.match(/const fragment=`([\s\S]*?)`;/)?.[1];
if (!fragmentShader) throw new Error("Lunar point fragment shader not found");
const glowShaderSha256 = createHash("sha256").update(fragmentShader).digest("hex");
const artifactDir = process.env.E105_ARTIFACT_DIR || join(tmpdir(), "eidos105-chrome-zoom-proof");

const entry = `
import React, {useCallback,useEffect,useState} from "react";
import {createRoot} from "react-dom/client";
import LunarPointCanvas from "../src/moonphase/lunar-point-canvas.jsx";
const glowShaderSha256 = ${JSON.stringify(glowShaderSha256)};
const query = new URLSearchParams(location.search);
const count = Number(query.get("count"));
const activeCount = Number(query.get("active"));
const scenario = query.get("scenario");
const sampleFrames = Number(query.get("frames") || 32);
const anchors = [];
const heap = () => performance.memory?.usedJSHeapSize ?? null;
const heapBeforeData = heap();
function measureCentralSpacing(points, include=()=>true){
  const region=12,cell=.5,bins=new Map(),local=[];
  for(const point of points){
    if(!include(point))continue;
    const [x,y,z]=point.camera;
    const sx=x*120,sy=y*120;
    if(z<=0||sx*sx+sy*sy>region*region)continue;
    const bx=Math.floor(sx/cell),by=Math.floor(sy/cell),key=bx+","+by;
    let bucket=bins.get(key);if(!bucket){bucket=[];bins.set(key,bucket);}
    const sample=[sx,sy,bx,by];bucket.push(sample);local.push(sample);
  }
  const distances=[];
  for(const [x,y,bx,by] of local){
    let best=Infinity;
    for(let dx=-12;dx<=12;dx++)for(let dy=-12;dy<=12;dy++){
      for(const other of bins.get((bx+dx)+","+(by+dy))||[]){
        const d=Math.hypot(x-other[0],y-other[1]);if(d>0&&d<best)best=d;
      }
    }
    if(Number.isFinite(best))distances.push(best);
  }
  distances.sort((a,b)=>a-b);
  const pct=p=>distances[Math.min(distances.length-1,Math.floor((distances.length-1)*p))]??null;
  return {regionRadiusPx:region,samples:distances.length,medianNearestPx:pct(.5),p95NearestPx:pct(.95)};
}
const points = Array.from({length:count},(_,i)=>{
  if(i===0)return {camera:[0,0,1],brightness:67,emphasized:true,decor:0};
  const y = 1 - 2*(i+0.5)/count;
  const r = Math.sqrt(Math.max(0,1-y*y));
  const a = i * 2.399963229728653;
  const on = activeCount > 0 && (i === 0 || Math.floor(i*activeCount/count) > Math.floor((i-1)*activeCount/count));
  return {camera:[r*Math.cos(a),y,r*Math.sin(a)],brightness:on?67:0,emphasized:on,decor:0};
});
const centralSpacing = measureCentralSpacing(points);
const activeSpacing = measureCentralSpacing(points, point => point.emphasized && point.brightness > 0);
window.gc?.();
const heapAfterData = heap();
const drawSamples=[], frameIntervals=[], gpuSamples=[], gpuQueries=[], zoomSamples=[];
let lastRaf=null, drawCount=0, bufferBytes=0, bufferMs=0, finishMs=0, gpuRenderer="unknown", timerAvailable=false, queryCount=0, ready=false;
const proto=WebGLRenderingContext.prototype;
const originalBufferData=proto.bufferData;
proto.bufferData=function(target,data,usage){
  const start=performance.now();
  const result=originalBufferData.call(this,target,data,usage);
  if(data?.byteLength){bufferBytes+=data.byteLength;bufferMs+=performance.now()-start;}
  return result;
};
const originalDraw=proto.drawArrays;
proto.drawArrays=function(mode,first,n){
  if(gpuRenderer==="unknown"){
    const info=this.getExtension("WEBGL_debug_renderer_info");
    if(info)gpuRenderer=this.getParameter(info.UNMASKED_RENDERER_WEBGL)||"unknown";
    const ext=this.getExtension("EXT_disjoint_timer_query");
    if(ext)timerAvailable=true;
  }
  const ext=this.getExtension("EXT_disjoint_timer_query");
  let q=null;
  if(ext&&queryCount<12){q=ext.createQueryEXT();ext.beginQueryEXT(ext.TIME_ELAPSED_EXT,q);}
  const t=performance.now();
  const result=originalDraw.call(this,mode,first,n);
  const ms=performance.now()-t;
  drawCount++;
  if(drawCount>1)drawSamples.push(ms);
  if(q){ext.endQueryEXT(ext.TIME_ELAPSED_EXT);gpuQueries.push({ext,q});queryCount++;}
  return result;
};
function App(){
  const [rotation,setRotation]=useState([1,0,0,0]),[zoom,setZoom]=useState(1);
  const onReady=useCallback(value=>{ready ||= value;},[]);
  window.__e105SetView=(nextZoom,angle=0)=>{setZoom(nextZoom);setRotation([Math.cos(angle/2),0,Math.sin(angle/2),0]);};
  useEffect(()=>{
    let n=0;
    const tick=ts=>{
      if(lastRaf!==null)frameIntervals.push(ts-lastRaf);
      lastRaf=ts;
      n++;
      setRotation([Math.cos(n*.004),0,Math.sin(n*.004),0]);
      const nextZoom=1.125+0.125*Math.sin(n*2*Math.PI/sampleFrames);
      zoomSamples.push(nextZoom);setZoom(nextZoom);
      if(n<sampleFrames+2)requestAnimationFrame(tick);
      else requestAnimationFrame(()=>{
        const gl=document.querySelector("canvas").getContext("webgl");
        const t=performance.now();gl.finish();finishMs=performance.now()-t;
        for(const {ext,q} of gpuQueries){if(ext.getQueryObjectEXT(q,ext.QUERY_RESULT_AVAILABLE_EXT)){const disjoint=gl.getParameter(ext.GPU_DISJOINT_EXT);if(!disjoint)gpuSamples.push(ext.getQueryObjectEXT(q,ext.QUERY_RESULT_EXT)/1e6);ext.deleteQueryEXT(q);}}
        const heapAfterUpload=heap();
        window.gc?.();
        const heapAfterGc=heap();
        const percentile=(a,p)=>{const s=[...a].sort((x,y)=>x-y);return s.length?s[Math.min(s.length-1,Math.floor((s.length-1)*p))]:null;};
        const round=x=>x==null?null:+x.toFixed(4);
        const pointScale=Math.min(1,Math.sqrt(10800/Math.max(10800,count)));
        const activeDensityScale=Math.min(1,Math.sqrt(10800/Math.max(10800,activeCount)));
        const activeScale=Math.sqrt(pointScale*activeDensityScale);
        const requestedActivePointDiameterPx=8*activeScale;
        const pointSizeRange=[...gl.getParameter(gl.ALIASED_POINT_SIZE_RANGE)];
        const activeFragmentRadiusScale=activeScale*8/Math.max(pointSizeRange[0],requestedActivePointDiameterPx);
        const result={scenario,count,activeCount,ready,gpuRenderer,timerAvailable,pointSizeRange,centralSpacing,activeSpacing,pointScale,activeScale,unlitAreaScale:pointScale*pointScale,activeFragmentRadiusScale,requestedActivePointDiameterPx,requestedDiameterOverSpacing:activeSpacing.medianNearestPx?round(requestedActivePointDiameterPx/activeSpacing.medianNearestPx):null,bufferBytes,bufferUploadMs:round(bufferMs),heapBeforeData,heapAfterData,heapAfterUpload,heapAfterGc,drawCalls:drawCount,drawSubmitMedianMs:round(percentile(drawSamples,.5)),drawSubmitP95Ms:round(percentile(drawSamples,.95)),rafMedianMs:round(percentile(frameIntervals.slice(2),.5)),rafP95Ms:round(percentile(frameIntervals,.95)),rafMaxMs:round(percentile(frameIntervals,1)),gpuMedianMs:round(percentile(gpuSamples,.5)),gpuP95Ms:round(percentile(gpuSamples,.95)),gpuSampleCount:gpuSamples.length,finishMs:round(finishMs),rotationSamples:n,zoomMin:round(Math.min(...zoomSamples)),zoomMax:round(Math.max(...zoomSamples)),glowShaderSha256};
        const out=document.getElementById("result");out.textContent=JSON.stringify(result);document.body.dataset.done="true";
      });
    };
    requestAnimationFrame(tick);
  },[]);
  return React.createElement(LunarPointCanvas,{rotation,zoom,active:true,points,anchors,onReady,className:"bench"});
}
createRoot(document.getElementById("root")).render(React.createElement(App));
`;

const bundle = await build({
  stdin: { contents: entry, resolveDir: join(frontend, "perf"), sourcefile: "benchmark-entry.jsx", loader: "jsx" },
  absWorkingDir: frontend,
  bundle: true,
  write: false,
  format: "iife",
  platform: "browser",
  target: ["chrome120"],
  jsx: "automatic",
});
const dir = await mkdtemp(join(tmpdir(), "eidos-v09-gpu-"));
const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
async function stopChrome(proc){
  if(proc.exitCode!==null||proc.signalCode!==null)return;
  const done=new Promise(resolve=>proc.once("exit",resolve));
  proc.kill("SIGTERM");
  if(await Promise.race([done.then(()=>true),sleep(2000).then(()=>false)]))return;
  proc.kill("SIGKILL");
  await done;
}
async function runCase(spec){
  const profile=join(dir,`profile-${spec.scenario}`);
  await mkdir(profile,{recursive:true});
  const proc=spawn(chrome,["--headless=new","--no-sandbox","--disable-dev-shm-usage","--disable-background-timer-throttling","--disable-renderer-backgrounding","--enable-precise-memory-info","--js-flags=--expose-gc","--enable-webgl","--enable-unsafe-swiftshader","--allow-file-access-from-files","--remote-allow-origins=*","--remote-debugging-port=0",`--user-data-dir=${profile}`,"about:blank"],{stdio:"ignore"});
  let socket=null;
  try{
    const activeFile=join(profile,"DevToolsActivePort");let port="";
    for(let i=0;i<100&&!port;i++){try{port=(await readFile(activeFile,"utf8")).split("\n")[0];}catch{}if(!port)await sleep(50);}
    if(!port)throw new Error("Chrome DevTools endpoint did not become available");
    const targets=await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
    const target=targets.find(t=>t.type==="page");
    socket=new WebSocket(target.webSocketDebuggerUrl);
    await new Promise((ok,fail)=>{socket.addEventListener("open",ok,{once:true});socket.addEventListener("error",fail,{once:true});});
    let nextId=0;const pending=new Map();
    socket.addEventListener("message",event=>{const m=JSON.parse(event.data);if(m.id&&pending.has(m.id)){const p=pending.get(m.id);pending.delete(m.id);m.error?p.reject(new Error(m.error.message)):p.resolve(m.result);}});
    const call=(method,params={})=>new Promise((resolve,reject)=>{const id=++nextId;pending.set(id,{resolve,reject});socket.send(JSON.stringify({id,method,params}));});
    await call("Page.enable");await call("Runtime.enable");
    const frames=spec.frames||32;
    const url=`file://${join(dir,"index.html")}?scenario=${spec.scenario}&count=${spec.count}&active=${spec.active}&frames=${frames}`;
    await call("Page.navigate",{url});
    const end=Date.now()+Math.max(30000,frames*40);
    while(Date.now()<end){
      const r=await call("Runtime.evaluate",{expression:`document.body?.dataset.done==="true"?document.querySelector("#result")?.textContent:null`,returnByValue:true});
      if(r.result.value){
        const result=JSON.parse(r.result.value);
        if(result.ready){
          await mkdir(artifactDir,{recursive:true});
          const capture=async(label,zoom,angle)=>{
            await call("Runtime.evaluate",{expression:`window.__e105SetView(${zoom},${angle})`});
            await call("Runtime.evaluate",{expression:"new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))",awaitPromise:true,returnByValue:true});
            const shot=await call("Page.captureScreenshot",{format:"png",fromSurface:true,captureBeyondViewport:false,clip:{x:0,y:0,width:280,height:280,scale:1}});
            const path=join(artifactDir,`${spec.scenario}-${label}.png`);
            const bytes=Buffer.from(shot.data,"base64");
            await writeFile(path,bytes);
            return {path,sha256:createHash("sha256").update(bytes).digest("hex"),bytes:bytes.length};
          };
          const baseline=await capture("baseline",1,0);
          const zoomed=await capture("zoom-rotation",1.25,1.1);
          result.glowProof={fragmentShaderSha256:glowShaderSha256,baseline,zoomed,distinctRenderedFrames:baseline.sha256!==zoomed.sha256};
        }
        return result;
      }
      await sleep(30);
    }
    throw new Error(`${spec.scenario} timed out with ready=${await call("Runtime.evaluate",{expression:"document.querySelector('canvas')?.dataset.ready",returnByValue:true})}`);
  }finally{
    try{socket?.close();}catch{}
    await stopChrome(proc);
  }
}

try{
  await writeFile(join(dir,"app.js"),bundle.outputFiles[0].contents);
  await writeFile(join(dir,"index.html"),'<meta charset="utf-8"><style>html,body,#root{margin:0;width:100%;height:100%}.bench{display:block;width:280px;height:280px}</style><div id="root"></div><pre id="result"></pre><script>window.onerror=(m,s,l,c,e)=>{document.querySelector("#result").textContent=JSON.stringify({m,s,l,c,e:String(e),stack:e?.stack});document.body.dataset.done="error"};</script><script src="app.js"></script>');
  const specs=[
    {scenario:"centers-10800",count:10_800,active:10_800},
    {scenario:"sparse-stress-1080000",count:1_080_000,active:10_800},
    {scenario:"active-1080000",count:1_080_000,active:1_080_000},
  ];
  const profileFrames=Number(process.env.E105_PROFILE_FRAMES)
    || (Number(process.env.E105_PROFILE_SECONDS)*60) || 32;
  const results=[];
  for(const spec of specs){
    if(process.env.E105_PROFILE_SCENARIO&&process.env.E105_PROFILE_SCENARIO!==spec.scenario)continue;
    try{results.push(await runCase({...spec,frames:profileFrames}));}
    catch(error){results.push({scenario:spec.scenario,error:error.message});}
  }
  const simulator=spawnSync("xcrun",["simctl","list","devices","available"],{encoding:"utf8",timeout:10000});
  console.log(JSON.stringify({
    chrome:spawnSync(chrome,["--version"],{encoding:"utf8"}).stdout.trim(),
    safariInstalled:existsSync("/Applications/Safari.app"),
    safariDriver:existsSync("/usr/bin/safaridriver"),
    iphoneSimulatorCommandAvailable:simulator.status===0,
    iphoneSimulatorError:simulator.status===0?null:(simulator.stderr||simulator.error?.message||"xcrun simctl unavailable").trim(),
    availableIphoneSimulators:(simulator.stdout||"").split("\n").filter(line=>/iPhone/i.test(line)),
    results,
  },null,2));
}finally{await rm(dir,{recursive:true,force:true});}
