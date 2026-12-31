import React,{useState} from "react";

import {diagnosticText} from "./diagnostic-info.js";

export default function ProductInformation(){
  const [copied,setCopied]=useState(false),[fallback,setFallback]=useState("");
  async function copyInformation(){
    const source=[...document.querySelectorAll('script[src]')].find(node=>node.src.includes("/ui/app.js"));
    const version=source?new URL(source.src).searchParams.get("v"):"";
    const text=diagnosticText({screen:document.documentElement.dataset.publicScreen,version,viewport:`${innerWidth}×${innerHeight}`});
    setCopied(false);setFallback("");
    try{await navigator.clipboard.writeText(text);setCopied(true);}
    catch{setFallback(text);}
  }
  return <details className="product-information"><summary>EIDOS 안내 및 출처</summary>
    <p>대화에 드러난 가치의 흔적을 나만의 달로 만납니다. 개인의 가치를 평가하거나 성격을 진단하지 않습니다.</p>
    <p>빛의 개수는 기록에서 관측된 빈도, 밝기는 의미의 유사도, 색은 열두 가치의 구분을 나타냅니다. 어두운 곳은 이 기록에서 확인되지 않은 부분이지, 당신에게 가치가 없다는 뜻이 아닙니다.</p>
    <p>감추기는 화면의 빛만 숨깁니다. 기록이나 분석 결과는 삭제되지 않습니다.</p>
    <p>화면을 터치하거나 마우스를 움직이면 메뉴가 나타납니다. 별자리는 선택하거나 위아래로 이동할 수 있습니다.</p>
    <p>현재는 초대형 파일럿입니다. 공개 가입과 직접 기록 등록은 준비 중입니다.</p>
    <p className="product-credit">달 표면 이미지: <a href="https://science.nasa.gov/svs/cgi-moon-kit/" target="_blank" rel="noreferrer">NASA CGI Moon Kit</a> · Ernie Wright · LROC WAC, Arizona State University.</p>
    <button type="button" className="button button-secondary" onClick={copyInformation}>문제 정보 복사</button>
    {copied&&<p role="status">화면·빌드 정보만 복사했습니다. 운영자에게 전달할 수 있습니다.</p>}
    {fallback&&<label>아래 정보를 복사해 주세요<textarea readOnly value={fallback} rows={4}/></label>}
  </details>;
}
