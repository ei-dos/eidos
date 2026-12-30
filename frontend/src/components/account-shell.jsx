import React, { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import RecordRegistrationGuide from "./record-registration-guide.jsx";

export default function AccountShell({ identity, onSignOut }) {
  const [mode,setMode]=useState("login");
  const [registration,setRegistration]=useState(()=>window.location.hash==="#record-registration");
  useEffect(()=>{
    const sync=()=>setRegistration(window.location.hash==="#record-registration"&&Boolean(identity));
    window.addEventListener("hashchange",sync);sync();
    return()=>window.removeEventListener("hashchange",sync);
  },[identity]);
  const closeModal=()=>{window.location.hash=document.documentElement.dataset.publicScreen==="moon"?"#main":"#moonphase";};
  useEffect(() => { document.documentElement.dataset.auth = identity ? "signed-in" : "signed-out"; }, [identity]);
  useEffect(()=>{
    const panel=document.getElementById("account-app");
    if(panel)panel.dataset.authMode=mode;
  },[mode]);
  useEffect(()=>{
    const root=document.documentElement,panel=document.getElementById("account-dialog"),backdrop=document.getElementById("account-overlay"),welcome=document.getElementById("welcome-screen"),main=document.getElementById("main"),nav=document.querySelector(".top-nav");
    if(!panel||!backdrop||!welcome||!main||!nav)return;
    let open=false,previousFocus=null,frame=0;
    const focusable=()=>Array.from(panel.querySelectorAll('button:not([disabled]), a[href], input:not([disabled]), select:not([disabled]), summary, [tabindex="0"]')).filter(el=>el.getClientRects().length>0);
    const clear=()=>{panel.removeAttribute("role");panel.removeAttribute("aria-modal");panel.removeAttribute("aria-labelledby");panel.removeAttribute("aria-label");panel.removeAttribute("tabindex");welcome.inert=false;main.inert=false;nav.inert=false;};
    const refresh=()=>{
      const next=root.dataset.screen==="account";
      if(next===open)return;
      open=next;
      if(open){
        previousFocus=document.activeElement;const initialMode=window.location.hash==="#account-signup"?"signup":"login";if(!identity){setMode(initialMode);document.getElementById("account-app").dataset.authMode=initialMode;}
        panel.setAttribute("role","dialog");panel.setAttribute("aria-modal","true");if(identity)panel.setAttribute("aria-label","계정과 기록");else panel.setAttribute("aria-labelledby","account-dialog-title");panel.tabIndex=-1;welcome.inert=true;main.inert=true;nav.inert=true;
        frame=requestAnimationFrame(()=>{(panel.querySelector(identity?".auth-modal-close":initialMode==="signup"?".auth-mode-switch button:nth-child(2)":"#e98-user-id")||panel).focus();});
      }else{
        cancelAnimationFrame(frame);clear();
        frame=requestAnimationFrame(()=>{(previousFocus?.isConnected&&previousFocus!==document.body?previousFocus:root.dataset.auth==="signed-out"?welcome.querySelector(".welcome-signin"):nav.querySelector('[data-screen-link="account"]'))?.focus();});
      }
    };
    const onKey=e=>{
      if(!open)return;
      if(e.key==="Escape"){e.preventDefault();closeModal();return;}
      if(e.key!=="Tab")return;
      const items=focusable(),first=items[0],last=items.at(-1);
      if(!first){e.preventDefault();panel.focus();return;}
      if(e.shiftKey&&(document.activeElement===first||!panel.contains(document.activeElement))){e.preventDefault();last.focus();}
      else if(!e.shiftKey&&(document.activeElement===last||!panel.contains(document.activeElement))){e.preventDefault();first.focus();}
    };
    const onBackdrop=e=>{if(open&&e.target===backdrop)closeModal();};
    const observer=new MutationObserver(refresh);observer.observe(root,{attributes:true,attributeFilter:["data-auth","data-screen"]});
    document.addEventListener("keydown",onKey);backdrop.addEventListener("click",onBackdrop);refresh();
    return()=>{observer.disconnect();document.removeEventListener("keydown",onKey);backdrop.removeEventListener("click",onBackdrop);cancelAnimationFrame(frame);clear();};
  },[identity]);
  const logout = () => { window.location.hash = "#account-app"; void onSignOut(); };
  return <>
    {createPortal(<button type="button" className="auth-modal-close" aria-label="닫기" onClick={closeModal}>×</button>, document.getElementById("account-close-slot"))}
    {createPortal(<section className="account-page panel">
      {identity && registration ? <RecordRegistrationGuide/> : <>
      <h2 id="account-dialog-title">{identity ? "설정" : mode==="signup"?"회원가입":"로그인"}</h2>
      {identity ? <>
        <div className="account-profile"><p className="eyebrow">로그인 계정</p><p className="account-name">{identity.userId}</p></div>
        <div className="settings-row"><label className="setting-label" htmlFor="account-language">언어</label><select id="account-language" defaultValue="ko" disabled><option value="en">영어</option><option value="ko">한국어</option></select></div>
        <div className="settings-row"><span className="setting-label">비밀번호</span><button type="button" className="button button-secondary" disabled>변경</button></div>
        <p className="settings-note">언어와 비밀번호 변경은 추후 지원합니다.</p>
        <div className="settings-row"><span className="setting-label">로그인 상태</span><button type="button" className="button button-secondary" onClick={logout}>로그아웃</button></div>
        <div className="settings-row settings-danger"><span className="setting-label">회원 탈퇴</span><button type="button" className="button button-secondary" disabled>탈퇴하기</button></div>
        <p className="settings-note">회원 탈퇴는 정식 공개 버전에서 지원합니다.</p>
      </> : <>
        <div className="auth-mode-switch" role="group" aria-label="계정 시작">
          <button type="button" aria-pressed={mode==="login"} onClick={()=>setMode("login")}>로그인</button>
          <button type="button" aria-pressed={mode==="signup"} onClick={()=>setMode("signup")}>회원가입</button>
        </div>
        {mode==="login" ? <p className="account-intro">당신의 달을 만나보세요.</p> : <div className="auth-signup-preview">
          <p className="account-intro">정식 공개 버전에서 회원가입을 지원합니다.</p>
          <label htmlFor="preview-email">이메일</label><input id="preview-email" type="email" disabled placeholder="이메일"/>
          <label htmlFor="preview-password">비밀번호</label><input id="preview-password" type="password" disabled placeholder="비밀번호"/>
          <label htmlFor="preview-confirm">비밀번호 확인</label><input id="preview-confirm" type="password" disabled placeholder="비밀번호 확인"/>
          <button type="button" className="button button-primary" disabled>회원가입</button>
        </div>}
      </>}
      <details className="account-credits"><summary>출처</summary><p>달 표면 관측 이미지: <a href="https://science.nasa.gov/svs/cgi-moon-kit/" target="_blank" rel="noreferrer">NASA / LROC · CGI Moon Kit</a></p><p>인용문: 마르틴 하이데거, <a href="https://www.cambridge.org/core/books/abs/pathmarks/letter-on-humanism-1946/389DCBF26D507AE92A6FE12EE34036E3" target="_blank" rel="noreferrer">Letter on Humanism (1946)</a></p></details>
      </>}
    </section>, document.getElementById("account-content"))}

  </>;
}
