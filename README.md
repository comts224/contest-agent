# contest-agent

교내 공지 탐색·지원 준비 AI Agent (전북대학교 AI Agent 활용 문제해결 경진대회 출품 예정).

> 현재 단계: **가상 공지 서버** 구축. 실제 학교 홈페이지는 허락 전까지 수집하지 않는다.

> 시연용 통합 브랜치(`integration/demo`)의 처음부터 실행·시연 방법은 [`docs/DEMO_SETUP.md`](docs/DEMO_SETUP.md)를 보세요.

## 개발 환경

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r mock_site\requirements-dev.txt
```

## 가상 공지 서버 (포트 8100)

```powershell
# 로컬 실행
.venv\Scripts\python -m uvicorn mock_site.app:app --port 8100 --reload

# 변경 시나리오(수정 2건·신규 2건·목록 제외 1건)
$env:MOCK_SCENARIO="updated"; .venv\Scripts\python -m uvicorn mock_site.app:app --port 8100

# Docker (Docker Desktop 실행 필요, compose 프로젝트 이름: contest-agent)
docker compose up -d --build mock_site
docker compose down        # 이 프로젝트의 컨테이너·네트워크만 내림
```

| 경로 | 설명 |
|---|---|
| `/notices?category=&q=&page=` | 목록(10건/페이지), 분류·검색 |
| `/notices/{id}` | 상세 |
| `/files/{id}/{파일명}` | 첨부 다운로드 |
| `/robots.txt`, `/health` | 크롤러 규칙, 상태 확인 |

## 가상 데이터

- 작성 원본: `tools/mock_data/source.py`
  - 데이터 빌드: `.venv\Scripts\python -m tools.mock_data.build`
  - 첨부 생성: `.venv\Scripts\python -m tools.mock_data.attachments` (PDF 8개·HWPX 6개, Windows 맑은 고딕 사용)
- 서버용 공개 데이터: `mock_site/data/notices.json`, `mock_site/data/scenarios/updated.json`, `mock_site/data/files/`
- 평가 전용 정답: `eval/truth/mock_notices_truth.json` (서버·크롤러·서비스·Agent에서 사용 금지)
  - 지원 자격 조건과 평가용 가상 사용자(컴퓨터·AI 관련 학과 3학년 재학생)의 정답 판정(지원 가능/불가/정보 부족)
  - 의도적 손상 첨부 목록(현재 1009번 `지원기준.pdf`, 모집 중 공지)
- 모집 상태 기준일: `REFERENCE_DATE` (기본 2026-12-28). 마감 시각은 Asia/Seoul(+09:00) 기준으로 보존

## PostgreSQL (포트 5432, 127.0.0.1 전용)

```powershell
copy .env.example .env      # 비밀번호를 바꿔 사용 (.env는 커밋 금지)
.venv\Scripts\python -m pip install -r backend\requirements.txt
docker compose up -d postgres
.venv\Scripts\python -m alembic upgrade head
```

- 테이블: `sources`, `notices`, `attachments`, `notice_meta`, `crawl_runs` (`backend/db/models.py`)
- 마이그레이션: `backend/db/migrations/versions/` (스키마 변경은 Alembic으로만)
- 검색·수집 대상 출처: `ENABLED_SOURCES` (기본 `mock_site`)
- 개발 데이터 보존을 위해 `docker compose down -v`는 사용하지 않는다.

## 수집기 (가상 공지 서버 → PostgreSQL)

```powershell
docker compose up -d postgres mock_site      # 또는 uvicorn으로 가상 서버를 8100에 실행
.venv\Scripts\python -m backend.collector.run --source mock_site
```

- 목록 페이지를 끝까지 따라가며 상세·첨부를 HTTP로 수집하고, 개인정보·실행 요소를 제거한 뒤 저장한다.
- 출처는 `ENABLED_SOURCES`에 있어야 한다. 실행 결과는 `crawl_runs`에 기록되고 화면에 요약이 출력된다.
- 종료 코드: 0 성공 / 2 일부 실패(partial) / 1 실패.
- 첨부는 `storage/attachments/`(Git 제외)에 SHA-256 이름으로 저장된다.
- 가상 서버의 robots.txt `Crawl-delay`(기본 1초, `MOCK_CRAWL_DELAY`)를 지키므로 1회 수집에 약 50초 걸린다.
- 주소 설정: `MOCK_SITE_FETCH_BASE`(수집기가 요청할 내부 주소, Docker 안에서는 `http://mock_site:8100`),
  `MOCK_SITE_PUBLIC_BASE`(DB에 저장할 원본 링크, 기본 `http://localhost:8100`).

## 문서 파서 (첨부 PDF·HWPX → 텍스트)

```powershell
.venv\Scripts\python -m alembic upgrade head     # 0002(parser_version) 적용
.venv\Scripts\python -m backend.parser.run       # pending만 파싱
.venv\Scripts\python -m backend.parser.run --retry-failed --retry-partial   # 실패·불완전 재시도
.venv\Scripts\python -m backend.parser.run --outdated    # 파서 버전이 바뀐 첨부 재파싱
.venv\Scripts\python -m backend.parser.run --all         # 전체 재파싱
```

