import { useEffect, useState } from 'react'
import {
  LIST_MAX, askAi, getHealth, getMeta, getNotice, listNotices, loadProfile, resetAi, saveProfile,
} from './api.js'
import AiAnswer from './AiAnswer.jsx'
import AiSearch from './AiSearch.jsx'
import Filters, { EMPTY_FILTERS } from './Filters.jsx'
import MyProfile from './MyProfile.jsx'
import NoticeDetail from './NoticeDetail.jsx'
import NoticeTable from './NoticeTable.jsx'

/** AI 답변 카드를 목록 행과 같은 모양으로 바꾼다. */
const cardToRow = (c) => ({
  ...c.period,
  notice_id: c.notice_id,
  title: c.title,
  category: c.category,
  analysis_state: c.analysis_state,
  eligibility: c.eligibility.verdict,
  reason: c.reason,
  card: c,
})

export default function App() {
  const [health, setHealth] = useState(null)
  const [meta, setMeta] = useState(null)
  const [filters, setFilters] = useState(EMPTY_FILTERS)
  const [list, setList] = useState({ loading: true })
  const [attempt, setAttempt] = useState(0)
  const [ai, setAi] = useState({ loading: false }) // { loading, question, result, error }
  const [selected, setSelected] = useState(null)
  const [profile, setProfile] = useState({}) // 내 조건(서버 세션에 저장된 값)
  const hasProfile = Object.keys(profile).length > 0

  useEffect(() => {
    getHealth().then(setHealth).catch(() => {})
    getMeta().then(setMeta).catch(() => {})
  }, [attempt])

  useEffect(() => {
    const ctrl = new AbortController()
    // 입력이 이어지는 동안은 기다렸다가 한 번만 요청한다
    const timer = setTimeout(() => {
      setList((l) => ({ ...l, loading: true }))
      listNotices(filters, ctrl.signal)
        .then((data) => setList({ data }))
        .catch((e) => e.name !== 'AbortError' && setList({ error: e.message }))
    }, 250)
    return () => {
      clearTimeout(timer)
      ctrl.abort()
    }
  }, [filters, attempt, profile])

  async function ask(question) {
    setAi((a) => ({ ...a, loading: true, error: null }))
    try {
      const result = await askAi(question)
      // AI가 대화에서 알아낸 조건을 '내 조건'에도 보여준다
      await loadProfile().then(setProfile).catch(() => {})
      setAi({ loading: false, question, result })
      return true
    } catch (e) {
      setAi((a) => ({ ...a, loading: false, error: e.message }))
      return false
    }
  }

  async function changeProfile(next) {
    setProfile(await saveProfile(next))
    if (!ai.result) return
    // AI가 고른 공지는 그대로 두고 지원 판정만 새 조건으로 다시 받는다
    const cards = await Promise.all(ai.result.cards.map(async (c) => (
      { ...(await getNotice(c.notice_id)).card, reason: c.reason }
    )))
    setAi((a) => (a.result === ai.result ? { ...a, result: { ...a.result, cards } } : a))
  }

  function closeAi() {
    setAi({ loading: false })
    resetAi()
  }

  const { data, error, loading } = list
  const reference = health?.reference ?? meta?.reference

  return (
    <>
      <header className="top">
        <h1>교내 공지 찾기</h1>
        <p className="top-note">
          {data?.mock_notice && <span>{data.mock_notice}</span>}
          {reference && <span>{reference.label}</span>}
        </p>
      </header>

      <main>
        <AiSearch
          live={health?.agent.live}
          loading={ai.loading}
          error={ai.error}
          following={!!ai.result}
          maxChars={meta?.limits.message_max_chars ?? 500}
          onAsk={ask}
        />

        <MyProfile profile={profile} meta={meta} busy={ai.loading} onSave={changeProfile} />

        {ai.result ? (
          <section aria-labelledby="ai-title">
            <AiAnswer question={ai.question} result={ai.result} busy={ai.loading} onClose={closeAi} />
            {ai.result.cards.length > 0 && (
              <NoticeTable
                resetKey={ai.question}
                rows={ai.result.cards.map(cardToRow)}
                showVerdict={hasProfile}
                onOpen={setSelected}
              />
            )}
          </section>
        ) : (
          <section aria-label="공지 목록">
            <Filters value={filters} meta={meta} canJudge={hasProfile} onChange={setFilters} />
            {error ? (
              <div className="empty" role="alert">
                <p>{error}</p>
                <button type="button" onClick={() => setAttempt((n) => n + 1)}>다시 불러오기</button>
              </div>
            ) : !data ? (
              <p className="empty" role="status">공지를 불러오는 중입니다.</p>
            ) : data.results.length === 0 ? (
              <div className="empty">
                <p>조건에 맞는 공지가 없습니다.</p>
                <button type="button" onClick={() => setFilters(EMPTY_FILTERS)}>필터 초기화</button>
              </div>
            ) : (
              <>
                {data.total_matched > data.returned && (
                  <p className="notice-line">
                    {data.total_matched}건 중 {LIST_MAX}건까지만 표시합니다. 필터로 범위를 좁혀 주세요.
                  </p>
                )}
                <NoticeTable
                  resetKey={JSON.stringify(filters)}
                  rows={data.results}
                  busy={loading}
                  showVerdict={hasProfile}
                  onOpen={setSelected}
                />
              </>
            )}
          </section>
        )}
      </main>

      {selected && (
        <NoticeDetail
          row={selected}
          judged={hasProfile}
          onClose={() => setSelected(null)}
        />
      )}
    </>
  )
}
