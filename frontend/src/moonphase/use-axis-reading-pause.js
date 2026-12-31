import {useEffect,useRef,useState} from "react";

// Focus completes first, then a quiet reading interval before orbit resumes.
export const AXIS_READING_PAUSE_MS=6500;
const reader=".axis-stepper,.axis-carousel,.axis-cue-button";
const visible=node=>Boolean(node?.getClientRects().length);

export function useAxisReadingPause({selected,active,held=false,onRelease}){
 const release=useRef(onRelease);release.current=onRelease;
 const [interacting,setInteracting]=useState(false);
 useEffect(()=>{
  if(!active||!selected){setInteracting(false);return;}
  let pending=0;
  const inspect=()=>{
   pending=0;
   const focused=document.activeElement;
   const keyboard=visible(focused)&&focused.matches(":focus-visible")&&focused.closest(reader);
   const hovering=window.matchMedia("(hover: hover)").matches&&[...document.querySelectorAll(".axis-stepper:hover")].some(visible);
   setInteracting(Boolean(keyboard||hovering));
  };
  const schedule=()=>{if(!pending)pending=requestAnimationFrame(inspect);};
  const events=["focusin","focusout","pointerover","pointerout","keydown"];
  for(const event of events)document.addEventListener(event,schedule,true);
  inspect();
  return()=>{if(pending)cancelAnimationFrame(pending);for(const event of events)document.removeEventListener(event,schedule,true);};
 },[active,selected]);
 useEffect(()=>{
  if(!selected||!active||held||interacting)return;
  const media=window.matchMedia("(prefers-reduced-motion: reduce)");
  if(media.matches)return;
  const timer=setTimeout(()=>{if(!media.matches)release.current?.();},AXIS_READING_PAUSE_MS);
  return()=>clearTimeout(timer);
 },[selected,active,held,interacting]);
}
