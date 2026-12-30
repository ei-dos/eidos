// Renderer-independent view state for the existing 2D Moonphase.
// Do not derive values from geometry or introduce a 3D implementation here.
export const axes = [
  ["interest_topics", "Interest topics"], ["inquiry_depth", "Inquiry depth"],
  ["preferences", "Preferences"], ["aesthetics_expression", "Aesthetics & expression"],
  ["core_values", "Core values"], ["decision_criteria", "Decision criteria"],
  ["goals_aspirations", "Goals & aspirations"], ["motivation_drivers", "Motivation"],
  ["thinking_style", "Thinking style"], ["emotional_responses", "Emotional responses"],
  ["behavior_patterns", "Behavior patterns"], ["relationship_style", "Relationships"],
];

export function axisIdForSlot(slotId) {
  if (typeof slotId !== "string") return null;
  const approved = /^pdm:v0\.7-m4\/([a-z_]+)\/r[0-9]{2}\/m[0-9]{3}$/.exec(slotId);
  if (approved && axes.some(([id]) => id === approved[1])) return approved[1];
  const legacy = axes.find(([id]) => slotId.startsWith(`pdm:slot:fixture:${id}:`));
  return legacy?.[0] ?? null;
}

export function allAxisIds() {
  return axes.map(([id]) => id);
}

export function adjacentAxis(ids, current, direction) {
  if (!Array.isArray(ids) || !ids.length || ![-1, 1].includes(direction)) return null;
  const index = ids.indexOf(current);
  return ids[index < 0 ? (direction > 0 ? 0 : ids.length - 1) : (index + direction + ids.length) % ids.length];
}

// A cyclic six-item window keeps the selected axis anchored in the viewport.
export function axisWindow(ids, current, offset = 1, size = 6) {
  if (!ids.length) return [];
  const count = Math.min(size, ids.length);
  const selected = Math.max(0, ids.indexOf(current));
  const start = (selected - Math.min(offset, count - 1) + ids.length) % ids.length;
  return Array.from({ length: count }, (_, index) => ids[(start + index) % ids.length]);
}

// Compact view moves whole adjacent pairs: odd ranks on top, even below.
export function pairedAxisWindow(ids, current, columns=3) {
  if(!ids.length)return [];
  const pairs=Array.from({length:Math.ceil(ids.length/2)},(_,i)=>[ids[i*2],ids[i*2+1]??null]);
  const selectedPair=Math.floor(Math.max(0,ids.indexOf(current))/2);
  const count=Math.min(columns,pairs.length);
  const start=(selectedPair-Math.floor(count/2)+pairs.length)%pairs.length;
  return Array.from({length:count},(_,i)=>pairs[(start+i)%pairs.length]).flat();
}

export function toggleAllAxes(selected) {
  return allAxisIds().every(id => selected.includes(id)) ? [] : allAxisIds();
}

// Full moon remains fully lit. Concealed/solo mode reveals only the explicitly
// explored axis; no observation, brightness value, or stored record is changed.
export function revealExploredAxis(selected, axisId) {
  const ids = allAxisIds();
  if (!ids.includes(axisId) || ids.every(id => selected.includes(id))) return selected;
  return selected.length === 1 && selected[0] === axisId ? selected : [axisId];
}


export function isSlotOnAxis(slotId, selectedAxis) {
  if (Array.isArray(selectedAxis)) return selectedAxis.includes(axisIdForSlot(slotId));
  return !selectedAxis || axisIdForSlot(slotId) === selectedAxis;
}

export function displaySlotLabel(slotId) {
  const axis = axes.find(([id]) => id === axisIdForSlot(slotId));
  return axis ? `${axis[1]} cell` : "Moonphase cell";
}

export function spherePosition(coordinates) {
  const [x, y, z] = coordinates;
  // A fixed orthographic view along the cube diagonal uses every API axis.
  const horizontal = (x - y) / Math.SQRT2;
  const vertical = (x + y - 2 * z) / Math.sqrt(6);
  return { cx: 140 + horizontal * 120, cy: 140 - vertical * 120 };
}


