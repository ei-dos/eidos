import React, {useEffect,useMemo,useRef,useState} from "react";
import { axis_centers } from "../../../src/eidos/moonphase/geometry-approved.json";
import GuideMoonSurface from "../moonphase/guide-moon-surface.jsx";
import { AxisObservation } from "../moonphase/axis-stepper.jsx";
import AxisGrid from "../moonphase/axis-grid.jsx";
import GalleryFrame, { GalleryAction, GalleryActionControl, GalleryLunarAction, GalleryCopy, GalleryRail } from "../moonphase/gallery-frame.jsx";
import { JourneyControls } from "../moonphase/journey-guide.jsx";
import LunarPointCanvas from "../moonphase/lunar-point-canvas.jsx";
import {constellationCap} from "../moonphase/constellation-geometry.js";
import {MOON_RADIUS_SCALE} from "../moonphase/projection-style.js";
import {buildConstellationParticles} from "../moonphase/constellation-particles.js";
import { axes } from "../moonphase/constellation-glyph.jsx";
import { values, axisName, axisEnglishName } from "../moonphase/guide-values.js";
import { getGalleryRotation, projectAxis } from "../moonphase/guide-geometry.js";

import {sharedGalleryOrbit,createGalleryOrbitStepper,createGalleryFocus,createGalleryFrameClock} from "../moonphase/gallery-orbit.js";
const orbit=sharedGalleryOrbit(axis_centers);
const coordinates=new Map(axis_centers.map(a=>[a.axis_id,a.coordinates]));
const constellationWidth=new Map(axis_centers.map(a=>[a.axis_id,`${100*MOON_RADIUS_SCALE*Math.sin(constellationCap(a,axis_centers))}%`]));

