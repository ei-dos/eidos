import React, { useEffect, useState } from "react";
import PopupFrame from "./popup-frame.jsx";
import RecordRegistrationGuide from "./record-registration-guide.jsx";
import ProductInformation from "./product-information.jsx";
import { DISPLAY_QUALITY_AUTO, loadDisplayQuality, publishDisplayQuality, saveDisplayQuality } from "../moonphase/display-quality.js";

const closePopup = () => { const screen=document.documentElement.dataset.publicScreen; window.location.hash = screen === "moon" ? "#main" : screen === "journey" ? "#journey" : "#moonphase"; };

export default function AccountShell({ identity, pending = false, onSignOut, open, loginForm, records }) {
  const [mode,setMode] = useState(() => window.location.hash === "#account-signup" ? "signup" : "login");
  const [registration,setRegistration] = useState(() => window.location.hash === "#record-registration");
  const [displayQuality,setDisplayQuality] = useState(DISPLAY_QUALITY_AUTO);
  useEffect(() => {
    const quality=identity?loadDisplayQuality(identity):DISPLAY_QUALITY_AUTO;
    setDisplayQuality(quality);
    publishDisplayQuality(quality);
  },[identity?.userId]);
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
  const changeDisplayQuality = event => {
    const quality=saveDisplayQuality(identity,event.target.value);
    setDisplayQuality(quality);
    publishDisplayQuality(quality);
  };
  return <PopupFrame open={open} title={title} size={identity && !showRegistration ? "wide" : "compact"} variant={!identity ? "auth" : "default"} onClose={closePopup} focusSelector={!identity && mode==="login" ? "#e98-user-id" : !identity ? ".auth-mode-switch button:nth-child(2)" : ".popup-close"}>
    <div id="account-records" hidden={!identity || showRegistration}>
      <div id="evidence-explorer">{records}</div><div id="account-coverage"></div>
    </div>
    <div id="account-app" data-auth-mode={mode}>
      <div id="account-content"><section className="account-page panel">
      {showRegistration ? <RecordRegistrationGuide/> : <>
      {identity && <h3 className="popup-section-title">설정</h3>}
      {identity ? <>
        <div className="account-profile"><p className="eyebrow">로그인 계정</p><p className="account-name">{identity.userId}</p></div>
        <div className="settings-row e110-quality-setting">
          <label className="setting-label" htmlFor="e110-display-quality">달 표시 품질</label>
          <select id="e110-display-quality" aria-describedby="e110-display-quality-help" value={displayQuality} onChange={changeDisplayQuality}>
            <option value="auto">Auto · 기본</option>
            <option value="high">High</option>
          </select>
          <p id="e110-display-quality-help" className="settings-note">Auto는 기기 성능에 맞춰 렌더링 해상도를 조절합니다. High는 지원되는 범위에서 더 높은 해상도를 사용합니다.</p>
        </div>
        <div className="settings-row"><span className="setting-label">언어</span><span>한국어</span></div>
        <div className="settings-row"><span className="setting-label">로그인 상태</span><button type="button" className="button button-secondary" onClick={logout}>로그아웃</button></div>
        <p className="settings-note">기록과 파일의 삭제는 기록 관리에서 할 수 있습니다. 언어·비밀번호 변경과 회원 탈퇴는 공개 버전에서 지원할 예정입니다.</p>
      </> : <>
        <div className="auth-mode-switch" role="group" aria-label="계정 시작">
          <button type="button" aria-pressed={mode==="login"} disabled={pending} onClick={()=>setMode("login")}>로그인</button>
          <button type="button" aria-pressed={mode==="signup"} disabled={pending} onClick={()=>setMode("signup")}>회원가입</button>
        </div>
        {mode==="login" ? null : <div className="auth-signup-preview">
          <p className="account-intro">현재 EIDOS는 초대된 계정으로 이용하는 파일럿입니다. 공개 회원가입은 준비 중입니다.</p>
          <p className="account-intro">초대 계정이 있다면 지금 로그인하여 나의 달을 만나보세요.</p>
          <button type="button" className="button button-primary" disabled={pending} onClick={()=>setMode("login")}>초대 계정으로 로그인</button>
        </div>}
      </>}

      </>}
    </section></div>
    <div id="account-auth-slot" hidden={Boolean(identity) || mode === "signup"}>{loginForm}</div>
    {!showRegistration&&<ProductInformation/>}
    </div>
  </PopupFrame>;
}
