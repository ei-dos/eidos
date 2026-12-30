import React, { useEffect, useRef, useState } from "react";
import { axes, AxisGlyph } from "./animal-glyph.jsx";
import { values, axisName } from "./guide-values.js";
import { useAxisStepper } from "./axis-stepper.jsx";
import { axisWindow } from "./view.js";

const byId = new Map(axes.map(axis => [axis[0], axis]));
const COMPACT = "(max-width:720px)";
export default function AxisGrid({ ids, current, onSelect, counts, id }) {
  const list = useRef(null);
  const [compact, setCompact] = useState(() => window.matchMedia(COMPACT).matches);
  useEffect(() => {
    const media = window.matchMedia(COMPACT);
    const update = () => setCompact(media.matches);
    media.addEventListener("change", update);
    return () => media.removeEventListener("change", update);
  }, []);
  const onKeyDown = useAxisStepper(list, { ids, current, onSelect, horizontal: compact });
  const visible = axisWindow(ids, current, compact ? 1 : 2);
  return <nav ref={list} id={id} className="reflection-axis-grid axis-carousel" tabIndex={0}
    aria-label={"열두 동물 관점: " + (compact ? "좌우" : "위아래") + " 스크롤 또는 방향키"}
    onKeyDown={onKeyDown}>
    {visible.map(axisId => {
      const axis = byId.get(axisId);
      if (!axis) return null;
      const label = axisName(axisId) + (Number.isInteger(counts?.[axisId]) ? " · " + counts[axisId] + "개 점등" : "");
      return <button key={axisId} type="button" aria-label={label} title={label}
        aria-pressed={current === axisId} onClick={() => onSelect(axisId)}>
        <AxisGlyph id={axisId} shape={axis[3]}/>
        <span className="reflection-axis-value">{values[axisId]?.label}</span>
      </button>;
    })}
  </nav>;
}
