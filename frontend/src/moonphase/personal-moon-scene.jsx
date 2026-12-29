import React,{useEffect,useLayoutEffect,useMemo,useRef,useState} from "react";
import GuideMoonSurface from "./guide-moon-surface.jsx";
import { slotLabelKo } from "../ui-ko.js";
import { axis_centers } from "../../../src/eidos/moonphase/geometry-approved.json";
import { identity, getGalleryRotation, setGalleryRotation, alignAxis, interpolate, axisRotation, quatMultiply, publicSpinAxis, cameraVector, rotate } from "./guide-geometry.js";
import { openCurrentCellEvidence } from "./current-evidence.js";
import { buildAnimalAnchorParticles } from "./animal-anchor-particles.js";
import LunarPointCanvas from "./lunar-point-canvas.jsx";

export default function PersonalMoonScene({markers,focusRequest,onFrontAxis,active,interactive,onReady,showAnimalAnchors=false,selectedAxis=null,animalRatios=null,activeAxes=null}){
 const [rotation,setRotation]=useState(getGalleryRotation),[ready,setReady]=useState(false);
 const latest=useRef(getGalleryRotation()),keyboard=useRef(null),moving=useRef(false);
 const points=useMemo(()=>markers.filter(p=>Number.isInteger(p.brightness)&&p.brightness>0).map(p=>({...p,camera:cameraVector(p.coordinates)})),[markers]);
 const anchors=useMemo(()=>showAnimalAnchors?buildAnimalAnchorParticles(selectedAxis,false,animalRatios,activeAxes):[],[showAnimalAnchors,selectedAxis,animalRatios,activeAxes]);
 latest.current=rotation;
 useLayoutEffect(()=>{keyboard.current=null;},[points,anchors]);
 const readyChange=React.useCallback(value=>{setReady(value);onReady(value);},[onReady]);
 const lastFront=useRef(null);
 useEffect(()=>{
  if(!active||!interactive||!onFrontAxis){lastFront.current=null;return;}
  let best=null,depth=-Infinity;
  for(const axis of axis_centers){const z=rotate(rotation,cameraVector(axis.coordinates))[2];if(z>depth){depth=z;best=axis.axis_id;}}
  if(best!==lastFront.current){lastFront.current=best;onFrontAxis(best);}
 },[rotation,active,interactive,onFrontAxis]);

 useEffect(()=>{
  if(!active||!ready||!interactive||!focusRequest)return;
  const target=axis_centers.find(axis=>axis.axis_id===focusRequest.axisId)?.coordinates;
  if(!target)return;
  const from=latest.current,to=alignAxis(from,target);
  const update=q=>{latest.current=q;setGalleryRotation(q);setRotation(q);};
  if(window.matchMedia("(prefers-reduced-motion: reduce)").matches){update(to);return;}
  moving.current=true;let frame=0,start=performance.now();
  const step=now=>{const t=Math.min(1,(now-start)/650);update(interpolate(from,to,1-Math.pow(1-t,3)));
   if(t<1)frame=requestAnimationFrame(step);else moving.current=false;
  };
  frame=requestAnimationFrame(step);return()=>{cancelAnimationFrame(frame);moving.current=false;};
 },[focusRequest,active,ready,interactive]);
 useEffect(()=>{
  if(!active||!ready)return;
  const reduced=window.matchMedia("(prefers-reduced-motion: reduce)");
  let frame=0,previous=null;
  const tick=now=>{
   if(document.hidden||reduced.matches||moving.current){previous=null;}
   else if(previous===null){previous=now;}
   else if(now-previous>=1000/30){
    const step=Math.min(100,now-previous)*2*Math.PI/60000;previous=now;
    const next=quatMultiply(axisRotation(publicSpinAxis,step),latest.current);latest.current=next;setGalleryRotation(next);setRotation(next);
   }
   frame=requestAnimationFrame(tick);
  };
  frame=requestAnimationFrame(tick);return()=>cancelAnimationFrame(frame);
 },[active,ready]);
 const visible=()=>points.filter(p=>p.emphasized&&rotate(latest.current,p.camera)[2]>0);
 const click=e=>{
  if(!interactive||!ready)return;
  const rect=e.currentTarget.getBoundingClientRect(),x=(e.clientX-rect.left)/rect.width*2-1,y=1-(e.clientY-rect.top)/rect.height*2;
  let nearest=null,distance=(12/rect.width)**2;
  for(const p of visible()){
   const [cx,cy]=rotate(latest.current,p.camera),d=(cx*120/140-x)**2+(cy*120/140-y)**2;
   if(d<distance){distance=d;nearest=p;}
  }
  if(nearest)openCurrentCellEvidence(nearest.slotId);
 };
 const key=e=>{
  if(!interactive||!ready||!["ArrowLeft","ArrowRight","Enter"," "].includes(e.key))return;
  e.preventDefault();const current=visible();if(!current.length)return;
  if(e.key==="Enter"||e.key===" "){
   const selected=points.find(p=>p.slotId===keyboard.current&&p.emphasized)||current[0];
   openCurrentCellEvidence(selected.slotId);return;
  }
  const index=current.findIndex(p=>p.slotId===keyboard.current);
  const next=current[(Math.max(0,index)+(e.key==="ArrowRight"?1:current.length-1))%current.length];
  keyboard.current=next.slotId;
  e.currentTarget.setAttribute("aria-label",slotLabelKo(next.slotId)+" · 밝기 "+next.brightness+" · Enter 키로 원문 확인");
 };
 return <>
  <GuideMoonSurface rotation={active&&ready?rotation:identity} active={active} className="moonphase-sphere personal-moon-surface"/>
  <LunarPointCanvas rotation={rotation} active={active} points={points} anchors={anchors} onReady={readyChange} className="moonphase-sphere personal-moon-points" interactive={interactive} onClick={click} onKeyDown={key}/>
 </>;
}
