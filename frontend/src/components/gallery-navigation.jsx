import React, { useEffect, useState } from "react";
import { installGalleryChrome } from "../moonphase/gallery-chrome.js";

const destinations = [
  { id: "moonphase", href: "#moonphase", label: "Moonphase" },
  { id: "moon", href: "#main", label: "Reflection" },
  { id: "journey", href: "#journey", label: "Journey" },
];
function readNavigation() {
  const root = document.documentElement.dataset;
  return { authenticated: root.auth === "signed-in", screen: root.screen || "moonphase", gallery: root.publicScreen || "moonphase" };
}

export default function GalleryNavigation() {
  const [navigation, setNavigation] = useState(readNavigation);
  useEffect(()=>installGalleryChrome(),[]);
  useEffect(() => {
    const refresh = () => setNavigation(readNavigation());
    const observer = new MutationObserver(refresh);
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ["data-auth", "data-screen", "data-public-screen"] });
    refresh();
    return () => observer.disconnect();
  }, []);
  const select = id => document.dispatchEvent(new CustomEvent("eidos:gallery-navigate", { detail: { id } }));
  return <nav className="top-nav" aria-label="상단 메뉴">
    <h1 id="welcome-heading" className="brand"><a className="brand-link" href={destinations[0].href} onClick={()=>select(destinations[0].id)} aria-label="EIDOS · Moonphase">EIDOS</a></h1>
    <div className="gallery-nav-destinations">
      {destinations.map(({id, href, label}) => <a key={id} href={href} data-screen-link={id}
        aria-current={navigation.gallery === id ? "page" : undefined} onClick={() => select(id)}>{label}</a>)}
    </div>
    <a className="gallery-nav-account" href="#account-app" data-screen-link="account"
      aria-current={navigation.screen === "account" ? "page" : undefined}>{navigation.authenticated ? "Account" : "로그인"}</a>
  </nav>;
}
