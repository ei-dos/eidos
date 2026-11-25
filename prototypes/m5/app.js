const dimensions = [
  ['emotional_responses', '감정 반응', '◌'],
  ['goals_aspirations', '목표와 바람', '↗'],
  ['values_beliefs', '가치와 신념', '✳'],
  ['relationships', '관계', '⌘'],
  ['habits_routines', '습관과 일상', '↻'],
  ['interests', '관심사', '✦'],
  ['strengths', '강점', '⌁'],
  ['challenges', '어려움', '⌂'],
  ['preferences', '선호', '♡'],
  ['communication', '소통 방식', '↔'],
  ['learning_growth', '배움과 성장', '⌃'],
  ['identity_context', '삶의 맥락', '◎'],
];

const records = [
  {
    id: 'synthetic-candidate-1',
    dimension: 'emotional_responses',
    claim: '아침 산책 뒤에 활력을 느꼈다고 기록했어요.',
    quote: 'After my morning walk, I felt energized',
    source: '합성 대화 예시',
    eventDate: '2026.01.10',
    recordedDate: '2026.01.10',
    timeKnown: true,
    status: 'review',
    evidenceLabel: '원문 근거 · 사용자 메시지',
  },
  {
    id: 'synthetic-candidate-2',
    dimension: 'goals_aspirations',
    claim: '같은 활동을 다시 하고 싶다는 의사를 표현했어요.',
    quote: 'morning walk · want to do it again tomorrow',
    source: '합성 대화 예시',
    eventDate: null,
    recordedDate: '2026.01.10',
    timeKnown: false,
    status: 'review',
    evidenceLabel: '원문 근거 · 사용자 메시지',
  },
];

const state = { dimension: null, view: 'all', period: 'all', query: '' };
const grid = document.querySelector('#dimension-grid');
const timeline = document.querySelector('#timeline');
const emptyState = document.querySelector('#empty-state');
const dialog = document.querySelector('#notice-dialog');
const toast = document.querySelector('#toast');
let toastTimer;

function dimensionName(id) {
  return dimensions.find(([key]) => key === id)?.[1] ?? '분류 전';
}

function renderDimensions() {
  grid.innerHTML = dimensions.map(([id, label, icon]) => {
    const count = records.filter((record) => record.dimension === id).length;
    const active = state.dimension === id ? ' active' : '';
    const hasRecords = count ? ' has-records' : '';
    return `<button class="dimension-chip${active}${hasRecords}" type="button" data-dimension="${id}" aria-pressed="${state.dimension === id}">
      <span class="dimension-icon" aria-hidden="true">${icon}</span><span class="dimension-name">${label}</span>${count ? `<span class="dimension-badge">${count}</span>` : ''}
    </button>`;
  }).join('');
}

function visibleRecords() {
  return records.filter((record) => {
    if (state.dimension && record.dimension !== state.dimension) return false;
    if (state.view === 'review' && record.status !== 'review') return false;
    if (state.period === 'known' && !record.timeKnown) return false;
    if (state.period === 'unknown' && record.timeKnown) return false;
    const haystack = `${record.claim} ${record.quote} ${dimensionName(record.dimension)}`.toLocaleLowerCase('ko');
    return haystack.includes(state.query.toLocaleLowerCase('ko'));
  });
}

function statusTag(record) {
  const labels = {
    review: ['review', '검토 전'],
    accepted: ['approved', '내가 확인함'],
    held: ['held', '보류함'],
    rejected: ['rejected', '제외함'],
    edited: ['approved', '내가 수정함'],
  };
  const [style, label] = labels[record.status];
  return `<span class="tag ${style}">${label}</span>`;
}

function renderCard(record) {
  const date = record.eventDate ?? '시점을 알 수 없음';
  const nodeClass = record.timeKnown ? '' : ' unknown';
  const actionButtons = record.status === 'review'
    ? `<div class="card-actions">
         <button class="action-button primary" data-action="accepted" data-id="${record.id}" type="button">확인</button>
         <button class="action-button" data-action="edit" data-id="${record.id}" type="button">수정</button>
         <button class="action-button" data-action="held" data-id="${record.id}" type="button">보류</button>
         <button class="action-button danger" data-action="rejected" data-id="${record.id}" type="button">제외</button>
       </div>`
    : `<div class="card-actions">
         <span class="tag ${record.status === 'accepted' || record.status === 'edited' ? 'approved' : record.status}">${record.status === 'accepted' ? '내가 확인함' : record.status === 'edited' ? '내가 수정함' : record.status === 'held' ? '보류함' : '제외함'}</span>
         <button class="action-button" data-action="undo" data-id="${record.id}" type="button">다시 검토</button>
       </div>`;
  const quote = escapeHtml(record.quote).replace('After my morning walk, I felt energized', 'After my morning walk, I felt <span class="quote-highlight">energized</span>');
  return `<div class="timeline-row">
    <div class="timeline-date">${date}</div><div class="timeline-node${nodeClass}" aria-hidden="true"></div>
    <article class="candidate-card" aria-labelledby="claim-${record.id}">
      <div class="candidate-topline"><span class="tag dimension">${dimensionName(record.dimension)}</span>${statusTag(record)}<span class="card-source"><span class="source-dot"></span>${record.source}</span></div>
      <h3 class="claim" id="claim-${record.id}">${escapeHtml(record.claim)}</h3>
      ${record.userEdit ? `<div class="user-note"><span class="evidence-label">내가 수정한 문구 · 원본 관측과 별도</span>${escapeHtml(record.userEdit)}</div>` : ''}
      <div class="evidence"><span class="evidence-label">${record.evidenceLabel} · 위 원본 관측의 근거</span>“${quote}”</div>
      <div class="card-meta"><span>◷ ${record.timeKnown ? `기록 시점 ${record.recordedDate}` : '사건 시점 미상'}</span><span class="meta-separator">·</span><span>사용자 메시지</span></div>
      ${record.editing ? `<label class="sr-only" for="edit-${record.id}">내 수정 문구</label><textarea class="edit-box" id="edit-${record.id}">${escapeHtml(record.userEdit ?? record.claim)}</textarea><div class="card-actions"><button class="action-button primary" data-action="save-edit" data-id="${record.id}" type="button">수정 저장</button><button class="action-button" data-action="cancel-edit" data-id="${record.id}" type="button">취소</button></div>` : actionButtons}
    </article>
  </div>`;
}

