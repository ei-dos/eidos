export const MOON_REFERENCE_SIZE = 280;
export const MOON_RADIUS = 120;
export const MOON_RADIUS_SCALE = MOON_RADIUS / (MOON_REFERENCE_SIZE / 2);

// One pixel-grain diameter for both instanced rendering and device fallback.
export function lunarGrainDiameterPx(width,radius){return Math.max(1,width*radius*.5*.003411089*1.48);}
