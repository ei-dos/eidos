import React from "react";
import { GalleryActionControl, GalleryCopy, GalleryRail } from "./gallery-frame.jsx";

// The Journey owns one shared Near/Full camera across the moon surface and points.
export function JourneyGuide({ signedIn,journey }) {
  return <GalleryRail className="guide-detail journey-guide">
    <GalleryCopy headline="시간에 따른 변화">
    <p className="guide-perspective-copy">{signedIn ? "기록이 쌓이며 달이 형성되는 과정과 표면을 살펴봅니다." : "기록을 등록하면 나의 달이 형성되는 과정을 볼 수 있습니다."}</p>
    {journey?.phase==="error"&&<p role="alert" className="reflection-status">{journey.message}</p>}
    </GalleryCopy>
  </GalleryRail>;
}
export function JourneyControls({ signedIn,journey,available,zoom=1,onToggleZoom }) {
  const explorationReady=journey?.phase==="done";
  return signedIn ? <div className="journey-controls">
    {journey?.phase==="playing"||journey?.phase==="loading"?<GalleryActionControl onClick={journey.skip}>건너뛰기</GalleryActionControl>:<GalleryActionControl onClick={journey?.start} disabled={!available}>시연</GalleryActionControl>}
    <GalleryActionControl onClick={onToggleZoom} disabled={!available||!explorationReady}
      aria-pressed={zoom>1} aria-label={zoom>1?"전체 보기":"가까이 보기"}>
      {zoom>1?"전체 보기":"가까이 보기"}
    </GalleryActionControl>
  </div> : <GalleryActionControl href="#account-signup">회원가입</GalleryActionControl>;
}
