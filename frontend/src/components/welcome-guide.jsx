import React, {useEffect,useRef,useState} from "react";
import { axis_centers } from "../../../src/eidos/moonphase/geometry-approved.json";
import { axes, AxisGlyph } from "../moonphase/animal-glyph.jsx";
import { guideInitial, buildIcosahedron, alignAxis, dragRotation, interpolate, projectAxis } from "../moonphase/guide-geometry.js";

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
const poly=buildIcosahedron(axis_centers);
export default function WelcomeGuide(){
  const [selected,setSelected]=useState(null),[rotation,setRotation]=useState(guideInitial),[intro,setIntro]=useState(false);
  const latest=useRef(guideInitial),anim=useRef(0),drag=useRef(null),suppressClick=useRef(false),plane=useRef(null);
  const setView=q=>{latest.current=q;setRotation(q);};
  const cancel=()=>{if(anim.current)cancelAnimationFrame(anim.current);anim.current=0;};
  useEffect(()=>()=>cancel(),[]);
  function choose(id){
    if(suppressClick.current)return;
    setSelected(id);setIntro(false);cancel();
    const from=latest.current,to=alignAxis(from,coordinates.get(id));
    if(window.matchMedia("(prefers-reduced-motion: reduce)").matches){setView(to);return;}
    const start=performance.now();
    const frame=now=>{const t=Math.min(1,(now-start)/500);setView(interpolate(from,to,1-Math.pow(1-t,3)));if(t<1)anim.current=requestAnimationFrame(frame);else anim.current=0;};
    anim.current=requestAnimationFrame(frame);
  }
  function down(e){
    if(e.button!==0)return; cancel();suppressClick.current=false;
    drag.current={id:e.pointerId,x:e.clientX,y:e.clientY,moved:false};
  }
  function move(e){
    const d=drag.current;if(!d||d.id!==e.pointerId)return;
    const dx=e.clientX-d.x,dy=e.clientY-d.y;
    if(!d.moved&&Math.hypot(dx,dy)<5)return;
    if(!d.moved){d.moved=true;plane.current.setPointerCapture(e.pointerId);}
    d.x=e.clientX;d.y=e.clientY;setView(dragRotation(latest.current,dx,dy));
  }
  function up(e){
    if(!drag.current||drag.current.id!==e.pointerId)return;
    suppressClick.current=drag.current.moved;
    drag.current=null;
    if(plane.current.hasPointerCapture(e.pointerId))plane.current.releasePointerCapture(e.pointerId);
    setTimeout(()=>{suppressClick.current=false;},0);
  }
  const axis=axes.find(a=>a[0]===selected),selectedValue=values[selected];
  const projected=axes.map(a=>({a,...projectAxis(rotation,coordinates.get(a[0]))})).sort((a,b)=>a.depth-b.depth);
  return <div className="welcome-guide" lang="ko">
    <header className="welcome-top"><h1 id="welcome-heading">EIDOS</h1><a className="welcome-signin" href="#account-app">로그인</a></header>
    <div className="welcome-grid">
      <div className="welcome-orbit">
        <div className="guide-plane" ref={plane} role="group" aria-label="열두 동물의 관점, 드래그하여 회전" onPointerDown={down} onPointerMove={move} onPointerUp={up} onPointerCancel={up} onPointerLeave={e=>{if(drag.current&&!drag.current.moved)up(e);}}>
          <svg className="guide-wireframe" viewBox="0 0 100 100" aria-hidden="true">{poly.edges.map((edge,i)=>{const a=projectAxis(rotation,edge.a),b=projectAxis(rotation,edge.b);const front=edge.faces.some(normal=>projectAxis(rotation,normal).depth>=0);return <line key={i} className={front?"front-edge":"back-edge"} x1={a.x+(b.x-a.x)*.25} y1={a.y+(b.y-a.y)*.25} x2={a.x+(b.x-a.x)*.75} y2={a.y+(b.y-a.y)*.75}/>;})}</svg>
          {projected.map(({a:[id,ego,animal,shape],x,y,depth})=><button key={id} type="button" className="guide-animal" aria-pressed={selected===id} aria-label={values[id][3]+" · "+values[id][4]} style={{left:x+"%",top:y+"%",zIndex:Math.round((depth+1)*100)+1,"--depth-opacity":.70+(.30*(depth+1)/2),"--depth-scale":.86+.14*(depth+1)/2}} onClick={()=>choose(id)}>
            <AxisGlyph id={id} shape={shape}/><span>{values[id][3]}</span>
          </button>)}
        </div><p className="guide-hint">드래그하여 회전 · 동물을 선택하세요</p>
      </div>
      <aside className="guide-detail" aria-live="polite">
        {intro ? <>
          <p className="eyebrow">나의 첫 월상</p><h2>당신의 대화에서 시작합니다.</h2>
          <p className="reflection-copy">EIDOS는 대화 속에 드러나는 여러 관점을 하나의 달로 표현합니다. 당신을 정해진 유형으로 단정하지 않으며, 근거가 된 대화는 직접 확인할 수 있습니다.</p>
          <p className="reflection-perspective">현재는 발급받은 계정으로 로그인할 수 있는 로컬 파일럿입니다. 지원하는 대화 파일만 분석하며 기록은 본인이 관리합니다. 이 안내에는 개인 자료가 포함되지 않습니다.</p>
          <a className="guide-cta" href="#account-app">로그인으로 계속</a><button type="button" className="guide-back" onClick={()=>setIntro(false)}>동물 안내로 돌아가기</button>
        </> : <>
          <p className="eyebrow">{axis?selectedValue[0]:"열두 가지 관점"}</p>
          <h2>{axis?selectedValue[3]+" · "+selectedValue[4]:"당신만의 달."}</h2>
          <p className="reflection-copy">{axis?selectedValue[1]:"당신의 대화에는 완성되어가는 당신의 흔적이 담겨 있습니다. 열두 동물은 그 모습을 비추는 서로 다른 거울입니다."}</p>
          <p className="guide-question">{axis?selectedValue[2]:"당신의 대화에는 어떤 당신이 담겨 있을까요?"}</p>
          <button className="guide-cta" type="button" onClick={()=>setIntro(true)}>나의 달 발견하기</button>
          {axis&&<button type="button" className="guide-back" onClick={()=>{setSelected(null);cancel();setView(guideInitial);}}>모든 관점으로 돌아가기</button>}
        </>}
      </aside>
    </div>
  </div>;
}
