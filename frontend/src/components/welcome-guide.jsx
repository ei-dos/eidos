import React, {useEffect,useMemo,useRef,useState} from "react";
import { axis_centers } from "../../../src/eidos/moonphase/geometry-approved.json";
import GuideMoonSurface from "../moonphase/guide-moon-surface.jsx";
import GuideDots from "../moonphase/guide-dots.jsx";
import LunarPointCanvas from "../moonphase/lunar-point-canvas.jsx";
import {buildAnimalAnchorParticles} from "../moonphase/animal-anchor-particles.js";
import { axisClearance } from "eidos:guide-cells";
import { axes, AxisGlyph } from "../moonphase/animal-glyph.jsx";
import { values } from "../moonphase/guide-values.js";
import { getGalleryRotation, setGalleryRotation, alignAxis, interpolate, projectAxis, quatMultiply, axisRotation, publicSpinAxis } from "../moonphase/guide-geometry.js";

const emptyEvidencePoints=[];
const coordinates=new Map(axis_centers.map(a=>[a.axis_id,a.coordinates]));

function WelcomeDescription(){
  return <><p className="guide-perspective-copy">AI와 나눈 대화에서 관심과 가치를 발견하고, 그 결과를 시각화합니다.</p>
    <ol className="guide-onboarding-steps">
      <li><strong>회원가입</strong><span>계정을 만들고 로그인합니다.</span></li>
      <li><strong>대화 기록 준비</strong><span>AI 서비스에서 대화 기록을 내보냅니다.</span></li>
      <li><strong>나의 흔적 확인</strong><span>분석 결과와 그 변화를 볼 수 있습니다.</span></li>
    </ol>
    <p className="guide-pilot-note">현재 파일럿은 발급받은 계정으로 로그인하며, 운영자를 통해 파일을 등록합니다.</p>
    <a className="guide-cta" href="#account-signup">회원가입</a>
  </>;
}
export default function WelcomeGuide(){
  const [selected,setSelected]=useState(null),[rotation,setRotation]=useState(getGalleryRotation),[intro,setIntro]=useState(false);
  const [screen,setScreen]=useState(()=>document.documentElement.dataset.publicScreen||"moonphase");
  const [playing,setPlaying]=useState(true),[preview,setPreview]=useState(null);
  const [visible,setVisible]=useState(false),[motionAllowed,setMotionAllowed]=useState(()=>!window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  const latest=useRef(getGalleryRotation()),anim=useRef(0),spin=useRef(0),list=useRef(null);
  const setView=q=>{latest.current=q;setGalleryRotation(q);setRotation(q);};
  const cancel=()=>{if(anim.current)cancelAnimationFrame(anim.current);anim.current=0;};
  const stopSpin=()=>{if(spin.current)cancelAnimationFrame(spin.current);spin.current=0;};
  function face(id,duration=1000,onDone=()=>{}){
    cancel();const from=latest.current,to=alignAxis(from,coordinates.get(id));
    if(window.matchMedia("(prefers-reduced-motion: reduce)").matches){setView(to);onDone();return;}
    const start=performance.now();
    const frame=now=>{const t=Math.min(1,(now-start)/duration);setView(interpolate(from,to,1-Math.pow(1-t,3)));if(t<1)anim.current=requestAnimationFrame(frame);else {anim.current=0;onDone();}};
    anim.current=requestAnimationFrame(frame);
  }
  useEffect(()=>{
    const root=document.documentElement,media=window.matchMedia("(prefers-reduced-motion: reduce)");
    let wasActive=false;
    const refresh=()=>{const active=root.dataset.auth==="signed-out"&&!document.hidden;setScreen(root.dataset.screen==="account"?(root.dataset.publicScreen||"moonphase"):(root.dataset.screen||"moonphase"));if(active&&!wasActive)setView(getGalleryRotation());wasActive=active;setVisible(active);if(!active){stopSpin();cancel();setPlaying(true);}};
    const motion=()=>{setMotionAllowed(!media.matches);if(media.matches){stopSpin();cancel();setPlaying(true);}};
    const observer=new MutationObserver(refresh);observer.observe(root,{attributes:true,attributeFilter:["data-auth","data-screen"]});
    document.addEventListener("visibilitychange",refresh);media.addEventListener("change",motion);refresh();
    return()=>{observer.disconnect();document.removeEventListener("visibilitychange",refresh);media.removeEventListener("change",motion);stopSpin();cancel();};
  },[]);
  useEffect(()=>{
    if(screen==="moonphase"){setSelected(null);setPlaying(true);setIntro(false);}
  },[screen]);
  useEffect(()=>{
    if(!visible||!motionAllowed||!playing)return;
    // A constant angular velocity, not a series of jumps between axes.
    let previous=null;
    const revolutionMs=60000,frameInterval=1000/30;
    function tick(now){
      if(previous===null)previous=now;
      const delta=now-previous;
      if(delta>=frameInterval){
        previous=now;
        const q=quatMultiply(axisRotation(publicSpinAxis,Math.min(delta,100)*2*Math.PI/revolutionMs),latest.current);
        setView(q);
        let front=null,depth=-Infinity;
        for(const [id] of axes){const d=projectAxis(q,coordinates.get(id)).depth;if(d>depth){front=id;depth=d;}}
        setPreview(front);
      }
      spin.current=requestAnimationFrame(tick);
    }
    spin.current=requestAnimationFrame(tick);
    return stopSpin;
  },[visible,motionAllowed,playing]);
  useEffect(()=>{
    const active=selected||preview,box=list.current;
    if(!active||!box)return;
    const row=box.querySelector('[data-guide-axis="'+active+'"]');if(!row)return;
    const b=box.getBoundingClientRect(),r=row.getBoundingClientRect();
    if(r.top<b.top)box.scrollTop+=r.top-b.top;if(r.bottom>b.bottom)box.scrollTop+=r.bottom-b.bottom;
    if(r.left<b.left)box.scrollLeft+=r.left-b.left;if(r.right>b.right)box.scrollLeft+=r.right-b.right;
  },[selected,preview]);
  function choose(id){
    if(selected===id){returnToAll();setIntro(false);return;}
    stopSpin();setPlaying(false);setPreview(id);setSelected(id);setIntro(false);
    face(id,650,()=>{if(motionAllowed)setSelected(null);setPlaying(true);});
  }
  function returnToAll(){stopSpin();cancel();setSelected(null);setPreview(null);setPlaying(true);}
  const displayed=selected||preview;
  const [animalGpuReady,setAnimalGpuReady]=useState(false);
  const animalAnchors=useMemo(()=>screen==="moon"?buildAnimalAnchorParticles(displayed,true):[],[screen,displayed]);
  const axis=axes.find(a=>a[0]===displayed),selectedValue=values[displayed];
  const projected=axes.map(a=>({a,...projectAxis(rotation,coordinates.get(a[0]))})).sort((a,b)=>a.depth-b.depth);
  return <div className="welcome-guide" lang="ko">
    <header className="welcome-top"><h1 id="welcome-heading">EIDOS</h1>
      <nav className="welcome-navigation" aria-label="로그인 전 탐색"><a href="#moonphase" aria-current={screen==="moonphase"?"page":undefined} onClick={()=>setIntro(false)}>Moonphase</a><a href="#main" aria-current={screen==="moon"?"page":undefined} onClick={()=>{setIntro(false);if(screen==="moon")returnToAll();}}>Reflection</a></nav>
      <a className="welcome-signin" href="#account-app">로그인</a>
    </header>
    {screen==="moonphase"?<div className="welcome-grid welcome-moonphase">
      <div className="welcome-axis-spacer" aria-hidden="true"/>
      <div className="welcome-orbit"><div className="guide-plane" role="img" aria-label="아직 밝혀지지 않은 공개 달">
        <GuideMoonSurface rotation={rotation} active={visible}/>
        <GuideDots rotation={rotation} active={visible}/>
      </div><div className="guide-hint"><a className="welcome-entry-link" href="#main" onClick={()=>setIntro(false)}>들여다보기</a></div></div>
      <blockquote className="welcome-quote"><p className="welcome-tagline">“언어는 존재의 집이다”</p><cite>마르틴 하이데거</cite></blockquote>
    </div>:<div className="welcome-grid">
      <nav className="guide-axis-nav" aria-label="열두 동물 목록" data-concealed={intro?"true":"false"} aria-hidden={intro?true:undefined}>
        <div className="guide-axis-list" ref={list}>
          {axes.map(([id,ego,animal,shape])=><button key={id} type="button" className="guide-axis-row" data-guide-axis={id} data-preview={preview===id?"true":"false"} aria-pressed={selected===id} aria-label={values[id][3]+" · "+values[id][0]} onClick={()=>choose(id)}>
            <AxisGlyph id={id} shape={shape}/><span><strong>{values[id][0]}</strong></span>
          </button>)}
        </div>
      </nav>
      <div className="welcome-orbit">
        <div className="guide-plane" role="group" aria-label="열두 동물의 관점 자동 탐색">
          <GuideMoonSurface rotation={rotation} active={visible}/>
          <GuideDots rotation={rotation} active={visible}/>
          <LunarPointCanvas rotation={rotation} active={visible} points={emptyEvidencePoints} anchors={animalAnchors} onReady={setAnimalGpuReady} className="guide-animal-points"/>
          {projected.map(({a:[id,ego,animal,shape],x,y,depth})=><button key={id} type="button" className="guide-animal" data-gpu-anchor={animalGpuReady} tabIndex={depth<0?-1:0} aria-hidden={depth<0?true:undefined} data-preview={preview===id?"true":"false"} aria-pressed={selected===id} aria-label={values[id][3]+" · "+values[id][0]} style={{left:x+"%",top:y+"%",width:(axisClearance[id]?.artworkPercent||8.3)+"%",padding:0,zIndex:Math.round((depth+1)*100)+1,"--depth-opacity":depth<0?Math.max(0,.30+depth*2):.42+.58*depth,"--depth-scale":.83+.17*Math.max(0,depth),visibility:depth<-.15?"hidden":"visible",pointerEvents:depth<0?"none":"auto"}} onClick={()=>choose(id)}>
            {!animalGpuReady&&<AxisGlyph id={id} shape={shape}/>}
          </button>)}
        </div><div className="guide-hint"><button type="button" className="welcome-entry-link" aria-expanded={intro} onClick={()=>setIntro(v=>!v)}>{intro?"감추기":"드러내기"}</button></div>
      </div>
      <aside className="guide-detail" aria-live={selected||intro?"polite":"off"}>
        {intro ? <WelcomeDescription/> : <>
          <h2 className="guide-question-heading">{axis?selectedValue[2]:"당신의 대화에는 어떤 당신이 담겨 있을까요?"}</h2>
          <p className="guide-perspective-name">{axis?selectedValue[3]+" · "+selectedValue[0]:""}</p>
          <p className="guide-perspective-copy">{axis?selectedValue[1]:"당신의 대화에는 완성되어가는 당신의 흔적이 담겨 있습니다. 열두 동물은 그 모습을 비추는 서로 다른 거울입니다."}</p>
        </>}
      </aside>
    </div>}
  </div>;
}
