import { useEffect, useState } from 'react'
import {
  LIST_MAX, askAi, getHealth, getMeta, getNotice, listNotices, listUpdates, loadProfile, resetAi,
  saveProfile,
} from './api.js'
import AiAnswer from './AiAnswer.jsx'
import AiSearch from './AiSearch.jsx'
import Filters, { EMPTY_FILTERS } from './Filters.jsx'
import MyProfile from './MyProfile.jsx'
import NoticeDetail from './NoticeDetail.jsx'
import NoticeTable from './NoticeTable.jsx'
import Updates from './Updates.jsx'
import { cardToRow } from './format.js'
import { addSeen, loadSeen } from './seen.js'

export default function App() {
  const [health, setHealth] = useState(null)
  const [meta, setMeta] = useState(null)
  const [filters, setFilters] = useState(EMPTY_FILTERS)
  const [list, setList] = useState({ loading: true })
  const [attempt, setAttempt] = useState(0)
  const [ai, setAi] = useState({ loading: false }) // { loading, question, result, error }
  const [selected, setSelected] = useState(null)
  const [profile, setProfile] = useState({}) // 내 조건(서버 세션에 저장된 값)
  const [tab, setTab] = useState('list') // list | updates
  const [updates, setUpdates] = useState({}) // { data, error }
  const [seen, setSeen] = useState(loadSeen)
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

  useEffect(() => {
    const ctrl = new AbortController()
    listUpdates(ctrl.signal)
      .then((data) => setUpdates({ data }))
      .catch((e) => e.name !== 'AbortError' && setUpdates({ error: e.message }))
    return () => ctrl.abort()
  }, [attempt, profile])

  const isUnread = (item) => item.dedupe_keys.some((k) => !seen.has(k))
  const markRead = (items) => setSeen((s) => addSeen(s, items.flatMap((x) => x.dedupe_keys)))
  const unread = updates.data?.items.filter(isUnread).length ?? 0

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
          <>
            <nav className="tabs" aria-label="보기">
              <button type="button" aria-current={tab === 'list' ? 'page' : undefined} onClick={() => setTab('list')}>
                공지 목록
              </button>
              <button type="button" aria-current={tab === 'updates' ? 'page' : undefined} onClick={() => setTab('updates')}>
                새 소식{unread > 0 && <span className="count" aria-label={`안 읽음 ${unread}건`}>{unread}</span>}
              </button>
            </nav>
            {tab === 'updates' ? (
              <section aria-label="새 소식">
                {updates.error ? (
                  <div className="empty" role="alert">
                    <p>{updates.error}</p>
                    <button type="button" onClick={() => setAttempt((n) => n + 1)}>다시 불러오기</button>
                  </div>
                ) : !updates.data ? (
                  <p className="empty" role="status">새 소식을 불러오는 중입니다.</p>
                ) : (
                  <Updates
                    data={updates.data}
                    isUnread={isUnread}
                    showVerdict={hasProfile}
                    onOpen={(item) => { markRead([item]); setSelected(cardToRow(item.card)) }}
                    onReadAll={() => markRead(updates.data.items)}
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
          </>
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
