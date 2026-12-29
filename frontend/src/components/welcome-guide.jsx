import React, {useEffect,useRef,useState} from "react";
import { axis_centers } from "../../../src/eidos/moonphase/geometry-approved.json";
import GuideMoonSurface from "../moonphase/guide-moon-surface.jsx";
import GuideDots from "../moonphase/guide-dots.jsx";
import { axes, AxisGlyph } from "../moonphase/animal-glyph.jsx";
import { guideInitial, alignAxis, interpolate, projectAxis, quatMultiply, axisRotation, publicSpinAxis } from "../moonphase/guide-geometry.js";

const values={
 "interest_topics": [
  "관심",
  "반복해서 마음을 끄는 것들.",
  "당신은 무엇을 자꾸 다시 찾게 되나요?",
  "까마귀",
  "수집가"
 ],
 "inquiry_depth": [
  "탐구",
  "답 너머를 알고 싶어 하는 호기심.",
  "무엇이 궁금할 때 질문을 멈추지 않나요?",
  "여우",
  "탐험가"
 ],
 "preferences": [
  "취향",
  "나에게 의미 있는 선택과 세밀한 감각.",
  "무엇이 당신에게 가장 당신답게 느껴지나요?",
  "고양이",
  "감식가"
 ],
 "aesthetics_expression": [
  "표현",
  "아름다움을 발견하고 생각에 형상을 부여하는 방식.",
  "어떤 아름다움이 오래 마음에 남나요?",
  "공작",
  "창조자"
 ],
 "core_values": [
  "신념",
  "소중하게 여기고 지키려 하는 가치.",
  "당신은 무엇을 끝까지 지키고 싶나요?",
  "사자",
  "수호자"
 ],
 "decision_criteria": [
  "균형",
  "선택의 순간에 무엇을 중요하게 여기는가.",
  "결정해야 할 때 가장 중요한 것은 무엇인가요?",
  "코끼리",
  "조율자"
 ],
 "goals_aspirations": [
  "방향",
  "삶의 방향을 이끄는 희망과 목적.",
  "당신은 어떤 방향으로 조용히 나아가고 있나요?",
  "바다거북",
  "항해자"
 ],
 "motivation_drivers": [
  "열망",
  "다시 움직이게 하는 마음의 이유.",
  "무엇이 당신을 다시 시작하게 하나요?",
  "말",
  "추진자"
 ],
 "thinking_style": [
  "성찰",
  "질문하고 이해하며 생각을 풀어가는 방식.",
  "아직 알지 못하는 것을 어떻게 이해하나요?",
  "올빼미",
  "사색가"
 ],
 "emotional_responses": [
  "감응",
  "마음을 움직이는 순간과 경험.",
  "어떤 경험이 아직도 마음에 울림을 주나요?",
  "사슴",
  "공명자"
 ],
 "behavior_patterns": [
  "습관",
  "작은 일상의 반복 속에 형성되는 변화.",
  "작은 습관들이 모여 어떤 당신이 되어가나요?",
  "다람쥐",
  "형성자"
 ],
 "relationship_style": [
  "연결",
  "타인과 관계를 맺고 거리를 조율하는 방식.",
  "어떤 관계가 당신에게 의미 있게 느껴지나요?",
  "늑대",
  "연결자"
 ]
};
const coordinates=new Map(axis_centers.map(a=>[a.axis_id,a.coordinates]));