function render() {
  renderDimensions();
  const filtered = visibleRecords();
  timeline.innerHTML = filtered.map(renderCard).join('');
  timeline.hidden = filtered.length === 0;
  emptyState.hidden = filtered.length !== 0;
  document.querySelector('#visible-count').textContent = filtered.length;
  document.querySelector('#review-count').textContent = records.filter((record) => record.status === 'review').length;
  const activeFilter = document.querySelector('#active-filter');
  const filterLabel = state.dimension ? dimensionName(state.dimension) : state.view === 'review' ? '검토할 내용' : '';
  activeFilter.hidden = !filterLabel;
  document.querySelector('#filter-label').textContent = filterLabel;
}

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, (character) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[character]);
}

function showToast(message) {
  toast.textContent = message;
  toast.classList.add('visible');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.remove('visible'), 2400);
}

function showNotice(title, copy) {
  document.querySelector('#dialog-title').textContent = title;
  document.querySelector('#dialog-copy').textContent = copy;
  dialog.showModal();
}

grid.addEventListener('click', (event) => {
  const button = event.target.closest('[data-dimension]');
  if (!button) return;
  state.dimension = state.dimension === button.dataset.dimension ? null : button.dataset.dimension;
  state.view = 'all';
  document.querySelectorAll('.side-item').forEach((item) => item.classList.toggle('selected', item.dataset.view === 'all'));
  render();
});

timeline.addEventListener('click', (event) => {
  const button = event.target.closest('[data-action]');
  if (!button) return;
  const record = records.find((item) => item.id === button.dataset.id);
  if (!record) return;
  if (button.dataset.action === 'edit') { record.editing = true; render(); document.querySelector(`#edit-${record.id}`)?.focus(); return; }
  if (button.dataset.action === 'cancel-edit') { record.editing = false; render(); return; }
  if (button.dataset.action === 'save-edit') {
    const editedClaim = document.querySelector(`#edit-${record.id}`).value.trim();
    if (!editedClaim) { showToast('문구를 입력해 주세요.'); return; }
    record.userEdit = editedClaim;
    record.editing = false;
    record.status = 'edited';
    render();
    showToast('이 프로토타입 화면에서만 수정했어요.');
    return;
  }
  record.editing = false;
  if (button.dataset.action === 'undo') record.status = 'review';
  else record.status = button.dataset.action;
  render();
  showToast('검토 상태를 이 화면에서만 바꿨어요.');
});

document.querySelectorAll('.side-item').forEach((button) => button.addEventListener('click', () => {
  state.view = button.dataset.view;
  state.dimension = null;
  document.querySelectorAll('.side-item').forEach((item) => item.classList.toggle('selected', item === button));
  render();
}));

document.querySelector('#period').addEventListener('change', (event) => { state.period = event.target.value; render(); });
document.querySelector('#search').addEventListener('input', (event) => { state.query = event.target.value.trim(); render(); });
document.querySelector('#clear-filter').addEventListener('click', () => { state.dimension = null; state.view = 'all'; render(); });
document.querySelector('#all-dimensions').addEventListener('click', () => document.querySelector('#dimensions').scrollIntoView({ behavior: 'smooth' }));
document.querySelector('#delete-request').addEventListener('click', () => showNotice('삭제 요청 흐름', '실제 삭제 요청은 아직 연결되지 않았어요. 운영 버전에서는 확인 절차와 파생 데이터 삭제 상태를 함께 보여줘야 합니다.'));
document.querySelector('#privacy-details').addEventListener('click', () => showNotice('데이터 사용 안내', '이 화면은 합성 예시만 사용합니다. 검색과 검토 상태 변경은 현재 브라우저 세션에서만 동작하며 외부로 전송되거나 저장되지 않습니다.'));
document.querySelector('#dialog-close').addEventListener('click', () => dialog.close());
document.addEventListener('keydown', (event) => {
  if (event.key === '/' && !['INPUT', 'TEXTAREA'].includes(document.activeElement.tagName)) {
    event.preventDefault(); document.querySelector('#search').focus();
  }
});

render();
