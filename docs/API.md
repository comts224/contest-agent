# 서비스 API 명세 (api-v1)

React 화면 개발용 문서입니다. 서버 코드는 `backend/api/app.py`, 자동 문서는 서버 실행 후 `http://127.0.0.1:8200/api/docs`.

- 주소: `http://127.0.0.1:8200` (이 PC에서만 접속). 모든 경로는 `/api`로 시작합니다.
- 형식: 요청·응답 모두 UTF-8 JSON. 날짜는 `YYYY-MM-DD`, 시각은 `HH:MM`, 시간대는 Asia/Seoul.
- CORS 허용 주소: `http://localhost:5273`, `http://127.0.0.1:5273` (React 개발 서버). 허용 헤더: `Content-Type`, `X-Session-Id`.
- 모든 공지는 **가상 데이터**입니다. 화면에 `mock_label`(또는 `mock_notice`)과 기준 시각(`reference.label`)을 반드시 표시하세요.
- 시연 모드에서는 기준 시각이 `2026-12-28 12:00`으로 고정되어 있습니다(`reference.demo_mode: true`).

## 실행

```
.venv\Scripts\python -m uvicorn backend.api.app:app --host 127.0.0.1 --port 8200
```

- PostgreSQL(`docker compose up -d postgres`)이 실행 중이어야 합니다.
- **질문 API(`POST /api/chat`)는 `AGENT_LIVE=1`일 때만 실제 Gemini를 호출합니다.** 기본은 꺼져 있고, 이때 질문 API는 `503 agent_live_disabled`를 돌려줍니다.
  목록·상세·세션 API는 Gemini를 부르지 않으므로 항상 쓸 수 있습니다.
  - PowerShell에서 켜기: `$env:AGENT_LIVE="1"; .venv\Scripts\python -m uvicorn backend.api.app:app --host 127.0.0.1 --port 8200`
  - 무료 등급 호출 상한(`AGENT_CALL_BUDGET`)이 있으므로 화면 개발 중에는 꺼 두고 목록·상세 API로 작업하는 것을 권장합니다.

## 세션 (`X-Session-Id` 헤더)

1. 화면을 열 때 `POST /api/sessions`로 세션을 만들고 받은 `session_id`를 **메모리(React state)에만** 보관합니다.
2. 이후 요청마다 헤더 `X-Session-Id: <session_id>`를 붙입니다. URL·쿼리에 넣지 마세요(서버는 헤더로만 받습니다).
3. 세션은 마지막 사용 후 2시간 지나면 만료됩니다. `404 session_not_found`를 받으면 새 세션을 만들고 사용자 조건을 다시 보내세요.
4. 화면을 닫거나 "조건 지우기"를 할 때 `DELETE /api/sessions`로 지울 수 있습니다.

- 세션에는 대화 기록과 사용자 조건(학과·학년 등)이 서버 메모리에만 있습니다. DB·파일·로그에 저장하지 않습니다.
- 한 세션의 정보는 그 세션 ID로만 조회됩니다. 세션 ID는 추측할 수 없는 43자 무작위 값입니다.
- 서버 전체 세션은 최대 200개입니다. 가득 차면 `503 session_limit`.
- 이름·학번·연락처는 받지 않습니다(입력란을 만들지 마세요).

## 오류 응답 형식 (모든 API 공통)

```json
{
  "error": {
    "code": "invalid_request",
    "message": "입력값이 올바르지 않습니다.",
    "details": [{"loc": "body.profile_form.gpa", "msg": "Input should be less than or equal to 4.5"}]
  }
}
```

- `code`로 분기하고 `message`는 사용자에게 그대로 보여 줘도 되는 한국어 문장입니다.
- `details`는 입력 오류일 때만 있습니다. 보안상 입력값 자체는 되돌려 주지 않습니다.

