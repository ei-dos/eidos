import React,{useEffect,useMemo,useRef,useState} from "react";
import GuideMoonSurface from "./guide-moon-surface.jsx";
import { axis_centers } from "../../../src/eidos/moonphase/geometry-approved.json";
import { getGalleryRotation, setGalleryRotation, interpolate, cameraVector } from "./guide-geometry.js";
import {sharedGalleryOrbit,createGalleryOrbitStepper,setGalleryOrbitPhase} from "./gallery-orbit.js";
import { buildAnimalAnchorParticles } from "./animal-anchor-particles.js";
import LunarPointCanvas from "./lunar-point-canvas.jsx";
import { createDirectionalBufferState, decodeDirectionalPositions, hasUsableDirectionalResult, mergeSnapshotCellsIntoDirectionalLights, updateDirectionalActiveBuffer } from "./lunar-point-buffer.js";

export const personalGalleryOrbit=sharedGalleryOrbit(axis_centers);

export default function PersonalMoonScene({markers,directionalGeometry=null,directionalCurrent=null,snapshotCells=[],selectionGeneration=null,focusRequest,onFrontAxis,active,interactive,onReady,showAnimalAnchors=false,selectedAxis=null,animalRatios=null,activeAxes=null}){
 const [rotation,setRotation]=useState(getGalleryRotation),[ready,setReady]=useState(false);
 const latest=useRef(getGalleryRotation()),moving=useRef(false);
 const consumedFocus=useRef(null);
 const directionalState=useMemo(()=>{
  if(!directionalGeometry)return null;
  try{return createDirectionalBufferState(decodeDirectionalPositions(directionalGeometry),directionalGeometry.index_manifest);}
  catch{return null;}
 },[directionalGeometry]);
 const directionalReady=hasUsableDirectionalResult(directionalState,directionalCurrent,selectionGeneration);
 const points=useMemo(()=>directionalReady?[]:markers.filter(p=>Number.isInteger(p.brightness)&&p.brightness>0).map(p=>({...p,camera:cameraVector(p.coordinates)})),[directionalReady,markers]);
 const anchors=useMemo(()=>!directionalReady&&showAnimalAnchors?buildAnimalAnchorParticles(selectedAxis,false,animalRatios,activeAxes):[],[directionalReady,showAnimalAnchors,selectedAxis,animalRatios,activeAxes]);
 const directionalLights=useMemo(()=>directionalReady
  ? mergeSnapshotCellsIntoDirectionalLights(directionalState,directionalCurrent?.lights || [],snapshotCells)
  : [],[directionalReady,directionalState,directionalCurrent,snapshotCells]);
 const directionalUpdate=useMemo(()=>directionalReady
  ? updateDirectionalActiveBuffer(directionalState,directionalLights)
  : null,[directionalReady,directionalState,directionalLights]);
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
  const phase=personalGalleryOrbit.ids.indexOf(focusRequest.axisId);
  if(phase<0)return;
  consumedFocus.current=focusRequest;
  const from=latest.current,to=personalGalleryOrbit.rotationAt(phase);
  const update=q=>{latest.current=q;setGalleryRotation(q);setRotation(q);};
  if(window.matchMedia("(prefers-reduced-motion: reduce)").matches){update(to);setGalleryOrbitPhase(phase);return;}
  moving.current=true;let frame=0,start=performance.now();
  const step=now=>{const t=Math.min(1,(now-start)/650);update(interpolate(from,to,1-Math.pow(1-t,3)));
   if(t<1)frame=requestAnimationFrame(step);else {setGalleryOrbitPhase(phase);moving.current=false;}
  };
  frame=requestAnimationFrame(step);return()=>{cancelAnimationFrame(frame);moving.current=false;};
 },[focusRequest,active,ready,interactive]);
 useEffect(()=>{if(active){const q=getGalleryRotation();latest.current=q;setRotation(q);}},[active]);
 useEffect(()=>{
  if(!active||!ready)return;
  const reduced=window.matchMedia("(prefers-reduced-motion: reduce)");
  let frame=0,previous=null,advance=null;
  const tick=now=>{
   if(document.hidden||reduced.matches||moving.current){previous=null;advance=null;}
   else if(previous===null){previous=now;advance=createGalleryOrbitStepper(personalGalleryOrbit,latest.current);}
   else if(now-previous>=1000/30){
    const step=Math.min(100,now-previous);previous=now;
    const next=advance(step);latest.current=next;setGalleryRotation(next);setRotation(next);
   }
   frame=requestAnimationFrame(tick);
  };
  frame=requestAnimationFrame(tick);return()=>cancelAnimationFrame(frame);
 },[active,ready]);
 return <>
  <GuideMoonSurface rotation={rotation} active={active} className="moonphase-sphere personal-moon-surface"/>
  <LunarPointCanvas rotation={rotation} active={active} points={points} anchors={anchors} directionalState={directionalReady?directionalState:null} directionalUpdate={directionalUpdate} onReady={readyChange} className="moonphase-sphere personal-moon-points"/>
 </>;
}
