import React, {useLayoutEffect,useRef,useState} from "react";
import {adjacentAxis} from "./view.js";
import {MOON_RADIUS_SCALE} from "./projection-style.js";
import {GALLERY_COMPACT_MAX,galleryLayoutFactors} from "./gallery-layout.js";

// One layout contract for public/personal Moonphase and Reflection.
// Renderers and evidence stay in their existing components.
export default function GalleryFrame({ as: Element = "div", mode, axisControls, content, className = "", style, children, ...props }) {
  const ref=useRef(null),contentRef=useRef(null);
  const [contentScroll,setContentScroll]=useState({available:false,atEnd:false});
  const syncContentScroll=()=>{
    const region=contentRef.current;
    const max=region?region.scrollHeight-region.clientHeight:0;
    const available=Boolean(region&&window.innerWidth<=GALLERY_COMPACT_MAX&&max>24&&
      region.querySelector('[data-gallery-slot="axes"]:not([hidden])')&&
      region.querySelector('[data-gallery-slot="copy"]:not([hidden])'));
    const atEnd=available&&region.scrollTop>max/2;
    setContentScroll(previous=>previous.available===available&&previous.atEnd===atEnd?previous:{available,atEnd});
  };
  const jumpContent=()=>{
    const region=contentRef.current;
    if(!region)return;
    region.scrollTo({top:contentScroll.atEnd?0:region.scrollHeight,behavior:window.matchMedia("(prefers-reduced-motion: reduce)").matches?"auto":"smooth"});
  };
  useLayoutEffect(()=>{
    const frame=ref.current;
    if(!frame)return;
    const contentRegion=contentRef.current;
    if(contentRegion)contentRegion.scrollTop=0;
    let scheduled=0;
    const set=(name,value)=>{
      if(frame.style.getPropertyValue(name)!==value)frame.style.setProperty(name,value);
    };
    const measure=()=>{
      scheduled=0;
      const width=window.innerWidth;
      const factors=galleryLayoutFactors(width);
      set("--gallery-compact-blend",String(factors.compact));
      set("--gallery-middle-blend",String(factors.middle));
      syncContentScroll();
    };
    const request=()=>{if(!scheduled)scheduled=requestAnimationFrame(measure);};
    const observer=new ResizeObserver(request);
    observer.observe(frame);
    if(contentRegion)observer.observe(contentRegion);
    const changes=new MutationObserver(request);
    if(contentRegion)changes.observe(contentRegion,{childList:true,subtree:true,characterData:true});
    window.addEventListener("resize",request);
    measure();
    return()=>{cancelAnimationFrame(scheduled);observer.disconnect();changes.disconnect();window.removeEventListener("resize",request);};
  },[mode]);
  return <Element {...props} ref={ref} className={`gallery-frame ${className}`} style={{...style,"--gallery-compact-max-width":`${GALLERY_COMPACT_MAX}px`,"--gallery-lunar-edge":`${(1+MOON_RADIUS_SCALE)*50}%`,"--gallery-lunar-pad-ratio":(1-MOON_RADIUS_SCALE)/2}} data-gallery-mode={mode}>{children}<div ref={contentRef} className="gallery-content" role="region" aria-label="달의 설명과 가치 선택" tabIndex={0} onScroll={syncContentScroll}>{content}{mode==="reflection"&&axisControls&&<div className="axis-gesture-cues" aria-label="별자리 이동">
    <button type="button" className="axis-cue-button axis-cue-prev" aria-label="이전 별자리" onClick={()=>axisControls.onSelect(adjacentAxis(axisControls.ids,axisControls.current,-1))}/>
    <button type="button" className="axis-cue-button axis-cue-next" aria-label="다음 별자리" onClick={()=>axisControls.onSelect(adjacentAxis(axisControls.ids,axisControls.current,1))}/>
  </div>}</div>{contentScroll.available&&<button className="gallery-content-jump" type="button" aria-label={contentScroll.atEnd?"콘텐츠 맨 위로 이동":"하단 설명 보기"} onClick={jumpContent}>{contentScroll.atEnd?"위로":"더 보기"}</button>}</Element>;
}

// Explicit semantic slots: content, not route names, determines placement.
export function GalleryRail({as: Element = "aside", slot = "copy", variant = "editorial", className = "", children, ...props}) {
  return <Element {...props} className={className} data-gallery-slot={slot} data-gallery-rail={variant}>{children}</Element>;
}

// One action slot and typography contract for all gallery states.
export function GalleryAction({ children }) {
  return <div className="gallery-action" data-gallery-chrome-part="footer">{children}</div>;
}
export function GalleryLightToggle({visible,onToggle,subject="별자리의 빛"}) {
  return <GalleryLunarAction aria-pressed={visible} aria-label={subject+(visible?" 감추기":" 드러내기")} onClick={onToggle}>{visible?"감추기":"드러내기"}</GalleryLunarAction>;
}
export function GalleryLunarAction({children,...props}) {
  return <GalleryActionControl {...props} emphasis="quiet" className="gallery-lunar-action" data-gallery-chrome-part="lunar-toggle">{children}</GalleryActionControl>;
}
export function GalleryActionControl({ href, children, className="", emphasis="primary", ...props }) {
  const common = { ...props, "data-emphasis":emphasis, className: `gallery-action-control ${className}` };
  return href ? <a {...common} href={href}>{children}</a> : <button {...common} type="button">{children}</button>;
}

// Shared editorial copy: a fixed central caption anchor keeps quotations and
// axis observations aligned across responsive gallery rails.
export function GalleryCopy({headline, headlineAs: Heading="h2", caption, captionAs: Caption="p", philosophical=false, captionItalic=false, children}) {
  return <div className="gallery-copy-content" data-philosophical={philosophical} data-caption={caption!=null} data-caption-italic={captionItalic}>
    <div className="gallery-copy-head"><Heading className="gallery-copy-headline">{headline}</Heading></div>
    {caption!=null&&<Caption className="gallery-copy-caption">{caption||" "}</Caption>}
    <div className="gallery-copy-body">{children}</div>
  </div>;
}