function WelcomeDescription(){
  return <><ol className="guide-onboarding-steps">
      <li><strong>계정 시작</strong><span>초대 계정으로 로그인합니다.</span></li>
      <li><strong>대화 기록 준비</strong><span>사용하는 AI 서비스에서 기록을 내보냅니다.</span></li>
      <li><strong>나의 여정 확인</strong><span>시간에 따라 형성된 나만의 달을 만납니다.</span></li>
    </ol>
  </>;
}
export default function WelcomeGuide(){
  const [selected,setSelected]=useState(null),[rotation,setRotation]=useState(getGalleryRotation);
  const [screen,setScreen]=useState(()=>document.documentElement.dataset.publicScreen||"moonphase");
  const [playing,setPlaying]=useState(true),[preview,setPreview]=useState(()=>orbit.frontAt(getGalleryRotation()));
  const [visible,setVisible]=useState(false),[motionAllowed,setMotionAllowed]=useState(()=>!window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  const latest=useRef(getGalleryRotation()),anim=useRef(0),spin=useRef(0);
  const setView=q=>{latest.current=q;setRotation(q);};
  const cancel=()=>{if(anim.current)cancelAnimationFrame(anim.current);anim.current=0;};
  const stopSpin=()=>{if(spin.current)cancelAnimationFrame(spin.current);spin.current=0;};
  function face(id,duration=1000,onDone=()=>{}){
    cancel();const focus=createGalleryFocus(orbit,id);if(!focus)return;
    if(window.matchMedia("(prefers-reduced-motion: reduce)").matches){setView(focus(1));onDone();return;}
    const start=performance.now();
    const frame=now=>{const t=Math.min(1,(now-start)/duration);setView(focus(t));if(t<1)anim.current=requestAnimationFrame(frame);else {anim.current=0;onDone();}};
    anim.current=requestAnimationFrame(frame);
  }
  useEffect(()=>{
    const root=document.documentElement,media=window.matchMedia("(prefers-reduced-motion: reduce)");
    let wasActive=false;
    const refresh=()=>{const active=root.dataset.auth==="signed-out"&&!document.hidden;setScreen(root.dataset.screen==="account"?(root.dataset.publicScreen||"moonphase"):(root.dataset.screen||"moonphase"));if(active&&!wasActive){const q=getGalleryRotation();setView(q);setPreview(orbit.frontAt(q));}wasActive=active;setVisible(active);if(!active){stopSpin();cancel();setPlaying(true);}};
    const motion=()=>{setMotionAllowed(!media.matches);if(media.matches){stopSpin();cancel();setPlaying(true);}};
    const observer=new MutationObserver(refresh);observer.observe(root,{attributes:true,attributeFilter:["data-auth","data-screen"]});
    document.addEventListener("visibilitychange",refresh);media.addEventListener("change",motion);refresh();
    return()=>{observer.disconnect();document.removeEventListener("visibilitychange",refresh);media.removeEventListener("change",motion);stopSpin();cancel();};
  },[]);
  useEffect(()=>{
    if(screen!=="moon"){setSelected(null);setPlaying(true);setConstellationGpuReady(null);}
  },[screen]);
  useEffect(()=>{
    if(!visible||!motionAllowed||!playing)return;
    // Constant-speed spin around one tilted axis.
    const clock=createGalleryFrameClock(),advance=createGalleryOrbitStepper();
    function tick(now){
      const delta=clock.sample(now);
      if(delta!==null){
        const q=advance(delta);
        setView(q);setPreview(orbit.frontAt(q));
      }
      spin.current=requestAnimationFrame(tick);
    }
    spin.current=requestAnimationFrame(tick);
    return stopSpin;
  },[visible,motionAllowed,playing]);
  function choose(id){
    if(selected===id){returnToAll();return;}
    stopSpin();setPlaying(false);setPreview(id);setSelected(id);
    face(id,650,()=>{if(motionAllowed)setSelected(null);setPlaying(true);});
  }
  function returnToAll(){cancel();setSelected(null);setPreview(orbit.frontAt(latest.current));setPlaying(true);}
  useEffect(()=>{
    const onNavigate=event=>{

      if(event.detail?.id==="moon")returnToAll();
    };
    document.addEventListener("eidos:gallery-navigate",onNavigate);
    return()=>document.removeEventListener("eidos:gallery-navigate",onNavigate);
  },[]);
  const displayed=selected||preview;
  const [constellationGpuReady,setConstellationGpuReady]=useState(null);
  const [constellationsMuted,setConstellationsMuted]=useState(false);
  const constellationAnchors=useMemo(()=>screen==="moon"?buildConstellationParticles(displayed,true,null,constellationsMuted?[]:null):[],[screen,displayed,constellationsMuted]);
  const axis=axes.find(a=>a[0]===displayed),selectedValue=values[displayed];
  const projected=axes.map(a=>({a,...projectAxis(rotation,coordinates.get(a[0]))})).sort((a,b)=>a.depth-b.depth);
  const reflection=screen==="moon",journey=screen==="journey";
  return <div className="welcome-guide" lang="ko">
    <GalleryFrame mode={reflection?"reflection":screen} axisControls={reflection?{ids:orbit.ids,current:displayed,onSelect:choose}:null} className={`welcome-grid${reflection?"":" welcome-moonphase"}`} data-intro={screen==="journey"} data-constellations-muted={reflection&&constellationsMuted}>
      {screen==="journey" ? <GalleryRail className="guide-intro-lead"><GalleryCopy philosophical headline="당신의 모습을 마주할 준비가 되었나요?"><p className="guide-perspective-copy">대화 속 관심과 가치를 발견하고, 나만의 달로 만나보세요.</p></GalleryCopy></GalleryRail> : !reflection && <div className="welcome-axis-spacer" aria-hidden="true"/>}
      <div key="moon" className="welcome-orbit"><div className="guide-plane" role={reflection?"group":"img"} aria-label={reflection?"열두 가치 별자리 자동 탐색":"아직 밝혀지지 않은 공개 달"}>
        <GuideMoonSurface rotation={rotation} active={visible}/>
        {reflection && <>
          <LunarPointCanvas rotation={rotation} active={visible} anchors={constellationAnchors} onReady={setConstellationGpuReady} className="guide-constellation-points"/>
          {constellationGpuReady===true&&projected.map(({a:[id],x,y,depth})=><button key={id} type="button" className="guide-constellation" tabIndex={depth<0?-1:0} aria-hidden={depth<0?true:undefined} aria-pressed={selected===id} aria-label={axisName(id)} style={{left:x+"%",top:y+"%",width:constellationWidth.get(id),padding:0,zIndex:Math.round((depth+1)*100)+1,visibility:depth<-.15?"hidden":"visible",pointerEvents:depth<0?"none":"auto"}} onClick={()=>choose(id)}/>)}
          {constellationGpuReady===false&&<p className="gallery-lunar-render-status" role="status">별자리의 빛을 불러오지 못했습니다.</p>}
        </>}
        {reflection&&<GalleryLunarAction aria-pressed={constellationsMuted} onClick={()=>setConstellationsMuted(current=>!current)}>{constellationsMuted?"드러내기":"감추기"}</GalleryLunarAction>}
      </div></div>
      <GalleryAction>{reflection ? <GalleryActionControl href="#journey">마주하기</GalleryActionControl> : journey ? <JourneyControls signedIn={false}/> : <GalleryActionControl href="#main">들어가기</GalleryActionControl>}</GalleryAction>
      {reflection ? <GalleryRail variant="reflection" className="guide-detail" aria-live={selected?"polite":"off"}>
        {<AxisObservation current={displayed} ids={orbit.ids} onSelect={choose}>
          <GalleryCopy philosophical headline={axis?selectedValue.question:"당신의 대화에는 어떤 당신이 담겨 있을까요?"} captionItalic caption={axis?axisEnglishName(displayed):""}>
            <p className="guide-perspective-copy">{axis?selectedValue.description:"당신의 대화에는 완성되어가는 당신의 흔적이 담겨 있습니다. 열두 별자리는 그 모습을 비추는 서로 다른 관점입니다."}</p>
          </GalleryCopy>
        </AxisObservation>}
      </GalleryRail> : journey ? <GalleryRail slot="axes" variant="onboarding" className="guide-detail"><WelcomeDescription/></GalleryRail> : <GalleryRail as="blockquote" variant="quote" className="welcome-quote"><GalleryCopy philosophical headlineAs="p" headline="“언어는 존재의 집이다”" captionAs="cite" caption="Martin Heidegger"/></GalleryRail>}
      {reflection && <AxisGrid ids={orbit.ids} current={displayed} onSelect={choose}/>}
    </GalleryFrame>
  </div>;
}
