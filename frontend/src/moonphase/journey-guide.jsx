import React from "react";
import { GalleryActionControl, GalleryCopy } from "./gallery-frame.jsx";

// M4 calendar-time replay; M5 near-surface exploration remains separately gated.
export function JourneyGuide({ signedIn,journey }) {
  return <aside className="guide-detail journey-guide">
    <GalleryCopy headline="시간에 따른 변화">
    <p className="guide-perspective-copy">{signedIn ? "기록이 쌓이며 달이 형성되는 과정과 표면을 살펴봅니다." : "기록을 등록하면 나의 달이 형성되는 과정을 볼 수 있습니다."}</p>
    {journey?.phase==="error"&&<p role="alert" className="reflection-status">{journey.message}</p>}
    </GalleryCopy>
  </aside>;
}
export function JourneyControls({ signedIn,journey,available }) {
  return signedIn ? <div className="journey-controls">
    {journey?.phase==="playing"||journey?.phase==="loading"?<GalleryActionControl onClick={journey.skip}>건너뛰기</GalleryActionControl>:<GalleryActionControl onClick={journey?.start} disabled={!available}>시연</GalleryActionControl>}
    <GalleryActionControl disabled title="확대 기능 준비 중">가까이 보기</GalleryActionControl>
  </div> : <GalleryActionControl href="#account-signup">회원가입</GalleryActionControl>;
}
