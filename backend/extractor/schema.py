"""Gemini가 돌려줄 구조화 출력 스키마(Pydantic).

- 모든 추출 항목은 근거(source: 문서 ID, quote: 원문 그대로의 인용)를 함께 낸다.
  코드(validate.py)가 인용문이 실제 원문에 있는지 확인하고, 없으면 그 항목을 버린다.
- 날짜는 출처별 후보를 모두 내게 한다. 하나로 고르는 일과 충돌 판단은 코드가 한다.
- 이 스키마는 모델 출력의 '모양'만 강제한다. 값의 사실 여부는 validate.py가 판정한다.
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

ConditionKind = Literal["department", "year", "enrollment", "degree", "participation", "team_size",
                        "language", "gpa", "credits", "other"]


class _M(BaseModel):
    model_config = ConfigDict(extra="ignore")


class Quoted(_M):
    text: str = Field(description="정리한 항목 내용(한국어, 원문 의미를 바꾸지 말 것)")
    source: str = Field(description="근거 문서 ID. 예: body, attachment:파일명")
    quote: str = Field(description="근거 문서에서 그대로 복사한 짧은 인용(200자 이내, 고치지 말 것)")


class DateCandidate(_M):
    date: Optional[str] = Field(None, description="YYYY-MM-DD. relative를 쓰면 null")
    time: Optional[str] = Field(None, description="HH:MM(24시간). 원문에 시각이 없으면 null")
    relative: Optional[Literal["posted_date"]] = Field(
        None, description="원문이 날짜 대신 '공고일'·'게시일'로 적었을 때만 posted_date")
    source: str
    quote: str = Field(description="해당 날짜(또는 '공고일')와 시각이 들어 있는 원문 인용")


class Condition(_M):
    kind: ConditionKind
    value: str = Field(description="조건 내용. 예: 3학년 이상, 휴학생 제외, TOEIC 750 이상")
    source: str
    quote: str


class Conflict(_M):
    field: Literal["apply_start", "apply_end", "eligibility", "required_documents", "apply_method",
                   "capacity", "other"]
    description: str = Field(description="어떤 출처끼리 무엇이 다른지")
    sources: list[str]


class Unverifiable(_M):
    field: str
    reason: str


class Extraction(_M):
    summary: Optional[str] = Field(None, description="공지 내용 2문장 이내 요약. 원문에 없는 내용 금지")
    apply_type: Literal["period", "rolling", "unknown"] = Field(
        description="period: 기간 모집, rolling: 상시 접수, unknown: 확인 불가")
    rolling: Optional[Quoted] = Field(None, description="상시 접수일 때 그 근거")
    apply_start_candidates: list[DateCandidate] = Field(default_factory=list)
    apply_end_candidates: list[DateCandidate] = Field(default_factory=list)
    eligibility: list[Quoted] = Field(default_factory=list, description="지원 자격 항목")
    conditions: list[Condition] = Field(default_factory=list, description="자격 조건을 종류별로 나눈 것")
    required_documents: list[Quoted] = Field(default_factory=list, description="제출 서류 항목")
    no_documents_required: Optional[Quoted] = Field(None, description="'제출 서류 없음'이 명시된 경우 그 근거")
    apply_method: Optional[Quoted] = None
    capacity: Optional[Quoted] = None
    conflicts: list[Conflict] = Field(default_factory=list)
    unverifiable: list[Unverifiable] = Field(default_factory=list)
