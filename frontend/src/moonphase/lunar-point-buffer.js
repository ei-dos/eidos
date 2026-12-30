// Keep coordinates in one static float buffer and brightness/flags in a
// compact byte buffer. This avoids per-point objects and temporary arrays.
export function packLunarPointBuffer(points, anchors) {
  const count = points.length + anchors.length;
  const positions = new Float32Array(count * 3);
  const attributes = new Uint8Array(count * 2);
  let activeCount = 0;
  for (let i = 0; i < anchors.length; i++) {
    const point = anchors[i], positionOffset = i * 3, attributeOffset = i * 2;
    positions[positionOffset] = point.camera[0];
    positions[positionOffset + 1] = point.camera[1];
    positions[positionOffset + 2] = point.camera[2];
    attributes[attributeOffset] = Math.round(Math.max(0, Math.min(0.99, point.light)) * 100);
    attributes[attributeOffset + 1] = (point.on ?? 1) + 2 * (point.decor ?? 1);
    if ((point.on ?? 1) > 0 && point.light > 0) activeCount++;
  }
  for (let i = 0; i < points.length; i++) {
    const point = points[i], positionOffset = (i + anchors.length) * 3, attributeOffset = (i + anchors.length) * 2;
    positions[positionOffset] = point.camera[0];
    positions[positionOffset + 1] = point.camera[1];
    positions[positionOffset + 2] = point.camera[2];
    attributes[attributeOffset] = Math.max(0, Math.min(99, point.brightness));
    attributes[attributeOffset + 1] = point.emphasized ? 1 : 0;
    if (point.emphasized && point.brightness > 0) activeCount++;
  }
  return { positions, attributes, activeCount };
}

// Directional geometry is immutable for a layout version. Sparse light updates
// touch only the active byte pairs; coordinates stay in the same Float32Array.
export function createDirectionalBufferState(positions, indexManifest) {
  if (!(positions instanceof Float32Array) || positions.length % 3 !== 0) {
    throw new TypeError("Directional positions must be interleaved XYZ float32 values.");
  }
  const positionCount = positions.length / 3;
  if (indexManifest?.position_count !== positionCount || !Array.isArray(indexManifest.meanings)) {
    throw new TypeError("Directional position count does not match its index manifest.");
  }
  const meanings = new Map();
  for (const meaning of indexManifest.meanings) {
    if (!meaning || typeof meaning.meaning_id !== "string" || !Number.isInteger(meaning.center_index)
        || !Array.isArray(meaning.spoke_axes)) throw new TypeError("Invalid directional index manifest.");
    const spokes = new Map();
    for (const spoke of meaning.spoke_axes) {
      if (typeof spoke?.axis_id !== "string" || !Number.isInteger(spoke.first_index)
          || !Number.isInteger(spoke.last_index) || spoke.last_index < spoke.first_index) {
        throw new TypeError("Invalid directional spoke index.");
      }
      spokes.set(spoke.axis_id, spoke);
    }
    meanings.set(meaning.meaning_id, { centerIndex: meaning.center_index, spokes });
  }
  return {
    positions,
    active: new Uint8Array(positionCount * 2),
    addressVersion: indexManifest.address_version,
    positionCount,
    meanings,
    activeIndices: [],
  };
}

function directionalIndex(state, addressId) {
  if (typeof addressId !== "string") return -1;
  const parts = addressId.split("|");
  if (parts.length !== 3 || parts[0] !== state.addressVersion) return -1;
  const meaning = state.meanings.get(parts[1]);
  if (!meaning) return -1;
  if (parts[2] === "center") return meaning.centerIndex;
  const match = /^([^:|]+):d([1-9])$/.exec(parts[2]);
  if (!match) return -1;
  const spoke = meaning.spokes.get(match[1]);
  if (!spoke) return -1;
  const index = spoke.first_index + Number(match[2]) - 1;
  return index <= spoke.last_index && index < state.positionCount ? index : -1;
}

export function updateDirectionalActiveBuffer(state, lights = []) {
  if (!state || !(state.positions instanceof Float32Array) || !(state.active instanceof Uint8Array)
      || !Array.isArray(lights)) throw new TypeError("Invalid directional buffer state.");
  const next = new Map();
  for (const light of lights) {
    const index = directionalIndex(state, light?.address_id);
    if (index < 0) continue;
    const brightness = Number(light.display_brightness);
    if (!Number.isInteger(brightness) || brightness < 1 || brightness > 99) continue;
    next.set(index, brightness);
  }

  const changed = new Set();
  for (const index of state.activeIndices) {
    const offset = index * 2;
    if (state.active[offset] !== 0 || state.active[offset + 1] !== 0) {
      state.active[offset] = 0;
      state.active[offset + 1] = 0;
      changed.add(index);
    }
  }
  for (const [index, brightness] of next) {
    const offset = index * 2;
    state.active[offset] = brightness;
    state.active[offset + 1] = 1;
    changed.add(index);
  }
  state.activeIndices = [...next.keys()];
  const ordered = [...changed].sort((a, b) => a - b);
  const dirtyRanges = [];
  for (const index of ordered) {
    const offset = index * 2;
    const last = dirtyRanges.at(-1);
    if (last && last.offset + last.length === offset) last.length += 2;
    else dirtyRanges.push({ offset, length: 2 });
  }
  return { activeCount: next.size, dirtyRanges };
}

export function hasUsableDirectionalResult(state, current, expectedGeneration) {
  return Boolean(state && Number.isInteger(expectedGeneration)
    && current?.selection_generation === expectedGeneration
    && (current.status === "ready" || current.status === "empty")
    && Array.isArray(current.lights));
}

export function mergeSnapshotCellsIntoDirectionalLights(state, lights = [], snapshotCells = []) {
  if (!state || !Array.isArray(lights) || !Array.isArray(snapshotCells)) return [];
  const merged = [...lights];
  for (const cell of snapshotCells) {
    if (typeof cell?.slot_id !== "string" || !state.meanings.has(cell.slot_id)
        || !Number.isInteger(cell.observation_count) || cell.observation_count < 1
        || !Number.isInteger(cell.display_brightness) || cell.display_brightness < 1 || cell.display_brightness > 99) continue;
    merged.push({
      address_id: `${state.addressVersion}|${cell.slot_id}|center`,
      display_brightness: cell.display_brightness,
    });
  }
  return merged;
}

export function decodeDirectionalPositions(response) {
  if (response?.status !== "approved" || response.coordinate_format !== "interleaved-f32le-xyz"
      || !Number.isInteger(response.position_count) || response.position_count < 1
      || response.index_manifest?.position_count !== response.position_count
      || response.index_manifest?.address_version !== response.address_version
      || response.index_manifest?.layout_version !== response.layout_version
      || typeof response.positions_f32le_base64 !== "string") {
    throw new TypeError("Approved directional geometry response is invalid.");
  }
  const binary = atob(response.positions_f32le_base64);
  if (binary.length !== response.position_count * 12) throw new TypeError("Directional geometry byte count is invalid.");
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  const littleEndian = new Uint8Array(new Uint32Array([1]).buffer)[0] === 1;
  if (littleEndian) return new Float32Array(bytes.buffer);
  const view = new DataView(bytes.buffer), positions = new Float32Array(response.position_count * 3);
  for (let i = 0; i < positions.length; i++) positions[i] = view.getFloat32(i * 4, true);
  return positions;
}