export function updateKnownSlotCoordinates(knownSlots, previousGeometryVersion, snapshot) {
  if (previousGeometryVersion && previousGeometryVersion !== snapshot.geometry_version) knownSlots.clear();
  for (const cell of snapshot.cell_states || []) {
    if (typeof cell.slot_id === "string" && Array.isArray(cell.coordinates)
        && cell.coordinates.length === 3
        && cell.coordinates.every((coordinate) => typeof coordinate === "number" && Number.isFinite(coordinate))) {
      knownSlots.set(cell.slot_id, [...cell.coordinates]);
    }
  }
  return snapshot.geometry_version;
}

export function updateApprovedSlotCoordinates(knownSlots, previousGeometryVersion, geometry) {
  if (previousGeometryVersion && previousGeometryVersion !== geometry?.geometry_version) knownSlots.clear();
  if (geometry?.status !== "approved" || !Array.isArray(geometry.slots)
      || geometry.slots.length !== 10_800 || typeof geometry.geometry_version !== "string") {
    knownSlots.clear();
    return null;
  }
  const next = new Map();
  for (const slot of geometry.slots) {
    const axisId = axisIdForSlot(slot?.slot_id);
    if (axisId === null || slot.axis_id !== axisId || next.has(slot.slot_id)
        || !Array.isArray(slot.coordinates) || slot.coordinates.length !== 3
        || !slot.coordinates.every((coordinate) => typeof coordinate === "number" && Number.isFinite(coordinate))) {
      knownSlots.clear();
      return null;
    }
    next.set(slot.slot_id, [...slot.coordinates]);
  }
  if (next.size !== 10_800) {
    knownSlots.clear();
    return null;
  }
  knownSlots.clear();
  for (const [slotId, coordinates] of next) knownSlots.set(slotId, coordinates);
  return geometry.geometry_version;
}

export function orderedProfileAxisIds(profiles) {
  const fallback = axes.map(([id]) => id);
  if (!Array.isArray(profiles) || profiles.length !== fallback.length) return fallback;
  const ids = profiles.map((profile) => profile?.axis_id);
  return ids.every((id) => fallback.includes(id)) && new Set(ids).size === fallback.length ? ids : fallback;
}

export function partitionMoonphaseMarkers(markers) {
  const inactiveCanvasPoints = [];
  const activeSvgTargets = [];
  for (const marker of Array.isArray(markers) ? markers : []) {
    (marker.brightness == null ? inactiveCanvasPoints : activeSvgTargets).push(marker);
  }
  return { inactiveCanvasPoints, activeSvgTargets };
}

// Display only evidence-backed, potentially luminous cells when all axes
// are switched off; never draw unobserved candidate addresses.
export function emptySlotPath(markers) {
  return markers.filter(marker => !marker.emphasized && Number.isInteger(marker.brightness) && marker.brightness > 0).map(({cx, cy}) => `M${(cx-.36).toFixed(2)} ${cy.toFixed(2)}a.36 .36 0 1 0 .72 0a.36 .36 0 1 0 -.72 0Z`).join(" ");
}

export function buildMoonphaseMarkers(knownSlots, activeCells, selectedAxis) {
  const activeById = new Map((Array.isArray(activeCells) ? activeCells : []).map((cell) => [cell.slot_id, cell]));
  const entries = [...knownSlots.entries()];
  // 2D axis selection changes emphasis, never the sphere transform.
  const markers = [];
  for (const [slotId, coordinates] of entries) {
    const active = activeById.get(slotId);
    const emphasized = isSlotOnAxis(slotId, selectedAxis);
    const { cx, cy } = spherePosition(coordinates);
    const value = active?.display_brightness;
    const brightness = Number.isInteger(value) && value >= 0 && value <= 99 ? value : null;
    const baseOpacity = brightness == null ? 0.18 : brightness / 100;
    const opacity = emphasized ? baseOpacity : Array.isArray(selectedAxis) ? 0 : brightness == null ? 0.05 : baseOpacity * 0.2;
    markers.push({ slotId, label: displaySlotLabel(slotId), cx, cy,
      radius: 2.5, brightness, coordinates, emphasized, opacity });
  }
  return { markers, activeCount: activeById.size };
}
