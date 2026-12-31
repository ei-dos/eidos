import React, { useEffect, useLayoutEffect, useRef, useState } from "react";
import { axes, ConstellationGlyph } from "./constellation-glyph.jsx";
import { values, axisName } from "./guide-values.js";
import { axisWindow, pairedAxisWindow } from "./view.js";
import {axisMotionPlan,AXIS_MOTION_MS,AXIS_MOTION_EASING} from "./axis-motion.js";

const byId = new Map(axes.map(axis => [axis[0], axis]));
import { GalleryRail } from "./gallery-frame.jsx";
import { GALLERY_COMPACT_MEDIA } from "./gallery-layout.js";

function AxisItemContent({axisId,selected=false}) {
 const axis=byId.get(axisId);
 if(!axis)return null;
 return <span className="axis-item-content"><ConstellationGlyph id={axisId} selected={selected}/><span className="reflection-axis-value">{values[axisId]?.label}</span></span>;
}

function AxisItem({ axisId, selected, count, onSelect, position }) {
 const axis = byId.get(axisId);
 if (!axis) return null;
 const label = axisName(axisId) + (Number.isInteger(count) ? " · " + count + "개 점등" : "");
 return <button type="button" className="axis-item" aria-label={label} title={label}
   data-axis-id={axisId} data-axis-position={position} aria-pressed={selected} onClick={() => onSelect(axisId)}>
   <AxisItemContent axisId={axisId} selected={selected}/>
 </button>;
}
export default function AxisGrid({ ids, current, onSelect, counts, id }) {
  const [compact, setCompact] = useState(() => window.matchMedia(GALLERY_COMPACT_MEDIA).matches);
  useEffect(() => {
    const media = window.matchMedia(GALLERY_COMPACT_MEDIA);
    const update = () => setCompact(media.matches);
    media.addEventListener("change", update);
    return () => media.removeEventListener("change", update);
  }, []);
  const visible = compact ? pairedAxisWindow(ids,current) : axisWindow(ids,current,2);
  const viewport=useRef(null),selectionFrame=useRef(null),previous=useRef(null);
  const animations=useRef([]),exitTimer=useRef(null);
  const [ghosts,setGhosts]=useState([]);
  const orderKey=visible.join("|");
  const measureFrame=()=>{
    const selected=viewport.current?.querySelector("button[aria-pressed=true]");
    const content=selected?.querySelector(".axis-item-content"), frame=selectionFrame.current;
    if(!content||!frame)return;
    const metrics={left:selected.offsetLeft+content.offsetLeft,top:selected.offsetTop+content.offsetTop,
      width:content.offsetWidth,height:content.offsetHeight};
    for(const [name,value] of Object.entries(metrics))frame.style.setProperty("--selection-"+name,value+"px");
    frame.dataset.ready="true";
  };
  useLayoutEffect(()=>{
    const region=viewport.current;if(!region)return;
    for(const animation of animations.current)animation.cancel();
    animations.current=[];
    if(exitTimer.current!==null){clearTimeout(exitTimer.current);exitTimer.current=null;}
    const nodes=[...region.querySelectorAll("button.axis-item")];
    const next=new Map(nodes.map(node=>[node.dataset.axisId,{x:node.offsetLeft,y:node.offsetTop,w:node.offsetWidth,h:node.offsetHeight}]));
    const old=previous.current;
    previous.current={compact,boxes:next};
    measureFrame();
    if(!old||old.compact!==compact||window.matchMedia("(prefers-reduced-motion: reduce)").matches){
      setGhosts([]);return;
    }
    const plan=axisMotionPlan(old.boxes,next);
    if(!plan.shift){setGhosts([]);return;}
    const {shift}=plan;
    for(const node of nodes){
      const move=plan.moves.get(node.dataset.axisId)||shift;
      if(Math.abs(move.x)+Math.abs(move.y)<1||!node.animate)continue;
      animations.current.push(node.animate([{transform:`translate(${move.x}px,${move.y}px)`},{transform:"translate(0,0)"}],
        {duration:AXIS_MOTION_MS,easing:AXIS_MOTION_EASING}));
    }
    setGhosts(plan.exiting.map(([axisId,box])=>({axisId,box,shift})));
    exitTimer.current=setTimeout(()=>{setGhosts([]);exitTimer.current=null;},AXIS_MOTION_MS);
  },[current,compact,orderKey]);
  useLayoutEffect(()=>{
    const region=viewport.current;if(!region)return;
    const observer=new ResizeObserver(measureFrame);observer.observe(region);measureFrame();
    return()=>observer.disconnect();
  },[]);
  useEffect(()=>()=>{for(const animation of animations.current)animation.cancel();if(exitTimer.current!==null)clearTimeout(exitTimer.current);},[]);

  return <GalleryRail as="nav" slot="axes" variant="atlas" id={id} className="reflection-axis-grid axis-carousel" tabIndex={0}
    aria-label="열두 가치 별자리: 선택 또는 방향키">
    <div className="axis-carousel-viewport" ref={viewport} style={{"--axis-motion-duration":AXIS_MOTION_MS+"ms","--axis-motion-easing":AXIS_MOTION_EASING}}>
      {visible.map((axisId,index) => axisId==null ? <span key={"empty-"+index} aria-hidden="true"/> : <AxisItem key={axisId} axisId={axisId} selected={current===axisId}
        position={ids.indexOf(axisId)+1} count={counts?.[axisId]} onSelect={onSelect}/>)}
      {ghosts.map(({axisId,box,shift})=><span key={"exit-"+axisId} className="axis-item axis-item-exit" aria-hidden="true"
        style={{left:box.x,top:box.y,width:box.w,height:box.h,"--axis-exit-x":-shift.x+"px","--axis-exit-y":-shift.y+"px"}}>
        <AxisItemContent axisId={axisId}/></span>)}
      <span className="axis-selection-frame" ref={selectionFrame} aria-hidden="true"/>
    </div>
  </GalleryRail>;
}