function WelcomeDescription(){
  return <><p className="eyebrow">나의 첫 월상</p><h2>당신의 대화에서 시작합니다.</h2>
    <p className="reflection-copy">EIDOS는 대화 속에 드러나는 여러 관점을 하나의 달로 표현합니다. 당신을 정해진 유형으로 단정하지 않으며, 근거가 된 대화는 직접 확인할 수 있습니다.</p>
    <p className="reflection-perspective">현재는 발급받은 계정으로 로그인할 수 있는 로컬 파일럿입니다. 지원하는 대화 파일만 분석하며 기록은 본인이 관리합니다. 이 안내에는 개인 자료가 포함되지 않습니다.</p>
    <a className="guide-cta" href="#account-app">로그인으로 계속</a>
  </>;
}
export default function WelcomeGuide(){
  const [selected,setSelected]=useState(null),[rotation,setRotation]=useState(guideInitial),[intro,setIntro]=useState(false);
  const [screen,setScreen]=useState(()=>document.documentElement.dataset.screen||"moonphase");
  const [playing,setPlaying]=useState(true),[preview,setPreview]=useState(null);
  const [visible,setVisible]=useState(false),[motionAllowed,setMotionAllowed]=useState(()=>!window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  const latest=useRef(guideInitial),anim=useRef(0),spin=useRef(0),list=useRef(null);
  const setView=q=>{latest.current=q;setRotation(q);};
  const cancel=()=>{if(anim.current)cancelAnimationFrame(anim.current);anim.current=0;};
  const stopSpin=()=>{if(spin.current)cancelAnimationFrame(spin.current);spin.current=0;};
  function face(id,duration=1000){
    cancel();const from=latest.current,to=alignAxis(from,coordinates.get(id));
    if(window.matchMedia("(prefers-reduced-motion: reduce)").matches){setView(to);return;}
    const start=performance.now();
    const frame=now=>{const t=Math.min(1,(now-start)/duration);setView(interpolate(from,to,1-Math.pow(1-t,3)));if(t<1)anim.current=requestAnimationFrame(frame);else anim.current=0;};
    anim.current=requestAnimationFrame(frame);
  }
  useEffect(()=>{
    const root=document.documentElement,media=window.matchMedia("(prefers-reduced-motion: reduce)");
    const refresh=()=>{const active=root.dataset.auth==="signed-out"&&root.dataset.screen!=="account"&&!document.hidden;setScreen(root.dataset.screen||"moonphase");setVisible(active);if(!active){stopSpin();cancel();}};
    const motion=()=>{setMotionAllowed(!media.matches);if(media.matches){stopSpin();cancel();}};
    const observer=new MutationObserver(refresh);observer.observe(root,{attributes:true,attributeFilter:["data-auth","data-screen"]});
    document.addEventListener("visibilitychange",refresh);media.addEventListener("change",motion);refresh();
    return()=>{observer.disconnect();document.removeEventListener("visibilitychange",refresh);media.removeEventListener("change",motion);stopSpin();cancel();};
  },[]);
  useEffect(()=>{
    if(screen==="moonphase"){setSelected(null);setPlaying(true);setIntro(false);}
  },[screen]);
  useEffect(()=>{
    if(!visible||!motionAllowed||!playing||selected||intro)return;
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
  },[visible,motionAllowed,playing,selected,intro]);
  useEffect(()=>{
    const active=selected||preview,box=list.current;
    if(!active||!box)return;
    const row=box.querySelector('[data-guide-axis="'+active+'"]');if(!row)return;
    const b=box.getBoundingClientRect(),r=row.getBoundingClientRect();
    if(r.top<b.top)box.scrollTop+=r.top-b.top;if(r.bottom>b.bottom)box.scrollTop+=r.bottom-b.bottom;
    if(r.left<b.left)box.scrollLeft+=r.left-b.left;if(r.right>b.right)box.scrollLeft+=r.right-b.right;
  },[selected,preview]);
  // Let the selected animal settle in front, dwell for three seconds, then
  // resume continuous rotation. A new selection cancels the previous dwell.
  useEffect(()=>{
    if(!selected||!visible||intro||!motionAllowed||screen!=="moon")return;
    const dwell=setTimeout(()=>{setSelected(null);setPlaying(true);},650+3000);
    return()=>clearTimeout(dwell);
  },[selected,visible,intro,motionAllowed,screen]);
  function choose(id){
    if(selected===id){returnToAll();setIntro(false);return;}
    stopSpin();setPlaying(false);setPreview(id);setSelected(id);setIntro(false);
    face(id,650);
  }
  function returnToAll(){stopSpin();cancel();setSelected(null);setPreview(null);setPlaying(true);}
  const displayed=selected||preview;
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
      <nav className="guide-axis-nav" aria-label="열두 동물 목록">
        <p className="eyebrow">열두 가지 관점</p>
        <div className="guide-axis-list" ref={list}>
          {axes.map(([id,ego,animal,shape])=><button key={id} type="button" className="guide-axis-row" data-guide-axis={id} data-preview={preview===id?"true":"false"} aria-pressed={selected===id} onClick={()=>choose(id)}>
            <AxisGlyph id={id} shape={shape}/><span><strong>{values[id][3]}</strong></span>
          </button>)}
        </div>
      </nav>
      <div className="welcome-orbit">
        <div className="guide-plane" role="group" aria-label="열두 동물의 관점 자동 탐색">
          <GuideMoonSurface rotation={rotation} active={visible}/>
          <GuideDots rotation={rotation} active={visible}/>
          {projected.map(({a:[id,ego,animal,shape],x,y,depth})=><button key={id} type="button" className="guide-animal" tabIndex={depth<0?-1:0} aria-hidden={depth<0?true:undefined} data-preview={preview===id?"true":"false"} aria-pressed={selected===id} aria-label={values[id][3]+" · "+values[id][4]} style={{left:x+"%",top:y+"%",zIndex:Math.round((depth+1)*100)+1,"--depth-opacity":depth<0?Math.max(0,.30+depth*2):.42+.58*depth,"--depth-scale":.83+.17*Math.max(0,depth),visibility:depth<-.15?"hidden":"visible",pointerEvents:depth<0?"none":"auto"}} onClick={()=>choose(id)}>
            <AxisGlyph id={id} shape={shape}/>
          </button>)}
        </div><div className="guide-hint"><button type="button" className="welcome-entry-link" aria-expanded={intro} onClick={()=>{if(!intro){stopSpin();cancel();}setIntro(v=>!v);}}>{intro?"안내 닫기":"시작하기"}</button></div>
      </div>
      <aside className="guide-detail" aria-live={selected||intro?"polite":"off"}>
        {intro ? <WelcomeDescription/> : <>
          <h2 className="guide-question-heading">{axis?selectedValue[2]:"당신의 대화에는 어떤 당신이 담겨 있을까요?"}</h2>
          <p className="guide-perspective-name">{axis?selectedValue[3]+" · "+selectedValue[4]+" · "+selectedValue[0]:"열두 가지 관점"}</p>
          <p className="guide-perspective-copy">{axis?selectedValue[1]:"당신의 대화에는 완성되어가는 당신의 흔적이 담겨 있습니다. 열두 동물은 그 모습을 비추는 서로 다른 거울입니다."}</p>
        </>}
      </aside>
    </div>}
  </div>;
}