- 상태: `ok`(정상) / `partial`(불완전, 텍스트는 저장하되 불완전 표시) / `failed` / `unsupported`(HWP 등).
- 사유는 `attachments.parse_error`, 파서 버전은 `parser_version`에 기록된다.
- 파일마다 별도 프로세스에서 30초 제한으로 실행하며, 파싱 전 SHA-256으로 저장 파일을 검증한다.

## 구조화 정보 추출 (Gemini → notice_meta)

```powershell
.venv\Scripts\python -m alembic upgrade head                 # 0003(추출 필드) 적용
.venv\Scripts\python -m backend.extractor.run --dry-run      # API 호출 없이 대상·예상 토큰·비용
.venv\Scripts\python -m backend.extractor.run --live         # 실제 호출(분석 없음·오래된 분석만)
.venv\Scripts\python -m backend.extractor.run --live --retry-failed   # failed 재시도
.venv\Scripts\python -m backend.extractor.run --live --outdated       # 모델·프롬프트 버전이 바뀐 공지
.venv\Scripts\python -m backend.extractor.run --live --force --source-id 1013   # 특정 공지만 재분석
.venv\Scripts\python -m eval.extraction.evaluate             # 정답과 비교한 정확도(평가 전용)
.venv\Scripts\python -m eval.extraction.synthetic --dry-run  # 합성 사례(주입·충돌·불완전·정보 없음)
```

- `.env`에 `GEMINI_API_KEY`가 필요하다(커밋 금지). 모델은 `GEMINI_MODEL`(기본 `gemini-3.5-flash-lite`).
- 실제 API 호출은 `--live`를 줄 때만 한다. 실행 1회 요청 상한 `GEMINI_MAX_CALLS_PER_RUN`(기본 40),
  단계 전체 상한 `GEMINI_CALL_BUDGET`(기본 100, `storage/llm_calls.jsonl` 기준).
- 모델 출력은 원문 인용 검증을 통과한 값만 저장한다. 필드별 상태는 `notice_meta.field_status`
  (`confirmed`·`partial`·`conflict`·`unknown`)에 기록된다.
- 실제 API 테스트는 `RUN_LIVE_GEMINI=1`일 때만 실행된다(기본 테스트는 API를 호출하지 않음).

## AI Agent (Gemini Function Calling, 핵심 로직)

```powershell
.venv\Scripts\python -m backend.agent.run --dry-run                       # API 호출 없이 설정·호출 상한 확인
.venv\Scripts\python -m backend.agent.run --live -m "12월에 신청할 수 있는 AI 공모전 찾아줘"
.venv\Scripts\python -m backend.agent.run --live -m "컴퓨터공학과 3학년 학부 재학생이야" -m "지원할 만한 장학금 있어?"
.venv\Scripts\python -m eval.agent.eligibility_eval                       # 지원 판정 엔진 vs 정답(API 호출 없음)
.venv\Scripts\python -m eval.agent.run_queries --dry-run                  # 평가 질의 8개·예상 호출량
```

- 도구 4개(`search_notices`·`get_notice_detail`·`check_eligibility`·`set_user_profile`)와 종료용 `final_answer`.
  DB는 읽기 전용 트랜잭션으로만 조회한다.
- 지원 가능 여부는 규칙 엔진(`backend/agent/eligibility.py`)이 eligible·ineligible·unknown으로 판정한다.
  답변 카드의 기간·서류·판정·원문 링크는 코드가 DB에서 채우고, Gemini는 공지 선택과 안내 문장만 맡는다.
- 기준 시각: `SERVICE_CLOCK=demo`(기본, `REFERENCE_DATE`+`REFERENCE_TIME` = 2026-12-28 12:00) 또는 `real`.
- 호출 상한: 질문당 LLM 6회·도구 8회·60초. API 요청은 실행 1회 `AGENT_MAX_CALLS_PER_RUN`(40),
  Agent 단계 전체 `AGENT_CALL_BUDGET`(80, `storage/agent_calls.jsonl` 기준, 추출 단계와 별도).
- FastAPI 연결·React 화면은 다음 단계에서 구현한다.

## 서비스 API (FastAPI, 포트 8200)

```
.venv\Scripts\python -m uvicorn backend.api.app:app --host 127.0.0.1 --port 8200
```

- React 화면용 API. 명세(요청·응답 예시, 오류 형식): [docs/API.md](docs/API.md), 자동 문서: http://127.0.0.1:8200/api/docs
- 공지 목록·상세·세션 API는 Gemini를 부르지 않는다. 질문 API(`POST /api/chat`)는 `AGENT_LIVE=1`일 때만 실제 호출한다(기본 꺼짐).
- 세션은 `X-Session-Id` 헤더, 서버 메모리에만 보관(2시간 만료). 사용자 조건은 DB·로그에 저장하지 않는다.

## 테스트

```powershell
.venv\Scripts\python -m pytest
```

- DB 테스트는 `TEST_DATABASE_URL`(이름이 `_test`로 끝나는 별도 DB)만 사용한다. 없으면 자동 생성한다.
- 테스트 DB가 설정되지 않았거나 PostgreSQL이 꺼져 있으면 DB 테스트는 건너뛴다.
  테스트 DB가 개발 DB와 같으면 DB 테스트를 중단하고 오류로 보고한다.
- 수집기 테스트는 가상 서버를 임시 포트로 직접 띄우고(Crawl-delay 0) 테스트 DB에서만 실행한다.
