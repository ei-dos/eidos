// EIDOS: eight source colors. Every UI and light shade is derived here.
export const EIDOS_PALETTE=Object.freeze(Object.fromEntries(Object.entries({
 space:[7,11,19],surface:[17,24,33],white:[242,245,255],dim:[163,176,194],
 gold:[255,225,129],"gold-glow":[255,184,92],error:[255,157,164],success:[126,213,166]
}).map(([name,rgb])=>[name,Object.freeze(rgb)])));
export const paletteCss=()=>`:root{${Object.entries(EIDOS_PALETTE).map(([name,rgb])=>`--eidos-${name}-rgb:${rgb.join(" ")};--eidos-${name}:rgb(var(--eidos-${name}-rgb));`).join("")}}\n`;
export const paletteGLSL=name=>`vec3(${EIDOS_PALETTE[name].map(v=>(v/255).toFixed(8)).join(",")})`;
