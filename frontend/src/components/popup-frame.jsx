import React, { useEffect, useLayoutEffect, useRef } from "react";

// One presentation and interaction contract for every account-related popup.
// Keep children mounted to preserve authenticated state while the gallery spins.
export default function PopupFrame({ id = "account", open, title, size = "compact", variant = "default", onClose, focusSelector, children }) {
  const frame = useRef(null),closeRef=useRef(onClose);
  closeRef.current=onClose;
  useLayoutEffect(()=>{if(open){const body=frame.current?.querySelector(".popup-body");if(body)body.scrollTop=0;}},[open,title]);
  useEffect(() => {
    if (!open) return;
    const panel = frame.current;
    const previouslyFocused = document.activeElement;
    const background = ["#welcome-screen", "#main", ".top-nav", ".skip-link"]
      .map(selector => document.querySelector(selector)).filter(Boolean);
    const oldInert = background.map(node => node.inert);
    background.forEach(node => { node.inert = true; });
    const focusable = () => [...panel.querySelectorAll('button:not([disabled]),a[href],input:not([disabled]),select:not([disabled]),textarea:not([disabled]),summary,[tabindex="0"]')]
      .filter(node => node.getClientRects().length > 0);
    function keydown(event) {
      if (event.key === "Escape") { event.preventDefault(); closeRef.current(); return; }
      if (event.key !== "Tab") return;
      const items = focusable(), first = items[0], last = items.at(-1);
      if (!first) { event.preventDefault(); panel.focus(); return; }
      const outside = !panel.contains(document.activeElement);
      if (event.shiftKey && (outside || document.activeElement === first)) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && (outside || document.activeElement === last)) { event.preventDefault(); first.focus(); }
    }
    document.addEventListener("keydown", keydown);
    return () => {
      document.removeEventListener("keydown", keydown);
      background.forEach((node, index) => { node.inert = oldInert[index]; });
      if (previouslyFocused?.isConnected && previouslyFocused !== document.body) previouslyFocused.focus({preventScroll:true});
      else document.querySelector('.top-nav [data-screen-link="account"]')?.focus({preventScroll:true});
    };
  }, [open]);
  useEffect(() => {
    if (!open) return;
    const id = requestAnimationFrame(() => {
      const panel = frame.current;
      (panel.querySelector(focusSelector || ".popup-close") || panel).focus({preventScroll:true});
    });
    return () => cancelAnimationFrame(id);
  }, [open, focusSelector, title]);
  return <div id={`${id}-overlay`} className="popup-overlay" hidden={!open} onClick={event => { if (event.target === event.currentTarget) onClose(); }}>
    <section id={`${id}-dialog`} className="popup-frame" data-size={size} data-variant={variant} ref={frame} role="dialog" aria-modal={open ? true : undefined} aria-labelledby={`${id}-dialog-title`} tabIndex={-1}>
      <header className="popup-header"><h2 id={`${id}-dialog-title`}>{title}</h2><button type="button" className="popup-close" aria-label="닫기" onClick={onClose}>×</button></header>
      <div className="popup-body">{children}</div>
    </section>
  </div>;
}
