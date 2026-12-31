// Presentation metadata keyed by stable analysis-axis IDs.
// Shared by public guide, personal reflection, and evidence labels.
export const values = {
  interest_topics: { label: "관심", english: "Interest", description: "반복해서 마음을 끄는 것들.", question: "당신은 무엇을 자꾸 다시 찾게 되나요?" },
  inquiry_depth: { label: "탐구", english: "Inquiry", description: "답 너머를 알고 싶어 하는 호기심.", question: "무엇이 궁금할 때 질문을 멈추지 않나요?" },
  preferences: { label: "취향", english: "Taste", description: "나에게 의미 있는 선택과 세밀한 감각.", question: "무엇이 당신에게 가장 당신답게 느껴지나요?" },
  aesthetics_expression: { label: "표현", english: "Expression", description: "아름다움을 발견하고 생각에 형상을 부여하는 방식.", question: "어떤 아름다움이 오래 마음에 남나요?" },
  core_values: { label: "신념", english: "Conviction", description: "소중하게 여기고 지키려 하는 가치.", question: "당신은 무엇을 끝까지 지키고 싶나요?" },
  decision_criteria: { label: "판단", english: "Judgment", description: "선택의 순간에 무엇을 중요하게 여기는가.", question: "당신은 무엇을 기준 삼아 선택하나요?" },
  goals_aspirations: { label: "목적", english: "Purpose", description: "삶의 방향을 이끄는 희망과 목적.", question: "당신은 무엇을 향해 나아가고 있나요?" },
  motivation_drivers: { label: "열정", english: "Passion", description: "다시 움직이게 하는 마음의 이유.", question: "무엇이 당신을 다시 시작하게 하나요?" },
  thinking_style: { label: "사고", english: "Thought", description: "질문하고 이해하며 생각을 풀어가는 방식.", question: "아직 알지 못하는 것을 어떻게 이해하나요?" },
  emotional_responses: { label: "감정", english: "Emotion", description: "마음을 움직이는 순간과 경험.", question: "어떤 경험이 아직도 마음에 울림을 주나요?" },
  behavior_patterns: { label: "습관", english: "Habit", description: "작은 일상의 반복 속에 형성되는 변화.", question: "작은 습관들이 모여 어떤 당신이 되어가나요?" },
  relationship_style: { label: "관계", english: "Relationships", description: "타인과 관계를 맺고 거리를 조율하는 방식.", question: "어떤 관계가 당신에게 의미 있게 느껴지나요?" },
};

export const axisName = id => {
  const value = values[id];
  return value ? value.label : "";
};

export const axisEnglishName=id=>values[id]?.english??"";
