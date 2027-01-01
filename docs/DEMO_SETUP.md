# 시연용 통합 브랜치 실행 안내 (integration/demo)

`integration/demo`는 백엔드 최신(`feature/search-intent`)과 프론트엔드(`feature/frontend-notify`)를 합친 **시연 전용 브랜치**입니다.
main 병합 전이라도 이 브랜치 하나로 전체 서비스를 실행할 수 있습니다. 이 브랜치에 직접 기능을 개발하지 말고, 수정은 각 기능 브랜치에서 합니다.

- 모든 공지는 직접 만든 **가상 데이터**입니다. 실제 학교 홈페이지는 수집하지 않습니다.
- 기준 시각은 시연용으로 **2026-12-28 12:00(Asia/Seoul) 고정**입니다(`SERVICE_CLOCK=demo`).

| 구성 | 주소 | 비고 |
|---|---|---|
| 화면(React + Vite) | http://127.0.0.1:5273 | `/api` 요청을 8200으로 넘김 |
| 서비스 API(FastAPI) | http://127.0.0.1:8200 | 시연 DB 사용, AI 검색은 `AGENT_LIVE=1`일 때만 |
| 가상 공지 서버 | http://127.0.0.1:8100 | 첨부 원본 링크·수집 시연용(`MOCK_SCENARIO=day2`) |
| PostgreSQL 17(Docker) | 127.0.0.1:5432 | 컴퓨터 밖에서는 접속 불가 |

## 1. 준비물

- Git, Docker Desktop, Python 3.12, Node.js 20 이상(확인한 버전: Node 24.15 / npm 11.12)
- Windows PowerShell 기준입니다. 포트 5273·8100·8200·5432가 비어 있어야 합니다.
- Gemini API 키(무료 등급)는 **AI 검색을 시연할 때와 데이터를 직접 만들 때만** 필요합니다.

## 2. 브랜치 받기

```powershell
git clone https://github.com/comts224/contest-agent.git
cd contest-agent
git switch integration/demo
# 이미 받아 둔 저장소라면: git fetch origin; git switch integration/demo; git pull
```