| HTTP | code | 의미 / 화면 처리 |
|---|---|---|
| 400 | `session_required` | `X-Session-Id` 헤더 없음 → 세션 생성 후 재시도 |
| 400 | `invalid_json` | 본문이 UTF-8 JSON이 아님 |
| 404 | `session_not_found` | 세션 없음·만료·형식 오류 → 새 세션 생성, 조건 다시 전송 |
| 404 | `notice_not_found` | 공지 없음 |
| 404 | `not_found` | 없는 경로 |
| 405 | `method_not_allowed` | 허용되지 않는 메서드 |
| 409 | `session_busy` | 같은 세션의 질문을 처리 중(질문 중에는 전송 버튼·조건 저장을 막으세요) |
| 422 | `invalid_request` | 입력 검증 실패(`details` 참고) |
| 422 | `message_too_long` | 질문 500자 초과 |
| 429 | `too_many_requests` | 서버가 다른 질문 2개를 처리 중 → 잠시 후 재시도 |
| 500 | `internal_error` | 서버 내부 오류(상세 내용은 노출하지 않음) |
| 503 | `agent_live_disabled` | 실제 AI 호출이 꺼져 있음(`AGENT_LIVE`) |
| 503 | `quota_exhausted` | Gemini 하루 사용량 소진 |
| 503 | `call_budget_exceeded` | 설정된 AI 호출 상한 도달 |
| 503 | `session_limit` | 세션 수 상한 도달 |

## API 목록

| 메서드 | 경로 | 세션 헤더 | Gemini | 설명 |
|---|---|---|---|---|
| GET | `/api/health` | - | 없음 | 서버·DB 상태, 기준 시각, AI 호출 활성 여부·사용량 |
| GET | `/api/meta` | - | 없음 | 분류·모집 상태·사용자 조건 항목(폼 구성용) |
| POST | `/api/sessions` | - | 없음 | 세션 생성 |
| DELETE | `/api/sessions` | 필수 | 없음 | 세션·사용자 조건 삭제 |
| GET | `/api/sessions/profile` | 필수 | 없음 | 내 사용자 조건 조회 |
| PUT | `/api/sessions/profile` | 필수 | 없음 | 사용자 조건 저장(통째로 교체) |
| POST | `/api/chat` | 필수 | **있음** | 자연어 질문 → Agent 답변·카드·도구 호출 과정 |
| GET | `/api/notices` | 선택 | 없음 | 공지 목록·필터(세션이 있으면 지원 판정 포함) |
| GET | `/api/notices/{notice_id}` | 선택 | 없음 | 공지 상세 카드 |

---

### GET /api/health

```json
{
  "status": "ok",
  "api_version": "api-v1",
  "db": "ok",
  "reference": {"reference_time": "2026-12-28 12:00", "timezone": "Asia/Seoul", "demo_mode": true,
                "label": "기준 시각 2026-12-28 12:00 (Asia/Seoul, 시연용 고정 시각)"},
  "enabled_sources": ["mock_site"],
  "agent": {"live": false, "model": "gemini-3.5-flash-lite", "api_key_configured": true,
            "call_budget": {"used_total": 45, "total": 80}},
  "sessions": {"active": 0, "max": 200, "ttl_seconds": 7200}
}
```

- DB에 연결할 수 없으면 `status: "degraded"`, `db: "error"`(HTTP 200).
- `agent.live`가 `false`이면 채팅 입력창에 "AI 호출 꺼짐" 안내를 표시하세요. API 키 값은 어떤 응답에도 나오지 않습니다.

### GET /api/meta

```json
{
  "categories": ["공모전", "장학", "비교과", "취업", "교육", "기타"],
  "statuses": [{"code": "open", "label": "모집 중"}, {"code": "upcoming", "label": "모집 예정"},
               {"code": "closed", "label": "마감"}, {"code": "rolling", "label": "상시 모집"},
               {"code": "unknown_period", "label": "기간 미확인"}],
  "default_statuses": ["open", "rolling", "unknown_period"],
  "profile_fields": [{"name": "department", "label": "학과"}, {"name": "year", "label": "학년"},
                     {"name": "enrollment", "label": "재학 상태"}, {"name": "degree", "label": "학위 과정"},
                     {"name": "school_member", "label": "본교 소속 여부"}, {"name": "interests", "label": "관심 분야"},
                     {"name": "gpa", "label": "직전 학기 평점"}, {"name": "language_scores", "label": "어학 성적"},
                     {"name": "graduation", "label": "졸업(예정) 시기"}],
  "profile_options": {"enrollment": ["재학", "휴학", "졸업"], "degree": ["학부", "대학원"],
                      "year": {"min": 1, "max": 6}, "gpa": {"min": 0, "max": 4.5}, "graduation": "YYYY-MM"},
  "school_names": ["가상대학교", "본교"],
  "department_table_note": "가상 데이터용 학과군 표(실제 학교 학과 분류 아님)",
  "limits": {"message_max_chars": 500, "list_max_limit": 50, "recommendations_max": 10},
  "reference": {"reference_time": "2026-12-28 12:00", "timezone": "Asia/Seoul", "demo_mode": true, "label": "..."}
}
```

