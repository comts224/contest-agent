/** 규칙 엔진 판정 코드 → 표시 문구. 화면이 판정을 바꾸지 않는다. */
export const VERDICT = { eligible: '지원 가능', ineligible: '지원 불가', unknown: '판단 불가' }

const day = (iso) => {
  const [y, m, d] = iso.split('-')
  return `${y}. ${Number(m)}. ${Number(d)}.`
}

/** 신청 기간 표시. 시작일과 마감일의 연도가 같으면 마감일 연도는 줄인다. */
export function period(p) {
  if (p.status === 'rolling') return '상시'
  if (!p.apply_start && !p.apply_end) return '미확인'
  const start = p.apply_start ? day(p.apply_start) : '시작일 미확인'
  if (!p.apply_end) return `${start} ~ 마감일 미확인`
  const sameYear = p.apply_start?.slice(0, 4) === p.apply_end.slice(0, 4)
  return `${start} ~ ${sameYear ? day(p.apply_end).slice(6) : day(p.apply_end)}`
}

export function deadline(p) {
  if (p.status === 'open' && p.days_left != null) {
    const left = p.days_left === 0 ? '오늘 마감' : `${p.days_left}일 남음`
    return { text: left, urgent: p.days_left <= 3 }
  }
  return { text: '-', urgent: false }
}

export function endTime(p) {
  if (!p.apply_end) return null
  return p.end_time_specified ? `마감 시각 ${p.end_time}` : '마감 시각 미기재(당일 23:59까지로 계산)'
}

const stamp = new Intl.DateTimeFormat('ko-KR', {
  timeZone: 'Asia/Seoul', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
})
export const dateTime = (iso) => stamp.format(new Date(iso))

/** 새 소식 변경 항목의 값(before·after)을 한 줄로 쓴다. 보여줄 값이 없으면 null. */
export function changeValue(field, v) {
  if (!v) return null
  if (field === 'apply_period') {
    return period({ status: v.type, apply_start: v.start, apply_end: v.end }) + (v.end_time ? ` ${v.end_time}` : '')
  }
  if (field === 'capacity') return v.text
  return v.items?.join(', ') || null
}

/** 공지 카드(AI 답변·새 소식)를 목록 행과 같은 모양으로 바꾼다. */
export const cardToRow = (c) => ({
  ...c.period,
  notice_id: c.notice_id,
  title: c.title,
  category: c.category,
  analysis_state: c.analysis_state,
  eligibility: c.eligibility.verdict,
  reason: c.reason,
  card: c,
})
