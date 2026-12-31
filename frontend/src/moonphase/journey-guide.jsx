import React from "react";
import { GalleryActionControl } from "./gallery-frame.jsx";

export function JourneyControls({signedIn,journey,available,zoom=1,onToggleZoom,onToggleLights,allLightsOn}) {
  if(!signedIn)return <GalleryActionControl href="#account-signup">회원가입</GalleryActionControl>;
  if(journey?.phase==="playing"||journey?.phase==="loading")return <GalleryActionControl onClick={journey.skip}>건너뛰기</GalleryActionControl>;
  const explorationReady=journey?.phase==="done";
  return <div className="journey-controls">
    <GalleryActionControl onClick={journey?.start} disabled={!available}>시연</GalleryActionControl>
    <GalleryActionControl onClick={onToggleZoom} disabled={!available||!explorationReady} aria-pressed={zoom>1} aria-label={zoom>1?"전체 보기":"가까이 보기"}>{zoom>1?"전체 보기":"가까이 보기"}</GalleryActionControl>
    <GalleryActionControl aria-label={allLightsOn?"모든 월상 빛 감추기":"모든 월상 빛 드러내기"} aria-pressed={allLightsOn} onClick={onToggleLights}>{allLightsOn?"감추기":"드러내기"}</GalleryActionControl>
  </div>;
}
