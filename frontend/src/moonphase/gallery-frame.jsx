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

// Shared editorial copy: a fixed central caption anchor keeps quotations and
// axis observations aligned across responsive gallery rails.
export function GalleryCopy({headline, headlineAs: Heading="h2", caption, captionAs: Caption="p", philosophical=false, children}) {
  return <div className="gallery-copy-content" data-philosophical={philosophical} data-caption={caption!=null}>
    <div className="gallery-copy-head"><Heading className="gallery-copy-headline">{headline}</Heading></div>
    {caption!=null&&<Caption className="gallery-copy-caption">{caption||" "}</Caption>}
    <div className="gallery-copy-body">{children}</div>
  </div>;
}
