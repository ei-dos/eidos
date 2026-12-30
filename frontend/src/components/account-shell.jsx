import React, { useEffect, useState } from "react";
import PopupFrame from "./popup-frame.jsx";
import RecordRegistrationGuide from "./record-registration-guide.jsx";

const closePopup = () => { window.location.hash = document.documentElement.dataset.publicScreen === "moon" ? "#main" : "#moonphase"; };

export default function AccountShell({ identity, onSignOut, open, loginForm, records }) {
  const [mode,setMode] = useState(() => window.location.hash === "#account-signup" ? "signup" : "login");
  const [registration,setRegistration] = useState(() => window.location.hash === "#record-registration");
  useEffect(() => {
    const sync = () => {
      const hash = window.location.hash;
      setRegistration(hash === "#record-registration" && Boolean(identity));
      if (!identity) setMode(hash === "#account-signup" ? "signup" : "login");
    };
    window.addEventListener("hashchange",sync);sync();
    return () => window.removeEventListener("hashchange",sync);
  }, [identity]);
  useEffect(() => { document.documentElement.dataset.auth = identity ? "signed-in" : "signed-out"; }, [identity]);
  const showRegistration = Boolean(identity && registration);
  const title = showRegistration ? "기록 등록" : identity ? "계정" : mode === "signup" ? "회원가입" : "로그인";
  const logout = () => { window.location.hash = "#account-app"; void onSignOut(); };
  return <PopupFrame open={open} title={title} size={identity && !showRegistration ? "wide" : "compact"} onClose={closePopup} focusSelector={!identity && mode==="login" ? "#e98-user-id" : !identity ? ".auth-mode-switch button:nth-child(2)" : ".popup-close"}>
    <div id="account-records" hidden={!identity || showRegistration}>
      <div id="evidence-explorer">{records}</div><div id="account-coverage"></div>
    </div>
    <div id="account-app" data-auth-mode={mode}>
      <div id="account-content"><section className="account-page panel">
      {showRegistration ? <RecordRegistrationGuide/> : <>
      {identity && <h3 className="popup-section-title">설정</h3>}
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
        {mode==="login" ? null : <div className="auth-signup-preview">
          <p className="account-intro">정식 공개 버전에서 회원가입을 지원합니다.</p>
          <label htmlFor="preview-email">이메일</label><input id="preview-email" type="email" disabled placeholder="이메일"/>
          <label htmlFor="preview-password">비밀번호</label><input id="preview-password" type="password" disabled placeholder="비밀번호"/>
          <label htmlFor="preview-confirm">비밀번호 확인</label><input id="preview-confirm" type="password" disabled placeholder="비밀번호 확인"/>
          <button type="button" className="button button-primary" disabled>회원가입</button>
        </div>}
      </>}

      </>}
    </section></div>
    <div id="account-auth-slot" hidden={Boolean(identity) || mode === "signup"}>{loginForm}</div>
    {!showRegistration && <details className="account-credits"><summary>출처</summary><p>달 표면 관측 이미지: <a href="https://science.nasa.gov/svs/cgi-moon-kit/" target="_blank" rel="noreferrer">NASA / LROC · CGI Moon Kit</a></p><p>인용문: 마르틴 하이데거, <a href="https://www.cambridge.org/core/books/abs/pathmarks/letter-on-humanism-1946/389DCBF26D507AE92A6FE12EE34036E3" target="_blank" rel="noreferrer">Letter on Humanism (1946)</a></p></details>}
    </div>
  </PopupFrame>;
}
