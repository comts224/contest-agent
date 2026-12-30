import { useEffect, useRef, useState } from 'react'
import { getNotice } from './api.js'
import { endTime, period } from './format.js'

const MARK = { pass: '충족', fail: '불충족', unknown: '확인 필요', unconfirmed: '확인 필요' }

function Conditions({ title, items, judged }) {
  if (!items.length) return null
  return (
    <>
      <h4>{title}</h4>
      <ul className="checks">
        {items.map((c, i) => (
          <li key={i}>
            {judged && <span className={`mark m-${c.result}`}>{MARK[c.result] ?? c.result}</span>}
            <span>{c.condition}{judged && c.reason && <small>{c.reason}</small>}</span>
          </li>
        ))}
      </ul>
    </>
  )
}

function Lines({ title, items }) {
  if (!items?.length) return null
  return (
    <>
      <h4>{title}</h4>
      <ul>{items.map((x, i) => <li key={i}>{x}</li>)}</ul>
    </>
  )
}

function Card({ card, judged }) {
  const { period: p, eligibility: e, required_documents: docs } = card
  return (
    <>
      {card.analysis_state !== 'fresh' && (
        <p className="warn">분석이 최신이 아니거나 실패한 공지입니다. 원문에서 내용을 확인해 주세요.</p>
      )}

      <dl>
        <dt>신청 기간</dt>
        <dd>{period(p)}{endTime(p) && <small>{endTime(p)}</small>}{p.status_note && <small>{p.status_note}</small>}</dd>
        <dt>신청 방법</dt>
        <dd>{card.apply_method ?? '원문에서 확인하지 못함'}</dd>
        {card.capacity && <><dt>모집 인원</dt><dd>{card.capacity}</dd></>}
      </dl>

      <h3>지원 자격</h3>
      {judged ? (
        <p>
          <span className={`verdict v-${e.verdict}`}>{e.verdict_label}</span>
          {e.missing_info.length > 0 && <small>더 필요한 정보: {e.missing_info.join(', ')}</small>}
        </p>
      ) : (
        <p className="muted">‘내 조건’을 입력하면 지원할 수 있는지 판정합니다.</p>
      )}
      <Conditions title="개인 자격" items={e.checks} judged={judged} />
      <Conditions title={`팀 구성: ${e.team_status_label}`} items={e.team_requirements} judged={judged} />
      <Lines title="우대 조건" items={e.preferences} />
      <Lines title="단정하지 못한 이유" items={e.limits} />

      <h3>제출 서류</h3>
      {docs?.items.length > 0 ? (
        <ul>{docs.items.map((d) => <li key={d}>{d}</li>)}</ul>
      ) : (
        <p>{docs?.none_required ? '제출 서류 없음' : '원문에서 확인하지 못함'}</p>
      )}
      {docs?.status === 'partial' && <p className="warn">서류가 더 있을 수 있습니다. 원문을 확인해 주세요.</p>}

      {card.unknowns.length > 0 && (
        <>
          <h3>확인하지 못한 항목</h3>
          <ul>{card.unknowns.map((u, i) => <li key={i}>{u.field}: {u.reason}</li>)}</ul>
        </>
      )}
    </>
  )
}

export default function NoticeDetail({ row, judged, onClose }) {
  const ref = useRef(null)
  const [card, setCard] = useState(row.card ?? null) // AI 결과에는 카드가 이미 들어 있다
  const [error, setError] = useState(null)

  useEffect(() => {
    ref.current.showModal()
  }, [])

  useEffect(() => {
    if (row.card) return
    const ctrl = new AbortController()
    getNotice(row.notice_id, ctrl.signal)
      .then((d) => setCard(d.card))
      .catch((e) => e.name !== 'AbortError' && setError(e.message))
    return () => ctrl.abort()
  }, [row])

  return (
    <dialog
      ref={ref}
      aria-labelledby="detail-title"
      onClose={onClose}
      onClick={(e) => e.target === ref.current && ref.current.close()}
    >
      <div className="detail">
        <div className="detail-head">
          <p><span className={`badge s-${row.status}`}>{row.status_label}</span> {row.category}</p>
          <button type="button" onClick={() => ref.current.close()}>닫기</button>
        </div>
        <h2 id="detail-title">{row.title}</h2>
        {card?.mock_label && <p className="muted">{card.mock_label}</p>}

        {error ? <p role="alert" className="warn">{error}</p>
          : card ? <Card card={card} judged={judged} />
            : <p role="status">불러오는 중입니다.</p>}

        {/^https?:\/\//.test(card?.url ?? '') && (
          <a className="primary" href={card.url} target="_blank" rel="noreferrer">원문 보기</a>
        )}
      </div>
    </dialog>
  )
}
