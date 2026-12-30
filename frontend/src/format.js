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
