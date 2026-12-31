import React, { useEffect, useLayoutEffect, useRef, useState } from "react";
import { installGalleryChrome } from "../moonphase/gallery-chrome.js";

const home={id:"moonphase",href:"#moonphase",label:"EIDOS"};
const destinations = [
  home,
  { id: "moon", href: "#main", label: "Lumen" },
  { id: "journey", href: "#journey", label: "Moonphase" },
];
function readNavigation() {
  const root = document.documentElement.dataset;
  return { authenticated: root.auth === "signed-in", screen: root.screen || "moonphase", gallery: root.publicScreen || "moonphase" };
}

export default function GalleryNavigation() {
  const [navigation, setNavigation] = useState(readNavigation);
  const destinationsRef=useRef(null);
  useLayoutEffect(()=>{
    const rail=destinationsRef.current;if(!rail)return;
    const measure=()=>{const link=rail.querySelector('[aria-current="page"]');if(!link)return;
      rail.style.setProperty("--nav-indicator-x",link.offsetLeft+"px");rail.style.setProperty("--nav-indicator-width",link.offsetWidth+"px");rail.dataset.indicatorReady="true";};
    const observer=new ResizeObserver(measure);observer.observe(rail);for(const link of rail.querySelectorAll("a"))observer.observe(link);measure();
    return()=>observer.disconnect();
  },[navigation.gallery]);
  useEffect(()=>installGalleryChrome(),[]);
  useEffect(() => {
    const refresh = () => { const next=readNavigation();setNavigation(previous=>previous.authenticated===next.authenticated&&previous.screen===next.screen&&previous.gallery===next.gallery?previous:next); };
    const observer = new MutationObserver(refresh);
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ["data-auth", "data-screen", "data-public-screen"] });
    refresh();
    return () => observer.disconnect();
  }, []);
  const select = id => document.dispatchEvent(new CustomEvent("eidos:gallery-navigate", { detail: { id } }));
  return <nav className="top-nav" data-gallery-chrome-part="navigation" aria-label="상단 메뉴">
    <h1 id="welcome-heading" className="brand"><a className="brand-link" href={home.href} onClick={()=>select(home.id)} aria-label="EIDOS · 첫 화면">EIDOS</a></h1>
    <div ref={destinationsRef} className="gallery-nav-destinations">
      {destinations.map(({id, href, label}) => <a key={id} href={href} data-screen-link={id}
        aria-current={navigation.gallery === id ? "page" : undefined} onClick={() => select(id)}>{label}</a>)}
      <span className="gallery-nav-indicator" aria-hidden="true"/>
    </div>
    <a className="gallery-nav-account" href="#account-app" data-screen-link="account"
      aria-current={navigation.screen === "account" ? "page" : undefined}>{navigation.authenticated ? "Account" : "로그인"}</a>
  </nav>;
}
