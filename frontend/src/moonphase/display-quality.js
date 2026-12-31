export const DISPLAY_QUALITY_EVENT = "eidos:display-quality-changed";
export const DISPLAY_QUALITY_AUTO = "auto";
export const DISPLAY_QUALITY_HIGH = "high";
const STORAGE_PREFIX = "eidos:display-quality:v1:";
const PIXEL_BUDGET = 4_200_000;

export function normalizeDisplayQuality(value) {
  return value === DISPLAY_QUALITY_HIGH ? DISPLAY_QUALITY_HIGH : DISPLAY_QUALITY_AUTO;
}

function storageOrNull() {
  try { return globalThis.localStorage || null; } catch { return null; }
}

function accountKey(identity) {
  const source = String(identity?.userId || identity?.user_id || "");
  if (!source) return null;
  // Keep the local preference separated per account without putting the login ID in storage keys.
  let first = 2166136261, second = 5381;
  for (const symbol of source) {
    const code = symbol.codePointAt(0);
    first = Math.imul(first ^ code, 16777619);
    second = Math.imul(second, 33) ^ code;
  }
  return `${STORAGE_PREFIX}${(first >>> 0).toString(36)}.${(second >>> 0).toString(36)}`;
}

export function loadDisplayQuality(identity, storage = storageOrNull()) {
  const key = accountKey(identity);
  if (!key || !storage) return DISPLAY_QUALITY_AUTO;
  try { return normalizeDisplayQuality(storage.getItem(key)); } catch { return DISPLAY_QUALITY_AUTO; }
}

export function saveDisplayQuality(identity, value, storage = storageOrNull()) {
  const key = accountKey(identity);
  const quality = key && storage ? normalizeDisplayQuality(value) : DISPLAY_QUALITY_AUTO;
  if (key && storage) {
    try { storage.setItem(key, quality); } catch { /* A blocked preference store leaves Auto in effect. */ }
  }
  return quality;
}

export function publishDisplayQuality(value) {
  const quality = normalizeDisplayQuality(value);
  if (typeof document !== "undefined") {
    document.documentElement.dataset.displayQuality = quality;
    document.dispatchEvent(new CustomEvent(DISPLAY_QUALITY_EVENT, { detail: { quality } }));
  }
  return quality;
}

export function resolveRenderDpr({ quality, nativeDpr = 1, width = 1, height = 1, hasParticles = false,
  autoScale = 1, maxViewportWidth = Infinity, maxViewportHeight = Infinity, pixelBudget = PIXEL_BUDGET, maxDpr = 3 } = {}) {
  const mode = normalizeDisplayQuality(quality);
  const native = Math.max(1, Number.isFinite(Number(nativeDpr)) ? Number(nativeDpr) : 1);
  const w = Math.max(1, Number(width) || 1), h = Math.max(1, Number(height) || 1);
  const requestedDpr = mode === DISPLAY_QUALITY_HIGH
    ? hasParticles ? Math.min(3, Math.max(2, native) * 1.25) : Math.min(2.5, native * 1.25)
    : hasParticles ? Math.min(2.25, native * 1.15) : Math.min(1.5, native);
  const safeDpr = Math.max(0.5, Math.min(
    Number(maxDpr) || 3,
    Math.sqrt(Math.max(1, Number(pixelBudget) || PIXEL_BUDGET) / (w * h)),
    Number(maxViewportWidth) / w,
    Number(maxViewportHeight) / h,
  ));
  const scale = mode === DISPLAY_QUALITY_AUTO
    ? Math.min(1, Math.max(0.55, Number(autoScale) || 1)) : 1;
  return {
    quality: mode,
    requestedDpr,
    dpr: Math.min(requestedDpr, safeDpr) * scale,
    autoScale: scale,
    budgetLimited: requestedDpr > safeDpr,
  };
}

export function createAutoQualityController() {
  let scale = 1, slowFrames = 0, fastFrames = 0;
  return {
    observeFrameInterval(intervalMs, quality = DISPLAY_QUALITY_AUTO) {
      if (normalizeDisplayQuality(quality) === DISPLAY_QUALITY_HIGH) {
        slowFrames = 0; fastFrames = 0;
        return 1;
      }
      if (!Number.isFinite(intervalMs) || intervalMs <= 0 || intervalMs > 100) return scale;
      if (intervalMs > 20) {
        slowFrames += 1; fastFrames = 0;
        if (slowFrames >= 5) { scale = Math.max(0.55, scale - 0.1); slowFrames = 0; }
      } else if (intervalMs < 17) {
        fastFrames += 1; slowFrames = 0;
        if (fastFrames >= 45) { scale = Math.min(1, scale + 0.05); fastFrames = 0; }
      } else {
        slowFrames = 0; fastFrames = 0;
      }
      return Number(scale.toFixed(2));
    },
    get scale() { return Number(scale.toFixed(2)); },
  };
}
