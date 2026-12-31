import {useEffect,useRef,useState} from "react";
import {journeySteps,JOURNEY_SECONDS} from "./expression-journey.js";
export function useExpressionJourney(snapshot,screen,manifest,onFinish){
 const [state,setState]=useState({phase:"idle",step:0,values:null});
 const active=useRef(null);
 function cancel(reset=true){
  const job=active.current;active.current=null;
  if(job){job.controller.abort();cancelAnimationFrame(job.frame);}
  if(reset)setState({phase:"idle",step:0,values:null});
 }
 useEffect(()=>{cancel();return()=>cancel(false);},[snapshot,screen]);
 async function start(){
  if(!snapshot?.journey_choice||screen!=="journey")return;
  cancel();
  const job={controller:new AbortController(),frame:0};active.current=job;
  setState({phase:"loading",step:0,values:null,snapshot});
  try{
   const q=new URLSearchParams({conversation_choice:String(snapshot.journey_choice),selection_generation:String(snapshot.selection_generation)});
   const response=await fetch("/v1/moonphase/journey?"+q,{credentials:"same-origin",cache:"no-store",signal:job.controller.signal});
   if(!response.ok)throw new Error("여정을 불러올 수 없습니다.");
   const steps=journeySteps(await response.json(),snapshot,manifest);
   if(!steps)throw new Error("현재 월상과 여정의 분석 범위가 일치하지 않습니다.");
   if(active.current!==job)return;
   let started=null,last=-1;
   const finish=()=>{active.current=null;setState({phase:"done",step:JOURNEY_SECONDS,values:null,snapshot});onFinish?.();};
   job.finish=finish;
   const tick=now=>{
    if(active.current!==job)return;
    if(started===null)started=now;
    const step=Math.min(JOURNEY_SECONDS,Math.floor((now-started)/1000));
    if(step===JOURNEY_SECONDS){finish();return;}
    if(step!==last){last=step;setState({phase:"playing",step,values:steps[step],snapshot});}
    job.frame=requestAnimationFrame(tick);
   };
   job.frame=requestAnimationFrame(tick);
  }catch(error){if(active.current===job){active.current=null;setState({phase:"error",step:0,values:null,message:error.message,snapshot});}}
 }
 function skip(){const job=active.current;if(!job)return;cancelAnimationFrame(job.frame);if(job.finish)job.finish();else cancel();}
 return { ...(screen==="journey"&&state.snapshot===snapshot?state:{phase:"idle",step:0,values:null}),start,skip };
}
