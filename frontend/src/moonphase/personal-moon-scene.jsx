import React,{useEffect,useMemo,useRef,useState} from "react";
import GuideMoonSurface from "./guide-moon-surface.jsx";
import { axis_centers } from "../../../src/eidos/moonphase/geometry-approved.json";
import { getGalleryRotation, setGalleryRotation, alignAxis, interpolate, axisRotation, quatMultiply, publicSpinAxis, cameraVector, rotate } from "./guide-geometry.js";
import { buildAnimalAnchorParticles } from "./animal-anchor-particles.js";
import LunarPointCanvas from "./lunar-point-canvas.jsx";
import { createDirectionalBufferState, decodeDirectionalPositions, hasUsableDirectionalResult, mergeSnapshotCellsIntoDirectionalLights, updateDirectionalActiveBuffer } from "./lunar-point-buffer.js";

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
  let best=null,depth=-Infinity;
  for(const axis of axis_centers){const z=rotate(rotation,cameraVector(axis.coordinates))[2];if(z>depth){depth=z;best=axis.axis_id;}}
  if(best!==lastFront.current){lastFront.current=best;onFrontAxis(best);}
 },[rotation,active,interactive,onFrontAxis]);

 useEffect(()=>{
  if(!active||!ready||!interactive||!focusRequest||consumedFocus.current===focusRequest)return;
  const target=axis_centers.find(axis=>axis.axis_id===focusRequest.axisId)?.coordinates;
  if(!target)return;
  consumedFocus.current=focusRequest;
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
 return <>
  <GuideMoonSurface rotation={rotation} active={active} className="moonphase-sphere personal-moon-surface"/>
  <LunarPointCanvas rotation={rotation} active={active} points={points} anchors={anchors} directionalState={directionalReady?directionalState:null} directionalUpdate={directionalUpdate} onReady={readyChange} className="moonphase-sphere personal-moon-points"/>
 </>;
}