(라벨 문구는 실제 응답 기준입니다. `statuses` 순서·문구는 서버 값을 그대로 쓰세요.)

### POST /api/sessions → 201

```json
{"session_id": "q3V0...(43자)", "ttl_seconds": 7200}
```

### DELETE /api/sessions → 204 (본문 없음)

### GET /api/sessions/profile

```json
{"profile": {"department": "컴퓨터공학과", "year": 3, "enrollment": "재학", "degree": "학부", "school_member": true},
 "provided_fields": ["department", "year", "enrollment", "degree", "school_member"]}
```

### PUT /api/sessions/profile

요청 본문은 사용자 조건 전체입니다(보내지 않은 항목은 "모름"으로 지워집니다). `{}`를 보내면 조건을 모두 지웁니다.

```json
{
  "department": "컴퓨터공학과",
  "year": 3,
  "enrollment": "재학",
  "degree": "학부",
  "school_member": true,
  "interests": ["AI"],
  "gpa": 3.8,
  "language_scores": [{"test": "TOEIC", "score": 850}],
  "graduation": "2028-02"
}
```

| 항목 | 형식 | 비고 |
|---|---|---|
| department | 문자열 2~40자 | 학과명 |
| year | 정수 1~6 | 학년 |
| enrollment | `재학`·`휴학`·`졸업` | |
| degree | `학부`·`대학원` | |
| school_member | true/false | **본교(가상대학교) 소속 여부. 사용자가 직접 선택해야 하며 기본값을 true로 두지 마세요** |
| interests | 문자열 배열(최대 8) | |
| gpa | 0~4.5 | |
| language_scores | `{test, score}` 배열(최대 4) | |
| graduation | `YYYY-MM` | 졸업(예정) 시기 |

- 모든 항목은 선택입니다. 입력하지 않은 값은 추측하지 않으므로 해당 조건은 "판단 불가"로 나옵니다.
- 정의되지 않은 항목을 보내면 `422 invalid_request`.
- 질문 처리 중이면 `409 session_busy`.

### POST /api/chat

요청:

```json
{
  "message": "12월에 신청할 수 있는 AI 공모전 찾아줘",
  "profile_form": {"department": "컴퓨터공학과", "year": 3, "enrollment": "재학", "degree": "학부", "school_member": true}
}
```

- `message`: 1~500자. `profile_form`은 선택이며, 보내면 세션의 조건에 **합쳐집니다**(보낸 항목만 덮어씀).
- 처리에 최대 약 60초 걸릴 수 있습니다. 로딩 표시를 하고 같은 세션에서 다시 보내지 마세요(`409`).

응답(200, 가짜 LLM으로 만든 예시이며 구조는 실제와 같습니다):

