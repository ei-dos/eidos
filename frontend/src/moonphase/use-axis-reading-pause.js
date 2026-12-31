import {useEffect,useRef} from "react";

// One reading rhythm for both visitor and personal constellations.
// Focus completes first, then a quiet reading interval before orbit resumes.
export const AXIS_READING_PAUSE_MS=6500;

export function useAxisReadingPause({selected,active,held=false,onRelease}){
 const release=useRef(onRelease);release.current=onRelease;
 useEffect(()=>{
  if(!selected||!active||held)return;
  const media=window.matchMedia("(prefers-reduced-motion: reduce)");
  if(media.matches)return;
  const timer=setTimeout(()=>{if(!media.matches)release.current?.();},AXIS_READING_PAUSE_MS);
  return()=>clearTimeout(timer);
 },[selected,active,held]);
}
