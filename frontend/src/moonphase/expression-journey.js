import {decodeExpressionValues} from "./expression-contract.js";
export const JOURNEY_SECONDS=15;
const sameValues=(a,b)=>a.length===b.length&&a.every((v,i)=>v[0]===b[i][0]&&v[1]===b[i][1]);
export function journeySteps(response,snapshot,manifest){
 if(!response||response.selection_generation!==snapshot.selection_generation||Date.parse(response.start_utc)!==Date.parse(snapshot.start_utc)||Date.parse(response.end_utc)!==Date.parse(snapshot.end_utc))return null;
 const result=response.expression;
 if(!result||result.layout_version!==manifest.version||!Array.isArray(result.frames))return null;
 const current=decodeExpressionValues(snapshot.expression,manifest);
 if(!current||!result.frames.length||!result.frames.at(-1).final)return null;
 const start=Date.parse(snapshot.start_utc),end=Date.parse(snapshot.end_utc);
 if(!Number.isFinite(start)||!Number.isFinite(end)||end<=start)return null;
 let prior=-Infinity,unknown=false;
 const frames=[];
 for(let i=0;i<result.frames.length;i++){
  const frame=result.frames[i],known=frame.source_time_utc!==null,time=known?Date.parse(frame.source_time_utc):end;
  if(!Number.isFinite(time)||time<start||time>end||time<prior||unknown||Boolean(frame.final)!==(i===result.frames.length-1))return null;
  if(!known)unknown=true;prior=time;
  const values=decodeExpressionValues({layout_version:result.layout_version,current:frame.current},manifest);
  if(!values)return null;
  frames.push({time,values});
 }
 if(!sameValues(frames.at(-1).values,current))return null;
 const empty=Array.from({length:manifest.meaning_ids.length},()=>[0,0]);
 const steps=[];let cursor=0,last=empty;
 for(let second=0;second<JOURNEY_SECONDS;second++){
  const time=start+(end-start)*second/JOURNEY_SECONDS;
  while(cursor<frames.length&&frames[cursor].time<=time){last=frames[cursor++].values;}
  steps.push(last);
 }
 steps.push(current);return steps;
}
