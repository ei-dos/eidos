import React from "react";

export const axes = [
  ["interest_topics", "Collector", "Raven", "M7 41 L18 38 Q24 27 39 27 L45 20 Q52 16 58 20 L63 17 L64 23 L77 27 L64 29 Q61 41 48 43 L44 55 L39 55 L39 44 L31 45 L26 55 L21 55 L23 44 L12 48Z"],
  ["inquiry_depth", "Explorer", "Fox", "M9 41 Q15 33 25 32 L34 28 L38 17 L34 9 L46 18 L57 9 L57 22 L71 27 L79 33 L65 37 L57 42 L50 54 L44 54 L46 42 L33 44 L27 54 L21 54 L23 43 L13 49Z"],
  ["preferences", "Connoisseur", "Cat", "M15 51 Q10 45 14 36 L20 31 L21 17 L31 25 Q38 21 45 25 L55 15 L58 33 Q67 38 64 49 L58 54 L33 54 Q26 58 20 54 Q10 59 8 52 L10 46Z"],
  ["aesthetics_expression", "Creator", "Peacock", "M40 51 Q25 52 11 45 Q19 42 27 38 Q12 37 7 27 Q20 30 29 31 Q14 23 15 13 Q29 21 36 25 Q29 13 37 7 Q45 20 45 25 Q50 11 59 8 Q61 22 55 30 Q67 21 74 23 Q69 36 57 39 Q69 39 76 47 Q60 51 48 49 L50 57 L42 57 L43 43 Q38 37 35 33Z"],
  ["core_values", "Guardian", "Lion", "M10 39 Q8 29 17 25 L18 16 L28 18 L35 10 L43 17 L54 13 L56 24 Q67 28 67 41 L61 47 L57 42 L51 52 L45 52 L46 42 L36 44 L33 54 L27 54 L27 44 L18 48 L15 54 L11 54 L12 43Z"],
  ["decision_criteria", "Balancer", "Elephant", "M8 36 Q9 20 27 18 L47 19 Q58 17 67 24 L74 22 Q75 31 68 35 L68 48 Q69 54 76 52 L77 58 Q65 60 63 49 L58 43 L55 55 L48 55 L47 43 L31 43 L29 55 L22 55 L22 43 L15 50 L11 49Z"],
  ["goals_aspirations", "Navigator", "Sea turtle", "M10 32 L2 23 L20 26 Q26 15 42 16 Q59 17 65 27 L79 21 L72 33 L80 43 L62 39 Q58 49 43 50 Q25 49 20 39 L4 45Z"],
  ["motivation_drivers", "Driver", "Horse", "M8 37 L17 30 Q31 25 45 29 L52 18 L61 19 L67 13 L70 22 L78 27 L68 32 L62 40 L59 55 L53 55 L52 40 L38 39 L34 55 L28 55 L30 39 L18 43 L15 54 L10 54 L12 39 L4 46Z"],
  ["thinking_style", "Thinker", "Owl", "M19 45 Q12 34 19 24 L16 12 L29 20 Q39 13 49 20 L63 12 L60 24 Q68 34 61 45 L53 44 L48 54 L42 48 L37 54 L31 47 L23 48Z"],
  ["emotional_responses", "Resonator", "Deer", "M9 39 Q15 29 30 28 L31 17 L22 11 L13 14 L9 9 L20 7 L28 12 L29 4 L35 11 L41 4 L43 15 L37 22 L44 27 Q56 23 64 27 L73 20 L79 25 L68 33 L64 43 L61 56 L56 56 L55 43 L44 43 L40 56 L35 56 L36 43 L23 44 L19 55 L14 55 L15 43Z"],
  ["behavior_patterns", "Shaper", "Squirrel", "M13 48 Q10 38 22 34 L29 22 Q39 16 45 24 L43 31 Q50 30 53 36 Q61 28 55 18 Q51 9 61 8 Q77 15 77 31 Q75 45 60 47 L53 44 L50 54 L44 54 L44 44 L34 45 L30 55 L24 55 L25 45 L19 54 L14 53Z"],
  ["relationship_style", "Connector", "Wolf", "M7 40 Q13 31 27 30 L31 19 L27 9 L41 20 L53 17 L65 7 L65 23 L78 28 L72 35 L63 39 L59 54 L53 54 L53 42 L43 43 L39 55 L33 55 L32 43 L19 46 L15 55 L9 55 L11 42Z"],
];

