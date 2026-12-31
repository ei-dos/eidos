import React from "react";
import {GalleryCopy,GalleryRail} from "./gallery-frame.jsx";
import {isRecordLoading} from "../components/record-view-state.js";
export function retryMoonphase(){document.dispatchEvent(new CustomEvent("eidos:retry-moonphase"));}
export default function GalleryRecordStatus({state}){
 if(!state)return null;
 const loading=isRecordLoading(state),error=state==="error";
 const title=loading?"당신의 달을 불러오는 중입니다":error?"월상을 불러오지 못했습니다":"아직 살펴볼 수 있는 기록이 없습니다";
 const description=loading?(state==="slow"?"기록을 확인하는 데 시간이 걸리고 있습니다. 잠시 기다려 주세요.":"기록을 확인하고 빛을 모으고 있습니다."):error?"조회에 실패했습니다. 데이터가 삭제된 것이 아니니 다시 불러와 주세요.":"기록 등록에서 첫 여정을 준비하세요.";
 return <GalleryRail className="gallery-record-status" data-gallery-keep-visible={true} role={error?"alert":"status"} aria-live="polite"><GalleryCopy philosophical headline={title}><p className="guide-perspective-copy">{description}</p></GalleryCopy></GalleryRail>;
}
