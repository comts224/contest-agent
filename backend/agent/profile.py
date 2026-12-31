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


# ── 발화 근거 확인 ─────────────────────────────────────────────────────────────
# 값이 발화 어딘가에 있다는 것만으로는 받지 않는다. 다음을 모두 본다.
# - 항목 낱말과 값이 붙어 있어야 한다(평점 3.5, 토익 800, 3학년). '3학년이고 토익 800'의 3을 평점으로 받지 않는다.
# - 값 바로 뒤의 부정('휴학생이 아니라', '토익 없고', '3학년 아니고')은 그 값을 부정한 것이다.
# - 같은 절의 가정·계획('휴학할까 고민', '900점 목표')·다른 사람('동생이 2학년')은 사용자 본인의 현재 값이 아니다.
# - 같은 항목을 여러 번 말했으면 가장 최근 발화를 따른다('3학년이에요' → '아 4학년이에요').
_CLAUSE_SPLIT = re.compile(r"[,.!?;\n]|(?:아니라|아니고|아닌데|인데|는데|지만|이고|이며|하고|으며)(?=\s|$)|(?<=[가-힣])고\s")
_NEG_AFTER = re.compile(r"^(?:\s*[가-힣]{0,4}?)?\s*(?:이|가|은|는|도|을|를)?\s*(?:아니|아닌|아님|아녜|않|안\s*(?:했|해|하|다녀|됐|돼)|없|못|말고)")
_HYPO = re.compile(r"고민|생각\s*중|예정|목표|계획|하려고|하려구|할까|될까|싶|되면|라면|이면(?!서)|만약|준비\s*중")
# '3학년도 지원돼요?'처럼 그 대상이 가능한지 묻는 표현은 본인 상태를 말한 것이 아니다
_ASKING_AFTER = re.compile(r"^[가-힣]{0,3}도\s*(?:지원|신청|참가|참여|응모|가능|되|돼|할\s*수)")
_OTHER = re.compile(r"동생|친구|형이|형은|누나|언니|오빠|선배|후배|엄마|아빠|부모|친척|룸메|지인|아들|딸이")
_LANG_RE = r"TOEIC|토익|TOEFL|토플|IELTS|아이엘츠|OPIc|오픽|TEPS|텝스"
_LANG_KEY = {"토익": "toeic", "토플": "toefl", "아이엘츠": "ielts", "오픽": "opic", "텝스": "teps"}


def _lang_key(name: str) -> str:
    n = _compact(name)
    return _LANG_KEY.get(n, n)


def _clause(text: str, start: int, end: int) -> str:
    """text[start:end]가 들어 있는 절(쉼표·마침표·'~인데'·'~고' 등으로 나눈 조각)."""
    lo, hi = 0, len(text)
    for m in _CLAUSE_SPLIT.finditer(text):
        if m.end() <= start:
            lo = m.end()
        elif m.start() >= end:
            hi = m.start()
            break
    return text[lo:hi]


def _asserted(text: str, m: re.Match, *, allow_hypo: bool = False) -> bool:
    """매치된 표현이 사용자 본인의 현재 상태를 긍정하는가(부정·가정·다른 사람이 아님)."""
    if _NEG_AFTER.match(text[m.end():m.end() + 12]) or _ASKING_AFTER.match(text[m.end():m.end() + 12]):
        return False
    cl = _clause(text, m.start(), m.end())
    if _OTHER.search(cl):
        return False
    return allow_hypo or not _HYPO.search(cl)


def _mentions(field_name: str, text: str, school_names: tuple[str, ...]) -> list[tuple[object, bool]]:
    """발화 하나에서 그 항목에 해당하는 표현들: [(값, 긍정 여부)]."""
    out: list[tuple[object, bool]] = []
    if field_name == "year":
        for m in re.finditer(r"(?<!\d)([1-6])\s*학년", text):
            out.append((int(m.group(1)), _asserted(text, m)))
    elif field_name == "enrollment":
        pats = {"재학": r"재학", "휴학": r"휴학", "졸업": r"졸업(?:했|생|하였|한\s*지|자(?!\s*예정))"}
        for v, pat in pats.items():
            for m in re.finditer(pat, text):
                out.append((v, _asserted(text, m)))
    elif field_name == "degree":
        for v, pat in {"학부": r"학부|학사", "대학원": r"대학원|석사|박사"}.items():
            for m in re.finditer(pat, text):
                out.append((v, _asserted(text, m)))
    elif field_name == "school_member":
        names = [re.escape(n) for n in school_names] + [r"우리\s*학교"]
        for m in re.finditer("|".join(names), text):
            out.append((True, _asserted(text, m)))
        for m in re.finditer(r"타\s*학교|타교|다른\s*학교", text):
            out.append((False, _asserted(text, m)))
    elif field_name == "gpa":
        for m in re.finditer(r"(?:평점|학점|성적|GPA|평균)\s*(?:은|는|이|가|:|=)?\s*(?:평균\s*)?(\d(?:\.\d{1,2})?)(?!\d)"
                             r"(?:\s*점)?(?:\s*/\s*4\.[35])?", text, re.I):
            out.append((float(m.group(1)), _asserted(text, m)))
    elif field_name == "language_scores":
        for m in re.finditer(rf"({_LANG_RE})\s*(?:점수|성적)?\s*(?:은|는|이|가|:)?\s*(\d+(?:\.\d+)?)\s*점?", text, re.I):
            out.append(((_lang_key(m.group(1)), float(m.group(2))), _asserted(text, m)))
    elif field_name == "graduation":
        for m in re.finditer(r"(\d{4}|\d{2})\s*년\s*(\d{1,2})\s*월|(\d{4})[-./](\d{1,2})(?!\d)", text):
            cl = _clause(text, m.start(), m.end())
            if "졸업" not in cl or _OTHER.search(cl):
                continue
            y = m.group(1) or m.group(3)
            y = int(y) + 2000 if len(y) == 2 else int(y)
            out.append((f"{y}-{int(m.group(2) or m.group(4)):02d}", True))
    return out


