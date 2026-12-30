import React from "react";
import { GalleryActionControl, GalleryCopy } from "./gallery-frame.jsx";

// Layout only. The M4 chronology and M5 surface exploration attach here after
// their real evidence-time and rendering contracts are implemented.
export function JourneyGuide({ signedIn }) {
  return <aside className="guide-detail journey-guide">
    <GalleryCopy headline="시간에 따른 변화">
    <p className="guide-perspective-copy">{signedIn ? "기록이 쌓이며 달이 형성되는 과정과 표면을 살펴봅니다." : "기록을 등록하면 나의 달이 형성되는 과정을 볼 수 있습니다."}</p>
    </GalleryCopy>
  </aside>;
}
export function JourneyControls({ signedIn }) {
  return signedIn ? <div className="journey-controls">
    <GalleryActionControl disabled title="시연 기능 준비 중">시연</GalleryActionControl>
    <GalleryActionControl disabled title="확대 기능 준비 중">가까이 보기</GalleryActionControl>
  </div> : <GalleryActionControl href="#account-signup">회원가입</GalleryActionControl>;
}
