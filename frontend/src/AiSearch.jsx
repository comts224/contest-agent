import { useState } from 'react'

const EXAMPLES = [
  '1월 초까지 낼 수 있고 혼자 참가해도 되는 공모전',
  '컴퓨터공학과 3학년 재학생이 지원할 만한 장학금',
  '제출 서류가 간단한 비교과 프로그램',
]

export default function AiSearch({ live, loading, error, following, maxChars, onAsk }) {
  const [text, setText] = useState('')
  const off = live === false
  const disabled = off || loading

  async function submit(e) {
    e.preventDefault()
    const q = text.trim()
    if (q && !disabled && (await onAsk(q))) setText('')
  }

  return (
    <section className="ai" aria-labelledby="ai-label">
      <form onSubmit={submit}>
        <label id="ai-label" htmlFor="ai-input">
          {following ? 'AI에게 이어서 묻기' : 'AI 검색: 원하는 조건을 문장으로 적어 주세요'}
        </label>
        <div className="ai-row">
          <input
            id="ai-input"
            value={text}
            maxLength={maxChars}
            disabled={disabled}
            autoComplete="off"
            placeholder={following ? '조건을 더하거나 바꿔 보세요' : '예: 3학년이 겨울방학에 할 수 있는 AI 관련 활동'}
            onChange={(e) => setText(e.target.value)}
          />
          <button type="submit" className="primary" disabled={disabled || !text.trim()}>AI로 찾기</button>
        </div>
      </form>

      <div aria-live="polite">
        {off && <p className="ai-state">지금은 AI 호출이 꺼져 있어 AI 검색을 쓸 수 없습니다. 아래 검색과 필터는 그대로 쓸 수 있습니다.</p>}
        {loading && <p className="ai-state"><span className="spinner" aria-hidden="true" />공지를 찾고 조건을 확인하는 중입니다. 최대 1분 정도 걸립니다.</p>}
        {error && !loading && <p className="ai-state error">{error}</p>}
      </div>

      {!off && !loading && !following && (
        <ul className="examples" aria-label="질문 예시">
          {EXAMPLES.map((x) => (
            <li key={x}><button type="button" onClick={() => setText(x)}>{x}</button></li>
          ))}
        </ul>
      )}
    </section>
  )
}