def grounded_fields(proposed: dict, user_texts: list[str], school_names: tuple[str, ...]) -> tuple[dict, dict]:
    """(받아들인 값, 거부 사유). 각 값이 사용자의 발화에 직접(부정·가정·다른 사람이 아닌 본인 상태로) 있어야 한다."""
    ok: dict = {}
    rejected: dict = {}
    not_found = "사용자가 직접 말한 내용에서 찾을 수 없음"
    not_asserted = "발화에 있지만 부정·가정·다른 사람 이야기이거나 이후 발화에서 바뀜"

    def check(f: str, value: object, match=lambda a, b: a == b) -> str | None:
        # 최근 발화부터 본다: 그 값을 긍정했으면 수락, 그 값을 부정·가정했거나 다른 값을 긍정했으면 거부,
        # 그 항목을 긍정한 내용이 없으면(예: '휴학은 안 했어요'만 있음) 이전 발화로 넘어간다.
        for t in reversed(user_texts):
            found = _mentions(f, t, school_names)
            same = [pos for v, pos in found if match(v, value)]
            if any(same):
                return None
            if same:
                return not_asserted
            if any(pos for _, pos in found):
                return "이후 발화에서 다른 값을 말함"
        return not_found

    for f, v in proposed.items():
        if v in (None, [], ""):
            continue
        if f == "department":
            dep = _compact(str(v))
            core = re.sub(r"(학과|학부|전공)$", "", dep)
            why, hit = not_found, False
            for t in reversed(user_texts):
                ms = [m for k in {dep, core} if len(k) >= 2
                      for m in re.finditer(r"\s*".join(map(re.escape, k)), t, re.I)]
                other = re.search(r"[가-힣A-Za-z]{2,}(?:학과|학부|전공)", t)
                if not ms:
                    if other:  # 이후 발화에서 다른 학과를 말했으면 그쪽을 따른다
                        why = "이후 발화에서 다른 학과를 말함"
                        break
                    continue
                hit = any(_asserted(t, m) for m in ms)
                why = None if hit else not_asserted
                break
            (ok.__setitem__(f, v) if why is None else reject_(rejected, f, why))
        elif f in ("year", "enrollment", "degree", "school_member"):
            why = check(f, v)
            (ok.__setitem__(f, v) if why is None else reject_(rejected, f, why))
        elif f == "gpa":
            why = check(f, float(v), lambda a, b: abs(a - b) < 1e-9)
            (ok.__setitem__(f, v) if why is None else reject_(rejected, f, why))
        elif f == "language_scores":
            kept = [sc for sc in v if check(f, (_lang_key(sc["test"]), float(sc["score"]))) is None]
            if kept:
                ok[f] = kept
            if len(kept) < len(v):
                rejected[f] = "발화에 없거나 본인의 현재 점수가 아닌 어학 성적은 받지 않음"
        elif f == "interests":
            c = _compact("\n".join(user_texts))
            kept = [x for x in v if _compact(x) in c]
            if kept:
                ok[f] = kept
            if len(kept) < len(v):
                rejected[f] = "일부 관심 분야가 발화에 없음: " + ", ".join(x for x in v if x not in kept)
        elif f == "graduation":
            why = check(f, str(v))
            (ok.__setitem__(f, v) if why is None else reject_(rejected, f, why))
        else:
            reject_(rejected, f, "받지 않는 항목")
    return ok, rejected


def reject_(rejected: dict, f: str, why: str) -> None:
    rejected[f] = why
