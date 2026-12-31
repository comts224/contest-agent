import { useEffect, useRef, useState } from 'react'
import { getAttachments, getCalendar, getNotice } from './api.js'
import { Attachments, Calendar, isRead } from './NoticeExtras.jsx'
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

/** 서류 항목이 없을 때: 못 읽은 첨부가 있는 경우와 다 읽었는데 안내가 없는 경우를 구분한다. */
function NoDocuments({ card, files }) {
  if (card.required_documents?.none_required) return <p>제출 서류 없음</p>
  if (files?.some((a) => !isRead(a))) {
    return <p className="warn">읽지 못한 첨부가 있어 제출 서류를 확인하지 못했습니다. 첨부파일을 직접 확인해 주세요.</p>
  }
  if (card.analysis_state !== 'fresh' || !files) return <p>원문에서 확인하지 못함</p>
  return <p>공지에서 제출 서류 안내를 찾지 못했습니다. 신청 방법을 함께 확인해 주세요.</p>
}

function Card({ card, judged, extras }) {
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
      <Calendar info={extras.calendar} error={extras.calendarError} />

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
        <NoDocuments card={card} files={extras.files} />
      )}
      {docs?.status === 'partial' && <p className="warn">서류가 더 있을 수 있습니다. 원문을 확인해 주세요.</p>}

      <Attachments items={extras.files} error={extras.filesError} />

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
  const [extras, setExtras] = useState({}) // 첨부·캘린더. 실패해도 나머지 상세는 그대로 보여준다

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

  useEffect(() => {
    const ctrl = new AbortController()
    const load = (send, onData, errorKey) => send(row.notice_id, ctrl.signal)
      .then((d) => setExtras((x) => ({ ...x, ...onData(d) })))
      .catch((e) => e.name !== 'AbortError' && setExtras((x) => ({ ...x, [errorKey]: e.message })))
    load(getAttachments, (d) => ({ files: d.attachments }), 'filesError')
    load(getCalendar, (d) => ({ calendar: d }), 'calendarError')
    return () => ctrl.abort()
  }, [row.notice_id])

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
          : card ? <Card card={card} judged={judged} extras={extras} />
            : <p role="status">불러오는 중입니다.</p>}

        {/^https?:\/\//.test(card?.url ?? '') && (
          <a className="primary" href={card.url} target="_blank" rel="noreferrer">원문 보기</a>
        )}
      </div>
    </dialog>
  )
}
