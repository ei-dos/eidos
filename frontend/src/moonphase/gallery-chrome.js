// A single idle controller for both gallery bars. Visibility never changes
// layout, route, camera or interaction state.
export const GALLERY_CHROME_IDLE_MS = 2000;
export function createGalleryChromeIdle({schedule, cancel, held, setVisible, idleMs=GALLERY_CHROME_IDLE_MS}) {
  let timer=null, visible=true;
  const clear=()=>{if(timer!==null){cancel(timer);timer=null;}};
  const show=()=>{if(!visible){visible=true;setVisible(true);}};
  const arm=()=>{clear();if(held()){show();return;}timer=schedule(()=>{timer=null;if(!held()){visible=false;setVisible(false);}},idleMs);};
  return {
    activity(){show();arm();},
    sync(){if(held()){clear();show();}else if(visible&&timer===null)arm();},
    get visible(){return visible;},
    dispose(){clear();},
  };
}
const CHROME=".top-nav,.gallery-action,.gallery-lunar-action";
const PROTECTED=".gallery-loading,.moonphase-import-status,#live-status[data-kind=error],[data-gallery-keep-visible=true]";
export function installGalleryChrome(doc=document, win=window) {
  const root=doc.documentElement;
  const reduced=win.matchMedia("(prefers-reduced-motion: reduce)");
  const pointers=new Map();
  let hoverPoint=null;
  const rendered=node=>node.getClientRects().length>0;
  const visibleMatch=selector=>[...doc.querySelectorAll(selector)].some(rendered);
  const held=()=>reduced.matches || root.dataset.screen==="account" ||
    root.dataset.galleryPlaying==="true" || pointers.size>0 ||
    Boolean(doc.activeElement?.matches?.(":focus-visible")&&doc.activeElement?.closest?.(CHROME+",.axis-carousel,.axis-stepper")) ||
    (idle.visible&&hoverPoint!==null&&Boolean(doc.elementFromPoint(hoverPoint.x,hoverPoint.y)?.closest?.(CHROME))) ||
    visibleMatch(PROTECTED);
  const idle=createGalleryChromeIdle({schedule:(fn,ms)=>win.setTimeout(fn,ms),cancel:id=>win.clearTimeout(id),held,
    setVisible:visible=>{root.dataset.galleryChrome=visible?"visible":"hidden";}});
  root.dataset.galleryChrome="visible";
  // Hidden bars cannot receive pointer events. If a tap wakes them where a
  // control was hidden, block only that click; normal lunar gestures continue.
  let wakePointer=null, wakeUntil=0;
  const activity=()=>idle.activity();
  const pointInChrome=e=>[...doc.querySelectorAll(CHROME)].some(n=>{
    if(!rendered(n))return false;
    const r=n.getBoundingClientRect();return e.clientX>=r.left&&e.clientX<=r.right&&e.clientY>=r.top&&e.clientY<=r.bottom;
  });
  const move=e=>{hoverPoint=e.pointerType==="mouse"?{x:e.clientX,y:e.clientY}:null;activity();};
  const down=e=>{
    hoverPoint=e.pointerType==="mouse"?{x:e.clientX,y:e.clientY}:null;
    if(!idle.visible&&pointInChrome(e)){wakePointer=e.pointerId;wakeUntil=Date.now()+750;e.preventDefault();e.stopPropagation();activity();return;}
    pointers.set(e.pointerId,e.pointerType);activity();
  };
  const up=e=>{pointers.delete(e.pointerId);if(wakePointer===e.pointerId){wakePointer=null;wakeUntil=Date.now()+300;e.preventDefault();e.stopPropagation();}activity();};
  const click=e=>{if(wakeUntil>Date.now()&&e.target.closest?.(CHROME)){e.preventDefault();e.stopImmediatePropagation();wakeUntil=0;}};
  const touchFinished=()=>{for(const [id,type] of pointers)if(type==="touch")pointers.delete(id);activity();};
  const blur=()=>{pointers.clear();hoverPoint=null;activity();};
  const rootChanges=new MutationObserver(activity);
  rootChanges.observe(root,{attributes:true,attributeFilter:["data-auth","data-screen","data-public-screen","data-gallery-playing"]});
  const contentChanges=new MutationObserver(()=>idle.sync());
  contentChanges.observe(doc.body,{childList:true,subtree:true});
  const events=[["pointermove",move],["pointerdown",down],["pointerup",up],["pointercancel",up],["pointerout",e=>{if(!e.relatedTarget){hoverPoint=null;idle.sync();}}],["touchend",touchFinished],["touchcancel",touchFinished],["wheel",activity],["keydown",activity],["focusin",activity],["focusout",()=>win.setTimeout(()=>idle.sync(),0)],["click",click]];
  for(const [type,fn] of events)doc.addEventListener(type,fn,{capture:true,passive:false});
  win.addEventListener("blur",blur);
  reduced.addEventListener("change",activity);
  idle.activity();
  return ()=>{idle.dispose();rootChanges.disconnect();contentChanges.disconnect();for(const [type,fn] of events)doc.removeEventListener(type,fn,true);win.removeEventListener("blur",blur);reduced.removeEventListener("change",activity);delete root.dataset.galleryChrome;};
}
