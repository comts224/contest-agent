import { useState } from 'react'

const TESTS = ['TOEIC', 'TOEFL', 'TEPS', 'IELTS']
const ALIAS = { 토익: 'TOEIC', 토플: 'TOEFL', 텝스: 'TEPS' }
const testName = (t) => ALIAS[t] ?? t.toUpperCase()

/** 저장된 조건을 한 줄로 보여줄 낱말들로 바꾼다. */
function summary(p) {
  return [
    p.department,
    p.year && `${p.year}학년`,
    p.enrollment,
    p.degree,
    p.school_member != null && (p.school_member ? '본교' : '타교'),
    p.gpa != null && `평점 ${p.gpa}`,
    p.graduation && `${p.graduation} 졸업(예정)`,
    ...(p.language_scores ?? []).map((s) => `${testName(s.test)} ${s.score}`),
    p.interests?.length > 0 && `관심: ${p.interests.join(', ')}`,
  ].filter(Boolean).join(' · ')
}

/** 입력칸의 글자를 API 형식으로 바꾼다. 비운 칸은 보내지 않는다(= 모름). */
function toProfile(form, before) {
  const text = (k) => form.get(k).trim()
  const known = TESTS.filter((t) => text(t)).map((t) => ({ test: t, score: Number(text(t)) }))
  // 입력칸이 없는 값(그 밖의 시험, 관심 분야)은 AI가 기억한 그대로 둔다
  const others = (before.language_scores ?? []).filter((s) => !TESTS.includes(testName(s.test)))
  const next = {
    department: text('department'),
    year: text('year') && Number(text('year')),
    enrollment: text('enrollment'),
    degree: text('degree'),
    school_member: { yes: true, no: false }[text('school_member')] ?? '',
    gpa: text('gpa') && Number(text('gpa')),
    graduation: text('graduation'),
    language_scores: [...known, ...others],
    interests: before.interests ?? [],
  }
  return Object.fromEntries(Object.entries(next).filter(([, v]) => v !== '' && v?.length !== 0))
}

function Form({ profile, meta, busy, onSave, onClose }) {
  const [error, setError] = useState(null)
  const [saving, setSaving] = useState(false)
  const opt = meta?.profile_options
  const score = (t) => profile.language_scores?.find((s) => testName(s.test) === t)?.score ?? ''

  async function submit(e) {
    e.preventDefault()
    setSaving(true)
    setError(null)
    try {
      await onSave(toProfile(new FormData(e.currentTarget), profile))
      onClose()
    } catch (err) {
      setError(err.message)
      setSaving(false)
    }
  }

  return (
    <form className="profile-form" onSubmit={submit}>
      <p className="muted">아는 것만 적으면 됩니다. 비운 항목은 추측하지 않고 “판단 불가”로 표시합니다.</p>
      <div className="fields">
        <label className="wide">
          <span>학과</span>
          <input name="department" defaultValue={profile.department} minLength={2} maxLength={40}
            placeholder="예: 컴퓨터공학과" autoFocus />
        </label>
        <label>
          <span>학년</span>
          <select name="year" defaultValue={profile.year ?? ''}>
            <option value="">모름</option>
            {Array.from({ length: opt?.year.max ?? 6 }, (_, i) => i + 1).map((n) => (
              <option key={n} value={n}>{n}학년</option>
            ))}
          </select>
        </label>
        <label>
          <span>재학 상태</span>
          <select name="enrollment" defaultValue={profile.enrollment ?? ''}>
            <option value="">모름</option>
            {(opt?.enrollment ?? []).map((x) => <option key={x}>{x}</option>)}
          </select>
        </label>
        <label>
          <span>학위 과정</span>
          <select name="degree" defaultValue={profile.degree ?? ''}>
            <option value="">모름</option>
            {(opt?.degree ?? []).map((x) => <option key={x}>{x}</option>)}
          </select>
        </label>
        <label>
          <span>{meta?.school_names[0] ?? '본교'} 학생</span>
          <select name="school_member" defaultValue={{ true: 'yes', false: 'no' }[profile.school_member] ?? ''}>
            <option value="">모름</option>
            <option value="yes">맞음</option>
            <option value="no">아님(타교)</option>
          </select>
        </label>
        <label>
          <span>직전 학기 평점</span>
          <input name="gpa" type="number" min="0" max={opt?.gpa.max ?? 4.5} step="0.01" defaultValue={profile.gpa}
            placeholder={`${opt?.gpa.max ?? 4.5} 만점`} />
        </label>
        <label>
          <span>졸업(예정) 시기</span>
          <input name="graduation" type="month" defaultValue={profile.graduation}
            pattern="\d{4}-\d{2}" placeholder="2028-02" />
        </label>
        {TESTS.map((t) => (
          <label key={t}>
            <span>{t} 점수</span>
            <input name={t} type="number" min="0" max="1000" step="0.5" defaultValue={score(t)} />
          </label>
        ))}
      </div>
      {meta?.department_table_note && <p className="muted">학과 판정 기준: {meta.department_table_note}</p>}
      {error && <p className="error" role="alert">{error}</p>}
      <div className="actions">
        <button type="submit" className="primary" disabled={saving || busy}>저장</button>
        <button type="button" onClick={onClose}>취소</button>
      </div>
    </form>
  )
}

export default function MyProfile({ profile, meta, busy, onSave }) {
  const [open, setOpen] = useState(false)
  const [error, setError] = useState(null)
  const text = summary(profile)

  function clear() {
    setError(null)
    onSave({}).catch((e) => setError(e.message))
  }

  return (
    <section className="profile" aria-labelledby="profile-title">
      <div className="profile-head">
        <h2 id="profile-title">내 조건</h2>
        <p className={text ? '' : 'muted'}>{text || '입력하면 공지마다 지원할 수 있는지 표시합니다.'}</p>
        {!open && (
          <div className="actions">
            <button type="button" disabled={busy} onClick={() => setOpen(true)}>{text ? '수정' : '입력하기'}</button>
            {text && <button type="button" disabled={busy} onClick={clear}>지우기</button>}
          </div>
        )}
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      {open && <Form key={JSON.stringify(profile)} profile={profile} meta={meta} busy={busy} onSave={onSave} onClose={() => setOpen(false)} />}
    </section>
  )
}