```json
{
  "api_version": "api-v1",
  "status": "ok",
  "message": "검색 결과 1건을 모두 표시합니다.\n12월에 신청할 수 있는 AI 공모전 1건을 찾았습니다.",
  "cards": [ { "...": "아래 '공지 카드' 참고" } ],
  "follow_up_questions": [],
  "reference": {"reference_time": "2026-12-28 12:00", "timezone": "Asia/Seoul", "demo_mode": true,
                "label": "기준 시각 2026-12-28 12:00 (Asia/Seoul, 시연용 고정 시각)"},
  "coverage": {"total_matched": 1, "shown": 1, "complete": true},
  "trace": [
    {"step": 1, "type": "llm", "status": "ok", "finish_reason": "STOP", "requested": ["search_notices"],
     "forced_final": false, "input_tokens": 1681, "output_tokens": 43, "duration_ms": 1500},
    {"step": 2, "type": "tool", "name": "search_notices",
     "args": {"keywords": "AI", "categories": ["공모전"], "open_from": "2026-12-01", "open_to": "2026-12-31",
              "exclude_ineligible": false, "limit": 10},
     "status": "ok", "summary": {"total_matched": 1, "returned": 1, "notice_ids": ["mock_site:1001"]}, "duration_ms": 78},
    {"step": 3, "type": "llm", "status": "ok", "finish_reason": "STOP", "requested": ["check_eligibility"],
     "forced_final": false, "input_tokens": 2400, "output_tokens": 30, "duration_ms": 1200},
    {"step": 4, "type": "tool", "name": "check_eligibility", "args": {"notice_id": "mock_site:1001"},
     "status": "ok", "summary": {"notice_id": "mock_site:1001", "verdict": "eligible", "reliable": true}, "duration_ms": 140},
    {"step": 5, "type": "llm", "status": "ok", "finish_reason": "STOP", "requested": ["final_answer"],
     "forced_final": false, "input_tokens": 3000, "output_tokens": 200, "duration_ms": 2000},
    {"step": 6, "type": "final", "status": "ok", "recommended": ["mock_site:1001"], "dropped_notice_ids": [],
     "removed_sentences": 0}
  ],
  "usage": {"llm_calls": 3, "tool_calls": 2, "input_tokens": 7081, "output_tokens": 273},
  "grounding": {"dropped_notice_ids": [], "removed_sentences": []},
  "profile_fields": ["department", "year", "enrollment", "degree", "school_member"],
  "model": "gemini-3.5-flash-lite",
  "prompt_version": "agent-v3"
}
```

| 필드 | 화면 사용 |
|---|---|
| `status` | `ok`가 아니면(`limit`·`timeout`·`llm_error`) `message`에 안내 문장이 들어 있고 `cards`는 빈 배열입니다(HTTP 200). |
| `message` | 답변 문장. 첫 줄은 시스템이 만든 건수 안내("검색 결과 N건 중 M건을 표시합니다." — 여러 번 검색했으면 "검색·조회로 확인한 공지 N건 중 M건을 표시합니다.")입니다. 줄바꿈(`\n`)을 유지해 표시하세요. AI 문장이 지원 가능 여부를 단정해 지워진 경우 시스템 안내 "지원 가능 여부는 각 공지 카드의 판정(규칙 엔진 결과)을 확인해 주세요."가 붙습니다. |
| `cards` | 추천 공지(최대 10개). 기간·서류·판정·링크는 모두 도구 결과로 **코드가 채운 값**입니다. |
| `follow_up_questions` | 판정에 필요한 추가 질문(최대 3개). 버튼·안내로 표시. |
| `coverage` | 마지막 검색의 전체 건수(`total_matched`)와 표시 건수(`shown`). `complete: false`면 "일부만 표시" 표시. 검색이 없었으면 `null`. |
| `trace` | 도구 호출 과정(시연용 시각화). `type`: `llm`(AI 판단 단계)·`tool`(실행한 도구)·`final`. 사용자 조건 값은 들어 있지 않습니다(`set_user_profile`은 항목 이름만). |
| `grounding` | 근거 검증 결과. `removed_sentences`는 지워진 AI 문장과 사유(판정 단정·도구 결과에 없는 숫자·일부 표시인데 전체라고 함·검색 결과에 없는 공지 언급). |
| `usage` | 이 질문의 AI 호출·도구 호출·토큰 수 |

trace의 `tool.name` 값: `search_notices`(공지 검색), `get_notice_detail`(공지 상세), `check_eligibility`(지원 판정), `set_user_profile`(대화에서 말한 조건 저장).
도구 오류는 `status: "error"`, `summary.error`에 코드(`search_retry_limit` 등)가 들어갑니다.

### GET /api/notices

쿼리 파라미터(모두 선택, 배열은 같은 이름을 반복: `?categories=공모전&categories=장학`):

