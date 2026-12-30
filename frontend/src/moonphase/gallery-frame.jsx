import React, {useLayoutEffect,useRef} from "react";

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
      set("--gallery-compact-blend",String(Math.max(0,Math.min(1,(width-393)/(720-393)))));
      set("--gallery-middle-blend",String(Math.max(0,Math.min(1,(width-721)/(840-721)))));
      if(width<=720){
        frame.style.removeProperty("--gallery-measured-action-offset");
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
      const inset=parseFloat(getComputedStyle(action).insetBlockStart)||0;
      const baseTop=a.top-inset, textInset=c&&c.height?c.top-a.top:a.height/2;
      const desiredTop=m.top+m.bottom-n.bottom;
      const offset=Math.max(0,Math.min(desiredTop-baseTop-textInset,window.innerHeight-baseTop-a.height-4));
      set("--gallery-measured-action-offset",offset.toFixed(2)+"px");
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
