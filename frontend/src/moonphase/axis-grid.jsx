import React from "react";
import { axes, AxisGlyph } from "./animal-glyph.jsx";
import { values } from "./guide-values.js";
import { animalAxisMuted } from "./animal-color.js";

const byId = new Map(axes.map(axis => [axis[0], axis]));
export default function AxisGrid({ ids, current, onSelect, lightRatios, activeAxes, counts, id }) {
  return <nav id={id} className="reflection-axis-grid" aria-label="열두 동물 관점">
    {ids.map(axisId => {
      const axis = byId.get(axisId);
      if (!axis) return null;
      const label = values[axisId][3] + " · " + values[axisId][0] + (Number.isInteger(counts?.[axisId]) ? " · " + counts[axisId] + "개 점등" : "");
      return <button key={axisId} type="button" aria-label={label} title={label}
        aria-pressed={current === axisId} onClick={() => onSelect(axisId)}>
        <AxisGlyph id={axisId} shape={axis[3]} lightFraction={lightRatios?.[axisId]}
          muted={animalAxisMuted(activeAxes, axisId)}/>
      </button>;
    })}
  </nav>;
}