| 파라미터 | 설명 |
|---|---|
| `keywords` | 제목·요약·본문에서 찾을 낱말(공백 구분, 50자 이내, 모든 낱말 포함. 제목 일치가 가장 앞에 온다). 기본 동의어(AI·인공지능, 공모전·경진대회 등)도 함께 찾는다. 띄어쓰기 차이('코딩테스트'↔'코딩 테스트')는 같은 말로 보고, 영문·한글이 붙은 말('AI공모전')과 동의어 낱말로 끝나는 합성어는 나눠 모두 찾는다. 뜻이 다른 낱말 속 글자('공모주'의 공모)는 일치로 보지 않는다 |
| `categories` | `공모전`·`장학`·`비교과`·`취업`·`교육`·`기타`. 분류는 수집한 사이트 분류이며, 아직 분석하지 않은 공지(`analysis_state: missing`)도 사이트 분류로 거른다(허용 분류가 아니면 `기타`) |
| `status` | `open`·`upcoming`·`closed`·`rolling`·`unknown_period`. 비우면 기본 `open`·`rolling`·`unknown_period` |
| `open_from`, `open_to` | **이 기간에 신청할 수 있는** 공지(신청 기간이 겹침) |
| `deadline_from`, `deadline_to` | **이 기간에 마감하는** 공지 |
| `exclude_ineligible` | true면 "지원 불가"가 확실한 공지만 뺌(세션 조건 필요, 판단 불가는 남김) |
| `limit` | 1~50, 기본 20 |

- 기간 조건만 주고 `status`를 비우면 기간과 기준 시각으로 거릅니다: 미래 기간은 모집 예정 공지도 포함하고, 이미 마감된 공지는 범위 전체가 과거일 때만 포함합니다.
- 세션 헤더가 있으면 각 행에 `eligibility`(`eligible`·`ineligible`·`unknown`)가 붙습니다.

응답:

```json
{
  "reference_time": "2026-12-28 12:00",
  "demo_mode": true,
  "mock_data": true,
  "mock_notice": "가상 데이터: 개발·시연용으로 창작한 공지",
  "searched_statuses": ["open", "rolling", "unknown_period"],
  "total_matched": 3,
  "returned": 3,
  "results": [
    {"notice_id": "mock_site:1004", "title": "[가상] 친환경 캠퍼스 슬로건 공모", "category": "공모전", "is_mock": true,
     "analysis_state": "fresh", "status": "open", "status_label": "모집 중", "apply_start": "2026-12-14",
     "apply_end": "2026-12-31", "end_time": "23:59", "end_time_specified": true, "days_left": 3,
     "eligibility": "eligible"}
  ],
  "not_included": {"status": 4}
}
```

- `not_included`: 조건 때문에 빠진 공지 수(사유별). `eligibility_note`: 세션 조건이 없어 판정하지 않았을 때 안내.
- `analysis_state`: `fresh`(최신 분석)·`stale`(원문·첨부 변경 후 미갱신)·`failed`(분석 실패)·`missing`(분석 없음). `fresh`가 아니면 "원문 확인 필요"를 표시하세요.
- `end_time_specified: false`이면 원문에 마감 시각이 없어 당일 23:59:59까지로 계산한 것입니다("마감 시각 미기재" 표시).

### GET /api/notices/{notice_id}

`notice_id`는 목록의 값(`mock_site:1001`) 또는 숫자 ID(`1001`). 응답: `{"reference": {...}, "card": {공지 카드}}`

## 공지 카드 (cards[], card)

```json
{
  "notice_id": "mock_site:1001",
  "title": "[가상] 제3회 캠퍼스 AI 아이디어 공모전 참가자 모집",
  "url": "http://localhost:8100/notices/1001",
  "is_mock": true,
  "mock_label": "가상 데이터: 개발·시연용으로 창작한 공지",
  "category": "공모전",
  "analysis_state": "fresh",
  "period": {"status": "open", "status_label": "모집 중", "status_note": null, "apply_start": "2026-12-01",
             "apply_end": "2027-01-09", "end_time": "17:00", "end_time_specified": true, "days_left": 12},
  "eligibility": {
    "verdict": "eligible", "verdict_label": "지원 가능", "reliable": true,
    "personal_verdict": "eligible", "personal_verdict_label": "지원 가능",
    "team_status": "none", "team_status_label": "팀 구성 필수 아님", "team_requirements": [],
    "checks": [
      {"condition": "본교 소속", "result": "pass", "reason": "본교 소속이라고 밝힘", "user_value": "본교", "source": "body"},
      {"condition": "재학 상태: 재학 (제외: 휴학)", "result": "pass", "reason": "재학생 포함", "user_value": "재학", "source": "body"},
      {"condition": "학위 과정: 학부", "result": "pass", "reason": "대상 과정", "user_value": "학부", "source": "body"}
    ],
    "missing_info": [], "preferences": [], "limits": [], "notes": [], "engine_version": "elig-r3"
  },
  "required_documents": {"status": "confirmed", "none_required": false,
                         "items": ["참가신청서(첨부 양식)", "아이디어 기획서(5쪽 이내, PDF)", "개인정보 수집·이용 동의서"],
                         "reason": null},
  "apply_method": "제출 서류를 이메일로 제출",
  "capacity": null,
  "unknowns": [],
  "reason": "AI 아이디어를 주제로 한 공모전입니다."
}
```

