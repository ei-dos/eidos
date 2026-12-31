// Keep coordinates in one static float buffer and brightness/flags in a
// compact byte buffer. This avoids per-point objects and temporary arrays.
export function packLunarPointBuffer(points, anchors) {
  const count = points.length + anchors.length;
  const positions = new Float32Array(count * 3);
  const attributes = new Uint8Array(count * 2);
  const offsets = new Float32Array(count * 2);
  let activeCount = 0;
  for (let i = 0; i < anchors.length; i++) {
    const point = anchors[i], positionOffset = i * 3, attributeOffset = i * 2;
    positions[positionOffset] = point.camera[0];
    positions[positionOffset + 1] = point.camera[1];
    positions[positionOffset + 2] = point.camera[2];
    offsets.set(point.screenOffset??[0,0],attributeOffset);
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
  return { positions, attributes, offsets, activeCount };
}
