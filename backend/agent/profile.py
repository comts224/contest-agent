"""사용자 조건(세션 메모리에만 보관, DB·로그에 저장하지 않음).

이름·학번·연락처 같은 개인정보는 받지 않는다. set_user_profile 도구로 들어온 값은 사용자가 이 세션에서
직접 쓴 문장에 근거가 있을 때만 받아들인다(모델이 추측한 값 거부). 화면 입력값은 사용자가 직접 입력한 값으로 본다.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Enrollment = Literal["재학", "휴학", "졸업"]
Degree = Literal["학부", "대학원"]

PROFILE_FIELDS = ("department", "year", "enrollment", "degree", "school_member", "interests", "gpa",
                  "language_scores", "graduation")
FIELD_LABELS = {"department": "학과", "year": "학년", "enrollment": "재학 상태", "degree": "학위 과정",
                "school_member": "본교 소속 여부", "interests": "관심 분야", "gpa": "직전 학기 평점",
                "language_scores": "어학 성적", "graduation": "졸업(예정) 시기"}


class LanguageScore(BaseModel):
    model_config = ConfigDict(extra="forbid")
    test: str = Field(min_length=2, max_length=20)
    score: float = Field(ge=0, le=1000)


class UserProfile(BaseModel):
    """모든 항목은 선택. 값이 없으면 '알 수 없음'이며 추측하지 않는다."""

    model_config = ConfigDict(extra="forbid")
    department: str | None = Field(default=None, min_length=2, max_length=40)
    year: int | None = Field(default=None, ge=1, le=6)
    enrollment: Enrollment | None = None
    degree: Degree | None = None
    school_member: bool | None = None
    interests: list[str] = Field(default_factory=list, max_length=8)
    gpa: float | None = Field(default=None, ge=0, le=4.5)
    language_scores: list[LanguageScore] = Field(default_factory=list, max_length=4)
    graduation: str | None = None  # YYYY-MM (졸업 또는 졸업 예정)

    @field_validator("graduation")
    @classmethod
    def _ym(cls, v: str | None) -> str | None:
        if v is None:
            return v
        m = re.fullmatch(r"(\d{4})-(\d{1,2})", v.strip())
        if not m or not 1 <= int(m.group(2)) <= 12:
            raise ValueError("graduation은 YYYY-MM 형식")
        return f"{m.group(1)}-{int(m.group(2)):02d}"

    @field_validator("interests")
    @classmethod
    def _interests(cls, v: list[str]) -> list[str]:
        return [x.strip()[:20] for x in v if x and x.strip()]

    def provided(self) -> list[str]:
        out = []
        for f in PROFILE_FIELDS:
            v = getattr(self, f)
            if v not in (None, [], ""):
                out.append(f)
        return out

    def merged(self, other: UserProfile) -> UserProfile:
        data = self.model_dump()
        for f in other.provided():
            data[f] = getattr(other, f) if not isinstance(getattr(other, f), list) else \
                [x.model_dump() if hasattr(x, "model_dump") else x for x in getattr(other, f)]
        return UserProfile.model_validate(data)


def _compact(s: str) -> str:
    return re.sub(r"\s+", "", s).lower()


def _num_in(text: str, value: float) -> bool:
    nums = {float(x) for x in re.findall(r"\d+(?:\.\d+)?", text)}
    return float(value) in nums


def grounded_fields(proposed: dict, user_texts: list[str], school_names: tuple[str, ...]) -> tuple[dict, dict]:
    """(받아들인 값, 거부 사유). 각 값이 사용자의 발화에 직접 있어야 한다."""
    text = "\n".join(user_texts)
    c = _compact(text)
    ok: dict = {}
    rejected: dict = {}

    def reject(f: str, why: str = "사용자가 직접 말한 내용에서 찾을 수 없음") -> None:
        rejected[f] = why

    for f, v in proposed.items():
        if v in (None, [], ""):
            continue
        if f == "department":
            dep = _compact(str(v))
            core = re.sub(r"(학과|학부|전공)$", "", dep)
            (ok.__setitem__(f, v) if dep in c or (len(core) >= 2 and core in c) else reject(f))
        elif f == "year":
            (ok.__setitem__(f, v) if re.search(rf"(?<!\d){int(v)}\s*학년", text) else reject(f))
        elif f == "enrollment":
            pats = {"재학": r"재학", "휴학": r"휴학", "졸업": r"졸업(했|생|하였|한\s*지|자(?!\s*예정))"}
            (ok.__setitem__(f, v) if re.search(pats[v], text) else reject(f))
        elif f == "degree":
            pats = {"학부": r"학부|학사", "대학원": r"대학원|석사|박사"}
            (ok.__setitem__(f, v) if re.search(pats[v], text) else reject(f))
        elif f == "school_member":
            if v is True:
                names = [re.escape(n) for n in school_names] + [r"우리\s*학교"]
                (ok.__setitem__(f, v) if re.search("|".join(names), text) else reject(f))
            else:
                (ok.__setitem__(f, v) if re.search(r"타\s*학교|타교|다른\s*학교", text) else reject(f))
        elif f == "interests":
            kept = [x for x in v if _compact(x) in c]
            if kept:
                ok[f] = kept
            if len(kept) < len(v):
                rejected[f] = "일부 관심 분야가 발화에 없음: " + ", ".join(x for x in v if x not in kept)
        elif f == "gpa":
            (ok.__setitem__(f, v) if _num_in(text, v) else reject(f))
        elif f == "language_scores":
            kept = [s for s in v if _compact(s["test"]) in c and _num_in(text, s["score"])]
            if kept:
                ok[f] = kept
            if len(kept) < len(v):
                rejected[f] = "발화에 없는 어학 성적은 받지 않음"
        elif f == "graduation":
            y, mth = str(v).split("-")
            pat = rf"({y}|{y[2:]})\s*년\s*0?{int(mth)}\s*월|{y}[-./]0?{int(mth)}(?!\d)"
            (ok.__setitem__(f, v) if re.search(pat, text) else reject(f))
        else:
            reject(f, "받지 않는 항목")
    return ok, rejected
