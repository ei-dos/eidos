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
  const close = event => event.currentTarget.closest("details")?.removeAttribute("open");
  const logout = event => { close(event); window.location.hash = "#evidence-explorer"; void onSignOut(); };
  return <>
    {createPortal(identity ? <details className="account-menu"><summary>Account</summary>
      <div className="account-menu-items">
        <a href="#account-app" onClick={close}>My account</a>
        <a href="#evidence-explorer" onClick={close}>Records</a>
        {canAdmin && <a href="#admin-app" onClick={close}>Admin</a>}
        <button type="button" onClick={logout}>Log out</button>
      </div>
    </details> : <a href="#evidence-explorer">Account</a>, document.getElementById("account-nav"))}
    {createPortal(<section className="account-page panel"><h2>My account</h2>
      {identity ? <><p className="eyebrow">Signed in as</p><p className="account-name">{identity.kind === "pilot" ? identity.userId : "Synthetic demo"}</p>
        <a href="#evidence-explorer">Manage your records</a>
        <button type="button" className="button button-secondary" onClick={logout}>Log out</button></> : <a href="#evidence-explorer">Sign in to continue</a>}
    </section>, document.getElementById("account-app"))}
    {createPortal(canAdmin ? <section className="admin-page panel"><h2>Admin</h2>
      {adminContent}
      <details className="developer-tools" id="developer-tools"><summary>Developer diagnostics</summary><BatchOperations/><AnalyticsExplorer/></details>
    </section> : <section className="account-page panel"><h2>Admin</h2><p>Verified developer Admin access is required.</p><a href="#account-app">Back to account</a></section>, document.getElementById("admin-app"))}
  </>;
}