// Render the local system emoji glyph only to derive a monochrome mask.
// No font, Apple artwork, or colored pixel image is embedded or distributed.
const emojiByAxis={
 interest_topics:"🐦‍⬛",inquiry_depth:"🦊",preferences:"🐱",aesthetics_expression:"🦚",
 core_values:"🦁",decision_criteria:"🐘",goals_aspirations:"🐢",motivation_drivers:"🐴",
 thinking_style:"🦉",emotional_responses:"🦌",behavior_patterns:"🐿️",relationship_style:"🐺"
};
const glyphCache=new Map();
function appleMask(id){
 if(typeof document==="undefined"||!/(Mac|iPhone|iPad|iPod)/i.test(navigator.userAgent))return null;
 const canvas=document.createElement("canvas");canvas.width=160;canvas.height=160;
 const c=canvas.getContext("2d",{willReadFrequently:true});
 if(!c)return null;
 c.font='112px "Apple Color Emoji"';c.textAlign="center";c.textBaseline="middle";
 const emoji=emojiByAxis[id],width=c.measureText(emoji).width;
 if(width>145||width<45)return null;
 c.fillText(emoji,80,80);
 const rgba=c.getImageData(0,0,160,160).data;
 let minX=160,minY=160,maxX=-1,maxY=-1;
 for(let y=0;y<160;y++)for(let x=0;x<160;x++){if(rgba[(y*160+x)*4+3]>100){minX=Math.min(minX,x);maxX=Math.max(maxX,x);minY=Math.min(minY,y);maxY=Math.max(maxY,y);}}
 if(maxX-minX<20||maxY-minY<20)return null;
 const scale=Math.min(74/(maxX-minX+1),56/(maxY-minY+1));
 const centerX=(minX+maxX)/2,centerY=(minY+maxY)/2;
 return (x,y)=>{
  const sx=Math.round((x-42)/scale+centerX),sy=Math.round((y-32)/scale+centerY);
  if(sx<0||sy<0||sx>=160||sy>=160)return [0,0];
  const i=(sy*160+sx)*4;
  return [rgba[i+3],rgba[i]*.299+rgba[i+1]*.587+rgba[i+2]*.114];
 };
}
function fallbackMask(shape){
 const canvas=document.createElement("canvas"),context=canvas.getContext("2d");
 if(!context)return null;
 const path=new Path2D(shape);
 return (x,y)=>[context.isPointInPath(path,x,y)?255:0,110];
}
const dotPath=points=>points.map(([x,y])=>"M"+x.toFixed(2)+" "+y.toFixed(2)+"h.01").join(" ");
// Trace the actual alpha edge with short contour segments, not a colored raster.
function contourPath(mask){
 const segments=[],step=1.2;
 for(let y=2;y<62;y+=step)for(let x=2;x<82;x+=step){
  const corners=[[x,y],[x+step,y],[x+step,y+step],[x,y+step]];
  const inside=corners.map(([a,b])=>mask(a,b)[0]>110);
  const hits=[];
  for(let n=0;n<4;n++){const k=(n+1)%4;if(inside[n]!==inside[k])hits.push([(corners[n][0]+corners[k][0])/2,(corners[n][1]+corners[k][1])/2]);}
  for(let n=0;n+1<hits.length;n+=2){const [a,b]=hits[n],[c,d]=hits[n+1];segments.push("M"+a.toFixed(2)+" "+b.toFixed(2)+"L"+c.toFixed(2)+" "+d.toFixed(2));}
 }
 return segments.join(" ");
}
function constellation(id,shape){
 if(glyphCache.has(id))return glyphCache.get(id);
 let mask=null;
 try{mask=appleMask(id);}catch{/* Platform fallback uses original outline. */}
 const apple=Boolean(mask);mask=mask||fallbackMask(shape);
 const outer=[],interior=[],stars=[];
 if(mask){
  const spacing=3.6;
  for(let y=4;y<61;y+=spacing)for(let x=4;x<81;x+=spacing){
   const px=x+Math.sin(x*1.7+y)*.59,py=y+Math.cos(y*2+x)*.59;
   const [alpha,light]=mask(px,py);if(alpha<110)continue;
   const neighbours=[[px-2.7,py],[px+2.7,py],[px,py-2.7],[px,py+2.7]].map(([a,b])=>mask(a,b));
   const boundary=neighbours.some(([a])=>a<100);
   const detail=apple&&neighbours.some(([a,l])=>a>130&&Math.abs(l-light)>40);
   const seed=Math.round(x/spacing)*7+Math.round(y/spacing)*11;
   if(boundary||detail)outer.push([px,py]);
   else if(seed%4===0)interior.push([px,py]);
   if((boundary&&seed%4===0||detail&&seed%6===0||seed%13===0)&&stars.every(([a,b])=>Math.hypot(px-a,py-b)>6))stars.push([px,py]);
  }
 }
 // A sparse graph of neighboring prominent stars; never bridge a gap in the silhouette.
 const links=[],degree=Array(stars.length).fill(0),seen=new Set();
 for(let i=0;i<stars.length;i++){
  const [x,y]=stars[i];
  const neighbours=stars.map(([a,b],j)=>({j,a,b,d:Math.hypot(a-x,b-y)})).filter(n=>n.j!==i&&n.d<15&&n.d>4&&[.25,.5,.75].every(t=>mask(x+(n.a-x)*t,y+(n.b-y)*t)[0]>95)).sort((a,b)=>a.d-b.d);
  for(const n of neighbours){if(degree[i]>=2)break;if(degree[n.j]>=2)continue;
   const key=[i,n.j].sort((a,b)=>a-b).join(":");if(seen.has(key))continue;
   seen.add(key);degree[i]++;degree[n.j]++;
   links.push("M"+x.toFixed(2)+" "+y.toFixed(2)+"L"+n.a.toFixed(2)+" "+n.b.toFixed(2));
  }
 }
 const paths={apple,outline:apple&&mask?contourPath(mask):shape,outer:dotPath(outer),interior:dotPath(interior),stars:dotPath(stars),links:links.join(" ")};
 glyphCache.set(id,paths);return paths;
}

export const AxisGlyph=React.memo(function AxisGlyph({id,shape}){
 const glyph=constellation(id,shape);
 return <svg className="axis-glyph" viewBox="0 0 84 64" aria-hidden="true" focusable="false" data-mask={glyph.apple?"native":"outline"}>
   <path d={glyph.outline} fill="none" stroke="currentColor" strokeWidth=".65" strokeLinecap="round" opacity=".38"/>
   <path d={glyph.links} fill="none" stroke="currentColor" strokeWidth=".60" strokeLinecap="round" opacity=".42"/>
   <path d={glyph.interior} fill="none" stroke="currentColor" strokeWidth="1.1" strokeLinecap="round" opacity=".50"/>
   <path d={glyph.outer} fill="none" stroke="currentColor" strokeWidth="1.62" strokeLinecap="round" opacity=".9"/>
   <path d={glyph.stars} fill="none" stroke="currentColor" strokeWidth="2.8" strokeLinecap="round"/>
 </svg>;
});
