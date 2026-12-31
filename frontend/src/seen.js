// 읽은 소식 표시. 브라우저에는 서버가 준 중복 방지 키(공지 ID·변경 번호)만 저장한다.
const KEY = 'seen-updates'
const MAX = 1000 // 오래된 키부터 버린다

export function loadSeen() {
  try {
    const keys = JSON.parse(localStorage.getItem(KEY))
    return new Set(Array.isArray(keys) ? keys : [])
  } catch {
    return new Set()
  }
}

/** 읽은 키를 더한 새 Set. 저장소를 쓸 수 없으면 이 화면에서만 기억한다. */
export function addSeen(seen, keys) {
  const next = [...new Set([...seen, ...keys])].slice(-MAX)
  try {
    localStorage.setItem(KEY, JSON.stringify(next))
  } catch { /* 사생활 보호 모드 등 */ }
  return new Set(next)
}
