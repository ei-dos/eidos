import React, { useEffect, useRef } from "react";
import { axes, AxisGlyph } from "./animal-glyph.jsx";
import { values, axisName } from "./guide-values.js";
import { animalAxisMuted } from "./animal-color.js";
import { useAxisStepper } from "./axis-stepper.jsx";

const byId = new Map(axes.map(axis => [axis[0], axis]));
export default function AxisGrid({ ids, current, onSelect, lightRatios, activeAxes, counts, id }) {
  const list = useRef(null);
  const onKeyDown=useAxisStepper(list,{ids,current,onSelect});
  useEffect(() => {
    const node = list.current, item = node?.querySelector('[aria-pressed="true"]');
    if (!node || !item || node.scrollHeight <= node.clientHeight + 2) return;
    const outer = node.getBoundingClientRect(), inner = item.getBoundingClientRect();
    if (inner.top < outer.top) node.scrollTop += inner.top - outer.top;
    else if (inner.bottom > outer.bottom) node.scrollTop += inner.bottom - outer.bottom;
  }, [current]);
  const position = Math.max(0, ids.indexOf(current));
  const progress = ids.length > 1 ? position / (ids.length - 1) : 0;
  return <><nav ref={list} id={id} className="reflection-axis-grid" tabIndex={0} aria-label="열두 동물 관점: 위아래 스크롤 또는 방향키" onKeyDown={onKeyDown}>
    {ids.map(axisId => {
      const axis = byId.get(axisId);
      if (!axis) return null;
      const label = axisName(axisId) + (Number.isInteger(counts?.[axisId]) ? " · " + counts[axisId] + "개 점등" : "");
      return <button key={axisId} type="button" aria-label={label} title={label}
        aria-pressed={current === axisId} onClick={() => onSelect(axisId)}>
        <AxisGlyph id={axisId} shape={axis[3]} lightFraction={lightRatios?.[axisId]}
          muted={animalAxisMuted(activeAxes, axisId)}/>
        <span className="reflection-axis-value">{values[axisId]?.label}</span>
      </button>;
    })}
  </nav><div className="axis-scroll-track" aria-hidden="true" style={{ "--axis-progress": progress }}>
    <span className="axis-scroll-thumb"/>
  </div></>;
}
