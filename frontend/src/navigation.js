// Presentation-only navigation. Both React panels stay mounted so authenticated
// selection, live Moonphase events and explicit evidence requests remain intact.
const RECORDS = new Set(["#evidence-explorer", "#e83-heading", "#e83-query", "#developer-tools"]);

export function screenForHash(hash) {
  if (hash === "#account-app") return "account";
  if (hash === "#admin-app" || hash === "#developer-tools") return "admin";
  if (RECORDS.has(hash)) return "records";
  return hash === "" || hash === "#moonphase" ? "moonphase" : "moon";
}

export function installNavigation(doc = document, win = window) {
  const apply = () => {
    const screen = screenForHash(win.location.hash);
    doc.documentElement.dataset.screen = screen;
    doc.dispatchEvent?.(new CustomEvent("eidos:screen-changed", { detail: { screen } }));
    for (const link of doc.querySelectorAll("[data-screen-link]")) {
      if (link.dataset.screenLink === screen || (link.hasAttribute("data-account-root") && (screen === "records" || screen === "admin"))) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    }
  };
  win.addEventListener("hashchange", apply);
  doc.addEventListener("eidos:open-current-cell", () => {
    if (screenForHash(win.location.hash) !== "records") {
      win.location.hash = "#evidence-explorer";
      apply();
      win.requestAnimationFrame(() => doc.getElementById("evidence-explorer")?.scrollIntoView({block:"start"}));
    }
  });
  apply();
}
