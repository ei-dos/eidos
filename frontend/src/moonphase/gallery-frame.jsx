import React, {useLayoutEffect,useRef} from "react";
import {GALLERY_COMPACT_MAX,galleryLayoutFactors,balancedGalleryAction} from "./gallery-layout.js";

// One layout contract for public/personal Moonphase and Reflection.
// Renderers and evidence stay in their existing components.
export default function GalleryFrame({ as: Element = "div", mode, className = "", children, ...props }) {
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
        frame.style.removeProperty("--gallery-action-fixed-top");
        return;
      }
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
    };
    const request=()=>{if(!scheduled)scheduled=requestAnimationFrame(measure);};
    const observer=new ResizeObserver(request);
    observer.observe(frame);
    const nav=document.querySelector(".gallery-nav-destinations");
    if(nav)observer.observe(nav);
    const action=frame.querySelector(".gallery-action");
    if(action)observer.observe(action);
    const changes=new MutationObserver(request);
    if(action)changes.observe(action,{childList:true,subtree:true});
    window.addEventListener("resize",request);
    measure();
    return()=>{cancelAnimationFrame(scheduled);observer.disconnect();changes.disconnect();window.removeEventListener("resize",request);};
  },[mode]);
  return <Element {...props} ref={ref} className={`gallery-frame ${className}`} data-gallery-mode={mode}>{children}</Element>;
}

// Shared natural-flow rail: separate columns on wide screens, one content stack on compact screens.
export function GalleryRailStack({ children }) {
  return <div className="gallery-rail-stack">{children}</div>;
}

// One action slot and typography contract for all gallery states.
export function GalleryAction({ children }) {
  return <div className="gallery-action">{children}</div>;
}
export function GalleryActionControl({ href, children, className="", ...props }) {
  const common = { ...props, className: `gallery-action-control ${className}` };
  return href ? <a {...common} href={href}>{children}</a> : <button {...common} type="button">{children}</button>;
}

// Shared editorial copy: a fixed central caption anchor keeps quotations and
// axis observations aligned across responsive gallery rails.
export function GalleryCopy({headline, headlineAs: Heading="h2", caption, captionAs: Caption="p", philosophical=false, children}) {
  return <div className="gallery-copy-content" data-philosophical={philosophical} data-caption={caption!=null}>
    <div className="gallery-copy-head"><Heading className="gallery-copy-headline">{headline}</Heading></div>
    {caption!=null&&<Caption className="gallery-copy-caption">{caption||" "}</Caption>}
    <div className="gallery-copy-body">{children}</div>
  </div>;
}
