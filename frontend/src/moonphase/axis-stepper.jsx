import React, { useEffect, useRef } from "react";
import { adjacentAxis } from "./view.js";

const WHEEL_THRESHOLD = 48;
const SWIPE_THRESHOLD = 40;
const WHEEL_IDLE_MS = 180;

export function useAxisStepper(region, { ids, current, onSelect, horizontal = false }) {
  const latest = useRef({ ids, current, onSelect, horizontal });
  latest.current = { ids, current, onSelect, horizontal };
  const move = direction => {
    const state = latest.current;
    const id = adjacentAxis(state.ids, state.current, direction);
    if (id && id !== state.current) { latest.current = { ...state, current: id }; state.onSelect(id); }
  };
  useEffect(() => {
    const node = region.current;
    if (!node) return;
    let wheelTotal = 0, wheelLocked = false, wheelTimer, touch = null;
    const resetWheel = () => { wheelTotal = 0; wheelLocked = false; };
    const wheel = event => {
      if (event.ctrlKey) return;
      const horizontal = latest.current.horizontal;
      const primary = horizontal ? event.deltaX : event.deltaY;
      const secondary = horizontal ? event.deltaY : event.deltaX;
      if (Math.abs(primary) <= Math.abs(secondary)) return;
      const delta = primary * (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? (horizontal ? node.clientWidth : node.clientHeight) : 1);
      if (!delta) return;
      if (event.cancelable) event.preventDefault();
      clearTimeout(wheelTimer);
      wheelTimer = setTimeout(resetWheel, WHEEL_IDLE_MS);
      if (wheelLocked) return;
      if (wheelTotal && Math.sign(wheelTotal) !== Math.sign(delta)) wheelTotal = 0;
      wheelTotal += delta;
      if (Math.abs(wheelTotal) >= WHEEL_THRESHOLD) {
        const direction = Math.sign(wheelTotal);
        wheelTotal = 0;
        wheelLocked = true;
        move(direction);
      }
    };
    const startTouch = event => {
      if (event.touches.length !== 1) { touch = null; return; }
      touch = { x: event.touches[0].clientX, y: event.touches[0].clientY, horizontal: latest.current.horizontal, claimed: false, native: false };
    };
    const moveTouch = event => {
      if (!touch || event.touches.length !== 1 || touch.native) { touch = null; return; }
      const dx = touch.x - event.touches[0].clientX, dy = touch.y - event.touches[0].clientY;
      const primary = touch.horizontal ? dx : dy, secondary = touch.horizontal ? dy : dx;
      if (!touch.claimed && Math.abs(primary) < 6) return;
      if (!touch.claimed && Math.abs(secondary) >= Math.abs(primary)) { touch.native = true; return; }
      touch.claimed = true;
      if (event.cancelable) event.preventDefault();
    };
    const endTouch = event => {
      if (touch?.claimed && event.changedTouches.length) {
        const delta = touch.horizontal ? touch.x - event.changedTouches[0].clientX : touch.y - event.changedTouches[0].clientY;
        if (Math.abs(delta) >= SWIPE_THRESHOLD) move(Math.sign(delta));
      }
      touch = null;
    };
    const cancelTouch = () => { touch = null; };
    node.addEventListener("wheel", wheel, { passive: false });
    node.addEventListener("touchstart", startTouch, { passive: true });
    node.addEventListener("touchmove", moveTouch, { passive: false });
    node.addEventListener("touchend", endTouch, { passive: true });
    node.addEventListener("touchcancel", cancelTouch, { passive: true });
    return () => {
      clearTimeout(wheelTimer);
      node.removeEventListener("wheel", wheel);
      node.removeEventListener("touchstart", startTouch);
      node.removeEventListener("touchmove", moveTouch);
      node.removeEventListener("touchend", endTouch);
      node.removeEventListener("touchcancel", cancelTouch);
    };
  }, []);
  return event=>{
    if(!["ArrowUp","ArrowDown","ArrowLeft","ArrowRight"].includes(event.key))return;
    event.preventDefault();
    move(event.key==="ArrowUp"||event.key==="ArrowLeft"?-1:1);
  };
}

// Observation text retains normal reading/scrolling; only the animal atlas
// uses the stepper gestures and keys.
export function AxisObservation({current,children}){
  const region=useRef(null);
  useEffect(()=>{
    const panel=region.current?.closest(".guide-detail, .axis-detail");
    if(panel)panel.scrollTop = 0;
  },[current]);
  return <div className="axis-stepper" ref={region}><div className="axis-stepper-copy">{children}</div></div>;
}
