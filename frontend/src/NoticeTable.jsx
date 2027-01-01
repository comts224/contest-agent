import { useState } from 'react'
import { VERDICT, deadline, period } from './format.js'

const PAGE_SIZES = [10, 20, 30]

export default function NoticeTable({ rows, resetKey, showVerdict = false, busy = false, onOpen }) {
  // 검색 조건(resetKey)이 바뀌면 1페이지로 돌아가고, 페이지당 건수는 유지한다
  const [pos, setPos] = useState({ key: resetKey, page: 1 })
  const page = pos.key === resetKey ? pos.page : 1
  const setPage = (n) => setPos({ key: resetKey, page: n })
  const [size, setSize] = useState(PAGE_SIZES[0])
  const pages = Math.max(1, Math.ceil(rows.length / size))
  const current = Math.min(page, pages)
  const start = (current - 1) * size
  const shown = rows.slice(start, start + size)

  return (
    <div className="board" aria-busy={busy}>
      <div className="board-head">
        <p aria-live="polite">총 <b>{rows.length}</b>건</p>
        <label>
          페이지당{' '}
          <select value={size} onChange={(e) => { setSize(Number(e.target.value)); setPage(1) }}>
            {PAGE_SIZES.map((n) => <option key={n} value={n}>{n}건</option>)}
          </select>
        </label>
      </div>

      <table>
        <thead>
          <tr>
            <th scope="col" className="c-cat">분류</th>
            <th scope="col">제목</th>
            <th scope="col" className="c-status">상태</th>
            <th scope="col" className="c-period">신청 기간</th>
            <th scope="col" className="c-due">마감</th>
            {showVerdict && <th scope="col" className="c-verdict">지원 판정</th>}
          </tr>
        </thead>
        <tbody>
          {shown.map((r) => {
            const due = deadline(r)
            return (
              <tr key={r.notice_id}>
                <td className="c-cat">{r.category}</td>
                <td className="c-title">
                  <button type="button" className="title" onClick={() => onOpen(r)}>{r.title}</button>
                  {r.reason && <p className="reason">{r.reason}</p>}
                  {r.analysis_state !== 'fresh' && <p className="warn">원문 확인 필요</p>}
                </td>
                <td className="c-status"><span className={`badge s-${r.status}`}>{r.status_label}</span></td>
                <td className="c-period">{period(r)}</td>
                <td className={`c-due${due.urgent ? ' urgent' : ''}`}>{due.text}</td>
                {showVerdict && (
                  <td className="c-verdict">
                    {r.eligibility && <span className={`verdict v-${r.eligibility}`}>{VERDICT[r.eligibility]}</span>}
                  </td>
                )}
              </tr>
            )
          })}
        </tbody>
      </table>

      {pages > 1 && (
        <nav className="pager" aria-label="페이지">
          <button type="button" disabled={current === 1} onClick={() => setPage(current - 1)}>이전</button>
          {Array.from({ length: pages }, (_, i) => i + 1).map((n) => (
            <button
              type="button"
              key={n}
              aria-label={`${n}페이지`}
              aria-current={n === current ? 'page' : undefined}
              onClick={() => setPage(n)}
            >
              {n}
            </button>
          ))}
          <button type="button" disabled={current === pages} onClick={() => setPage(current + 1)}>다음</button>
        </nav>
      )}
    </div>
  )
}
