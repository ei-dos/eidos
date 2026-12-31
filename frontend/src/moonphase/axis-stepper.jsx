import React, { useEffect, useLayoutEffect, useRef } from "react";
import { adjacentAxis } from "./view.js";
import { createAxisWheelGesture } from "./axis-wheel-gesture.js";
import { AXIS_MOTION_MS, AXIS_MOTION_EASING } from "./axis-motion.js";
import { GALLERY_COMPACT_MEDIA } from "./gallery-layout.js";

const SWIPE_THRESHOLD = 55;

export function useAxisStepper(region, { ids, current, onSelect }) {
  const latest = useRef({ ids, current, onSelect });
  latest.current = { ids, current, onSelect };
  const move = direction => {
    const state = latest.current;
    const id = adjacentAxis(state.ids, state.current, direction);
    if (id && id !== state.current) { latest.current = { ...state, current: id }; state.onSelect(id); }
  };
  useEffect(() => {
    const observation = region.current;
    const node = observation?.closest(".gallery-frame");
    if (!node) return;
    const media = window.matchMedia(GALLERY_COMPACT_MEDIA);
    const active = () => node.dataset.galleryMode === "reflection";
    const targetArea = target => {
      if(!active()||!target?.closest)return null;
      const panel=target.closest(".guide-detail,.axis-detail");
      if(panel&&panel.contains(observation))return panel;
      return media.matches ? target.closest(".axis-carousel") : null;
    };
    const canRead = (area,delta) => area.matches(".guide-detail,.axis-detail") &&
      area.scrollHeight>area.clientHeight+1 && (delta>0?area.scrollTop+area.clientHeight<area.scrollHeight-1:area.scrollTop>1);
    const stepWheel=createAxisWheelGesture();
    let touch=null;
    const wheel = event => {
      const area=targetArea(event.target);
      if (!area || event.ctrlKey || Math.abs(event.deltaY) <= Math.abs(event.deltaX) || canRead(area,event.deltaY)) return;
      const delta = event.deltaY * (event.deltaMode === 1 ? 64 : event.deltaMode === 2 ? area.clientHeight : 1);
      if (!delta) return;
      if (event.cancelable) event.preventDefault();
      const direction=stepWheel(delta,performance.now());
      if(direction)move(direction);
    };
    const startTouch = event => {
      const area=targetArea(event.target);
      if (!area || event.touches.length !== 1) { touch = null; return; }
      touch = { area, x: event.touches[0].clientX, y: event.touches[0].clientY, claimed: false, native: false };
    };
    const moveTouch = event => {
      if (!touch || event.touches.length !== 1 || touch.native) { touch = null; return; }
      const dx = touch.x - event.touches[0].clientX, dy = touch.y - event.touches[0].clientY;
      if (!touch.claimed && Math.abs(dy) < 6) return;
      if (!touch.claimed && (Math.abs(dx) >= Math.abs(dy) || canRead(touch.area,dy))) { touch.native = true; return; }
      touch.claimed = true;
      if (event.cancelable) event.preventDefault();
    };
    const endTouch = event => {
      if (touch?.claimed && event.changedTouches.length) {
        const delta = touch.y - event.changedTouches[0].clientY;
        if (Math.abs(delta) >= SWIPE_THRESHOLD) move(Math.sign(delta));
      }
      touch = null;
    };
    const cancelTouch = () => { touch = null; };
    const keydown=event=>{
      if(!active()||!event.target?.closest?.(".axis-carousel,.axis-stepper,.axis-cue-button")||event.target?.matches?.("input,select,textarea,[contenteditable=true]"))return;
      if(!["ArrowUp","ArrowDown","Home","End"].includes(event.key))return;
      event.preventDefault();
      const focusItem=Boolean(event.target?.closest(".axis-item"));
      if(event.key==="Home"||event.key==="End"){
        const {ids,onSelect}=latest.current;onSelect(event.key==="Home"?ids[0]:ids.at(-1));
      }else move(event.key==="ArrowUp"?-1:1);
      if(focusItem)requestAnimationFrame(()=>node.querySelector(".axis-item[aria-pressed=true]")?.focus({preventScroll:true}));
    };
    node.addEventListener("keydown",keydown);
    node.addEventListener("wheel", wheel, { passive: false });
    node.addEventListener("touchstart", startTouch, { passive: true });
    node.addEventListener("touchmove", moveTouch, { passive: false });
    node.addEventListener("touchend", endTouch, { passive: true });
    node.addEventListener("touchcancel", cancelTouch, { passive: true });
    return () => {
      node.removeEventListener("keydown",keydown);
      node.removeEventListener("wheel", wheel);
      node.removeEventListener("touchstart", startTouch);
      node.removeEventListener("touchmove", moveTouch);
      node.removeEventListener("touchend", endTouch);
      node.removeEventListener("touchcancel", cancelTouch);
    };
  }, []);
}

// The observation owns a single frame-wide gesture controller; the compact
// carousel is an additional input surface, not a separate gesture state.
export function AxisObservation({current,ids,onSelect,children}){
  const region=useRef(null),last=useRef(current);
  useAxisStepper(region,{ids,current,onSelect});
  useEffect(()=>{
    const panel=region.current?.closest(".guide-detail, .axis-detail");
    if(panel)panel.scrollTop = 0;
  },[current]);
  useLayoutEffect(()=>{
    const old=last.current;last.current=current;
    const copy=region.current?.querySelector(".axis-stepper-copy");
    if(!copy||!old||old===current||window.matchMedia("(prefers-reduced-motion: reduce)").matches||!copy.animate)return;
    const direction=adjacentAxis(ids,old,1)===current?1:adjacentAxis(ids,old,-1)===current?-1:Math.sign(ids.indexOf(current)-ids.indexOf(old));
    const gap=parseFloat(getComputedStyle(region.current).getPropertyValue("--axis-cue-gap"))||0;
    const motion=copy.animate([{transform:`translateY(${direction*gap}px)`,opacity:.65},{transform:"translateY(0)",opacity:1}],{duration:AXIS_MOTION_MS,easing:AXIS_MOTION_EASING});
    return()=>motion.cancel();
  },[current]);
  return <div className="axis-stepper" ref={region} tabIndex={0} aria-label="별자리 설명: 위아래 스크롤 또는 방향키"><div className="axis-stepper-copy">{children}</div></div>;
}
