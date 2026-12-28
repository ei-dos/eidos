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

export function isSlotOnAxis(slotId, selectedAxis) {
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

export function buildMoonphaseMarkers(knownSlots, activeCells, selectedAxis) {
  const activeById = new Map((Array.isArray(activeCells) ? activeCells : []).map((cell) => [cell.slot_id, cell]));
  const entries = [...knownSlots.entries()];
  let focusCenter = null;
  let focusScale = 1;
  if (selectedAxis) {
    const axisPositions = entries.filter(([slotId]) => isSlotOnAxis(slotId, selectedAxis)).map(([, coordinates]) => spherePosition(coordinates));
    if (axisPositions.length) {
      focusCenter = axisPositions.reduce((center, point) => ({ cx: center.cx + point.cx, cy: center.cy + point.cy }), { cx: 0, cy: 0 });
      focusCenter.cx /= axisPositions.length;
      focusCenter.cy /= axisPositions.length;
      const maxDistance = entries.reduce((maximum, [, coordinates]) => {
        const point = spherePosition(coordinates);
        return Math.max(maximum, Math.hypot(point.cx - focusCenter.cx, point.cy - focusCenter.cy));
      }, 0);
      focusScale = maxDistance > 0 ? Math.min(1, 120 / maxDistance) : 1;
    }
  }
  const markers = [];
  for (const [slotId, coordinates] of entries) {
    const active = activeById.get(slotId);
    const emphasized = isSlotOnAxis(slotId, selectedAxis);
    const projected = spherePosition(coordinates);
    const cx = focusCenter ? 140 + (projected.cx - focusCenter.cx) * focusScale : projected.cx;
    const cy = focusCenter ? 140 + (projected.cy - focusCenter.cy) * focusScale : projected.cy;
    const value = active?.display_brightness;
    const brightness = Number.isInteger(value) && value >= 0 && value <= 99 ? value : null;
    const baseOpacity = brightness == null ? 0.18 : brightness / 100;
    const opacity = emphasized ? baseOpacity : brightness == null ? 0.05 : baseOpacity * 0.2;
    markers.push({ slotId, label: displaySlotLabel(slotId), cx, cy,
      radius: 2.5, brightness, coordinates, emphasized, opacity });
  }
  return { markers, activeCount: activeById.size };
}
