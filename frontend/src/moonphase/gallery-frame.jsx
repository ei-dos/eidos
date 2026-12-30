import React from "react";

// One layout contract for public/personal Moonphase and Reflection.
// Renderers and evidence stay in their existing components.
export default function GalleryFrame({ as: Element = "div", mode, className = "", children, ...props }) {
  return <Element {...props} className={`gallery-frame ${className}`} data-gallery-mode={mode}>{children}</Element>;
}

// One action slot and typography contract for all gallery states.
export function GalleryAction({ children }) {
  return <div className="gallery-action">{children}</div>;
}
export function GalleryActionControl({ href, children, className="", ...props }) {
  const common = { ...props, className: `gallery-action-control ${className}` };
  return href ? <a {...common} href={href}>{children}</a> : <button {...common} type="button">{children}</button>;
}
