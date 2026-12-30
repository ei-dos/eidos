import React, { useEffect, useRef } from "react";
import { adjacentAxis } from "./view.js";

const WHEEL_THRESHOLD = 48;
const SWIPE_THRESHOLD = 40;
const WHEEL_IDLE_MS = 180;
const WHEEL_STEP_MS = 220;

export default function AxisStepper({ ids, current, onSelect, children }) {
  const region = useRef(null), latest = useRef({ ids, current, onSelect });
  latest.current = { ids, current, onSelect };
  const move = direction => {
    const state = latest.current;
    const id = adjacentAxis(state.ids, state.current, direction);
    if (id && id !== state.current) { latest.current = { ...state, current: id }; state.onSelect(id); }
  };
  useEffect(() => {
    const node = region.current;
    if (!node) return;
    const panel = node.closest(".guide-detail, .axis-detail");
    const canScrollText = direction => {
      if (!panel || panel.scrollHeight <= panel.clientHeight + 2) return false;
      return direction < 0 ? panel.scrollTop > 2 : panel.scrollTop + panel.clientHeight < panel.scrollHeight - 2;
    };
    let wheelTotal = 0, lastWheelStep = -Infinity, wheelTimer, touch = null;
    const resetWheel = () => { wheelTotal = 0; lastWheelStep = -Infinity; };
    const wheel = event => {
      if (event.ctrlKey || Math.abs(event.deltaY) <= Math.abs(event.deltaX)) return;
      const delta = event.deltaY * (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? node.clientHeight : 1);
      if (!delta || canScrollText(Math.sign(delta))) return;
      if (event.cancelable) event.preventDefault();
      clearTimeout(wheelTimer);
      wheelTimer = setTimeout(resetWheel, WHEEL_IDLE_MS);
      if (wheelTotal && Math.sign(wheelTotal) !== Math.sign(delta)) wheelTotal = 0;
      wheelTotal += delta;
      const now = performance.now();
      if (Math.abs(wheelTotal) >= WHEEL_THRESHOLD && now - lastWheelStep >= WHEEL_STEP_MS) {
        const direction = Math.sign(wheelTotal);
        wheelTotal = 0;
        lastWheelStep = now;
        move(direction);
      }
    };
    const startTouch = event => {
      if (event.touches.length !== 1 || event.target.closest?.("button, a, input, textarea, select")) { touch = null; return; }
      touch = { x: event.touches[0].clientX, y: event.touches[0].clientY, claimed: false, native: false };
    };
    const moveTouch = event => {
      if (!touch || event.touches.length !== 1 || touch.native) { touch = null; return; }
      const dx = event.touches[0].clientX - touch.x, dy = touch.y - event.touches[0].clientY;
      if (!touch.claimed && Math.abs(dy) < 6) return;
      if (!touch.claimed && (Math.abs(dx) >= Math.abs(dy) || canScrollText(Math.sign(dy)))) { touch.native = true; return; }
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
  useEffect(() => {
    const panel = region.current?.closest(".guide-detail, .axis-detail");
    if (panel) panel.scrollTop = 0;
  }, [current]);
  const position = Math.max(0, ids.indexOf(current));
  const progress = ids.length > 1 ? position / (ids.length - 1) : 0;
  return <div className="axis-stepper" ref={region} role="region" tabIndex={0}
      aria-label="동물 관점 이동: 위아래 스크롤 또는 방향키"
      onKeyDown={event => {
        if (event.target !== event.currentTarget || !["ArrowUp", "ArrowDown"].includes(event.key)) return;
        event.preventDefault();
        move(event.key === "ArrowUp" ? -1 : 1);
      }}>
    <div className="axis-stepper-copy">{children}</div>
    <div className="axis-scroll-track" aria-hidden="true" style={{ "--axis-progress": progress }}>
      <span className="axis-scroll-thumb"/>
    </div>
  </div>;
}
