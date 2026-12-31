import React,{useCallback,useEffect,useState} from "react";
import {createRoot} from "react-dom/client";
import LunarPointCanvas from "../src/moonphase/lunar-point-canvas.jsx";
import {createExpressionBuffer,updateExpressionBuffer} from "../src/moonphase/expression-buffer.js";

const query=new URLSearchParams(location.search);
const cellCount=1_080_000;
const activeCount=Number(query.get("active"));
const scenario=query.get("scenario");
const quality=query.get("quality")==="high"?"high":"auto";
const sampleFrames=Number(query.get("frames"))||32;
const glowShaderSha256=query.get("shader")||"unknown";
const heap=()=>performance.memory?.usedJSHeapSize??null;
const heapBeforeData=heap();

// Synthetic approved-shape layout: 10,800 meanings own 100 fixed addresses each.
const mapping=new ArrayBuffer(cellCount*3);
const meaning=new Uint16Array(mapping,0,cellCount);
const rank=new Uint8Array(mapping,cellCount*2,cellCount);
for(let i=0;i<cellCount;i++){meaning[i]=Math.floor(i/100);rank[i]=i%100;}
const expressionState=createExpressionBuffer(mapping);
const perMeaning=activeCount===cellCount?100:activeCount===10_800?1:0;
const values=Array.from({length:10_800},()=>[perMeaning,67]);
const expressionUpdate=updateExpressionBuffer(expressionState,values);
const heapAfterData=heap();
const typedArrayBytes=mapping.byteLength+expressionState.positions.byteLength+expressionState.active.byteLength;
window.gc?.();

const frameIntervals=[],submitSamples=[],zoomSamples=[];
let lastRaf=null,uploadedBufferBytes=0,bufferUploadCpuMs=0,ready=false;
const glPrototype=WebGLRenderingContext.prototype;
const originalBufferData=glPrototype.bufferData;
glPrototype.bufferData=function(target,data,usage){
  const start=performance.now();
  const result=originalBufferData.call(this,target,data,usage);
  if(data?.byteLength){uploadedBufferBytes+=data.byteLength;bufferUploadCpuMs+=performance.now()-start;}
  return result;
};

function percentile(values,p){
  const sorted=[...values].sort((a,b)=>a-b);
  return sorted.length?sorted[Math.min(sorted.length-1,Math.floor((sorted.length-1)*p))]:null;
}
const round=value=>value==null?null:+value.toFixed(4);

function App(){
  const [rotation,setRotation]=useState([1,0,0,0]);
  const [zoom,setZoom]=useState(1);
  const onReady=useCallback(value=>{ready ||= value;},[]);
  window.__e110SetView=(nextZoom,angle=0)=>{setZoom(nextZoom);setRotation([Math.cos(angle/2),0,Math.sin(angle/2),0]);};
  useEffect(()=>{
    let n=0;
    const tick=timestamp=>{
      if(lastRaf!==null)frameIntervals.push(timestamp-lastRaf);
      lastRaf=timestamp;
      n++;
      setRotation([Math.cos(n*.004),0,Math.sin(n*.004),0]);
      const nextZoom=1.125+0.125*Math.sin(n*2*Math.PI/sampleFrames);
      zoomSamples.push(nextZoom);setZoom(nextZoom);
      const submit=Number(document.querySelector("canvas")?.dataset.renderSubmitMs);
      if(Number.isFinite(submit))submitSamples.push(submit);
      if(n<sampleFrames+2){requestAnimationFrame(tick);return;}
      requestAnimationFrame(()=>{
        const canvas=document.querySelector("canvas"),gl=canvas?.getContext("webgl");
        if(!gl){document.body.dataset.done="true";document.querySelector("#result").textContent=JSON.stringify({scenario,quality,ready:false,error:"WebGL unavailable"});return;}
        const info=gl.getExtension("WEBGL_debug_renderer_info");
        const gpuRenderer=info?gl.getParameter(info.UNMASKED_RENDERER_WEBGL)||"unknown":"debug renderer unavailable";
        const finishStart=performance.now();gl.finish();const finishMs=performance.now()-finishStart;
        const heapAfterUpload=heap();window.gc?.();const heapAfterGc=heap();
        const data=canvas.dataset;
        const result={scenario,quality,requestedActiveCount:activeCount,ready,gpuRenderer,positionCount:Number(data.positionCount),activeCount:Number(data.litCount),enabledCount:Number(data.enabledCount),expressionInstances:Number(data.expressionInstances),drawCallsPerFrame:Number(data.renderDrawCalls),renderDpr:Number(data.renderDpr),autoResolutionScale:Number(data.autoResolutionScale),budgetLimited:data.renderBudgetLimited==="true",frameCount:frameIntervals.length,measuredSeconds:round(frameIntervals.reduce((sum,x)=>sum+x,0)/1000),frameP50Ms:round(percentile(frameIntervals,.5)),frameP95Ms:round(percentile(frameIntervals,.95)),frameMaxMs:round(percentile(frameIntervals,1)),submitSamples:submitSamples.length,submitP50Ms:round(percentile(submitSamples,.5)),submitP95Ms:round(percentile(submitSamples,.95)),memory:{jsHeapBeforeData:heapBeforeData,jsHeapAfterData:heapAfterData,jsHeapAfterUpload:heapAfterUpload,jsHeapAfterGc:heapAfterGc,typedArrayBytes,uploadedBufferBytes,bufferUploadCpuMs:round(bufferUploadCpuMs)},finishMs:round(finishMs),rotationSamples:n,zoomMin:round(Math.min(...zoomSamples)),zoomMax:round(Math.max(...zoomSamples)),glowShaderSha256};
        document.querySelector("#result").textContent=JSON.stringify(result);
        document.body.dataset.done="true";
      });
    };
    requestAnimationFrame(tick);
  },[]);
  return <LunarPointCanvas rotation={rotation} zoom={zoom} quality={quality} active anchors={[]} expressionState={expressionState} expressionUpdate={expressionUpdate} onReady={onReady} className="bench"/>;
}

createRoot(document.getElementById("root")).render(<App/>);
