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

function silhouettePoints(pathData) {
  const canvas = document.createElement("canvas");
  const context = canvas.getContext("2d");
  if (!context) return [];
  const path = new Path2D(pathData);
  const points = [];
  for (let row = 5; row < 59; row += 2.3) {
    for (let col = 8; col < 77; col += 2.3) {
      const x = col + Math.sin(col * 2.3 + row) * 0.32;
      const y = row + Math.cos(row * 1.7 + col) * 0.32;
      if (context.isPointInPath(path, x, y)) points.push([x, y]);
    }
  }
  return points;
}
const animalPoints = new Map(axes.map((axis) => [axis[0], silhouettePoints(axis[3])]));

export const AxisGlyph = React.memo(function AxisGlyph({ id, shape }) {
  return <svg className="axis-glyph" viewBox="0 0 84 64" aria-hidden="true" focusable="false">
    <path d={shape} fill="none" stroke="currentColor" strokeWidth=".75" opacity=".72" />
    {animalPoints.get(id).map(([x, y], index) => <circle key={index} cx={x} cy={y} r={index % 11 === 0 ? .8 : .48} />)}
  </svg>;
});
