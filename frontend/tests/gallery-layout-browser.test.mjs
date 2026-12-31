import test from "node:test";
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { spawn } from "node:child_process";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, extname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const enabled = process.env.EIDOS_GALLERY_BROWSER_TEST === "1";
const sleep = ms => new Promise(r => setTimeout(r, ms));
async function until(fn, label) {
  for (let i=0;i<80;i++) { const result=await fn().catch(()=>null); if(result)return result; await sleep(100); }
  throw new Error("Timed out: " + label);
}
test("isolated six-state gallery uses identical header and stage geometry", {skip: !enabled}, async () => {
  const dist=fileURLToPath(new URL("../dist",import.meta.url));
  const manifest=JSON.parse(await readFile(new URL("../../src/eidos/moonphase/expression-layout-draft.json",import.meta.url),"utf8"));
  const replayStart="2026-01-01T00:00:00Z",replayEnd="2026-01-16T00:00:00Z";
  const first={meaning_id:manifest.meaning_ids[0],active_count:25,brightness:50,evidence_count:1};
  const final={...first,active_count:58,evidence_count:2};
  const gpuFixture=process.env.EIDOS_GALLERY_GPU_TEST==="1";
  const approvedCatalog=gpuFixture?JSON.parse(await readFile(new URL("../../src/eidos/moonphase/geometry-approved.json",import.meta.url),"utf8")):null;
  const geometryFixture=approvedCatalog?{status:"approved",geometry_version:approvedCatalog.geometry_version,map_version:approvedCatalog.source_map_version,slots:approvedCatalog.rows.map(row=>({slot_id:row.production_id,axis_id:row.axis_id,coordinates:row.coordinates}))}:null;
  const replaySnapshot={status:"ready",crosswalk_version:"pdm-crosswalk:approved-catalog-semantic:v2",selection_generation:42,journey_choice:"fixture-choice",start_utc:replayStart,end_utc:replayEnd,cell_states:[],profiles:[],expression:{layout_version:manifest.version,current:[final]}};
  if(geometryFixture){replaySnapshot.geometry_version=geometryFixture.geometry_version;replaySnapshot.map_version=geometryFixture.map_version;const slot=geometryFixture.slots.find(s=>s.slot_id===first.meaning_id)||geometryFixture.slots[0];replaySnapshot.cell_states=[{slot_id:slot.slot_id,coordinates:slot.coordinates,observation_count:1,frequency:1}];}
  let replayRequests=0;let journeyDelay=0;let currentRequests=0;let searchRequest=null;let deletionConfirmRequests=0;let fixtureSession=false;let fixtureLogoutFails=false;let fixtureMode="error";
  const replayResponse={selection_generation:42,start_utc:replayStart,end_utc:replayEnd,expression:{layout_version:manifest.version,frames:[{source_time_utc:"2026-01-04T00:00:00Z",current:[first],final:false},{source_time_utc:null,current:[final],final:true}]}};
  const profile=await mkdtemp(join(tmpdir(),"eidos-gallery-layout-"));
  const browserPath=process.env.CHROME_PATH || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
  const server=createServer(async(req,res)=>{
    const path=new URL(req.url,"http://127.0.0.1").pathname;
    // The fixture never contacts the real API/DB or reads any user records.
    if(path.startsWith("/v1/")){
      if(path==="/v1/session/login"){fixtureSession=true;return res.writeHead(204).end();}
      if(path==="/v1/session/me")return res.writeHead(fixtureSession?200:401,{"content-type":"application/json"}).end(JSON.stringify(fixtureSession?{role:"user",user_id:"layout-fixture",profile_id:"fixture"}:{detail:"unauthorized"}));
      if(path==="/v1/moonphase/journey"){replayRequests++;if(journeyDelay)await sleep(journeyDelay);return res.writeHead(200,{"content-type":"application/json"}).end(JSON.stringify(replayResponse));}
      if(path==="/v1/session/logout"){if(fixtureLogoutFails)return res.writeHead(503).end();fixtureSession=false;return res.writeHead(204).end();}
      if(path==="/v1/evidence/options"){
        await sleep(600);
        if(fixtureMode==="error")return res.writeHead(503,{"content-type":"application/json"}).end(JSON.stringify({detail:"fixture unavailable"}));
        return res.writeHead(200,{"content-type":"application/json"}).end(JSON.stringify({selection_generation:42,conversations:fixtureMode==="empty"?[]:[{choice:1,label:"Conversation 1",time_options:[{label:"Any time",start_utc:null,end_utc:null},{label:"2026-01-01",start_utc:"2026-01-01T00:00:00Z",end_utc:"2026-01-02T00:00:00Z"}]}]}));
      }
      if(path==="/v1/moonphase/geometry"&&geometryFixture)return res.writeHead(200,{"content-type":"application/json"}).end(JSON.stringify(geometryFixture));
      if(path==="/v1/moonphase/current"){currentRequests++;return res.writeHead(200,{"content-type":"application/json"}).end(JSON.stringify(replaySnapshot));}
      if(path==="/v1/pilot/deletion/all-data/preview")return res.writeHead(200,{"content-type":"application/json"}).end(JSON.stringify({file_count:2,import_count:1,confirmation_generation:7}));
      if(path==="/v1/pilot/deletion/all-data/confirm"){deletionConfirmRequests++;return res.writeHead(204).end();}
      if(path==="/v1/evidence/search"){let body="";for await(const chunk of req)body+=chunk;searchRequest=JSON.parse(body);return res.writeHead(200,{"content-type":"application/json"}).end(JSON.stringify({decision:"abstain",matches:[]}));}
      const payload=path==="/v1/pilot/deletion/files"?{files:[]}:{};
      return res.writeHead(path==="/v1/moonphase/geometry"?404:200,{"content-type":"application/json"}).end(JSON.stringify(payload));
    }
    if(!path.startsWith("/ui/"))return res.writeHead(404).end();
    const relative=path.slice(4)||"index.html",file=resolve(dist,relative);
    if(!file.startsWith(dist+"/"))return res.writeHead(403).end();
    try{
      const bytes=await readFile(file),type={".html":"text/html",".js":"text/javascript",".css":"text/css",".png":"image/png",".jpg":"image/jpeg",".jpeg":"image/jpeg",".json":"application/json"}[extname(file)]||"application/octet-stream";
      res.writeHead(200,{"content-type":type}).end(bytes);
    }catch{res.writeHead(404).end();}
  });
  await new Promise(r=>server.listen(0,"127.0.0.1",r));
  const url="http://127.0.0.1:"+server.address().port+"/ui/";
  const child=spawn(browserPath,["--headless",...(process.env.EIDOS_GALLERY_GPU_TEST==="1"?["--use-angle=swiftshader","--enable-unsafe-swiftshader"]:["--disable-gpu"]),"--disable-background-networking","--no-first-run","--remote-debugging-port=0","--user-data-dir="+profile,"about:blank"],{stdio:"ignore"});
  let ws;
  try {
    const port=await until(async()=>Number((await readFile(join(profile,"DevToolsActivePort"),"utf8")).split("\n")[0]),"CDP");
    const target=await until(async()=> (await (await fetch("http://127.0.0.1:"+port+"/json/list")).json()).find(t=>t.type==="page"),"page");
    ws=new WebSocket(target.webSocketDebuggerUrl);
    await new Promise((resolve,reject)=>{ws.addEventListener("open",resolve,{once:true});ws.addEventListener("error",reject,{once:true});});
    let seq=0;const pending=new Map();
    ws.addEventListener("message",e=>{const m=JSON.parse(e.data);const p=pending.get(m.id);if(p){pending.delete(m.id);m.error?p.reject(new Error(m.error.message)):p.resolve(m.result);}});
    const send=(method,params={})=>new Promise((resolve,reject)=>{const id=++seq;pending.set(id,{resolve,reject});ws.send(JSON.stringify({id,method,params}));});
    const evalJS=async expression=>{const r=await send("Runtime.evaluate",{expression,returnByValue:true,awaitPromise:true,userGesture:true});if(r.exceptionDetails)throw new Error("Browser expression failed: "+JSON.stringify(r.exceptionDetails.exception?.description||r.exceptionDetails.text));return r.result.value;};
    await send("Emulation.setEmulatedMedia",{features:[{name:"prefers-reduced-motion",value:"reduce"}]});
    if(process.env.EIDOS_GALLERY_FORCE_NO_GPU==="1")await send("Page.addScriptToEvaluateOnNewDocument",{source:'const originalGetContext=HTMLCanvasElement.prototype.getContext;HTMLCanvasElement.prototype.getContext=function(type,...args){return type==="webgl"||type==="webgl2"?null:originalGetContext.call(this,type,...args)}'});
    await send("Page.navigate",{url});
    await until(()=>evalJS('!!document.querySelector(".gallery-nav-destinations")'),"nav mounted");
    assert.equal(await evalJS('getComputedStyle(document.documentElement).scrollbarWidth'),"none");
    assert.deepEqual(await evalJS('[...document.querySelectorAll(".gallery-nav-destinations a")].map(a=>[a.textContent,a.getAttribute("href")])'),[["EIDOS","#moonphase"],["Lumen","#main"],["Moonphase","#journey"]]);
    assert.equal(await evalJS('getComputedStyle(document.body).scrollbarWidth'),"none");
    const go=async hash=>{await evalJS("location.hash="+JSON.stringify(hash));await sleep(150);};
    await go("#main");
    const arrowSelection=await evalJS('(()=>{const nav=document.querySelector("#welcome-screen .axis-carousel"),items=[...nav.querySelectorAll("button")],i=items.findIndex(e=>e.ariaPressed==="true");return {current:items[i].ariaLabel,next:items[i+1].ariaLabel}})()');
    await evalJS('document.querySelector("#welcome-screen .axis-cue-next").click()');
    await until(()=>evalJS(`document.querySelector("#welcome-screen .axis-carousel button[aria-pressed=true]")?.ariaLabel===${JSON.stringify(arrowSelection.next)}`),"next arrow selects one axis");
    await evalJS('document.querySelector("#welcome-screen .axis-cue-prev").click()');
    await until(()=>evalJS(`document.querySelector("#welcome-screen .axis-carousel button[aria-pressed=true]")?.ariaLabel===${JSON.stringify(arrowSelection.current)}`),"previous arrow selects one axis");
    assert.equal(await evalJS('getComputedStyle(document.querySelector("#welcome-screen .gallery-copy-caption")).fontStyle'),"italic");
    await go("#moonphase");
    const indicator=await evalJS('(()=>{const a=document.querySelector(".gallery-nav-destinations [aria-current=page]").getBoundingClientRect(),b=document.querySelector(".gallery-nav-indicator").getBoundingClientRect();return Math.abs(a.x-b.x)<1&&Math.abs(a.width-b.width)<1})()');assert.equal(indicator,true,"shared moving underline aligns with current destination");
    if(process.env.EIDOS_QUALITY_MODE_TEST==="1"){
      await send("Emulation.setDeviceMetricsOverride",{width:960,height:800,deviceScaleFactor:1.5,mobile:false});
      assert.equal(await evalJS('!!document.querySelector("#e110-display-quality")'),false,"quality choice is hidden while signed out");
    }
    if(process.env.EIDOS_UX_FLOW_ONLY==="1"){
      // Invitation guidance and keyboard dismissal.
      await send("Emulation.setDeviceMetricsOverride",{width:393,height:852,deviceScaleFactor:1,mobile:false});
      assert.match(await evalJS('document.querySelector(".welcome-quote").textContent'),/당신의 대화가 하나의 달/);
      await go("#journey");
      assert.match(await evalJS('document.querySelector(".guide-onboarding-steps").textContent'),/초대 계정만/);
      await go("#account-signup");
      await until(()=>evalJS('!!document.querySelector(".auth-signup-preview")'),"invitation clearly stated before login");
      assert.match(await evalJS('document.querySelector(".auth-signup-preview").textContent'),/공개 회원가입은 준비 중/);
      await send("Input.dispatchKeyEvent",{type:"keyDown",key:"Escape",code:"Escape"});
      await until(()=>evalJS('document.documentElement.dataset.screen==="journey"'),"keyboard closes signup and returns to prior moon");
      console.log("Public invitation guide and keyboard close verified");
      await send("Emulation.setDeviceMetricsOverride",{width:960,height:800,deviceScaleFactor:1,mobile:false});
      await send("Emulation.setEmulatedMedia",{features:[{name:"prefers-reduced-motion",value:"no-preference"}]});
      await go("#main");
      const chosen=await evalJS('(()=>{const b=[...document.querySelectorAll("#welcome-screen .axis-item")].find(n=>n.ariaPressed!=="true");const id=b.dataset.axisId;b.click();return id;})()');
      await sleep(1500);
      assert.equal(await evalJS('document.querySelector("#welcome-screen .gallery-frame").dataset.axisReading'),"true");
      assert.equal(await evalJS('document.querySelector("#welcome-screen .axis-item[aria-pressed=true]").dataset.axisId'),chosen,"reading holds the chosen constellation after focus");
      const pos=await evalJS('(()=>{const r=document.querySelector("#welcome-screen .axis-stepper").getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height/2}})()');
      await send("Input.dispatchMouseEvent",{type:"mouseMoved",...pos});
      await sleep(6500);
      assert.equal(await evalJS('document.querySelector("#welcome-screen .axis-item[aria-pressed=true]").dataset.axisId'),chosen,"reader hovering the explanation is not interrupted");
      await send("Input.dispatchMouseEvent",{type:"mouseMoved",x:2,y:2});
      await until(()=>evalJS('document.querySelector("#welcome-screen .gallery-frame").dataset.axisReading==="false"'),"guest orbit resumes after reader leaves");
      console.log("Reading stabilizes selection beyond ordinary 6.5s dwell");
      await send("Emulation.setEmulatedMedia",{features:[{name:"prefers-reduced-motion",value:"reduce"}]});
      await go("#moonphase");
    }
    if(process.env.EIDOS_GALLERY_NAV_ONLY==="1"){
      await send("Emulation.setDeviceMetricsOverride",{width:960,height:800,deviceScaleFactor:1,mobile:false});
      await send("Emulation.setEmulatedMedia",{features:[{name:"prefers-reduced-motion",value:"no-preference"}]});await sleep(400);
      const indicatorX=()=>evalJS('document.querySelector(".gallery-nav-indicator").getBoundingClientRect().x');
      const start=await indicatorX();await evalJS('location.hash="#main"');await sleep(80);
      const during=await indicatorX();await sleep(400);const end=await indicatorX();
      assert.ok(start<during&&during<end,JSON.stringify({start,during,end}));
      const arrow=await evalJS('(()=>{const r=document.querySelector("#welcome-screen .axis-cue-next").getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height/2}})()');
      await send("Input.dispatchMouseEvent",{type:"mouseMoved",...arrow});await sleep(220);
      assert.equal(await evalJS('getComputedStyle(document.querySelector("#welcome-screen .axis-cue-next")).color'),"rgb(255, 225, 129)");
      assert.equal(await evalJS('document.querySelector("#welcome-screen .axis-cue-next").matches(":hover")'),true);
      console.log("Animated underline and mouseover click target verified",{start,during,end});return;
    }
    const layout=async()=>evalJS(`(()=>{
      const auth=document.documentElement.dataset.auth;
      const root=auth==="signed-in"?document.querySelector("#main .gallery-frame"):document.querySelector("#welcome-screen .gallery-frame");
      const box=e=>{if(!e)return null;const b=e.getBoundingClientRect();return [b.x,b.y,b.width,b.height].map(v=>Math.round(v*10)/10)};
      const nav=document.querySelector(".top-nav");
      return {auth,screen:document.documentElement.dataset.publicScreen,header:[...nav.querySelectorAll(".brand,.gallery-nav-destinations a,.gallery-nav-account")].map(box),nav:box(nav),navLink:box(nav.querySelector(".gallery-nav-destinations [aria-current=page]")||nav.querySelector(".gallery-nav-destinations")),control:box(root.querySelector(".gallery-action-control:not(.gallery-lunar-action),.gallery-loading")),stage:box(root),moon:box(root.querySelector(auth==="signed-in"?".personal-moon-surface":".guide-plane")),action:box(root.querySelector(".gallery-action")),copy:box(root.querySelector(document.documentElement.dataset.publicScreen==="journey" ? auth==="signed-in"?".journey-guide":".guide-intro-lead" : auth==="signed-in"?"#axis-detail":document.documentElement.dataset.publicScreen==="moonphase"?".welcome-quote":".guide-detail")),atlas:box(root.querySelector(".reflection-axis-grid")),overflow:document.documentElement.scrollWidth>innerWidth};
    })()`);
    const input=async(selector,value)=>evalJS(`(()=>{const n=document.querySelector(${JSON.stringify(selector)});Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,"value").set.call(n,${JSON.stringify(value)});n.dispatchEvent(new Event("input",{bubbles:true}));return true})()`);
    const compare=(a,b,label)=>{assert.deepEqual(a,b,label)};
    if(process.env.EIDOS_GALLERY_FORCE_NO_GPU==="1"){
      await go("#main");await until(()=>evalJS('!!document.querySelector(".gallery-lunar-render-status")'),"honest lunar error state");
      assert.equal(await evalJS('document.querySelectorAll(".guide-plane .guide-constellation,.guide-plane .axis-glyph").length'),0);
      assert.equal(await evalJS('document.querySelectorAll("#welcome-screen .reflection-axis-grid button").length'),6);
      console.log("GPU failure has no alternative animal drawing; axis list remains available");return;
    }
    // Isolated functional regression: actual React buttons and real Journey hook,
    // with deterministic synthetic evidence, not the owner's active session or DB.
    await send("Emulation.setDeviceMetricsOverride",{width:960,height:800,deviceScaleFactor:1,mobile:false});
    await go("#account-app");await until(()=>evalJS('!!document.querySelector("#e98-user-id")'),"fixture login");
    await input("#e98-user-id","layout-fixture");await input("#e98-password","fixture-only");
    await until(()=>evalJS('!document.querySelector(".e98-login button").disabled'),"fixture login enabled");
    await evalJS('document.querySelector(".e98-login button").click()');
    await until(()=>evalJS('document.documentElement.dataset.auth==="signed-in"'),"fixture logged in");
    await until(()=>evalJS('document.querySelector("#main .gallery-action-control")?.textContent==="다시 불러오기"'),"failed record read shows retry, not registration");
    assert.equal(await evalJS('document.querySelector("#main .gallery-action-control")?.getAttribute("href")'),null);
    fixtureMode="empty";await evalJS('document.querySelector("#main .gallery-action-control").click()');
    await until(()=>evalJS('document.querySelector("#main .gallery-action-control")?.textContent==="기록 등록"'),"only confirmed empty allows registration");
    if(process.env.EIDOS_UX_FLOW_ONLY==="1"){
      await evalJS('document.querySelector("#main .gallery-action-control").click()');
      await until(()=>evalJS('!!document.querySelector(".registration-guide")'),"empty new account has actionable registration guidance");
      assert.match(await evalJS('document.querySelector(".registration-guide").textContent'),/직접 파일 등록을 지원하지 않습니다/);
      assert.equal(await evalJS('document.querySelectorAll(".registration-guide input[type=file]").length'),0);
      await evalJS('[...document.querySelectorAll(".registration-providers button")].find(b=>b.textContent.includes("Claude")).click()');
      assert.match(await evalJS('document.querySelector(".registration-guide").textContent'),/지원 준비 중/);
      await go("#moonphase");
      console.log("Empty and unsupported registration states verified without upload");
    }
    fixtureMode="ready";await evalJS('document.dispatchEvent(new CustomEvent("eidos:retry-moonphase"));true');
    await until(()=>evalJS('document.querySelector("#main .gallery-action-control")?.textContent==="들어가기"'),"actual current readback ready");
    if(process.env.EIDOS_QUALITY_MODE_TEST==="1"){
      await go("#account-app");
      await until(()=>evalJS('!!document.querySelector("#e110-display-quality")'),"account quality choice available after sign in");
      assert.equal(await evalJS('document.querySelector("#e110-display-quality").value'),"auto","Auto is the account default");
      assert.equal(await evalJS('document.documentElement.dataset.displayQuality'),"auto");
      await go("#main");
      await until(()=>evalJS('document.querySelector(".personal-moon-points")?.dataset.expressionRenderer==="subpixel-quads"&&Number(document.querySelector(".personal-moon-points").dataset.expressionInstances)>0'),"synthetic account expression reaches actual Chrome WebGL instancing");
      const auto=await evalJS('(()=>{const d=document.querySelector(".personal-moon-points").dataset;return {quality:d.renderQuality,dpr:Number(d.renderDpr),drawCalls:Number(d.renderDrawCalls),active:Number(d.expressionInstances),lit:Number(d.litCount),budgetLimited:d.renderBudgetLimited}})()');
      assert.equal(auto.quality,"auto");assert.ok(auto.drawCalls>0&&auto.active>0,"synthetic active cells were submitted to the real Chrome renderer");
      const readsBefore=currentRequests;
      await go("#account-app");
      await evalJS('(()=>{const s=document.querySelector("#e110-display-quality");s.value="high";s.dispatchEvent(new Event("change",{bubbles:true}));})()');
      await until(()=>evalJS('document.documentElement.dataset.displayQuality==="high"&&document.querySelector(".personal-moon-points")?.dataset.renderQuality==="high"'),"High mode reaches account renderer");
      const high=await evalJS('(()=>{const d=document.querySelector(".personal-moon-points").dataset;return {quality:d.renderQuality,dpr:Number(d.renderDpr),drawCalls:Number(d.renderDrawCalls),active:Number(d.expressionInstances),lit:Number(d.litCount),budgetLimited:d.renderBudgetLimited}})()');
      assert.ok(high.dpr>auto.dpr,"High requests higher supported render resolution");
      assert.equal(high.active,auto.active,"quality change retains active cell count");assert.equal(high.lit,auto.lit,"quality change retains observed light count");
      assert.equal(currentRequests,readsBefore,"quality change does not reload or mutate Moonphase evidence");assert.equal(searchRequest,null,"quality change does not request source evidence");
      await send("Page.reload",{ignoreCache:true});
      await until(()=>evalJS('document.documentElement.dataset.auth==="signed-in"&&document.querySelector("#e110-display-quality")?.value==="high"'),"High persists for this account");
      await until(()=>evalJS('document.querySelector(".personal-moon-points")?.dataset.renderQuality==="high"&&Number(document.querySelector(".personal-moon-points").dataset.renderDrawCalls)>0'),"persisted High redraws synthetic cells");
      await send("Emulation.setDeviceMetricsOverride",{width:390,height:844,deviceScaleFactor:2,mobile:true});
      await go("#account-app");
      const mobile=await evalJS('(()=>{const s=document.querySelector("#e110-display-quality"),r=s.getBoundingClientRect();return {overflow:document.documentElement.scrollWidth>innerWidth,visible:r.width>0&&r.left>=0&&r.right<=innerWidth,selected:s.value}})()');
      assert.equal(mobile.overflow,false,"quality setting adds no horizontal mobile overflow");assert.equal(mobile.visible,true,"quality setting remains visible at 390px");assert.equal(mobile.selected,"high");
      await evalJS('document.querySelector("#e110-display-quality").focus()');
      await send("Input.dispatchKeyEvent",{type:"keyDown",key:"Tab",code:"Tab"});await send("Input.dispatchKeyEvent",{type:"keyUp",key:"Tab",code:"Tab"});
      await send("Input.dispatchKeyEvent",{type:"keyDown",key:"Tab",code:"Tab",modifiers:8});await send("Input.dispatchKeyEvent",{type:"keyUp",key:"Tab",code:"Tab",modifiers:8});
      assert.equal(await evalJS('document.activeElement.id'),"e110-display-quality","quality selector remains reachable with keyboard focus");
      assert.equal(await evalJS('document.activeElement.matches(":focus-visible")'),true,"keyboard focus indicator is visible");
      console.log("Account-only quality verified in real synthetic Chrome",{auto,high});
      await evalJS('[...document.querySelectorAll("#account-app button")].find(b=>b.textContent==="로그아웃").click()');
      await until(()=>evalJS('document.documentElement.dataset.auth==="signed-out"&&document.documentElement.dataset.displayQuality==="auto"'),"logout returns the renderer to Auto");
      return;
    }
    if(process.env.EIDOS_UX_FLOW_ONLY==="1"){
      await go("#main");
      await until(()=>evalJS('!!document.querySelector("#main .journey-controls button:not([disabled])")'),"signed-in controls ready");
      assert.equal(await evalJS('(()=>{const root=document.querySelector("#main .journey-controls"),primary=getComputedStyle(root.querySelector("[data-emphasis=primary]")).color,secondary=[...root.querySelectorAll("[data-emphasis=secondary]")].map(n=>getComputedStyle(n).color);return primary==="rgb(255, 225, 129)"&&secondary.length===2&&secondary.every(c=>c!==primary)})()'),true,"only the forward action uses primary gold");

      journeyDelay=1000;
      const began=await evalJS('(()=>{const t=performance.now();document.querySelector("#main .journey-controls button").click();return t})()');
      await until(()=>evalJS('document.querySelector(".journey-action-note")?.textContent.includes("불러오는 중")'),"loading acknowledgement");
      const feedback=await evalJS('performance.now()')-began;
      await until(async()=>replayRequests===1,"journey request started");
      await evalJS('document.querySelector("#main .gallery-action-control").click()');
      await sleep(1200);
      assert.equal(await evalJS('document.querySelector("#main .gallery-frame").dataset.journeyPlaying'),"false","skipped pending journey does not restart");
      assert.equal(await evalJS('document.querySelector("#main .journey-controls button:last-of-type").disabled'),false,"close view is available after skip");
      journeyDelay=400;
      const normal=await evalJS('(()=>{const t=performance.now();document.querySelector("#main .journey-controls button").click();return t})()');
      await until(()=>evalJS('document.querySelector("#main .gallery-frame").dataset.journeyPlaying==="true"'),"first playable frame starts replay");
      const first=await evalJS('performance.now()')-normal;
      assert.equal(await evalJS('document.querySelector("[role=progressbar]").getAttribute("aria-valuemax")'),"15");
      await until(()=>evalJS('Number(document.querySelector("[role=progressbar]")?.getAttribute("aria-valuenow"))>=1'),"visible replay progress");
      console.log("Replay duration, elapsed time and skip verified");
      console.log("UX fixture: tap to loading",Math.round(feedback),"ms, tap to first playable",Math.round(first),"ms (400 ms fixture delay); Skip during fetch verified");
      await evalJS('document.querySelector("#main .gallery-action-control").click()');
      await go("#account-app");
      await send("Emulation.setDeviceMetricsOverride",{width:393,height:852,deviceScaleFactor:1,mobile:false});
      await evalJS('document.querySelector(".popup-body").scrollTop=document.querySelector(".popup-body").scrollHeight');
      await go("#main");await go("#account-app");
      assert.equal(await evalJS('document.querySelector(".popup-body").scrollTop'),0,"reopened mobile account starts with useful primary record controls");
      return;
    }
    if(process.env.EIDOS_PLATFORM_FLOW_ONLY==="1"){
      await send("Page.reload",{ignoreCache:true});
      await until(()=>evalJS('document.documentElement.dataset.auth==="signed-in"'),"server-validated session restored after refresh");
      await until(()=>evalJS('document.querySelector("#main .gallery-action-control")?.textContent==="들어가기"'),"restored actual current");
      await go("#account-app");
      await until(()=>evalJS('!!document.querySelector("#e83-query")'),"search primary visible");
      assert.equal(await evalJS('document.querySelector("#e83-query").getClientRects().length>0'),true);
      assert.equal(await evalJS('document.querySelector(".product-information summary").textContent'),"EIDOS 안내 및 출처");
      await evalJS('document.querySelector(".product-information").open=true');
      assert.match(await evalJS('document.querySelector(".product-information").textContent'),/빛의 개수는 기록에서 관측된 빈도/);
      assert.match(await evalJS('document.querySelector(".product-information").textContent'),/가치가 없다는 뜻이 아닙니다/);
      assert.match(await evalJS('document.querySelector(".product-information").textContent'),/기록이나 분석 결과는 삭제되지 않습니다/);
      console.log("Lighting legend and non-destructive concealment verified");
      const before=currentRequests;
      await evalJS('(()=>{document.querySelector(".records-query-details").open=true;const select=document.querySelector("#e83-conversation");select.value="1";select.dispatchEvent(new Event("change",{bubbles:true}));})()');
      await evalJS('(()=>{const t=document.querySelector("#e83-time");t.value="1";t.dispatchEvent(new Event("change",{bubbles:true}));})()');
      await input("#e83-query","fixture query");
      await evalJS('document.querySelector(".e102-pilot-search button").click()');
      await until(async()=>searchRequest?.conversation_choice===1&&searchRequest?.start_utc==="2026-01-01T00:00:00Z","search scope applied");
      await until(()=>evalJS('document.querySelector(".e83-result h3")?.textContent==="일치 결과 없음"'),"search result shown");
      await evalJS('document.querySelector(".records-query-details").open=false');
      assert.match(await evalJS('document.querySelector(".search-scope-value").textContent'),/2026-01-01/);
      const widen=await evalJS('[...document.querySelectorAll(".e83-result button")].find(b=>b.textContent==="전체 기록으로 범위 변경")?.textContent');
      assert.equal(widen,"전체 기록으로 범위 변경");
      await evalJS('[...document.querySelectorAll(".e83-result button")].find(b=>b.textContent==="전체 기록으로 범위 변경").click()');
      assert.match(await evalJS('document.querySelector(".search-scope-value").textContent'),/전체 기록/);
      assert.equal(currentRequests,before,"search scope never reloads or clears current lunar snapshot");
      console.log("Collapsed search scope and no-results recovery verified");
      await evalJS('document.querySelector(".record-management-details").open=true');
      await until(()=>evalJS('[...document.querySelectorAll(".e103-deletion-actions button")].some(b=>b.textContent==="전체 기록 삭제 검토"&&!b.disabled)'),"safe delete review available");
      await evalJS('[...document.querySelectorAll(".e103-deletion-actions button")].find(b=>b.textContent==="전체 기록 삭제 검토").click()');
      await until(()=>evalJS('!!document.querySelector(".e103-confirm-choice input")'),"delete impact displayed");
      await evalJS('document.querySelector(".e103-confirm-choice input").click()');
      assert.equal(await evalJS('document.querySelector(".e103-confirm-button").disabled'),false);
      await evalJS('[...document.querySelectorAll(".e103-impact button")].find(b=>b.textContent==="취소").click()');
      await until(()=>evalJS('!document.querySelector(".e103-impact")'),"cancel clears impact and confirmation");
      assert.equal(deletionConfirmRequests,0,"cancel never sends a delete confirmation");
      console.log("Impact preview and cancellation preserved data");
      await go("#moonphase");await until(()=>evalJS('document.querySelector("#main .gallery-action-control")?.textContent==="들어가기"'),"unchanged whole moon on return");
      await go("#account-app");fixtureLogoutFails=true;
      await evalJS('[...document.querySelectorAll("#account-app button")].find(b=>b.textContent==="로그아웃").click()');
      await until(()=>evalJS('document.documentElement.dataset.auth==="signed-out"&&!!document.querySelector(".e98-login button[disabled]")'),"failed signout revokes UI and blocks login");
      assert.equal(fixtureSession,true,"server still has session after failed logout");
      fixtureLogoutFails=false;
      await send("Page.reload",{ignoreCache:true});
      await go("#account-app");
      await until(()=>evalJS('document.documentElement.dataset.auth==="signed-out"&&!!document.querySelector("#e98-user-id")'),"logout remains signed out after refresh");
      assert.equal(fixtureSession,false,"reload retries interrupted logout instead of restoring session");
      console.log("Session restore and interrupted logout recovery verified");return;
    }
    await go("#main");
    await until(()=>evalJS('!!document.querySelector("#main .journey-controls button:not([disabled])")'),"Journey button enabled for authorized expression");
    if(process.env.EIDOS_GALLERY_GPU_TEST==="1"){
      try{await until(()=>evalJS('document.querySelector(".personal-moon-points")?.dataset.constellationRenderer==="subpixel-quads"&&Number(document.querySelector(".personal-moon-points").dataset.constellationInstances)>0'),"signed-in shared GPU renderer");}catch(e){console.log("GPU fixture state",await evalJS('(()=>{const c=document.querySelector(".personal-moon-points");return {dataset:c?{...c.dataset}:null,status:document.querySelector("#sphere-status")?.textContent,gl:c?.getContext("webgl")?.getError()}})()'));throw e;}
      const privateGrain=await evalJS('(()=>{const d=document.querySelector(".personal-moon-points").dataset;return {expression:d.expressionRenderer,animal:d.constellationRenderer,expressions:Number(d.expressionInstances),animals:Number(d.constellationInstances),dpr:d.renderDpr}})()');
      assert.equal(privateGrain.expression,privateGrain.animal);assert.ok(privateGrain.expressions>0&&privateGrain.animals>0);console.log("Personal shared renderer verified",privateGrain);
      await until(()=>evalJS('!!document.querySelector("#main .guide-constellation:not([aria-hidden=true])")'),"personal lunar selection targets available");
      const targetLabel=await evalJS('(()=>{const r=[...document.querySelectorAll("#main .guide-constellation:not([aria-hidden=true])")].find(b=>b.ariaPressed!=="true");if(!r)return null;const id=r.dataset.axisId;r.click();return id})()');
      if(targetLabel)await until(()=>evalJS(`document.querySelector("#axis-nav button[aria-pressed=true]")?.dataset.axisId===${JSON.stringify(targetLabel)}`),"personal moon click selects the same axis rail");
      const litBefore=await evalJS('Number(document.querySelector(".personal-moon-points").dataset.litCount)');
      await evalJS('[...document.querySelectorAll("#main .gallery-lunar-action")].find(b=>b.ariaLabel==="모든 월상 빛 감추기").click()');
      await until(()=>evalJS('Number(document.querySelector(".personal-moon-points").dataset.enabledCount)===0'),"hide personal expression lights");
      assert.equal(await evalJS('Number(document.querySelector(".personal-moon-points").dataset.litCount)'),litBefore);
      assert.ok(await evalJS('Number(document.querySelector(".personal-moon-points").dataset.constellationInstances)')>0,"fixed traces remain without counting as active cells");
      await evalJS('[...document.querySelectorAll("#main .gallery-lunar-action")].find(b=>b.ariaLabel==="모든 월상 빛 드러내기").click()');
    }
    assert.equal(await evalJS('document.querySelector("#main .journey-controls a").textContent'),"마주하기");
    assert.equal(await evalJS('document.querySelector("#main .journey-controls a").getAttribute("href")'),"#journey");
    assert.equal(await evalJS('document.querySelector("#main .journey-controls button:last-of-type").disabled'),false,"near view not gated by replay");
    await evalJS('document.querySelector("#main .journey-controls button:last-of-type").click()');
    assert.equal(await evalJS('document.querySelector("#moonphase-sphere").style.getPropertyValue("--moon-camera-zoom")'),"1.45");
    await evalJS('document.querySelector("#main .journey-controls button:last-of-type").click()');
    await evalJS('document.querySelector("#main .journey-controls button").click()');
    await until(()=>evalJS('document.querySelector("#main .gallery-frame").dataset.journeyPlaying==="true"'),"replay actually playing");
    assert.equal(replayRequests,1);assert.equal(await evalJS('document.querySelector("#main .gallery-action-control").textContent'),"건너뛰기");
    assert.equal(await evalJS('document.querySelectorAll("#main .gallery-action-control").length'),1);
    await evalJS('document.querySelector("#main .gallery-action-control").click()');
    await until(()=>evalJS('document.querySelector("#main .sphere-layout").dataset.zoomInput==="true"'),"zoom enabled after skip");
    await evalJS('document.querySelector("#main .journey-controls button:last-of-type").click()');
    assert.equal(await evalJS('document.querySelector("#main .journey-controls button:last-of-type").textContent'),"전체 보기");
    assert.equal(await evalJS('document.querySelector("#moonphase-sphere").style.getPropertyValue("--moon-camera-zoom")'),"1.45");
    await evalJS('document.querySelector("#main .journey-controls button:last-of-type").click()');
    assert.equal(await evalJS('document.querySelector("#moonphase-sphere").style.getPropertyValue("--moon-camera-zoom")'),"1");
    await go("#journey");assert.equal(await evalJS('document.querySelectorAll("#main .gallery-action-control,#main #axis-nav").length'),0,"signed-in Moonphase is pure viewing");
    console.log("Journey start, real fetch, skip, near/far, pure Moonphase verified");
    await go("#account-app");await evalJS('[...document.querySelectorAll("#account-app button")].find(b=>b.textContent==="로그아웃").click()');
    await until(()=>evalJS('document.documentElement.dataset.auth==="signed-out"'),"fixture logged out after Journey");
    if(process.env.EIDOS_GALLERY_GPU_TEST==="1"){
      await go("#main");
      await until(()=>evalJS('document.querySelector(".guide-constellation-points")?.dataset.constellationRenderer==="subpixel-quads"'),"public shared GPU renderer");
      const publicGrain=await evalJS('(()=>{const d=document.querySelector(".guide-constellation-points").dataset;return {renderer:d.constellationRenderer,expressions:Number(d.expressionInstances),animals:Number(d.constellationInstances),count:Number(d.constellationCount),dpr:d.renderDpr}})()');
      assert.equal(publicGrain.expressions,0);assert.ok(publicGrain.animals>0);assert.equal(publicGrain.animals,publicGrain.count);
      await evalJS('document.querySelector(".gallery-lunar-action").click()');
      assert.equal(await evalJS('document.querySelector(".guide-constellation-points").dataset.constellationRenderer'),"subpixel-quads");
      const hidden=await evalJS('Number(document.querySelector(".guide-constellation-points").dataset.constellationInstances)');
      assert.ok(hidden>0&&hidden<publicGrain.animals,"conceal removes selected lines but retains the fixed stellar trace");
      await evalJS('document.querySelector(".gallery-lunar-action").click()');
      console.log("Public animal-only instanced draw verified",publicGrain);
    }
    if(process.env.EIDOS_JOURNEY_ONLY==="1")return;
    let compactMeasure=null;
    const largeWebViewports=[[1920,1080],[2560,900]];
    for(const [width,height] of (process.env.EIDOS_GALLERY_WIDE_ONLY==="1"?largeWebViewports:process.env.EIDOS_GALLERY_NARROW_ONLY==="1"?[[320,740]]:[[1440,900],[960,800],[960,1100],[760,800],[432,852],[393,852],[390,667],[393,640],[320,740],[1024,600],...largeWebViewports])){
      await send("Emulation.setDeviceMetricsOverride",{width,height,deviceScaleFactor:1,mobile:false});
      await go("#moonphase");const publicMoon=await layout();assert.equal(await evalJS('getComputedStyle(document.querySelector("#welcome-screen .guide-moon-surface")).opacity'),"0.3");
      await evalJS('(()=>{window.__publicMoonSurface=document.querySelector("#welcome-screen .guide-moon-surface");window.__publicFrame=document.querySelector("#welcome-screen .gallery-frame");return true})()');
      assert.equal(await evalJS('getComputedStyle(document.querySelector(".brand-link")).color'),await evalJS('getComputedStyle(document.querySelector(".welcome-quote .gallery-copy-headline")).color'));
      const moonCaption=await evalJS('(()=>{const n=document.querySelector(".gallery-copy-caption");const b=n.getBoundingClientRect(),s=getComputedStyle(n);return {x:b.x+b.width/2,y:b.y+b.height/2,size:s.fontSize,weight:s.fontWeight,lineHeight:s.lineHeight,style:s.fontStyle,color:s.color}})()');
      await go("#main");const publicReflection=await layout();assert.equal(await evalJS('getComputedStyle(document.querySelector("#welcome-screen .guide-moon-surface")).opacity'),"0.3");
      assert.equal(await evalJS('(()=>{const a=document.querySelector(".gallery-lunar-action"),b=document.querySelector(".welcome-grid .gallery-action-control:not(.gallery-lunar-action)");const r=a.getBoundingClientRect(),m=a.closest(".guide-plane").getBoundingClientRect();return a.textContent==="감추기"&&b.textContent==="마주하기"&&r.bottom<=b.getBoundingClientRect().top&&Math.abs(r.x+r.width/2-m.x-m.width/2)<1&&r.top>=m.top+m.height*13/14-.5&&(innerWidth<=720||Math.abs(r.top-(m.top+m.height*13/14)-(b.getBoundingClientRect().top-(m.top+m.height*13/14)-r.height)*.33)<1.5)&&document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)?.closest(".gallery-lunar-action")===a})()'),true,"conceal above reveal at "+width+" "+JSON.stringify(await evalJS('(()=>{const a=document.querySelector(".gallery-lunar-action"),r=a.getBoundingClientRect(),m=a.closest(".guide-plane").getBoundingClientRect(),b=document.querySelector(".welcome-grid .gallery-action-control:not(.gallery-lunar-action)").getBoundingClientRect(),hit=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);return {text:a.textContent,hit:hit?.className,r:[r.x,r.y,r.width,r.height],m:[m.x,m.y,m.width,m.height],b:[b.x,b.y,b.width,b.height]}})()')));
      assert.equal(await evalJS('window.__publicMoonSurface===document.querySelector("#welcome-screen .guide-moon-surface") && window.__publicFrame===document.querySelector("#welcome-screen .gallery-frame")'),true,"public Reflection must preserve the Moonphase canvas and frame");
      if(width===1440)assert.equal(await evalJS('document.querySelector("#welcome-screen .axis-carousel button[aria-pressed=true]")?.ariaLabel'),"탐구","fresh gallery starts at fox");

      await evalJS('document.querySelector(".gallery-lunar-action").click()');
      assert.equal(await evalJS('document.documentElement.dataset.publicScreen==="moon"&&document.querySelector(".welcome-grid").dataset.constellationsMuted==="true"&&document.querySelector(".gallery-lunar-action").textContent==="드러내기"'),true,"conceal preserves Lumen and mutes animals");
      await evalJS('document.querySelector(".gallery-lunar-action").click()');
      assert.equal(await evalJS('document.querySelector(".welcome-grid").dataset.constellationsMuted==="false"'),true,"animals can be illuminated again");
      assert.equal(await evalJS('getComputedStyle(document.querySelector(".reflection-axis-grid")).scrollbarWidth'),"none");
      const verifyCarousel=async()=> {
        const rail=await evalJS('(()=>{const n=document.querySelector(document.documentElement.dataset.auth==="signed-in"?"#axis-nav":"#welcome-screen .axis-carousel"),r=n.getBoundingClientRect(),b=[...n.querySelectorAll("button")],q=b.map(e=>e.getBoundingClientRect()),selected=b.findIndex(e=>e.ariaPressed==="true"),horizontal=innerWidth<=720;const visible=t=>horizontal?(Math.min(t.right,r.right)-Math.max(t.left,r.left))/t.width:(Math.min(t.bottom,r.bottom)-Math.max(t.top,r.top))/t.height;const labels=b.map(e=>e.querySelector(".reflection-axis-value").getBoundingClientRect());const aligned=b.every(e=>{const i=e.querySelector(".axis-glyph").getBoundingClientRect(),t=e.querySelector(".reflection-axis-value").getBoundingClientRect();return Math.abs((i.top+i.bottom-t.top-t.bottom)/2)<1.5&&i.right<=t.left+.5});return {aligned,labels:labels.every(t=>t.left>=r.left-.5&&t.right<=r.right+.5&&t.top>=r.top-.5&&t.bottom<=r.bottom+.5),count:b.length,selected,first:visible(q[0]),last:visible(q.at(-1)),background:getComputedStyle(n).backgroundColor,overflow:getComputedStyle(n.querySelector(".axis-carousel-viewport")).overflow,track:!!document.querySelector(".axis-scroll-track"),glyphFirst:visible(b[0].querySelector(".axis-glyph").getBoundingClientRect()),glyphLast:visible(b.at(-1).querySelector(".axis-glyph").getBoundingClientRect()),hintTop:getComputedStyle(n.closest(".gallery-frame").querySelector(".axis-cue-prev")).borderTopWidth,hintBottom:getComputedStyle(n.closest(".gallery-frame").querySelector(".axis-cue-next")).borderTopWidth,hintColor:getComputedStyle(n.closest(".gallery-frame").querySelector(".axis-cue-prev")).borderTopColor,hintGap:getComputedStyle(n.closest(".gallery-frame").querySelector(".axis-cue-prev")).top,lowerGap:getComputedStyle(n.closest(".gallery-frame").querySelector(".axis-cue-next")).bottom,selectedFrame:getComputedStyle(n.querySelector(".axis-selection-frame")).opacity,neutralFrames:n.querySelectorAll(".axis-selection-frame").length===1}})()');
        assert.equal(rail.count,6);
        assert.ok(rail.labels,"all visible animal labels remain inside viewport "+width+" "+JSON.stringify(rail));
        if(width<=720){
          const placements=await evalJS('(()=>[...document.querySelectorAll(document.documentElement.dataset.auth==="signed-in"?"#axis-nav .axis-item":"#welcome-screen .axis-item")].map(b=>{const r=b.getBoundingClientRect();return {rank:Number(b.dataset.axisPosition),x:r.x,y:r.y,selected:b.ariaPressed==="true"}}))()');
          assert.ok(rail.selected===2||rail.selected===3,"selected pair remains in center column");
          for(let i=0;i<placements.length;i+=2){const top=placements[i],bottom=placements[i+1];assert.equal(top.rank%2,1);assert.equal(bottom.rank,top.rank+1);assert.ok(Math.abs(top.x-bottom.x)<1&&bottom.y>top.y,"odd animal immediately above even animal");}
        }else assert.equal(rail.selected,2);
        assert.ok(Math.abs(rail.first-1)<.04 && Math.abs(rail.last-1)<.04,"all edge cells are fully visible: "+JSON.stringify(rail));
        assert.equal(rail.background,"rgba(0, 0, 0, 0)");
        assert.equal(rail.overflow,"hidden");assert.equal(rail.track,false);
        assert.ok(parseFloat(rail.hintTop)>=1&&parseFloat(rail.hintBottom)>=1);assert.equal(rail.hintColor,"rgb(242, 245, 255)");if(width>720){assert.equal(rail.hintGap,"-16px");assert.equal(rail.lowerGap,"-16px");}else assert.ok(Math.abs(parseFloat(rail.hintGap)-parseFloat(rail.lowerGap))<1,"compact arrow gaps share the same responsive margin");assert.equal(rail.selectedFrame,"1");assert.ok(rail.neutralFrames);
        assert.ok(rail.aligned,"icon and value must share one center and order "+width+" "+JSON.stringify(rail));
        const cueBounds=await evalJS('(()=>{const f=document.querySelector(document.documentElement.dataset.auth==="signed-in"?"#main .gallery-frame":"#welcome-screen .gallery-frame"),c=f.querySelector(".axis-gesture-cues").getBoundingClientRect(),n=f.querySelector(".axis-carousel").getBoundingClientRect(),d=f.querySelector(".axis-stepper").closest(".guide-detail,.axis-detail").getBoundingClientRect();return {cue:[c.x+c.width/2,c.top,c.bottom],axis:[n.x+n.width/2,n.top,n.bottom],copy:[d.x+d.width/2,d.top,d.bottom]}})()');
        if(width>720){
          assert.ok(Math.abs(cueBounds.cue[0]-cueBounds.copy[0])<1,"wide cue centered on description");
          assert.ok(Math.abs(cueBounds.cue[1]-cueBounds.axis[1])<1&&Math.abs(cueBounds.cue[2]-cueBounds.axis[2])<1,"wide arrows keep rail height");
        }else{
          assert.ok(Math.abs(cueBounds.cue[0]-cueBounds.axis[0])<1,"compact cue centered on shared primary atlas");
          assert.ok(cueBounds.cue[1]<=cueBounds.axis[1]&&cueBounds.cue[2]>=cueBounds.axis[2],"compact arrows frame the entire atlas");
          const region=await evalJS('(()=>{const n=document.querySelector(document.documentElement.dataset.auth==="signed-in"?"#main .gallery-content":"#welcome-screen .gallery-content"),r=n.getBoundingClientRect(),a=n.querySelector(".axis-carousel").getBoundingClientRect(),m=n.closest(".gallery-frame").querySelector(".guide-plane,.personal-moon-surface").getBoundingClientRect();return {top:r.top,bottom:r.bottom,axisTop:a.top,moonBottom:m.bottom,scrollHeight:n.scrollHeight,height:n.clientHeight}})()');
          assert.ok(region.top>=region.moonBottom-.5&&region.axisTop>=region.top-.5,"compact content starts after the same lunar edge");
          assert.ok(region.height>0&&region.bottom<=height,"content remains in viewport");
        }
        assert.ok(Math.abs(rail.glyphFirst-1)<.05&&Math.abs(rail.glyphLast-1)<.05,"both edge animals fully visible");
        const proportions=await evalJS('(()=>[...document.querySelectorAll(document.documentElement.dataset.auth==="signed-in"?"#axis-nav .axis-item":"#welcome-screen .axis-item")].map(b=>{const g=b.querySelector(".axis-glyph").getBoundingClientRect(),v=b.querySelector(".reflection-axis-value"),r=b.getBoundingClientRect(),c=b.querySelector(".axis-item-content").getBoundingClientRect();return {ratio:g.width/parseFloat(getComputedStyle(v).fontSize),aspect:g.height/g.width,fits:c.left>=r.left-.5&&c.right<=r.right+.5}}))()');
        assert.equal(proportions.length,6);
        for(const p of proportions){assert.ok(Math.abs(p.ratio-3.1)<.02&&Math.abs(p.aspect-.83)<.02&&p.fits,"shared glyph-to-label ratio and fit at "+width+" "+JSON.stringify(p));}
      };
      assert.equal(await evalJS('getComputedStyle(document.querySelector(".welcome-grid .gallery-content > .guide-detail")).scrollbarWidth'),"none");
      await evalJS('document.querySelector(".reflection-axis-grid button").click()');await sleep(150);
      await verifyCarousel();
      if(width<=720){
        const metric=await evalJS('(()=>{const n=document.querySelector(".axis-carousel"),b=n.querySelector(".axis-item"),g=b.querySelector(".axis-glyph"),v=b.querySelector(".reflection-axis-value");return [n.getBoundingClientRect().width,n.getBoundingClientRect().height,b.getBoundingClientRect().width,g.getBoundingClientRect().width,parseFloat(getComputedStyle(v).fontSize)].map(x=>Math.round(x*10)/10)})()');
        if(compactMeasure===null)compactMeasure=metric;
        else assert.deepEqual(metric,compactMeasure,"33 and mobile share identical compact item geometry");
      }
      const centers=await evalJS('(()=>{const b=document.querySelector(".reflection-axis-grid button[aria-pressed=true]"),r=b.getBoundingClientRect(),i=b.querySelector(".axis-glyph").getBoundingClientRect(),t=b.querySelector(".reflection-axis-value").getBoundingClientRect();return {button:(r.left+r.right)/2,group:(Math.min(i.left,t.left)+Math.max(i.right,t.right))/2,iconY:(i.top+i.bottom)/2,textY:(t.top+t.bottom)/2}})()');
      assert.ok(Math.abs(centers.button-centers.group)<1.5 && Math.abs(centers.iconY-centers.textY)<1.5,"selected icon and value are centered together");
      const atlasCenter=await evalJS('(()=>{const n=document.querySelector("#welcome-screen .reflection-axis-grid"),r=n.getBoundingClientRect(),buttons=[...n.querySelectorAll("button")].map(b=>b.getBoundingClientRect());return {surface:(r.left+r.right)/2,group:(Math.min(...buttons.map(b=>b.left))+Math.max(...buttons.map(b=>b.right)))/2}})()');
      assert.ok(Math.abs(atlasCenter.surface-atlasCenter.group)<1,"whole atlas is centered independently of the indicator");
      const verifyAxisPalette=async()=>{
        const colors=await evalJS('(()=>[...document.querySelectorAll(document.documentElement.dataset.auth==="signed-in"?"#main .reflection-axis-grid button":"#welcome-screen .reflection-axis-grid button")].map(b=>({selected:b.getAttribute("aria-pressed")==="true",text:getComputedStyle(b.querySelector(".reflection-axis-value")).color,glyph:getComputedStyle(b.querySelector(".axis-glyph")).color,stroke:getComputedStyle(b.querySelector(".axis-glyph circle")).stroke,opacity:getComputedStyle(b.querySelector(".axis-glyph")).opacity})))()');
        assert.equal(colors.length,6);
        assert.equal(colors.filter(c=>c.selected).length,1);
        for(const c of colors){
          const expected=c.selected?moonCaption.color:"rgb(242, 245, 255)";
          assert.equal(c.text,expected);assert.equal(c.glyph,expected);assert.equal(c.stroke,expected);assert.equal(c.opacity,"1");
        }
      };
      await verifyAxisPalette();
      const copyBounds=await evalJS('(()=>{const n=document.querySelector(".guide-detail"),q=n.getBoundingClientRect(),items=[...n.querySelectorAll(".gallery-copy-headline,.gallery-copy-caption,.gallery-copy-body p")].map(e=>e.getBoundingClientRect());return {fitsHorizontally:items.every(r=>r.left>=q.left-.5&&r.right<=q.right+.5),noOverlap:items.every((r,i)=>i===0||r.top>=items[i-1].bottom-.5),fitsVertically:items.every(r=>r.top>=q.top-.5&&r.bottom<=q.bottom+.5),positions:items.map(r=>[r.top,r.bottom]),shift:getComputedStyle(n.closest(".gallery-frame")).getPropertyValue("--axis-compact-heading-shift"),cue:getComputedStyle(n.closest(".gallery-frame")).getPropertyValue("--axis-compact-upper-cue-top"),moon:n.closest(".gallery-frame").querySelector(".guide-plane").getBoundingClientRect().bottom,lunar:n.closest(".gallery-frame").querySelector(".gallery-lunar-action").getBoundingClientRect().bottom}})()');
      assert.ok(copyBounds.fitsHorizontally&&copyBounds.noOverlap&&copyBounds.fitsVertically,"public copy readable without clipping at "+width+" "+JSON.stringify(copyBounds));
      const reflectedCaption=await evalJS('(()=>{const n=document.querySelector(".gallery-copy-caption");const b=n.getBoundingClientRect(),s=getComputedStyle(n);return {x:b.x+b.width/2,y:b.y+b.height/2,size:s.fontSize,weight:s.fontWeight,lineHeight:s.lineHeight,style:s.fontStyle,color:s.color}})()');
      assert.equal(reflectedCaption.size,moonCaption.size);
      assert.equal(reflectedCaption.weight,moonCaption.weight);
      assert.equal(reflectedCaption.lineHeight,moonCaption.lineHeight);
      assert.equal(moonCaption.style,"italic");
      assert.equal(reflectedCaption.style,"italic");
      assert.equal(reflectedCaption.color,moonCaption.color);
      const selectedAnimal=()=>evalJS('document.querySelector(".reflection-axis-grid button[aria-pressed=true]")?.ariaLabel');
      const original=await selectedAnimal();
      const surface=width>720?".guide-detail .axis-stepper":".axis-carousel";
      // Synthetic WheelEvent has no browser-default scrolling. On short desktop
      // rails, represent the reader reaching the bottom before stepping axes.
      const wheel=async(dx,dy,count=1)=>evalJS(`(()=>{const n=document.querySelector(${JSON.stringify(surface)});const panel=n.closest(".guide-detail");if(panel&&${dy}>0&&Math.abs(${dy})>Math.abs(${dx}))panel.scrollTop=panel.scrollHeight;for(let i=0;i<${count};i++)n.dispatchEvent(new WheelEvent("wheel",{bubbles:true,cancelable:true,deltaX:${dx},deltaY:${dy}}))})()`);
      if(width>720){
        await evalJS('document.querySelector(".axis-carousel").dispatchEvent(new WheelEvent("wheel",{bubbles:true,cancelable:true,deltaY:240}))');
        await until(async()=>await selectedAnimal()!==original,"wide constellation rail advances by wheel");
        await evalJS(`[...document.querySelectorAll(".axis-carousel button")].find(b=>b.ariaLabel===${JSON.stringify(original)}).click()`);
        await until(async()=>await selectedAnimal()===original,"restore initial selection");
        await sleep(400);
      }
      await wheel(120,0);assert.equal(await selectedAnimal(),original,"horizontal wheel never steps axes");
      await wheel(0,20,3);assert.equal(await selectedAnimal(),original,"small accidental wheel movement does not change selection");
      await sleep(190);
      const nextAnimal=await evalJS('(()=>{const b=[...document.querySelectorAll(".axis-carousel button")];return b[b.findIndex(e=>e.ariaPressed==="true")+1].ariaLabel})()');
      const selectedBox=()=>evalJS('(()=>{const n=document.querySelector(".axis-carousel button[aria-pressed=true]"),r=n.getBoundingClientRect();return {x:r.x,y:r.y,rank:Number(n.dataset.axisPosition)}})()');
      const beforeStep=await selectedBox();
      await wheel(0,120,5);
      await until(async()=>await selectedAnimal()===nextAnimal,"one wheel burst selects exactly next animal");
      if(width<=720&&beforeStep.rank%2===1){const afterStep=await selectedBox();assert.ok(Math.abs(afterStep.x-beforeStep.x)<1&&afterStep.y>beforeStep.y&&afterStep.rank===beforeStep.rank+1,"first vertical step moves straight to lower animal");}
      const nextContinuous=await evalJS('(()=>{const b=[...document.querySelectorAll(".axis-carousel button")];return b[b.findIndex(e=>e.ariaPressed==="true")+1].ariaLabel})()');
      for(let i=0;i<7;i++){await sleep(70);await wheel(0,8);}
      assert.equal(await selectedAnimal(),nextAnimal,"weak momentum does not skip an extra animal");
      await wheel(0,120);assert.equal(await selectedAnimal(),nextAnimal,"partial travel does not repeat");
      await sleep(70);await wheel(0,120);
      await until(async()=>await selectedAnimal()===nextContinuous,"continued deliberate travel advances exactly one further step");
      {
        const nextSwipe=await evalJS('(()=>{const b=[...document.querySelectorAll(".axis-carousel button")];return b[b.findIndex(e=>e.ariaPressed==="true")+1].ariaLabel})()');
        await evalJS(`(()=>{const n=document.querySelector(".axis-carousel"),b=n.querySelector("button"),t=(y)=>new Touch({identifier:1,target:b,clientX:40,clientY:y});b.dispatchEvent(new TouchEvent("touchstart",{bubbles:true,touches:[t(120)]}));b.dispatchEvent(new TouchEvent("touchmove",{bubbles:true,cancelable:true,touches:[t(55)]}));b.dispatchEvent(new TouchEvent("touchend",{bubbles:true,changedTouches:[t(55)]}));})()`);
        await until(async()=>await selectedAnimal()===nextSwipe,"vertical swipe selects exactly next animal");
      }
      assert.ok(Math.abs(reflectedCaption.x-moonCaption.x)<1 && (width<=720?reflectedCaption.y>=moonCaption.y-1:Math.abs(reflectedCaption.y-moonCaption.y)<2),"caption follows the shared lunar edge at "+width+" "+JSON.stringify({moonCaption,reflectedCaption}));
      if(width<=720){
        for(const [animal,question] of [["판단","당신은 무엇을 기준 삼아 선택하나요?"],["목적","당신은 무엇을 향해 나아가고 있나요?"]]){
          await until(async()=>evalJS(`(()=>{const animal=${JSON.stringify(animal)};const buttons=[...document.querySelectorAll("#welcome-screen .reflection-axis-grid button")];const target=buttons.find(x=>x.ariaLabel===animal);if(target){if(target.ariaPressed!=="true")target.click();return true;}buttons.at(-1)?.click();return false;})()`),"animal reachable from shared list");
          await until(()=>evalJS(`document.querySelector(".guide-detail .gallery-copy-headline").textContent===${JSON.stringify(question)}`),"short philosophical question");
          const lines=await evalJS('(()=>{const n=document.querySelector(".guide-detail .gallery-copy-headline"),r=document.createRange();r.selectNodeContents(n);return new Set([...r.getClientRects()].map(b=>Math.round(b.top))).size})()');
          assert.equal(lines,1,"compact philosophical question fits on one line at "+width);
        }
      }
      await evalJS('document.querySelector(".welcome-grid .gallery-action-control:not(.gallery-lunar-action)").click()');await until(()=>evalJS('document.documentElement.dataset.publicScreen==="journey"'),"public reveal routes to Journey");await sleep(80);
      assert.equal(await evalJS('window.__publicMoonSurface===document.querySelector("#welcome-screen .guide-moon-surface") && window.__publicFrame===document.querySelector("#welcome-screen .gallery-frame")'),true,"public Journey must preserve the same moon canvas and frame");
      const publicJourney=await layout();assert.equal(await evalJS('getComputedStyle(document.querySelector("#welcome-screen .guide-moon-surface")).opacity'),"0.8");compare(publicJourney.action,publicReflection.action,"Journey action stays put at "+width);compare(publicJourney.moon,publicReflection.moon,"Journey moon stays put at "+width);
      if(width<=720){
        const metrics=await evalJS('(()=>{const aside=document.querySelector(".gallery-frame[data-intro=true] .gallery-content > .guide-detail"),list=aside.querySelector(".guide-onboarding-steps"),first=list.querySelector("li strong");return {asideTop:aside.getBoundingClientRect().top,listTop:list.getBoundingClientRect().top,firstTop:first.getBoundingClientRect().top,padding:getComputedStyle(aside).paddingTop,margin:getComputedStyle(list).marginTop}})()');
        assert.ok(Math.abs(metrics.asideTop-publicReflection.atlas[1])<1&&Math.abs(metrics.listTop-publicReflection.atlas[1])<1&&Math.abs(metrics.firstTop-publicReflection.atlas[1])<1,"signup first text starts at exact shared animal rail anchor "+JSON.stringify({width,metrics,animalTop:publicReflection.atlas[1]}));
        assert.equal(metrics.padding,"0px");assert.equal(metrics.margin,"0px");
      }
      assert.equal(await evalJS('document.querySelector(".welcome-grid .gallery-action-control").textContent'),"회원가입");
      assert.equal(await evalJS('getComputedStyle(document.querySelector(".guide-intro-lead")).gridArea'),"copy");
      assert.equal(await evalJS('getComputedStyle(document.querySelector(".gallery-frame[data-intro=true] .gallery-content > .guide-detail")).gridArea'),"axes");
      assert.equal(await evalJS('getComputedStyle(document.querySelector(".guide-onboarding-steps")).textAlign'),"left");
      assert.equal(await evalJS('document.querySelector(".guide-intro-lead .gallery-copy-headline").textContent'),"당신의 모습을 마주할 준비가 되었나요?");
      await go("#account-app");await until(()=>evalJS('!!document.querySelector("#e98-user-id")'),"login input");
      assert.equal(await evalJS('getComputedStyle(document.querySelector(".popup-body")).scrollbarWidth'),"none");
      const popupSize=()=>evalJS('(()=>{const p=document.querySelector(".popup-frame").getBoundingClientRect();return [p.width,p.height]})()');
      const popupControls=()=>evalJS('(()=>[...document.querySelectorAll(".popup-frame :is(input:not([type=checkbox]),select,.button)")].filter(el=>el.getClientRects().length).map(el=>{const s=getComputedStyle(el);return [s.minHeight,s.borderRadius,s.fontSize]}))()');
      const authBounds=await popupSize(), loginControls=await popupControls();
      await evalJS('document.querySelector(".auth-mode-switch button:nth-child(2)").click()');await sleep(50);
      assert.deepEqual(await popupSize(),authBounds,"stable shared login/signup dimensions");
      for(const control of [...loginControls,...await popupControls()])assert.deepEqual(control,["44px","7px","12.8px"],"consistent popup control height radius and typography");
      await evalJS('document.querySelector(".auth-mode-switch button:first-child").click()');await sleep(50);
      await input("#e98-user-id","layout-fixture");await input("#e98-password","fixture-only");
      await until(()=>evalJS('!document.querySelector(".e98-login button").disabled'),"login usable");
      await evalJS(`(()=>{
        window.__accountFlash=false;
        const observer=new MutationObserver(()=>{
          const open=document.querySelector(".popup-overlay:not([hidden]) .popup-frame[data-size=wide]");
          if(open)window.__accountFlash=true;
        });observer.observe(document.getElementById("account-root"),{subtree:true,childList:true,attributes:true});
        window.__loginFlashObserver=observer;
        document.querySelector(".e98-login button").click();
      })()`);

      await until(()=>evalJS('document.documentElement.dataset.auth==="signed-in" && document.documentElement.dataset.screen==="moonphase"'),"fixture logged in and routed");
      await until(()=>evalJS('!!document.querySelector(".gallery-loading") && document.querySelectorAll(".loading-moon-slot").length===12'),"Moonphase shows 12-moon loading atlas");
      const loadingAtlas=await layout();
      assert.equal(await evalJS('window.__loginFlashObserver.disconnect();window.__accountFlash'),false,"account must not flash after login");
      await until(()=>evalJS('!document.querySelector(".gallery-loading")'),"Moonphase initial loading finished");
      await go("#moonphase");const privateMoon=await layout();assert.equal(await evalJS('getComputedStyle(document.querySelector(".personal-moon-surface")).opacity'),"0.3","privateMoon background");
      await go("#main");const privateReflection=await layout();
      assert.equal(await evalJS('(()=>{const a=document.querySelector("#main .gallery-lunar-action"),b=document.querySelector("#main .journey-controls a"),m=a.closest(".gallery-lunar-host").getBoundingClientRect(),r=a.getBoundingClientRect();return a.textContent==="감추기"&&b.textContent==="마주하기"&&Math.abs(r.x+r.width/2-m.x-m.width/2)<1&&r.bottom<b.getBoundingClientRect().top&&document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)?.closest(".gallery-lunar-action")===a})()'),true,"signed-in lunar toggle is centered and clickable at "+width);
      assert.equal(await evalJS('getComputedStyle(document.querySelector("#axis-detail .gallery-copy-headline")).fontStyle'),"italic");
assert.equal(await evalJS('getComputedStyle(document.querySelector(".personal-moon-surface")).opacity'),"0.3","privateReflection background");
      await evalJS('window.__sameMoonSurface=document.querySelector(".personal-moon-surface");[...document.querySelectorAll("#axis-nav button")].at(-1).click()');
      await go("#moonphase");await go("#main");
      assert.equal(await evalJS('window.__sameMoonSurface===document.querySelector(".personal-moon-surface")'),true,"signed-in gallery keeps its rendered moon on route changes");
      await go("#journey");const privateJourney=await layout();assert.equal(await evalJS('getComputedStyle(document.querySelector(".personal-moon-surface")).opacity'),"0.3","privateJourney background");
      await evalJS('document.querySelector(".brand-link").click()');
      await until(()=>evalJS('document.documentElement.dataset.publicScreen==="moonphase"'),"personal brand returns to EIDOS");
      for(const item of [publicMoon,publicReflection,publicJourney,privateMoon,privateReflection,privateJourney]){
        compare(item.header,publicMoon.header,"header geometry at "+width);
        for(let i=1;i<item.header.length;i++)assert.ok(item.header[i][0]>=item.header[i-1][0]+item.header[i-1][2],"nav controls do not overlap at "+width);
        assert.ok(item.header[2][0]-(item.header[1][0]+item.header[1][2])>=(width>720?22:6)-.2,"wider nav spacing at "+width);
        compare(item.nav,publicMoon.nav,"nav geometry at "+width);
        if(width>720){
          compare(item.stage,publicMoon.stage,"stage geometry at "+width);
          compare(item.moon,publicMoon.moon,"moon geometry at "+width);
        }else{
          assert.ok(Math.abs(item.moon[0]+item.moon[2]/2-publicMoon.moon[0]-publicMoon.moon[2]/2)<1,"one compact lunar center at "+width+" "+JSON.stringify({actual:item,expected:publicMoon}));
          compare(item.moon,publicMoon.moon,"one compact lunar geometry at "+width);
          assert.ok(Math.abs(item.moon[2]*6/7-publicMoon.moon[2]*6/7)<1,"equal projected disc diameter");
        }
        compare(item.action,publicMoon.action,"shared action slot geometry at "+width);
        const topGap=item.moon[1]-(width>720?item.navLink[1]+item.navLink[3]:item.nav[1]+item.nav[3]);
        const bottomGap=width>720?item.control?item.control[1]-(item.moon[1]+item.moon[3]):topGap:height-(item.action[1]+item.action[3]);
        assert.ok(topGap>=24 && (width>720?Math.abs(topGap-bottomGap)<2:Math.abs(topGap-bottomGap-Math.min(12,Math.max(8,height*.014)))<2),"visible or compact outer breathing room at "+width+" "+JSON.stringify({topGap,bottomGap}));
        assert.ok(item.action[1]+item.action[3]<=height,"action remains visible at "+width);
        assert.equal(item.overflow,false,"horizontal overflow at "+width);
      }
      await go("#main");
      assert.equal(await evalJS('(()=>{const buttons=document.querySelectorAll("#axis-nav button");buttons[buttons.length-1].click();return buttons.length})()'),6);
      await sleep(150);
      await verifyCarousel();
      await verifyAxisPalette();
      const privateAtlasCenter=await evalJS('(()=>{const n=document.querySelector("#axis-nav"),r=n.getBoundingClientRect(),buttons=[...n.querySelectorAll("button")].map(b=>b.getBoundingClientRect());return {surface:(r.left+r.right)/2,group:(Math.min(...buttons.map(b=>b.left))+Math.max(...buttons.map(b=>b.right)))/2}})()');
      assert.ok(Math.abs(privateAtlasCenter.surface-privateAtlasCenter.group)<1,"personal atlas is centered independently of indicator");
      compare(privateReflection.copy,publicReflection.copy,"Reflection copy geometry at "+width);
      if(width>720){
        compare(publicMoon.copy,publicReflection.copy,"Moonphase quote geometry at "+width);
        assert.ok(Math.abs(publicReflection.copy[2]-publicReflection.atlas[2])<1,"web side rails share equal width");
        assert.ok(Math.abs(publicReflection.copy[1]+publicReflection.copy[3]/2-publicReflection.atlas[1]-publicReflection.atlas[3]/2)<1,"web side rails share one vertical center");
      }
      else{
        compare(publicMoon.moon,privateMoon.moon,"same copy-only lunar geometry");
        compare(publicReflection.moon,privateReflection.moon,"same atlas and copy lunar geometry");
        compare(publicReflection.moon,publicMoon.moon,"Atlas never changes the common Moon");
        assert.ok(Math.abs(publicMoon.copy[1]-publicReflection.atlas[1])<1,"quote and selector share one primary content anchor at "+width);
        compare(privateJourney.moon,publicMoon.moon,"Pure view never changes the common Moon");
        if(width===393&&height===640){
          assert.ok(publicMoon.moon[2]*6/7>=width*.80,"short iPhone viewport gives the visible Moon at least 80% viewport width");
          const fixed=await layout();
          await until(()=>evalJS('!!document.querySelector("#main .gallery-content-jump")'),"short gallery gives a visible content jump");
          await evalJS('document.querySelector("#main .gallery-content-jump").click()');
          await until(()=>evalJS('document.querySelector("#main .gallery-content").scrollTop>50'),"secondary description reachable in the inner rail");
          const afterJump=await layout();
          compare(afterJump.moon,fixed.moon,"inner content scroll preserves moon");
          compare(afterJump.action,fixed.action,"inner content scroll preserves footer");
          await evalJS('document.querySelector("#main .gallery-content-jump").click()');
          await until(()=>evalJS('document.querySelector("#main .gallery-content").scrollTop<1'),"primary selector reachable again");
        }
      }
      compare(publicJourney.copy,publicReflection.copy,"public Moonphase copy geometry at "+width);
      assert.equal(privateJourney.copy,null,"signed-in Moonphase has no editorial rail");
      compare(privateReflection.atlas,publicReflection.atlas,"Reflection atlas geometry at "+width);
      const loader=loadingAtlas.atlas;
      assert.ok(loader && Math.abs(loader[0]-privateReflection.atlas[0])<1 && Math.abs(loader[1]-privateReflection.atlas[1])<2 && Math.abs(loader[2]-privateReflection.atlas[2])<1 && Math.abs(loader[3]-privateReflection.atlas[3])<2,"loading atlas uses identical frame at "+width+" "+JSON.stringify({loader,reflection:privateReflection.atlas}));
      console.log(JSON.stringify({width,height,header:publicMoon.header,moon:publicMoon.moon,visibleDiscDiameter:Math.round(publicMoon.moon[2]*6/7*10)/10,reflectionDiscDiameter:Math.round(publicReflection.moon[2]*6/7*10)/10,action:publicMoon.action,copy:publicReflection.copy,atlas:publicReflection.atlas}));
      await go("#account-app");
      await evalJS('[...document.querySelectorAll("#account-app button")].find(b=>b.textContent==="로그아웃").click()');
      await until(()=>evalJS('document.documentElement.dataset.auth==="signed-out"'),"fixture logged out");
    }
    // Compare the two actual adjacent breakpoint widths rather than only
    // representative devices, to guard against the moon jumping upward.
    await go("#moonphase");
    await send("Emulation.setDeviceMetricsOverride",{width:721,height:800,deviceScaleFactor:1,mobile:false});await sleep(150);
    const beforeBoundary=await layout();
    await send("Emulation.setDeviceMetricsOverride",{width:720,height:800,deviceScaleFactor:1,mobile:false});await sleep(150);
    const afterBoundary=await layout();
    assert.ok(Math.abs(beforeBoundary.moon[1]-afterBoundary.moon[1])<2 && Math.abs(beforeBoundary.moon[2]-afterBoundary.moon[2])<2,"continuous 721/720 moon geometry "+JSON.stringify({before:beforeBoundary.moon,after:afterBoundary.moon}));
    console.log("Breakpoint moon",JSON.stringify({before:beforeBoundary.moon,after:afterBoundary.moon}));
    await send("Emulation.setDeviceMetricsOverride",{width:560,height:800,deviceScaleFactor:1,mobile:false});await sleep(150);
    const midCompact=await layout();
    await send("Emulation.setDeviceMetricsOverride",{width:393,height:800,deviceScaleFactor:1,mobile:false});await sleep(150);
    const smallCompact=await layout();
    assert.ok(midCompact.moon[2]>=smallCompact.moon[2] && midCompact.moon[2]>=afterBoundary.moon[2]*.8 && midCompact.moon[2]<=afterBoundary.moon[2]+1,"intermediate compact moon stays substantial "+JSON.stringify({mid:midCompact.moon,small:smallCompact.moon}));
    console.log("Compact moon diameter",JSON.stringify({boundary:afterBoundary.moon[2],mid:midCompact.moon[2],small:smallCompact.moon[2]}));
    // Compact tall content must never hide the primary action below the fold.
    for(const w of [720,560,393]){
      await send("Emulation.setDeviceMetricsOverride",{width:w,height:800,deviceScaleFactor:1,mobile:false});await sleep(150);
      await evalJS('window.scrollTo(0,0)');await sleep(80);const atTop=await layout();
      assert.ok(atTop.action[1]+atTop.action[3]<=800,"compact action reachable without scrolling at "+w);
      assert.equal(await evalJS('(()=>{const n=document.querySelector(".welcome-grid .gallery-action-control"),r=n.getBoundingClientRect();return document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)?.closest(".gallery-action-control")===n})()'),true,"primary action hit target at "+w);
      await evalJS('window.scrollTo(0,document.documentElement.scrollHeight)');await sleep(80);const atBottom=await layout();
      compare(atBottom.action,atTop.action,"compact action stays fixed during scroll at "+w);
      await evalJS('window.scrollTo(0,0)');
    }
    assert.ok(Math.abs(afterBoundary.moon[1]-midCompact.moon[1])<1 && Math.abs(midCompact.moon[1]-smallCompact.moon[1])<1,"same top spacing throughout compact sizes");
    console.log("Compact moon top",JSON.stringify({boundary:afterBoundary.moon[1],mid:midCompact.moon[1],small:smallCompact.moon[1]}));
    await send("Emulation.setDeviceMetricsOverride",{width:721,height:1100,deviceScaleFactor:1,mobile:false});await sleep(150);
    const tallBefore=await layout();
    await send("Emulation.setDeviceMetricsOverride",{width:720,height:1100,deviceScaleFactor:1,mobile:false});await sleep(150);
    const tallAfter=await layout();
    assert.ok(Math.abs(tallBefore.moon[1]-tallAfter.moon[1])<2 && Math.abs(tallBefore.moon[2]-tallAfter.moon[2])<2,"tall breakpoint is continuous");
    await send("Emulation.setDeviceMetricsOverride",{width:320,height:720,deviceScaleFactor:1,mobile:false});await sleep(150);
    const tiny=await layout();
    for(let i=1;i<tiny.header.length;i++)assert.ok(tiny.header[i][0]>=tiny.header[i-1][0]+tiny.header[i-1][2],"320px nav does not overlap");
    assert.equal(tiny.overflow,false);
    // Actual normal-motion scroll: the viewport/selection frame stay in place
    // while content moves, including a passive outgoing glyph.
    await send("Emulation.setDeviceMetricsOverride",{width:960,height:800,deviceScaleFactor:1,mobile:false});
    await go("#main");
    await send("Emulation.setEmulatedMedia",{features:[{name:"prefers-reduced-motion",value:"no-preference"}]});
    await evalJS('document.querySelector(".axis-carousel button:first-child").click()');await sleep(350);
    const railMotion=()=>evalJS('(()=>{const n=document.querySelector(".axis-carousel-viewport"),s=n.querySelector(".axis-selection-frame"),r=n.getBoundingClientRect(),b=s.getBoundingClientRect();return {viewport:[r.x,r.y,r.width,r.height],frame:[b.x,b.y,b.width,b.height],moving:[...n.querySelectorAll("button")].some(e=>e.getAnimations().some(a=>a.playState==="running")),ghosts:n.querySelectorAll(".axis-item-exit").length}})()');
    const fixedBefore=await railMotion();
    await evalJS('document.querySelector(".axis-stepper").dispatchEvent(new WheelEvent("wheel",{bubbles:true,cancelable:true,deltaY:240}))');
    await until(async()=>{const m=await railMotion();return m.moving&&m.ghosts>0},"items physically slide through fixed rail");
    const during=await railMotion();
    compare(during.viewport,fixedBefore.viewport,"viewport remains fixed while items scroll");
    assert.ok(Math.abs(during.frame[1]-fixedBefore.frame[1])<1,"selection box stays vertically fixed while content moves");
    await sleep(350);
    assert.equal((await railMotion()).ghosts,0,"temporary offscreen item removed after motion");
    // Explicitly exercise the normal-motion shared idle controller. The rest
    // of this fixture uses reduced motion to keep geometry checks deterministic.
    await send("Emulation.setDeviceMetricsOverride",{width:393,height:852,deviceScaleFactor:1,mobile:false});
    await go("#moonphase");
    await evalJS('document.activeElement?.blur();window.scrollTo(0,0)');
    await send("Emulation.setEmulatedMedia",{features:[{name:"prefers-reduced-motion",value:"no-preference"}]});
    await send("Input.dispatchMouseEvent",{type:"mouseMoved",x:195,y:260});
    const awake=await layout();
    assert.equal(await evalJS('document.documentElement.dataset.galleryChrome'),"visible");
    await until(()=>evalJS('document.documentElement.dataset.galleryChrome==="hidden"'),"both bars hide after idle");
    await sleep(1100);
    const faded=await layout();
    compare(faded.moon,awake.moon,"idle fade does not move the moon");
    compare(faded.action,awake.action,"idle fade does not move the action");
    compare(faded.header,awake.header,"idle fade does not move the header");
    assert.deepEqual(await evalJS('[...document.querySelectorAll(".top-nav,#welcome-screen .gallery-action")].map(n=>getComputedStyle(n).opacity)'),["0","0"]);
    const actionPoint=await evalJS('(()=>{const r=document.querySelector("#welcome-screen .gallery-action-control").getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height/2}})()');
    const initialHash=await evalJS('location.hash');
    await send("Input.dispatchTouchEvent",{type:"touchStart",touchPoints:[actionPoint]});
    await send("Input.dispatchTouchEvent",{type:"touchEnd",touchPoints:[]});
    await until(()=>evalJS('document.documentElement.dataset.galleryChrome==="visible"'),"touch wakes both bars");
    assert.equal(await evalJS('location.hash'),initialHash,"touch into hidden button does not navigate");
    await send("Input.dispatchMouseEvent",{type:"mouseMoved",x:195,y:260});
    await until(()=>evalJS('document.documentElement.dataset.galleryChrome==="hidden"'),"idle after wake");
    await send("Input.dispatchKeyEvent",{type:"keyDown",key:"Tab",code:"Tab"});
    await send("Input.dispatchKeyEvent",{type:"keyUp",key:"Tab",code:"Tab"});
    await evalJS('document.querySelector(".brand-link").focus()');
    await sleep(2250);
    assert.equal(await evalJS('document.documentElement.dataset.galleryChrome'),"visible","keyboard focus keeps controls visible");
    await go("#account-app");await sleep(2500);
    assert.equal(await evalJS('document.documentElement.dataset.galleryChrome'),"visible","modal keeps controls visible");
    await go("#moonphase");await evalJS('document.activeElement?.blur()');
    await send("Emulation.setEmulatedMedia",{features:[{name:"prefers-reduced-motion",value:"reduce"}]});
    await sleep(2250);
    assert.equal(await evalJS('document.documentElement.dataset.galleryChrome'),"visible","reduced-motion chrome remains visible");
  } finally {
    ws?.close();
    if(child.exitCode===null && child.signalCode===null){
      const closed=new Promise(r=>child.once("close",r));child.kill();await closed;
    }
    await new Promise(r=>server.close(r));
    await rm(profile,{recursive:true,force:true,maxRetries:6,retryDelay:150});
  }
});
