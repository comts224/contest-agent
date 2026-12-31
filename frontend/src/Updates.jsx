import { useState } from 'react'
import { VERDICT, changeValue, dateTime, deadline } from './format.js'

const KINDS = { new: '신규', changed: '변경', deadline_soon: '마감 임박' }

function Change({ change: c }) {
  const before = c.verified ? null : changeValue(c.field, c.before)
  return (
    <li>
      {!c.verified && <span className="badge check-needed">확인 필요</span>} {c.summary}
      {before && <small>이전에 확인된 값: {before}</small>}
    </li>
  )
}

function Item({ item, unread, showVerdict, onOpen }) {
  const { card, deadline: due } = item
  const verdict = card.eligibility.verdict
  return (
    <li className={unread ? 'update unread' : 'update'}>
      <p className="update-meta">
        {item.kinds.map((k) => <span key={k} className={`badge k-${k}`}>{KINDS[k] ?? k}</span>)}
        <span>{card.category}</span>
        {item.detected_at && <span>{dateTime(item.detected_at)} 감지</span>}
        {showVerdict && <span className={`verdict v-${verdict}`}>{VERDICT[verdict]}</span>}
      </p>
      <button type="button" className="title" onClick={() => onOpen(item)}>
        {card.title}{unread && <span className="sr-only"> (안 읽음)</span>}
      </button>
      {item.changes.length > 0 && (
        <ul>{item.changes.map((c) => <Change key={`${c.change_id}-${c.field}`} change={c} />)}</ul>
      )}
      {due && (
        <p className="urgent">
          {deadline({ status: 'open', days_left: due.days_left }).text}
          {' · '}
          {due.time_specified ? dateTime(due.apply_end_at) : '마감 시각 미기재(당일 23:59까지로 계산)'}
        </p>
      )}
    </li>
  )
}

export default function Updates({ data, isUnread, showVerdict, onOpen, onReadAll }) {
  const [kind, setKind] = useState('')
  const items = kind ? data.items.filter((x) => x.kinds.includes(kind)) : data.items

  return (
    <div className="updates">
      {!data.detection.initialized && (
        <p className="notice-line">
          아직 비교 기준점이 없어 신규·변경은 표시할 수 없습니다. 마감이 임박한 공지만 보여줍니다.
        </p>
      )}
      <div className="updates-head">
        <div className="kinds" role="group" aria-label="소식 종류">
          <button type="button" aria-pressed={!kind} onClick={() => setKind('')}>전체 {data.total}</button>
          {Object.entries(KINDS).map(([k, label]) => (
            <button type="button" key={k} aria-pressed={kind === k} onClick={() => setKind(k)}>
              {label} {data.counts[k]}
            </button>
          ))}
        </div>
        <button type="button" disabled={!data.items.some(isUnread)} onClick={onReadAll}>모두 읽음</button>
      </div>
      {data.total > data.shown && (
        <p className="notice-line">{data.total}건 중 {data.shown}건까지만 표시합니다.</p>
      )}
      {items.length ? (
        <ul className="update-list">
          {items.map((x) => (
            <Item key={x.notice_id} item={x} unread={isUnread(x)} showVerdict={showVerdict} onOpen={onOpen} />
          ))}
        </ul>
      ) : <p className="empty">표시할 소식이 없습니다.</p>}
      <p className="muted">
        신규·변경은 최근 7일, 마감 임박은 3일 이내입니다. {data.notes.join(' ')}
      </p>
    </div>
  )
}
