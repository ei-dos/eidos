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
const artifactDir = process.env.E105_ARTIFACT_DIR || join(tmpdir(), "eidos110-chrome-quality-proof");

const bundle = await build({
  entryPoints: [join(frontend, "perf/v09-renderer-entry.jsx")],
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
  const profile=join(dir,`profile-${spec.quality}-${spec.scenario}`);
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
    await call("Emulation.setDeviceMetricsOverride",{width:280,height:280,deviceScaleFactor:spec.deviceScaleFactor,mobile:false});
    const url=`file://${join(dir,"index.html")}?scenario=${spec.scenario}&active=${spec.active}&quality=${spec.quality}&frames=${frames}&shader=${glowShaderSha256}`;
    await call("Page.navigate",{url});
    const end=Date.now()+Math.max(30000,frames*40);
    while(Date.now()<end){
      const r=await call("Runtime.evaluate",{expression:`document.body?.dataset.done==="true"?document.querySelector("#result")?.textContent:null`,returnByValue:true});
      if(r.result.value){
        const result=JSON.parse(r.result.value);
        if(result.ready){
          await mkdir(artifactDir,{recursive:true});
          const capture=async(label,zoom,angle)=>{
            await call("Runtime.evaluate",{expression:`window.__e110SetView(${zoom},${angle})`});
            await call("Runtime.evaluate",{expression:"new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))",awaitPromise:true,returnByValue:true});
            const shot=await call("Page.captureScreenshot",{format:"png",fromSurface:true,captureBeyondViewport:false,clip:{x:0,y:0,width:280,height:280,scale:1}});
            const path=join(artifactDir,`${spec.quality}-${spec.scenario}-${label}.png`);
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
    {scenario:"sparse-stress-1080000",active:10_800},
    {scenario:"active-1080000",active:1_080_000},
  ];
  const profileFrames=Number(process.env.E105_PROFILE_FRAMES)
    || (Number(process.env.E105_PROFILE_SECONDS)*60) || 120;
  const qualityModes=process.env.E105_PROFILE_MODE?[process.env.E105_PROFILE_MODE]:["auto","high"];
  const deviceScaleFactor=Number(process.env.E105_DEVICE_SCALE)||2;
  const results=[];
  for(const quality of qualityModes)for(const spec of specs){
    if(process.env.E105_PROFILE_SCENARIO&&process.env.E105_PROFILE_SCENARIO!==spec.scenario)continue;
    try{results.push(await runCase({...spec,quality,deviceScaleFactor,frames:profileFrames}));}
    catch(error){results.push({scenario:spec.scenario,quality,error:error.message});}
  }
  let failure=results.find(result=>result.error||!result.ready||result.positionCount!==1_080_000||result.activeCount!==result.requestedActiveCount||result.expressionInstances!==result.requestedActiveCount||result.drawCallsPerFrame<1);
  if(!failure)for(const spec of specs){
    if(process.env.E105_PROFILE_SCENARIO&&process.env.E105_PROFILE_SCENARIO!==spec.scenario)continue;
    const auto=results.find(result=>result.scenario===spec.scenario&&result.quality==="auto");
    const high=results.find(result=>result.scenario===spec.scenario&&result.quality==="high");
    if(auto&&high&&high.renderDpr<=auto.renderDpr){failure={scenario:spec.scenario,error:"High DPR did not exceed Auto DPR"};break;}
  }
  console.log(JSON.stringify({
    chrome:spawnSync(chrome,["--version"],{encoding:"utf8"}).stdout.trim(),
    rendererMode:"headless Chrome; WebGL renderer reported per scenario; device scale factor is emulated",
    results,
  },null,2));
  if(failure)process.exitCode=1;
}finally{await rm(dir,{recursive:true,force:true});}