## 3. 패키지 설치

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r backend\requirements.txt -r mock_site\requirements-dev.txt
cd frontend; npm ci; cd ..
```

`npm ci`는 `package-lock.json`의 버전 그대로 설치합니다(`node_modules/`, `dist/`는 Git 제외).

## 4. 환경변수(.env)

```powershell
copy .env.example .env
```

`.env`를 열어 아래만 바꿉니다. **`.env`는 절대 커밋하지 않습니다**(Git 제외 대상).

| 항목 | 값 |
|---|---|
| `POSTGRES_PASSWORD` | 본인이 정한 비밀번호 |
| `DATABASE_URL`, `TEST_DATABASE_URL` | 주소 안의 `change_me_local_only`를 위 비밀번호로 변경(주소는 `127.0.0.1` 유지) |
| `GEMINI_API_KEY` | AI 검색·데이터 생성 시에만. 무료 등급 키(유료·결제 설정 금지) |
| `GEMINI_CALL_BUDGET=150`, `AGENT_CALL_BUDGET=200`, `GEMINI_MIN_INTERVAL=5.0` | 권장(무료 할당량 RPM 15·RPD 500 안에서 여유) |

`AGENT_LIVE`는 `.env`에 두지 않고 실행할 때만 켭니다(아래 6번).

## 5. DB와 시연 데이터 준비

```powershell
docker compose up -d postgres          # compose 프로젝트 이름은 contest-agent로 고정
.venv\Scripts\python -m alembic upgrade head   # 개발 DB(contest_agent) 테이블 생성
```

> `docker compose down -v`는 DB 데이터를 지우므로 사용하지 않습니다.

시연 DB(`contest_agent_demo`)를 준비하는 방법은 두 가지입니다.

### 방법 A (권장, Gemini 호출 없음) — 받은 시연 DB 복원

팀원에게 `contest-agent-demo-data.zip`을 받아 풉니다(GitHub에는 없음, 직접 전달).

| 파일 | 내용 |
|---|---|
| `contest_agent_demo.dump` | 시연 DB 덤프(0004, 공지 32·분석 32·변경 기록 4·갱신 기록 4) |
| `storage_demo_attachments.zip` | 시연 DB가 가리키는 첨부 14개(저장소 `mock_site/data`의 가상 첨부와 같은 파일) |
| `README.txt`, `SHA256SUMS.txt` | 복원 요약, 파일 해시(`Get-FileHash <파일>`로 비교) |

가상 데이터만 들어 있고 API 키·비밀번호·`.env`·Gemini 호출 기록은 없습니다. `contest_agent_demo.dump`와 `storage_demo_attachments.zip`을
프로젝트 폴더에 복사한 뒤 실행합니다(두 파일은 `.gitignore`에 있어 커밋되지 않습니다).

```powershell
docker compose cp contest_agent_demo.dump postgres:/tmp/demo.dump
docker compose exec -T postgres createdb -U contest_agent contest_agent_demo
docker compose exec -T postgres pg_restore -U contest_agent -d contest_agent_demo --no-owner /tmp/demo.dump
docker compose exec -T postgres rm /tmp/demo.dump
```

파일을 컨테이너에 복사한 뒤 복원하므로 PowerShell 버전과 관계없이 동작합니다. 이미 `contest_agent_demo`가 있으면 `createdb`가 실패하니,
기존 시연 DB를 계속 쓸지 먼저 확인하세요(지우는 명령은 안내하지 않습니다).

첨부 저장본은 화면 시연에는 필요 없지만(첨부는 가상 서버의 원본 링크로 엶), 통합 갱신·재파싱까지 하려면 풀어 둡니다.

```powershell
Expand-Archive storage_demo_attachments.zip -DestinationPath storage_demo   # → storage_demo\attachments\<sha256>.pdf
```

복원 확인: 6번처럼 서버를 띄운 뒤 http://127.0.0.1:8200/api/health 가 `"db":"ok"`이고, 화면의 '새 소식'에 9건이 보이면 정상입니다.

### 방법 B — 직접 만들기(Gemini 약 35~40회, 본인 무료 키)

```powershell
# 1) 가상 서버(기본 시나리오)를 띄운 창을 하나 둡니다
.venv\Scripts\python -m uvicorn mock_site.app:app --port 8100
# 2) 다른 창에서 개발 DB 채우기: 수집(약 1분) → 첨부 텍스트 추출 → 구조화 추출(공지 30건, Gemini)
.venv\Scripts\python -m backend.collector.run --source mock_site
.venv\Scripts\python -m backend.parser.run
.venv\Scripts\python -m backend.extractor.run --dry-run     # 대상·예상 호출 수 확인
.venv\Scripts\python -m backend.extractor.run --live
# 3) 시연 DB 만들기(개발 DB 복사, 8200 서버가 켜져 있으면 안 됨) → 최신 스키마 → 변경 감지 기준점
.venv\Scripts\python -m tools.demo_db create --yes
.venv\Scripts\python -m tools.demo_db run alembic upgrade head
.venv\Scripts\python -m tools.demo_db run backend.refresh.run --baseline
# 4) 가상 서버를 day2 시나리오로 다시 띄운 뒤(1번 창 종료 후) 통합 갱신: 변경·신규 감지 + 새 공지 분석(Gemini 최대 5회)
$env:MOCK_SCENARIO="day2"; .venv\Scripts\python -m uvicorn mock_site.app:app --port 8100
.venv\Scripts\python -m tools.demo_db run backend.refresh.run --source mock_site --live
```

결과가 시연 DB 기준 공지 32건, 새 소식 9건(신규 2·변경 2·마감 임박 5) 근처면 정상입니다(모델 응답에 따라 분석 내용은 조금 다를 수 있음).

## 6. 서버 실행(창 3개)

```powershell
# 창 1: 가상 공지 서버(day2)
$env:MOCK_SCENARIO="day2"; .venv\Scripts\python -m uvicorn mock_site.app:app --host 127.0.0.1 --port 8100
# 창 2: 서비스 API(시연 DB). AI 검색까지 시연할 때만 AGENT_LIVE=1
$env:AGENT_LIVE="1"; .venv\Scripts\python -m tools.demo_db run uvicorn backend.api.app:app --host 127.0.0.1 --port 8200
# 창 3: 화면
cd frontend; npm run dev
```

브라우저에서 http://127.0.0.1:5273 을 엽니다. 종료는 각 창에서 Ctrl+C, DB는 `docker compose stop postgres`.

- AI 검색을 켜지 않으면(`AGENT_LIVE` 없음) 화면에 'AI 검색이 꺼져 있다'는 안내가 나오고 나머지 기능은 그대로 동작합니다.
- AI 질문 1개당 Gemini 요청 2~4회입니다. 시연 중에는 한 사람만 질문하고, 통합 갱신(`refresh --live`)과 동시에 돌리지 않습니다.

## 7. 시연 시나리오(시연 DB 기준)

1. **첫 화면**: 상단의 '기준 시각 2026-12-28 12:00(시연용 고정)'과 가상 데이터 표시, 모집 중 공지 목록(16건)을 보여 줍니다.
2. **검색·필터**: 분류(장학·공모전 등), 상태, '신청 가능 기간'과 '마감 기간'을 바꿔 가며 목록이 바뀌는 것을 보여 줍니다.
3. **내 조건**: 예) 재학·3학년·컴퓨터공학과·본교 소속·평점 3.8 입력 → 목록에 지원 가능(5)·불가(3)·판단 불가(8) 판정이 붙고,
   '지원 불가 숨기기'로 불가 공지가 빠집니다. 판정은 AI가 아니라 규칙 엔진 결과입니다.
4. **상세·첨부(분석 실패 명시)**: '[가상] 지역인재 생활비 장학금 신청 안내'(1009) → 첨부 `지원기준.pdf`가 '분석 실패'로 표시되고,
   지원 자격·제출 서류를 추측하지 않고 판단 불가로 남깁니다. 첨부 이름을 누르면 가상 서버의 원본 파일이 열립니다.
5. **새 소식(맞춤 알림)**: 신규 2건(1033 생성형 AI 해커톤·1034 대학원생 논문 공모), 변경 2건(1001 신청 마감 1/9→1/16 연장과 공고문 변경,
   1006 '휴학생도 참가 가능'·'기여 계획서' 추가), 마감 임박 5건(D-1~D-3). '모두 읽음'으로 안 읽음 표시가 사라집니다.
6. **캘린더**: 마감 임박 공지 상세에서 'Google 캘린더에 추가' 또는 'ICS 받기'. 원문에 시각이 없으면 종일 일정이며,
   추가한 일정은 공지가 바뀌어도 자동 갱신되지 않는다는 안내가 함께 나옵니다.
7. **AI 검색(AGENT_LIVE=1일 때)**: 예) "1월에 신청할 수 있는 공모전 알려줘", "저는 컴퓨터공학과 3학년인데 장학금 알려줘",
   "AI 관련 공모전만 알려줘". 답변 첫 줄의 전체·표시 건수, 카드의 판정·기간(코드가 채움), 'AI가 확인한 과정' 단계를 보여 줍니다.
   말한 조건(학과·학년)은 '내 조건'에 자동으로 들어갑니다.

## 8. 문제 해결

| 증상 | 확인 |
|---|---|
| 화면에 '서버에 연결할 수 없습니다' | 창 2(8200)가 실행 중인지, `.env`의 DB 비밀번호가 맞는지 |
| 새 소식이 비어 있음·오류 | 시연 DB로 실행했는지(`tools.demo_db run ...`), 시연 DB에 0004가 적용됐는지 |
| 첨부 링크가 열리지 않음 | 창 1(8100) 가상 서버가 `MOCK_SCENARIO=day2`로 실행 중인지 |
| `contest_agent_demo이(가) 없습니다` | 5번의 방법 A 또는 B로 시연 DB를 먼저 준비 |
| AI 검색이 꺼져 있다는 안내 | 창 2를 `AGENT_LIVE=1`로 다시 실행, `.env`의 `GEMINI_API_KEY` 확인 |
| 포트 사용 중 | 다른 프로그램이 5273·8100·8200·5432를 쓰는지 확인(다른 프로젝트 서버는 끄지 말고 포트를 비워 둔 상태에서 실행) |

## 9. 알려진 한계

- 시연 DB에는 초기화 기능이 없습니다. 같은 시연을 반복할 때는 통합 갱신을 다시 돌리지 말고 화면만 사용합니다.
- 중요 변경은 신청 기간·마감 시각·지원 자격·제출 서류·모집 인원·첨부·모집 취소 표시만 감지합니다(제목·문구 수정 제외).
- 프론트엔드 자동 테스트는 없습니다(빌드와 API 호출만 확인).
- AI 검색은 무료 등급이라 Google 서버 사정(503)으로 가끔 재시도·실패할 수 있습니다. 실패하면 확인되지 않은 정보는 보여 주지 않습니다.
