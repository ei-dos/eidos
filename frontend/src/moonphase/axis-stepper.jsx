import React from "react";
import { adjacentAxis } from "./view.js";
import { values } from "./guide-values.js";

export default function AxisStepper({ ids, current, onSelect }) {
  const previous = adjacentAxis(ids, current, -1), next = adjacentAxis(ids, current, 1);
  return <nav className="axis-stepper" aria-label="동물 관점 이동">
    <button type="button" aria-label="이전 동물" disabled={!previous} onClick={() => onSelect(previous)}>‹</button>
    <span aria-current={current?"true":undefined}>{current ? values[current]?.[0] : "관점 선택"}</span>
    <button type="button" aria-label="다음 동물" disabled={!next} onClick={() => onSelect(next)}>›</button>
  </nav>;
}
