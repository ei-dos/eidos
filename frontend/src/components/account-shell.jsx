import React, { useEffect } from "react";
import { createPortal } from "react-dom";

export default function AccountShell({ identity, onSignOut }) {
  useEffect(() => { document.documentElement.dataset.auth = identity ? "signed-in" : "signed-out"; }, [identity]);
  const logout = () => { window.location.hash = "#account-app"; void onSignOut(); };
  return <>
    {createPortal(<section className="account-page panel">
      <h2>{identity ? "Settings" : "Sign in"}</h2>
      {identity ? <>
        <div className="account-profile"><p className="eyebrow">Signed in as</p><p className="account-name">{identity.kind === "pilot" ? identity.userId : "Synthetic demo"}</p></div>
        <div className="settings-row"><label className="setting-label" htmlFor="account-language">Language</label><select id="account-language" defaultValue="en" disabled><option value="en">English</option><option value="ko">한국어</option></select></div>
        <div className="settings-row"><span className="setting-label">Password</span><button type="button" className="button button-secondary" disabled>Change</button></div>
        <p className="settings-note">Language and password changes are not yet available.</p>
        <div className="settings-row"><span className="setting-label">Session</span><button type="button" className="button button-secondary" onClick={logout}>Log out</button></div>
        <div className="settings-row settings-danger"><span className="setting-label">Account deletion</span><button type="button" className="button button-secondary" disabled>Delete account</button></div>
        <p className="settings-note">Account deletion is not yet available in this preview.</p>
      </> : <><a className="welcome-back" href="#moonphase">Back to EIDOS</a><p className="account-intro">Sign in to access your own Moonphase and records.</p></>}
      <details className="account-credits"><summary>Credits</summary><p>달 표면 관측 이미지: <a href="https://science.nasa.gov/svs/cgi-moon-kit/" target="_blank" rel="noreferrer">NASA / LROC · CGI Moon Kit</a></p><p>인용문: 마르틴 하이데거, <a href="https://www.cambridge.org/core/books/abs/pathmarks/letter-on-humanism-1946/389DCBF26D507AE92A6FE12EE34036E3" target="_blank" rel="noreferrer">Letter on Humanism (1946)</a></p></details>
    </section>, document.getElementById("account-content"))}

  </>;
}
