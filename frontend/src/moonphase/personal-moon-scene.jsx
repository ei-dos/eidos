import React,{useEffect,useMemo,useRef,useState} from "react";
import GuideMoonSurface from "./guide-moon-surface.jsx";
import { axis_centers } from "../../../src/eidos/moonphase/geometry-approved.json";
import { getGalleryRotation } from "./guide-geometry.js";
import {sharedGalleryOrbit,createGalleryOrbitStepper,createGalleryFocus,createGalleryFrameClock} from "./gallery-orbit.js";
import { buildConstellationParticles } from "./constellation-particles.js";
import LunarPointCanvas from "./lunar-point-canvas.jsx";
import ConstellationTargets from "./constellation-targets.jsx";
import {createExpressionBuffer,updateExpressionBuffer} from "./expression-buffer.js";

export const personalGalleryOrbit=sharedGalleryOrbit(axis_centers);

export default function PersonalMoonScene({replaying=false,reading=false,quality="auto",zoom=1,expressionGeometry=null,expressionCurrent=null,snapshotCells=[],selectionGeneration=null,focusRequest,onFrontAxis,active,interactive,onSelectAxis,onReady,showConstellationAnchors=false,selectedAxis=null,constellationRatios=null,activeAxes=null}){
 const [rotation,setRotation]=useState(getGalleryRotation),[ready,setReady]=useState(false);
 const latest=useRef(getGalleryRotation()),moving=useRef(false);
 const consumedFocus=useRef(null);
 const expressionState=useMemo(()=>{
  if(!expressionGeometry?.mapping)return null;
  try{return createExpressionBuffer(expressionGeometry.mapping);}catch{return null;}
 },[expressionGeometry]);
 const expressionReady=Boolean(expressionState&&expressionCurrent?.selection_generation===selectionGeneration&&expressionGeometry?.layout_version===expressionCurrent?.layout_version&&Array.isArray(expressionCurrent?.values));
  const anchors=useMemo(()=>showConstellationAnchors?buildConstellationParticles(selectedAxis,false,constellationRatios,activeAxes):[],[showConstellationAnchors,selectedAxis,constellationRatios,activeAxes]);
 const expressionUpdate=useMemo(()=>expressionReady?updateExpressionBuffer(expressionState,expressionCurrent.values,activeAxes,expressionCurrent.display_profile):null,[expressionReady,expressionState,expressionCurrent,activeAxes]);
 latest.current=rotation;
 const readyChange=React.useCallback(value=>{setReady(value);onReady(value);},[onReady]);
 const lastFront=useRef(null);
 useEffect(()=>{
  if(!active||!interactive||!onFrontAxis){lastFront.current=null;return;}
  const best=personalGalleryOrbit.frontAt(rotation);
  if(best!==lastFront.current){lastFront.current=best;onFrontAxis(best);}
 },[rotation,active,interactive,onFrontAxis]);

 useEffect(()=>{
  if(!active||!ready||!interactive||!focusRequest||consumedFocus.current===focusRequest)return;
  const focus=createGalleryFocus(personalGalleryOrbit,focusRequest.axisId);
  if(!focus)return;
  consumedFocus.current=focusRequest;
  const update=q=>{latest.current=q;setRotation(q);};
  if(window.matchMedia("(prefers-reduced-motion: reduce)").matches){update(focus(1));return;}
  moving.current=true;let frame=0,start=performance.now();
  const step=now=>{const t=Math.min(1,(now-start)/650);update(focus(t));
   if(t<1)frame=requestAnimationFrame(step);else {moving.current=false;}
  };
  frame=requestAnimationFrame(step);return()=>{cancelAnimationFrame(frame);moving.current=false;};
 },[focusRequest,active,ready,interactive]);
 useEffect(()=>{if(active){const q=getGalleryRotation();latest.current=q;setRotation(q);}},[active]);
 useEffect(()=>{
  if(!active||!ready)return;
  const reduced=window.matchMedia("(prefers-reduced-motion: reduce)");
  let frame=0;
  const clock=createGalleryFrameClock(),advance=createGalleryOrbitStepper();
  const tick=now=>{
   if(document.hidden||reduced.matches||moving.current||reading||zoom>1.01){clock.reset();}
   else {
    const elapsed=clock.sample(now);
    if(elapsed!==null){const next=advance(elapsed*(replaying?1.5:1));latest.current=next;setRotation(next);}
   }
   frame=requestAnimationFrame(tick);
  };
  frame=requestAnimationFrame(tick);return()=>cancelAnimationFrame(frame);
 },[active,ready,replaying,reading,zoom]);
 return <>
  <GuideMoonSurface rotation={rotation} zoom={zoom} quality={quality} active={active} className="moonphase-sphere personal-moon-surface"/>
  <LunarPointCanvas rotation={rotation} zoom={zoom} quality={quality} active={active} anchors={anchors} expressionState={expressionReady?expressionState:null} expressionUpdate={expressionUpdate} onReady={readyChange} className="moonphase-sphere personal-moon-points"/>
  {interactive&&ready&&onSelectAxis&&<ConstellationTargets rotation={rotation} selected={selectedAxis} onSelect={onSelectAxis} zoom={zoom}/>}
 </>;
}
