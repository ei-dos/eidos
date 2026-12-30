// Presentation-only navigation. Both React panels stay mounted so authenticated
// selection, live Moonphase events and explicit evidence requests remain intact.
const RECORDS = new Set(["#evidence-explorer", "#e83-heading", "#e83-query"]);

export function screenForHash(hash) {
  if (hash === "#account-app" || hash === "#account-signup" || hash === "#record-registration") return "account";
  if (RECORDS.has(hash)) return "account";
  if (hash === "#journey") return "journey";
  return hash === "" || hash === "#moonphase" ? "moonphase" : "moon";
}

// Apply programmatic route transitions synchronously so React can batch the
// route change with the completed login state, instead of flashing Account.
export function navigateTo(hash, doc = document, win = window) {
  win.location.hash = hash;
  doc.dispatchEvent(new CustomEvent("eidos:route-sync"));
}

export function installNavigation(doc = document, win = window) {
  const apply = () => {
    const screen = screenForHash(win.location.hash);
    if (screen === "moonphase" || screen === "journey" || screen === "moon") doc.documentElement.dataset.publicScreen = screen;
    else if (!doc.documentElement.dataset.publicScreen) doc.documentElement.dataset.publicScreen = "moonphase";
    doc.documentElement.dataset.screen = screen;
    doc.documentElement.dataset.accountMode = win.location.hash==="#record-registration" && doc.documentElement.dataset.auth==="signed-in" ? "registration" : "account";
    doc.dispatchEvent?.(new CustomEvent("eidos:screen-changed", { detail: { screen } }));
  };
  win.addEventListener("hashchange", apply);
  doc.addEventListener("eidos:route-sync", apply);
  doc.addEventListener("eidos:open-current-cell", () => {
    if (screenForHash(win.location.hash) !== "account") {
      win.location.hash = "#evidence-explorer";
      apply();
      win.requestAnimationFrame(() => doc.getElementById("evidence-explorer")?.scrollIntoView({block:"start"}));
    }
  });
  apply();
}
