import React from "react";
import { JOURNEY_SECONDS } from "./expression-journey.js";
import { GalleryActionControl } from "./gallery-frame.jsx";

export function JourneyControls({signedIn,journey,available,zoom=1,onToggleZoom}) {
  if(!signedIn)return <GalleryActionControl href="#account-signup">회원가입</GalleryActionControl>;
  if(journey?.phase==="playing"||journey?.phase==="loading")return <>
    <GalleryActionControl onClick={journey.skip}>건너뛰기</GalleryActionControl>
    {journey.phase==="loading"?<p className="journey-action-note" role="status">시간의 기록을 불러오는 중…</p>:<p className="journey-action-note" role="progressbar" aria-label="월상 시연" aria-valuemin={0} aria-valuemax={JOURNEY_SECONDS} aria-valuenow={journey.step}>{journey.step} / {JOURNEY_SECONDS}초</p>}
  </>;
  return <div className="journey-controls">
    <GalleryActionControl emphasis="secondary" onClick={journey?.start} disabled={!available} title={`시간에 따라 밝아지는 달 · ${JOURNEY_SECONDS}초 시연`}>{JOURNEY_SECONDS}초 시연</GalleryActionControl>
    <GalleryActionControl href="#journey">마주하기</GalleryActionControl>
    <GalleryActionControl emphasis="secondary" onClick={onToggleZoom} disabled={!available} aria-pressed={zoom>1} aria-label={zoom>1?"전체 보기":"가까이 보기"}>{zoom>1?"전체 보기":"가까이 보기"}</GalleryActionControl>
    {journey?.phase==="error"&&<p className="journey-action-note" role="alert" data-gallery-keep-visible="true">시연을 불러오지 못했습니다. 다시 시도해 주세요.</p>}
  </div>;
}