| 필드 | 화면 표시 |
|---|---|
| `url` | "원문 보기" 링크(가상 공지 서버) |
| `period` | 신청 기간·마감 시각·남은 일수. `status_label`을 배지로 |
| `eligibility.verdict_label` | 최종 판정(지원 가능·지원 불가·판단 불가). **AI 문장이 아니라 이 값을 판정으로 표시** |
| `eligibility.checks` | 개인 지원 자격 항목별 결과(`pass`·`fail`·`unknown`) |
| `eligibility.team_status_label`, `team_requirements` | 팀 구성 요건(개인 자격과 **따로** 표시). `result`: `pass`·`unconfirmed` |
| `eligibility.missing_info` | 판정에 필요한데 모르는 정보(예: "학년", "팀 구성 요건") |
| `eligibility.limits` | 판정을 단정하지 못한 사유(첨부 분석 실패·오래된 분석 등) |
| `eligibility.preferences` | 우대 조건(판정에 쓰지 않음) |
| `required_documents.status` | `confirmed`·`partial`(일부만 확인)·`unknown`. `partial`이면 "추가 서류가 있을 수 있음, 원문 확인" 표시 |
| `unknowns` | 확인하지 못한 항목과 사유 목록 |
| `reason` | AI가 쓴 추천 이유(상세 API에서는 `null`) |

### 판정 예시: 팀 구성 필수 공지(1002)

개인 자격은 충족하지만 팀 구성 요건을 확인하지 못해 최종 판정은 "판단 불가"입니다.

```json
{
  "verdict": "unknown", "verdict_label": "판단 불가",
  "personal_verdict": "eligible",
  "team_status": "unconfirmed", "team_status_label": "팀 구성 요건 미확인(신청 전 확인 필요)",
  "team_requirements": [
    {"condition": "팀원 전원이 본교 소속이어야 함", "result": "unconfirmed", "reason": "필수 팀 구성 요건을 확인하지 못함: 팀원 전원이 본교 소속이어야 함"},
    {"condition": "2~3명 팀 구성 필요", "result": "unconfirmed", "reason": "필수 팀 구성 요건을 확인하지 못함: 2~3명 팀 구성 필요"},
    {"condition": "팀원 중 1명 이상 2학년 이상", "result": "pass", "reason": "본인이 3학년이므로 충족 가능"}
  ],
  "missing_info": ["팀 구성 요건"]
}
```

### 판정 예시: 손상 첨부 공지(1009)

```json
{
  "required_documents": {"status": "partial", "none_required": false, "items": ["신청서 (신청서.hwpx 양식)"],
                         "reason": "첨부 분석 실패·불완전: 지원기준.pdf"},
  "eligibility": {"verdict": "unknown", "verdict_label": "판단 불가",
                  "limits": ["지원 자격 확인 상태: unknown — 첨부 분석 실패·불완전: 지원기준.pdf",
                             "분석 실패·불완전·미지원 첨부: 지원기준.pdf", "지원 자격 정보가 없음"]},
  "unknowns": [{"field": "지원 자격", "reason": "첨부 분석 실패·불완전: 지원기준.pdf"},
               {"field": "제출 서류", "reason": "첨부 분석 실패·불완전: 지원기준.pdf"}]
}
```

## 화면 구현 시 지켜야 할 점

- 판정·기간·서류·링크는 카드 값을 그대로 표시하고, AI 문장(`message`·`reason`)으로 판정을 바꾸지 마세요.
- "판단 불가"는 숨기지 말고 사유(`missing_info`·`limits`·`unknowns`)와 함께 표시하세요.
- 대리 신청·제출·이메일 발송 버튼은 만들지 않습니다. 원문 링크로 안내합니다.
- 세션 ID·사용자 조건을 localStorage·쿠키·URL에 저장하지 마세요(세션 메모리 원칙).
