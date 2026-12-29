import React, { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import BatchOperations from "./batch-operations.jsx";
import AnalyticsExplorer from "./analytics.jsx";

// UI presentation only: administrator authorization is server-derived and
// every Admin API retains its own server-side access check.
export default function AccountShell({ identity, onSignOut, adminContent }) {
  const [verifiedSession, setVerifiedSession] = useState(null);
  useEffect(() => {
    setVerifiedSession(null);
    if (identity?.kind !== "pilot") return;
    const controller = new AbortController();
    let active = true;
    async function verify() {
      try {
        const response = await fetch("/v1/session/me", { credentials:"same-origin", cache:"no-store", signal:controller.signal });
        const session = response.ok ? await response.json() : null;
        if (active) setVerifiedSession(session?.user_id === identity.userId ? session : null);
      } catch {
        if (active) setVerifiedSession(null);
      }
    }
    void verify();
    return () => { active = false; controller.abort(); };
  }, [identity]);
  const canAdmin = identity?.kind === "pilot" && verifiedSession?.user_id === identity.userId && verifiedSession.can_admin === true;
  const logout = () => { window.location.hash = "#account-app"; void onSignOut(); };
  return <>
    {createPortal(<section className="account-page panel">
      <p className="eyebrow">Your space</p><h2>Account</h2>
      {identity ? <>
        <div className="account-profile"><p className="eyebrow">Signed in as</p><p className="account-name">{identity.kind === "pilot" ? identity.userId : "Synthetic demo"}</p></div>
        <div className="account-links">
          <a className="account-link" href="#evidence-explorer"><strong>Records</strong><span>Search and manage your conversations and files.</span><span className="account-arrow" aria-hidden="true">›</span></a>
          {canAdmin && <a className="account-link" href="#admin-app"><strong>Admin</strong><span>Developer-only pilot management.</span><span className="account-arrow" aria-hidden="true">›</span></a>}
        </div>
        <button type="button" className="button button-secondary account-signout" onClick={logout}>Log out</button>
      </> : <p className="account-intro">Sign in to access your own Moonphase and records.</p>}
    </section>, document.getElementById("account-content"))}
    {createPortal(canAdmin ? <section className="admin-page panel"><h2>Admin</h2>
      {adminContent}
      <details className="developer-tools" id="developer-tools"><summary>Developer diagnostics</summary><BatchOperations/><AnalyticsExplorer/></details>
    </section> : <section className="account-page panel"><h2>Admin</h2><p>Verified developer Admin access is required.</p><a href="#account-app">Back to account</a></section>, document.getElementById("admin-app"))}
  </>;
}
