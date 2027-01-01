const TOOLS = {
  search_notices: '공지 검색',
  get_notice_detail: '공지 상세 확인',
  check_eligibility: '지원 자격 판정',
  set_user_profile: '말한 조건 기억',
}

function stepResult({ status, summary = {} }) {
  if (status === 'error') return '실패'
  if (summary.duplicate) return '이전 결과 사용'
  if ('total_matched' in summary) return `${summary.total_matched}건 찾음`
  if (summary.saved_fields) return `${summary.saved_fields.length}개 항목`
  return summary.notice_id ?? '완료'
}

export default function AiAnswer({ question, result, busy, onClose }) {
  const steps = result.trace.filter((t) => t.type === 'tool')
  return (
    <div className="answer">
      <div className="answer-head">
        <h2 id="ai-title">“{question}”</h2>
        <button type="button" disabled={busy} onClick={onClose}>전체 목록으로</button>
      </div>
      <p className="answer-text">{result.message}</p>

      {result.follow_up_questions.length > 0 && (
        <div className="follow">
          <p>아래 내용을 위 입력창에 알려 주시면 더 정확히 찾습니다.</p>
          <ul>{result.follow_up_questions.map((q) => <li key={q}>{q}</li>)}</ul>
        </div>
      )}

      {steps.length > 0 && (
        <details>
          <summary>AI가 확인한 과정 {steps.length}단계</summary>
          <ol>
            {steps.map((t) => <li key={t.step}>{TOOLS[t.name] ?? t.name}: {stepResult(t)}</li>)}
          </ol>
        </details>
      )}
    </div>
  )
}
