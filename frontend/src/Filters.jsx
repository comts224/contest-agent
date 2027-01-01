export const EMPTY_FILTERS = {
  keywords: '', category: '', statuses: [], dateType: 'open', from: '', to: '', hideIneligible: false,
}

export default function Filters({ value, meta, canJudge, onChange }) {
  const set = (patch) => onChange({ ...value, ...patch })
  const all = meta?.statuses.map((s) => s.code) ?? []
  const status = value.statuses.length > 1 ? 'all' : (value.statuses[0] ?? '')
  const dated = value.from || value.to
  const changed = JSON.stringify(value) !== JSON.stringify(EMPTY_FILTERS)

  return (
    <form className="filters" role="search" onSubmit={(e) => e.preventDefault()}>
      <label className="f-keyword">
        <span>검색어</span>
        <input
          type="search"
          value={value.keywords}
          maxLength={50}
          placeholder="제목이나 내용에 있는 낱말"
          onChange={(e) => set({ keywords: e.target.value })}
        />
      </label>

      <label>
        <span>분류</span>
        <select value={value.category} onChange={(e) => set({ category: e.target.value })}>
          <option value="">전체</option>
          {meta?.categories.map((c) => <option key={c}>{c}</option>)}
        </select>
      </label>

      <label>
        <span>모집 상태</span>
        <select
          value={status}
          onChange={(e) => {
            const v = e.target.value
            set({ statuses: v === 'all' ? all : v ? [v] : [] })
          }}
        >
          <option value="">{dated ? '기간에 맞춰 자동' : '마감·예정 제외'}</option>
          {meta?.statuses.map((s) => <option key={s.code} value={s.code}>{s.label}</option>)}
          <option value="all">전체</option>
        </select>
      </label>

      <fieldset>
        <legend>기간</legend>
        <select
          aria-label="기간 기준"
          value={value.dateType}
          onChange={(e) => set({ dateType: e.target.value })}
        >
          <option value="open">신청할 수 있는</option>
          <option value="deadline">마감하는</option>
        </select>
        <input type="date" aria-label="시작일" value={value.from} max={value.to || undefined}
          onChange={(e) => set({ from: e.target.value })} />
        <span aria-hidden="true">~</span>
        <input type="date" aria-label="종료일" value={value.to} min={value.from || undefined}
          onChange={(e) => set({ to: e.target.value })} />
      </fieldset>

      {canJudge && (
        <label className="check">
          <input type="checkbox" checked={value.hideIneligible}
            onChange={(e) => set({ hideIneligible: e.target.checked })} />
          지원 불가 숨기기
        </label>
      )}

      <button type="button" disabled={!changed} onClick={() => onChange(EMPTY_FILTERS)}>초기화</button>
    </form>
  )
}
