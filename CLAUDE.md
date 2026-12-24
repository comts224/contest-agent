# CLAUDE.md

전북대학교 AI Agent 활용 문제해결 경진대회 출품 프로젝트.
학생이 자연어로 교내 공지를 찾고 지원 자격·필요 서류를 확인하도록 돕는 AI Agent.

이 문서에는 **팀이 확정한 결정과 개발 규칙만** 적는다. 미확정 사항은 적지 않는다.

## 확정된 기술 스택

- Frontend: React + Vite
- Backend: Python + FastAPI
- Database: PostgreSQL
- AI: Gemini API, Agent는 Function Calling + 직접 구현한 Controller
- 가상 공지 서버: FastAPI + Jinja2
- 개발 환경: Docker Compose

## 확정된 설계 원칙

- 수집 계층과 서비스 계층을 분리한다. Agent·검색은 DB만 사용하고 수집 코드를 import하지 않는다.
- DB는 PostgreSQL 하나를 쓰고 `source` 컬럼으로 가상/실제 데이터를 구분한다.
  - 가상 데이터와 실제 데이터가 검색 결과에 섞이지 않게 한다.
  - `(source, source_id)` 기준으로 중복을 막는다.
- 모집 상태(예정/진행/마감)는 저장하지 않고 기준일로 계산한다.
  기준일은 `REFERENCE_DATE`로 바꿀 수 있다(시연 기본값 2026-12-28).
- 신청 마감 시각이 있으면 시각까지 보존한다. 시간대는 Asia/Seoul(+09:00) 기준이다.
- 첨부파일은 PDF·HWPX를 우선 지원한다. 파싱 실패는 실패로 명시한다.
- 최근 목록에서 사라졌다는 이유만으로 공지를 삭제·비활성화하지 않는다.
- 변경 이력 저장은 초기 버전에서 하지 않는다.

## 데이터 규칙 (반드시 지킬 것)

- **실제 전북대 홈페이지는 학교 허락 전까지 자동 수집하지 않는다.**
- 가상 공지는 직접 창작한다. 실제 학교 공지 내용을 복사하지 않는다.
- 가상 공지 서버는 전북대 홈페이지와 다른 독립 디자인을 쓰고, 모든 페이지에 가상 공지임을 표시한다.
- 가상 공지 서버의 원본 데이터는 JSON 파일(`mock_site/data/`)이다. 서버는 DB를 쓰지 않는다.
- `eval/truth/`의 정답(truth) 데이터는 **평가 전용**이다.
  공지 HTML, 가상 서버, 크롤러, 서비스 DB, AI Agent 어디에서도 읽거나 전달하지 않는다.
  `tools/mock_data/`도 정답을 담고 있으므로 서버·크롤러·서비스·Agent에서 import하지 않는다.
- 의도적으로 손상시킨 첨부파일(현재 1009번 `지원기준.pdf`)이 있다. 손상 여부는 정답 데이터에만 기록된다.
  첨부 분석에 실패하면 지원 자격·필요 서류를 추측하지 않고 실패를 명시해야 한다.

## 개발 환경 규칙

- 프로젝트 전용 가상환경 `.venv`만 사용한다. 전역 Python 환경은 변경하지 않는다.
- Windows 기본 인코딩이 cp949이므로 파일 입출력 시 `encoding="utf-8"`을 명시한다.
- 비밀 값(API 키 등)은 `.env`에 두고 커밋하지 않는다. 예시는 `.env.example`.

## 폴더

- `mock_site/` — 가상 공지 서버 (독립 실행, 포트 8100)
- `tools/mock_data/` — 가상 공지 작성 원본, 데이터·첨부파일 생성 스크립트
- `eval/` — 평가용 정답 데이터와 그 검증 테스트
- Docker Compose 프로젝트 이름은 `contest-agent`로 고정한다(다른 프로젝트와 리소스 분리).

## 자주 쓰는 명령

```
.venv\Scripts\python -m tools.mock_data.build          # 가상 데이터 재생성
.venv\Scripts\python -m tools.mock_data.attachments    # 첨부파일(PDF·HWPX) 재생성 (Windows 맑은 고딕 필요)
.venv\Scripts\python -m pytest                          # 전체 테스트
.venv\Scripts\python -m uvicorn mock_site.app:app --port 8100 --reload
```
