// Same yellow hue for every private animal; a faint unlit floor, then sqrt coverage.
export function animalLightIntensity(ratio){
 const value=Math.max(0,Math.min(1,Number.isFinite(ratio)?ratio:0));
 return .04+.96*Math.sqrt(value);
}
// Null denotes the full Moonphase; an empty selection mutes all axes.
export function animalAxisMuted(activeAxes,id){return Array.isArray(activeAxes)&&!activeAxes.includes(id);}

// Muted shapes are a subtle white trace: 30% of inactive-cell opacity at full coverage.
export function mutedAnimalIntensity(ratio,cap=.30){return .57*cap*Math.sqrt(Math.max(0,Math.min(1,Number.isFinite(ratio)?ratio:0)));}
