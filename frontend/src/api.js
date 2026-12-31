// 서비스 API 호출(docs/API.md). 세션 ID는 메모리에만 두고 헤더로만 보낸다.

export class ApiError extends Error {
  constructor(code, message) {
    super(message)
    this.code = code
  }
}

const OFFLINE = '서버에 연결할 수 없습니다. 백엔드(포트 8200)가 실행 중인지 확인해 주세요.'

async function request(path, { method = 'GET', body, session, signal } = {}) {
  const headers = {}
  if (body) headers['Content-Type'] = 'application/json'
  if (session) headers['X-Session-Id'] = session
  let res
  try {
    res = await fetch(`/api${path}`, { method, headers, signal, body: body && JSON.stringify(body) })
  } catch (e) {
    if (e.name === 'AbortError') throw e
    throw new ApiError('offline', OFFLINE)
  }
  if (res.status === 204) return null
  const data = await res.json().catch(() => null)
  if (!res.ok || !data) throw new ApiError(data?.error?.code ?? 'offline', data?.error?.message ?? OFFLINE)
  return data
}

export const LIST_MAX = 50 // API가 한 번에 주는 최대 건수(다음 묶음을 받는 기능은 API에 없음)

export const getHealth = () => request('/health')
export const getMeta = () => request('/meta')

// ── 세션: 대화와 사용자 조건을 서버 메모리에 묶어 두는 번호표 ──
let sessionId = null
let opening = null // 동시에 여러 요청이 와도 세션은 하나만 만든다
let saved = {} // 마지막으로 저장한 사용자 조건. 세션이 만료되면 새 세션에 다시 보낸다

const hasProfile = () => Object.keys(saved).length > 0
const putProfile = (session, body) => request('/sessions/profile', { method: 'PUT', body, session })

async function openSession() {
  const { session_id: id } = await request('/sessions', { method: 'POST' })
  if (hasProfile()) await putProfile(id, saved)
  sessionId = id
  return id
}

async function currentSession() {
  if (sessionId) return sessionId
  opening ??= openSession().finally(() => { opening = null })
  return opening
}

/** 세션을 붙여 요청한다. 만료됐으면 새 세션으로 한 번만 다시 보낸다. */
async function withSession(send) {
  const id = await currentSession()
  try {
    return await send(id)
  } catch (e) {
    if (e.code !== 'session_not_found') throw e
    if (sessionId === id) sessionId = null
    return send(await currentSession())
  }
}

/** 공지 조회. 사용자 조건이 있을 때만 세션을 붙여 지원 판정을 함께 받는다. */
const read = (path, signal) =>
  hasProfile() ? withSession((session) => request(path, { signal, session })) : request(path, { signal })

export const getNotice = (id, signal) => read(`/notices/${encodeURIComponent(id)}`, signal)

const noticePath = (id, rest) => `/notices/${encodeURIComponent(id)}/${rest}`
export const getAttachments = (id, signal) => request(noticePath(id, 'attachments'), { signal })
export const getCalendar = (id, signal) => request(noticePath(id, 'calendar'), { signal })

/** 새 소식: 최근 7일의 신규·변경과 3일 안에 마감하는 공지(API 기본값). */
export const listUpdates = (signal) => read(`/updates?limit=${LIST_MAX}`, signal)

export function listNotices(filters, signal) {
  const q = new URLSearchParams({ limit: LIST_MAX })
  if (filters.keywords.trim()) q.set('keywords', filters.keywords.trim())
  if (filters.category) q.append('categories', filters.category)
  for (const s of filters.statuses) q.append('status', s)
  if (filters.from) q.set(`${filters.dateType}_from`, filters.from)
  if (filters.to) q.set(`${filters.dateType}_to`, filters.to)
  if (filters.hideIneligible && hasProfile()) q.set('exclude_ineligible', 'true')
  return read(`/notices?${q}`, signal)
}

/** 사용자 조건을 통째로 바꾼다. 빈 객체면 모두 지운다. */
export async function saveProfile(profile) {
  saved = (await withSession((session) => putProfile(session, profile))).profile
  return saved
}

/** 서버가 기억하는 사용자 조건을 가져온다(AI가 대화에서 새로 알아낸 것 포함). */
export async function loadProfile() {
  saved = (await withSession((session) => request('/sessions/profile', { session }))).profile
  return saved
}

export const askAi = (message) =>
  withSession((session) => request('/chat', { method: 'POST', body: { message }, session }))

/** 대화 기록을 지운다. 사용자 조건은 남겨 두고 다음 요청 때 새 세션에 옮긴다. */
export async function resetAi() {
  const old = sessionId
  sessionId = null
  if (old) await request('/sessions', { method: 'DELETE', session: old }).catch(() => {})
}
