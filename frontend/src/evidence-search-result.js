export function presentFusionMatch(match) {
  const validSimilarity = Number.isFinite(match?.similarity)
    && match.similarity >= 0 && match.similarity <= 1;
  const validBrightness = Number.isInteger(match?.brightness)
    && match.brightness >= 0 && match.brightness <= 100;
  const brightness = validSimilarity && validBrightness ? match.brightness : null;
  return {
    label: match?.direct_match === true ? "Direct match" : "Candidate",
    cellLabel: match?.slot_id == null ? "Unassigned · no Moonphase cell" : "Assigned Moonphase cell",
    brightness,
    brightnessLabel: brightness == null
      ? "Unlit · valid similarity unavailable"
      : brightness === 0 ? "Unlit" : `Search brightness ${brightness} / 100`,
  };
}
