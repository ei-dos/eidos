import React, { useEffect, useState } from "react";
import { axes, AxisGlyph } from "./animal-glyph.jsx";
import { values, axisName } from "./guide-values.js";
import { axisWindow, pairedAxisWindow } from "./view.js";

const byId = new Map(axes.map(axis => [axis[0], axis]));
import { GALLERY_COMPACT_MEDIA } from "./gallery-layout.js";

function AxisItem({ axisId, selected, count, onSelect, position }) {
 const axis = byId.get(axisId);
 if (!axis) return null;
 const label = axisName(axisId) + (Number.isInteger(count) ? " · " + count + "개 점등" : "");
 return <button type="button" className="axis-item" aria-label={label} title={label}
   data-axis-position={position} aria-pressed={selected} onClick={() => onSelect(axisId)}>
   <span className="axis-item-content">
    <AxisGlyph id={axisId} shape={axis[3]}/>
    <span className="reflection-axis-value">{values[axisId]?.label}</span>
   </span>
 </button>;
}
export default function AxisGrid({ ids, current, onSelect, counts, id }) {
  const [compact, setCompact] = useState(() => window.matchMedia(GALLERY_COMPACT_MEDIA).matches);
  useEffect(() => {
    const media = window.matchMedia(GALLERY_COMPACT_MEDIA);
    const update = () => setCompact(media.matches);
    media.addEventListener("change", update);
    return () => media.removeEventListener("change", update);
  }, []);
  const visible = compact ? pairedAxisWindow(ids,current) : axisWindow(ids,current,2);
  return <nav id={id} className="reflection-axis-grid axis-carousel" tabIndex={0}
    aria-label="열두 동물 관점: 선택 또는 방향키">
    <div className="axis-carousel-viewport">
      {visible.map((axisId,index) => axisId==null ? <span key={"empty-"+index} aria-hidden="true"/> : <AxisItem key={axisId} axisId={axisId} selected={current===axisId}
        position={ids.indexOf(axisId)+1} count={counts?.[axisId]} onSelect={onSelect}/>)}
    </div>
  </nav>;
}
