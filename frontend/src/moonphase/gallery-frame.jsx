import React, {useLayoutEffect,useRef} from "react";
import {adjacentAxis} from "./view.js";
import {MOON_RADIUS_SCALE} from "./projection-style.js";
import {GALLERY_COMPACT_MAX,galleryLayoutFactors,balancedGalleryAction,lunarActionOffset} from "./gallery-layout.js";

// One layout contract for public/personal Moonphase and Reflection.
// Renderers and evidence stay in their existing components.
export default function GalleryFrame({ as: Element = "div", mode, axisControls, className = "", children, ...props }) {
  const ref=useRef(null);
  useLayoutEffect(()=>{
    const frame=ref.current;
    if(!frame)return;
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
      if(width<=GALLERY_COMPACT_MAX){
        if(frame.querySelector(".axis-gesture-cues")){
          const cue=frame.querySelector(".axis-gesture-cues"),headline=frame.querySelector(".gallery-copy-headline");
          const animals=[...frame.querySelectorAll(".axis-carousel-viewport .axis-item-content")];
          if(cue&&headline&&animals.length){
            // Layout coordinates ignore the transient scroll animations. Mirror
            // the existing lower cue's distance to the visible content, not
            // the larger, empty copy and atlas containers.
            const top=node=>{let y=0;for(let n=node;n;n=n.offsetParent)y+=n.offsetTop;return y;};
            const lowerButton=cue.querySelector(".axis-cue-next");if(!lowerButton)return;
            const lower=getComputedStyle(lowerButton),size=parseFloat(lower.height),inset=parseFloat(lower.bottom);
            const contentBottom=Math.max(...animals.map(n=>top(n)+n.offsetHeight));
            const lowerGap=top(cue)+cue.offsetHeight-inset-size-contentBottom;
            const desired=top(headline)-top(cue)-size-lowerGap;
            const lunarAction=frame.querySelector(".gallery-lunar-action");
            if(lunarAction){
              const moon=lunarAction.closest(".gallery-lunar-host"),caption=frame.querySelector(".gallery-copy-caption");
              const maxShift=caption?Math.max(0,top(caption)-top(headline)-headline.offsetHeight-1):0;
              const maxUpper=Math.max(size/2,desired+maxShift);
              const edge=top(moon)+moon.offsetHeight*(1+MOON_RADIUS_SCALE)/2;
              const gap=lunarActionOffset(edge,top(cue)+maxUpper,lunarAction.offsetHeight);
              set("--gallery-lunar-action-gap",gap.toFixed(2)+"px");
            }else frame.style.removeProperty("--gallery-lunar-action-gap");
            const lunarClearance=lunarAction?top(lunarAction)+lunarAction.offsetHeight-top(cue):0;
            const upper=Math.max(size/2,desired,lunarClearance);
            set("--axis-compact-upper-cue-top",upper.toFixed(2)+"px");
            // Only the heading's ink shifts when the cue would touch the moon.
            // Caption, description, atlas and footer keep their shared anchors.
            set("--axis-compact-heading-shift",(upper-desired).toFixed(2)+"px");
          }
        }
        frame.style.removeProperty("--gallery-action-fixed-top");
        return;
      }
      frame.style.removeProperty("--axis-compact-upper-cue-top");
      frame.style.removeProperty("--axis-compact-heading-shift");
      const nav=document.querySelector(".gallery-nav-destinations [aria-current=page]")||document.querySelector(".gallery-nav-destinations");
      const moon=frame.querySelector(".guide-plane,.personal-moon-surface,.moonphase-sphere");
      const action=frame.querySelector(".gallery-action");
      if(!nav||!moon||!action||!moon.getBoundingClientRect().width)return;
      const n=nav.getBoundingClientRect(),m=moon.getBoundingClientRect(),a=action.getBoundingClientRect();
      const control=action.querySelector(".gallery-action-control,.gallery-loading");
      const c=control?.getBoundingClientRect();
      // Balance the visible lunar edges, active nav underline and action text,
      // rather than the empty outer layout boxes. No per-page coordinates.
      const textInset=c&&c.height?c.top-a.top:a.height/2;
      const moonBottom=m.bottom+window.scrollY;
      const offset=balancedGalleryAction({viewportHeight:window.innerHeight,navBottom:n.bottom,moonTop:m.top+window.scrollY,moonBottom,actionTop:moonBottom,actionHeight:a.height,inset:0,textInset});
      set("--gallery-action-fixed-top",(moonBottom+offset).toFixed(2)+"px");
      const lunarAction=frame.querySelector(".gallery-lunar-action");
      if(lunarAction&&control){
        const edge=m.top+m.height*(1+MOON_RADIUS_SCALE)/2;
        const gap=lunarActionOffset(edge,control.getBoundingClientRect().top,lunarAction.offsetHeight);
        set("--gallery-lunar-action-gap",gap.toFixed(2)+"px");
      }else frame.style.removeProperty("--gallery-lunar-action-gap");
    };
    const request=()=>{if(!scheduled)scheduled=requestAnimationFrame(measure);};
    const observer=new ResizeObserver(request);
    observer.observe(frame);
    const nav=document.querySelector(".gallery-nav-destinations");
    if(nav)observer.observe(nav);
    const action=frame.querySelector(".gallery-action");
    if(action)observer.observe(action);
    const changes=new MutationObserver(request);
    if(frame.querySelector(".axis-gesture-cues"))changes.observe(frame,{childList:true,subtree:true,characterData:true});
    else if(action)changes.observe(action,{childList:true,subtree:true});
    window.addEventListener("resize",request);
    measure();
    return()=>{cancelAnimationFrame(scheduled);observer.disconnect();changes.disconnect();window.removeEventListener("resize",request);};
  },[mode]);
  return <Element {...props} ref={ref} className={`gallery-frame ${className}`} data-gallery-mode={mode}>{children}{mode==="reflection"&&axisControls&&<div className="axis-gesture-cues" aria-label="별자리 이동">
    <button type="button" className="axis-cue-button axis-cue-prev" aria-label="이전 별자리" onClick={()=>axisControls.onSelect(adjacentAxis(axisControls.ids,axisControls.current,-1))}/>
    <button type="button" className="axis-cue-button axis-cue-next" aria-label="다음 별자리" onClick={()=>axisControls.onSelect(adjacentAxis(axisControls.ids,axisControls.current,1))}/>
  </div>}</Element>;
}

// Explicit semantic slots: content, not route names, determines placement.
export function GalleryRail({as: Element = "aside", slot = "copy", variant = "editorial", className = "", children, ...props}) {
  return <Element {...props} className={className} data-gallery-slot={slot} data-gallery-rail={variant}>{children}</Element>;
}

// One action slot and typography contract for all gallery states.
export function GalleryAction({ children }) {
  return <div className="gallery-action">{children}</div>;
}
export function GalleryLightToggle({visible,onToggle,subject="별자리의 빛"}) {
  return <GalleryLunarAction aria-pressed={visible} aria-label={subject+(visible?" 감추기":" 드러내기")} onClick={onToggle}>{visible?"감추기":"드러내기"}</GalleryLunarAction>;
}
export function GalleryLunarAction({children,...props}) {
  return <GalleryActionControl {...props} emphasis="quiet" className="gallery-lunar-action" style={{"--gallery-lunar-edge":`${(1+MOON_RADIUS_SCALE)*50}%`}}>{children}</GalleryActionControl>;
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
