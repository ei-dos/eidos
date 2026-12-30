import React,{useEffect,useMemo,useRef,useState} from "react";
import GuideMoonSurface from "./guide-moon-surface.jsx";
import { axis_centers } from "../../../src/eidos/moonphase/geometry-approved.json";
import { getGalleryRotation, cameraVector } from "./guide-geometry.js";
import {sharedGalleryOrbit,createGalleryOrbitStepper,createGalleryFocus} from "./gallery-orbit.js";
import { buildAnimalAnchorParticles } from "./animal-anchor-particles.js";
import LunarPointCanvas from "./lunar-point-canvas.jsx";
import {createExpressionBuffer,updateExpressionBuffer} from "./expression-buffer.js";

export const personalGalleryOrbit=sharedGalleryOrbit(axis_centers);

export default function PersonalMoonScene({replaying=false,markers,zoom=1,expressionGeometry=null,expressionCurrent=null,snapshotCells=[],selectionGeneration=null,focusRequest,onFrontAxis,active,interactive,onReady,showAnimalAnchors=false,selectedAxis=null,animalRatios=null,activeAxes=null}){
 const [rotation,setRotation]=useState(getGalleryRotation),[ready,setReady]=useState(false);
 const latest=useRef(getGalleryRotation()),moving=useRef(false);
 const consumedFocus=useRef(null);
 const expressionState=useMemo(()=>{
  if(!expressionGeometry?.mapping)return null;
  try{return createExpressionBuffer(expressionGeometry.mapping);}catch{return null;}
 },[expressionGeometry]);
 const expressionReady=Boolean(expressionState&&expressionCurrent?.selection_generation===selectionGeneration&&expressionGeometry?.layout_version===expressionCurrent?.layout_version&&Array.isArray(expressionCurrent?.values));
 const points=useMemo(()=>expressionReady?[]:markers.filter(p=>Number.isInteger(p.brightness)&&p.brightness>0).map(p=>({...p,camera:cameraVector(p.coordinates)})),[expressionReady,markers]);
 const anchors=useMemo(()=>showAnimalAnchors?buildAnimalAnchorParticles(selectedAxis,false,animalRatios,activeAxes):[],[showAnimalAnchors,selectedAxis,animalRatios,activeAxes]);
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
  let frame=0,previous=null,advance=null;
  const tick=now=>{
   if(document.hidden||reduced.matches||moving.current||zoom>1.01){previous=null;advance=null;}
   else if(previous===null){previous=now;advance=createGalleryOrbitStepper();}
   else if(now-previous>=1000/30){
    const step=Math.min(100,now-previous)*(replaying?4:1);previous=now;
    const next=advance(step);latest.current=next;setRotation(next);
   }
   frame=requestAnimationFrame(tick);
  };
  frame=requestAnimationFrame(tick);return()=>cancelAnimationFrame(frame);
 },[active,ready,replaying,zoom]);
 return <>
  <GuideMoonSurface rotation={rotation} zoom={zoom} active={active} className="moonphase-sphere personal-moon-surface"/>
  <LunarPointCanvas rotation={rotation} zoom={zoom} active={active} points={points} anchors={anchors} expressionState={expressionReady?expressionState:null} expressionUpdate={expressionUpdate} onReady={readyChange} className="moonphase-sphere personal-moon-points"/>
 </>;
}
