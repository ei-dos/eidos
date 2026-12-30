import React from "react";

// One layout contract for public/personal Moonphase and Reflection.
// Renderers and evidence stay in their existing components.
export default function GalleryFrame({ as: Element = "div", mode, className = "", children, ...props }) {
  return <Element {...props} className={`gallery-frame ${className}`} data-gallery-mode={mode}>{children}</Element>;
}
