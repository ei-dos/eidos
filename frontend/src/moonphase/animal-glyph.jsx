import React from "react";

// Twelve original, monochrome animal emblems with distinctive silhouettes.
// Each path is drawn in the same 84×64 field; no bitmap or emoji dependency.
export const axes = [
  ["interest_topics","Collector","Raven","M9 50 Q19 41 25 31 Q30 18 45 17 Q51 8 64 12 Q70 14 73 20 L83 24 L72 28 Q69 36 58 39 L49 50 L48 59 L43 59 L42 51 L36 52 L34 59 L30 59 L30 51 L14 56 L18 50Z"],
  ["inquiry_depth","Explorer","Fox","M8 43 Q7 30 19 26 L16 7 L34 21 Q43 18 49 20 L62 7 L65 28 Q72 33 79 38 L64 45 L55 47 Q48 56 37 57 L24 49 Q15 55 7 51Z"],
  ["preferences","Connoisseur","Cat","M18 24 L17 6 Q29 11 36 20 Q42 17 48 20 L66 6 L66 24 Q72 33 67 43 Q60 54 42 57 Q24 54 17 43 Q12 33 18 24Z"],
  ["aesthetics_expression","Creator","Peacock","M39 46 Q19 44 8 33 Q3 23 11 17 Q18 13 26 24 Q15 12 24 7 Q33 3 39 22 Q36 5 45 4 Q54 4 53 23 Q62 5 70 12 Q77 20 64 30 Q78 19 81 29 Q82 40 58 46 L50 54 L54 59 L40 59 L43 53 Q32 50 39 46 M46 43 Q48 30 54 26 Q55 20 62 20 L66 22 L63 24 Q59 25 57 33 L54 45Z"],
  ["core_values","Guardian","Lion","M22 19 Q11 11 10 26 Q4 34 13 43 Q14 56 29 54 Q41 62 54 54 Q68 57 70 44 Q80 34 72 25 Q73 12 60 19 Q51 8 42 13 Q31 8 22 19Z"],
  ["decision_criteria","Balancer","Elephant","M11 38 Q9 20 25 15 Q39 10 50 19 Q58 14 66 20 Q73 25 72 35 L72 52 Q72 58 78 53 L81 55 Q78 63 69 60 Q64 58 64 49 L64 39 Q59 41 55 39 L53 56 L47 56 L46 42 L31 43 L28 56 L22 56 L22 43 Q15 43 11 38Z"],
  ["goals_aspirations","Navigator","Sea turtle","M16 32 Q8 27 3 16 Q15 17 26 24 Q35 12 48 13 Q59 15 66 26 Q73 19 79 24 Q86 29 77 35 L68 36 Q65 43 58 47 L65 57 Q54 56 49 50 Q34 52 24 42 L12 55 Q16 44 16 32Z"],
  ["motivation_drivers","Driver","Horse","M18 53 Q19 37 30 23 L30 7 L39 18 L48 5 L51 20 Q65 24 73 35 L79 40 Q78 47 68 48 L58 43 Q53 43 50 47 L47 59 L24 59Z"],
  ["thinking_style","Thinker","Owl","M19 29 Q17 18 20 9 L33 18 Q42 14 51 18 L64 9 Q67 17 65 29 Q72 41 63 51 Q55 59 42 59 Q29 59 21 51 Q12 41 19 29Z"],
  ["emotional_responses","Resonator","Deer","M36 27 L31 18 L21 17 L15 11 L8 11 L10 7 L18 7 L24 12 L29 12 L25 3 L30 3 L35 15 L40 23 L44 23 L49 15 L54 3 L59 3 L55 12 L60 12 L66 7 L74 7 L76 11 L69 11 L63 17 L53 18 L48 27 Q56 23 65 27 Q64 34 54 37 L51 43 Q47 56 42 59 Q35 56 31 43 L30 37 Q20 34 19 27 Q29 23 36 27Z"],
  ["behavior_patterns","Shaper","Squirrel","M43 49 Q51 43 49 35 Q37 22 47 11 Q56 1 69 8 Q82 16 76 31 Q72 42 61 46 Q58 58 43 58 L20 58 Q12 55 16 47 L23 40 Q20 32 26 28 L28 18 L36 24 Q45 24 46 32 L39 36 Q45 40 43 49Z"],
  ["relationship_style","Connector","Wolf","M11 52 Q16 39 27 30 L21 12 L36 21 L48 7 L53 20 Q61 21 67 25 L79 18 L83 24 Q72 34 64 39 L56 43 Q51 54 40 59 L20 59Z"],
];

const engraving = {
  interest_topics:["M24 39 Q40 27 56 29 Q46 42 28 47","M58 19 L62 18"],
  inquiry_depth:["M25 15 L31 25 L43 32 M58 16 L54 27 L43 32 M43 32 L64 40","M60 34 L63 33"],
  preferences:["M24 17 L30 25 M60 17 L54 25 M25 33 Q30 28 35 33 M49 33 Q54 28 59 33 M39 40 L42 43 L45 40 M42 43 L42 48 M31 43 L20 39 M53 43 L64 39"],
  aesthetics_expression:["M17 23 L39 43 M29 13 L43 42 M45 11 L46 40 M63 18 L51 42 M74 31 L53 45"],
  core_values:["M26 24 Q33 18 42 23 Q51 18 58 24 L61 37 Q58 49 42 52 Q26 49 23 37Z","M29 33 L35 34 M49 34 L55 33 M37 42 L42 46 L47 42 M42 46 L42 49"],
  decision_criteria:["M48 23 Q35 21 33 32 Q38 44 49 39 Q55 32 48 23 M64 27 L66 26 M61 40 Q62 44 66 43"],
  goals_aspirations:["M24 30 Q43 16 61 30 Q57 45 43 46 Q31 44 24 30Z M43 22 L36 31 L43 40 L51 31Z M73 29 L75 29"],
  motivation_drivers:["M37 21 Q32 36 26 48 M48 25 Q52 27 55 31 M65 41 L68 43 M33 47 Q35 53 35 57"],
  thinking_style:["M24 29 Q28 19 38 24 Q47 18 59 26 Q64 34 55 41 Q48 44 42 37 Q34 44 27 40 Q20 35 24 29Z M32 30 L34 30 M50 30 L52 30 M39 39 L42 44 L45 39 M31 47 L36 50 M48 50 L53 47"],
  emotional_responses:["M30 31 L36 34 M54 31 L48 34 M37 43 Q42 40 47 43 M39 50 L45 50"],
  behavior_patterns:["M49 19 Q62 9 69 22 Q73 37 57 43 M27 32 L30 31 M29 44 Q34 39 39 43 M35 52 L44 52"],
  relationship_style:["M29 21 L34 29 M49 18 L45 29 M50 30 L53 28 M62 32 L74 26 M44 40 Q36 47 30 57"],
};

export const AxisGlyph=React.memo(function AxisGlyph({id,shape}){
 return <svg className="axis-glyph" viewBox="0 0 84 64" aria-hidden="true" focusable="false">
  <path className="axis-silhouette" d={shape} fill="currentColor" stroke="currentColor" strokeWidth=".65" strokeLinejoin="round"/>
  {(engraving[id]||[]).map((d,index)=><path key={index} className="axis-engraving" d={d} fill="none" strokeLinecap="round" strokeLinejoin="round"/>)}
 </svg>;
});
