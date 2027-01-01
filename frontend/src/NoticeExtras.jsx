// 상세 화면의 첨부 목록과 캘린더 버튼
const isWeb = (url) => /^https?:\/\//.test(url ?? '')

const size = (n) => {
  if (n == null) return null
  return n < 1024 * 1024 ? `${Math.max(1, Math.round(n / 1024))}KB` : `${(n / 1024 / 1024).toFixed(1)}MB`
}

export const isRead = (a) => a.download_status === 'ok' && a.parse_status === 'ok'

export function Attachments({ items, error }) {
  if (error) return <><h3>첨부파일</h3><p className="warn">첨부 목록을 불러오지 못했습니다. {error}</p></>
  if (!items?.length) return null
  return (
    <>
      <h3>첨부파일</h3>
      <ul className="files">
        {items.map((a) => (
          <li key={a.filename}>
            {isWeb(a.original_url)
              ? <a href={a.original_url} target="_blank" rel="noreferrer">{a.filename}</a>
              : a.filename}
            {size(a.size_bytes) && <span className="muted"> {size(a.size_bytes)}</span>}
            {!isRead(a) && <span className="badge check-needed">{a.status_label}</span>}
            {a.notice && <small>{a.notice}</small>}
          </li>
        ))}
      </ul>
    </>
  )
}

export function Calendar({ info, error }) {
  if (error) return <p className="warn">캘린더 정보를 불러오지 못했습니다. {error}</p>
  if (!info) return null
  if (!info.available) return <p className="muted">캘린더에 추가할 수 없습니다. {info.reason}</p>
  return (
    <div className="calendar">
      <p className="calendar-links">
        {isWeb(info.google_url) && (
          <a href={info.google_url} target="_blank" rel="noreferrer">Google 캘린더에 추가</a>
        )}
        <a href={info.ics_url} download>캘린더 파일(ICS) 받기</a>
      </p>
      {info.limitations.map((x) => <small key={x}>{x}</small>)}
    </div>
  )
}
