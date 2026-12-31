"""지원 가능 여부 규칙 엔진(LLM을 쓰지 않는다).

판정은 eligible·ineligible·unknown 세 가지다.
- 추출 단계의 조건 분류(kind)만 믿지 않고, 지원 자격 원문 항목(text)을 직접 해석한다.
- 해석하지 못한 표현은 버리지 않고 '확인할 수 없는 조건'(unknown)으로 남긴다.
- ineligible은 신뢰할 수 있는 분석에서 사용자가 직접 준 값과 명확히 맞지 않을 때만 낸다.
- eligible은 모든 필수 조건을 확인해 모두 충족했을 때만 낸다.
- 분석이 오래됐거나 불완전하면(첨부 실패·부분 추출·충돌·미확인) 가능·불가를 단정하지 않는다(unknown).
- 사용자가 주지 않은 정보는 추측하지 않는다. 학년으로 졸업 시기를 추정하지 않고, 본교 소속도 가정하지 않는다.
- 우대 조건은 필수 조건과 구분해 판정에서 뺀다.
- 개인 지원 자격(personal)과 팀 구성 요건(team)을 구분한다. 팀 구성이 필수인 공지에서 그 요건을 확인하지 못했으면
  개인 자격을 모두 충족해도 최종 판정은 unknown이다(개인 자격 불충족이면 ineligible).
- 한 항목 안에서 같은 종류의 대상(재학생 및 졸업생 등)은 합집합, 서로 다른 조건은 AND로 본다.
  서로 다른 종류의 조건이 '또는'으로 이어지면 해석이 불명확하므로 unknown이다.
- 제외·부정('4학년 제외', '휴학생 지원 불가', '대학원생은 신청할 수 없음')은 '그 대상만 가능'이 아니라 제외로 해석한다.
  '휴학생도 신청 가능'·'(휴학생 포함)'은 기본 대상(재학생)에 더해 그 대상도 가능하다는 뜻이다.
- 어학 시험이 '및·와·과'로 이어지면 모두 충족해야 하고, '또는'이면 하나만 충족하면 된다. 섞여 있으면 unknown.
- 성적 조건은 직전 학기·누적을 구분한다. 입력값은 직전 학기 평점이므로 누적·범위 불명확·다른 만점 기준은 unknown.
- 학과군·단과대학은 가상 학과 표에 학과명이 정확히 있을 때만 판정한다(학과명 일부 문자열로 추정하지 않음).
- 해석하지 못한 제외·부정·예외 표현이 남은 항목은 가능·불가를 단정하지 않는다(항목 전체 unknown).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from backend.agent.departments import (MOCK_TABLE_NOTE, college_of_department, groups_of_department, groups_of_phrase,
                                       known_college)
from backend.agent.profile import FIELD_LABELS, UserProfile

ENGINE_VERSION = "elig-r6"

PASS, FAIL, UNKNOWN, UNCONFIRMED, INFO = "pass", "fail", "unknown", "unconfirmed", "info"
TEAM_KINDS = ("team", "team_year")


@dataclass
class Req:
    kind: str  # school enrollment degree year team_year department gpa credits language team info other no_limit
    data: dict[str, Any] = field(default_factory=dict)
    text: str = ""


@dataclass
class ParsedItem:
    text: str
    reqs: list[Req]
    preferences: list[str]
    ambiguous: str | None = None
    leftover: str | None = None


@dataclass
class Check:
    item: str
    condition: str
    result: str
    reason: str
    needs: list[str] = field(default_factory=list)
    user_value: str | None = None
    source: str | None = None
    scope: str = "personal"  # personal(개인 지원 자격) | team(팀 구성 요건)


@dataclass
class EligibilityResult:
    verdict: str            # 최종 판정
    reliable: bool
    checks: list[Check]
    missing_info: list[str]
    personal_verdict: str   # 개인 지원 자격만 본 판정
    team_status: str        # none(팀 구성 필수 아님) | confirmed | unconfirmed
    team_requirements: list[dict[str, Any]]
    preferences: list[str]
    limits: list[str]  # 판정을 제한한 사유(분석 불완전·오래됨 등)
    notes: list[str]
    engine_version: str = ENGINE_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict, "reliable": self.reliable,
            "checks": [c.__dict__ for c in self.checks], "missing_info": self.missing_info,
            "personal_verdict": self.personal_verdict, "team_status": self.team_status,
            "team_requirements": self.team_requirements, "preferences": self.preferences,
            "limits": self.limits, "notes": self.notes, "engine_version": self.engine_version,
        }


# ── 항목 해석 ────────────────────────────────────────────────────────────────

_POP = r"(?:재학생|휴학생|졸업\s*예정자|졸업생|수료생|교직원|학부생|대학원생)"
_SEP = r"\s*(?:,|·|및|또는|혹은|이나|와|과|/)\s*"
_POPLIST = rf"{_POP}(?:{_SEP}{_POP})*"
# 제외·부정 표현: '제외', '불가', '할 수 없음', '대상에서 제외' 등
_NEG = (r"(?:(?:지원|신청|참가|참여|응모)\s*)?(?:대상\s*에서\s*)?"
        r"(?:제외(?:한|하고|하며|됨|함|임|합니다)?|불가(?:능)?(?:함|합니다)?|(?:할|될)\s*수\s*없(?:음|다|습니다|으며)?|못\s*함)")
# 학년 나열: '3학년', '3, 4학년', '3·4학년', '3학년 및 4학년', '2·3·4학년'
_YEARLIST = r"(?<!\d)\d\s*(?:학년)?(?:\s*(?:,|·|및|또는|와|과|/)\s*\d\s*(?:학년)?)*\s*학년"
_FILLER = {"및", "또는", "구성된", "중", "이상", "이내", "가능", "참가", "보유", "자", "학생", "대상", "해당", "등",
           "이수", "소속", "팀", "개인", "명", "으로", "로", "만", "포함", "모두", "소지자", "보유자", "소지", "기준",
           "참여", "신청", "응모", "단", "다만", "에", "인", "의", "중", "중인", "을", "를", "은", "는", "이", "가", "로", "인자", "자로"}
_PARTICLE = re.compile(r"(으로|로|은|는|이|가|을|를|의|에|과|와|만)$")
# 해석하지 못하고 남으면 항목 전체를 판단 불가로 돌리는 표현(제외·부정·예외·포함) — 잘못 해석한 채 확정하지 않기 위함
_MODIFIER = re.compile(r"제외|불가|없|못|않|아닌|금지|예외|단,|다만|포함|가능|이외|외에|한함|한정")
_LANG = r"(TOEIC|토익|TOEFL|토플|IELTS|OPIc|오픽|TEPS|텝스)"
_LANG_NORM = {"토익": "TOEIC", "토플": "TOEFL", "오픽": "OPIC", "텝스": "TEPS"}
_LANG_TERM = rf"{_LANG}(?:\s*(?:iBT|IBT|PBT|CBT))?\s*(\d+(?:\.\d+)?|[A-Za-z]{{1,3}}\d?)\s*점?\s*(?:이상)?"
_AND_WORDS = {"및", "와", "과", "그리고", ","}
_OR_WORDS = {"또는", "혹은", "/", "이나"}
_POP_ENROLL = {"재학생": "재학", "휴학생": "휴학", "졸업생": "졸업", "교직원": "교직원", "졸업예정자": "졸업예정", "수료생": "수료"}
# 우대·가산점·우선 선발 표시(필수 조건이 아님)
_PREF_MARK = (r"(?:을|를|은|는|이|가|에게|에|도)?\s*(?:우대(?:함|합니다|하며|하고)?|우선\s*(?:선발|선정|고려|배정)(?:함|합니다)?"
              r"|가산점(?:\s*(?:부여|있음|적용))?(?:함|합니다)?|가점(?:\s*(?:부여|있음|적용))?(?:함|합니다)?)")
# 한 문장 안에서 필수 조건과 우대 조건을 잇는 말('3학년 이상 재학생으로 TOEIC 900점 이상자 우대')
_PREF_CUT = re.compile(r"(?:으로|로서|이며|이고|이면서|하며|하고|인\s*자로|인\s*자\s*중|중에서|중)\s+")
# 서로 다른 조건을 '또는'으로 잇는 말
_OR_RE = re.compile(r"또는|혹은|이거나|거나")
_POP_DEGREE = {"학부생": "학부", "대학원생": "대학원"}


def _norm(s: str) -> str:
    s = re.sub(r"^[\s\-–·■□○●▶*]+", "", s or "")
    return re.sub(r"\s+", " ", s).strip()


def _lang(name: str) -> str:
    return _LANG_NORM.get(name, name.upper())


def _years(s: str) -> list[int]:
    return sorted({int(x) for x in re.findall(r"\d", s)})


def _pops(s: str) -> list[str]:
    return re.findall(_POP, s)


def parse_item(text: str, school_names: tuple[str, ...]) -> ParsedItem:
    t = _norm(text)
    reqs: list[Req] = []
    prefs: list[str] = []
    enroll: dict[str, Any] = {"allowed": set(), "excluded": set(), "also": set(), "listed": set(),
                              "generic_student": False}
    degrees: dict[str, set[str]] = {"allowed": set(), "excluded": set()}  # levels: 석사·박사 중 하나만 특정
    unresolved: list[str] = []
    school_re = "|".join(re.escape(n) for n in school_names)

    def sub(pattern: str, fn, s: str) -> str:
        return re.sub(pattern, lambda m: (fn(m) or " "), s)

    def add_pops(names: list[str], mode: str) -> None:
        for n in (re.sub(r"\s+", "", x) for x in names):
            if mode == "listed" and n in _POP_DEGREE:
                degrees["allowed"].add(_POP_DEGREE[n])
            elif n in _POP_ENROLL:
                enroll[mode].add(_POP_ENROLL[n])
            elif n in _POP_DEGREE:
                degrees["excluded" if mode == "excluded" else "allowed"].add(_POP_DEGREE[n])

    # 1) 우대 조건(필수 아님): '우대 사항: …' 머리말, '(… 우대)', 절 단위('4학년 및 졸업생 우대', '평점 4.0 이상자 우대',
    #    '4학년은 가산점 부여', '저소득층 우선 선발'). 한 문장에 필수 조건이 함께 있으면 잇는 말('~으로', '~이며') 뒤만 우대다.
    def _pref(phrase: str, mark: str) -> str:
        parts = _PREF_CUT.split(phrase)
        keep, pref = " ".join(parts[:-1]), parts[-1].strip()
        if pref:
            prefs.append(f"{pref} {re.sub(r'^(?:을|를|은|는|이|가|에게|에|도)', '', mark.strip()).strip()}")
        return f" {keep} " if keep.strip() else " "
    t = sub(r"^\s*(?:우대|가산점|가점)\s*(?:사항|조건|대상|기준)?\s*[:：]\s*(.+)$",
            lambda m: prefs.append(m.group(1).strip() + " (우대)"), t)
    t = re.sub(rf"\(([^()]*?)\s*({_PREF_MARK})\s*\)", lambda m: _pref(m.group(1), m.group(2)), t)
    t = re.sub(rf"(?:^|(?<=[,;:]))((?:[^,;:()]|\([^()]*\))*?)\s*({_PREF_MARK})", lambda m: _pref(m.group(1), m.group(2)), t)
    t = sub(r"(?:에\s*)?(?:한함|한정함?|한하여|한한다|한합니다)", lambda m: None, t)
    # 2) 제한 없음 표현
    t = sub(r"(?:전공|학과)\s*(?:무관|불문|제한\s*없(?:음|이)|구분\s*없(?:음|이)|관계\s*없(?:음|이)|에\s*관계\s*없이)"
            r"|(?:전|모든)\s*(?:학과|전공)",
            lambda m: reqs.append(Req("no_limit", {"what": "department"}, m.group(0))), t)
    t = sub(r"([가-힣]+\s*)?(경험|학년|성별|나이)\s*무관",
            lambda m: reqs.append(Req("info", {"note": m.group(0).strip()}, m.group(0))), t)
    t = sub(r"전\s*학년", lambda m: reqs.append(Req("year", {"any": True}, m.group(0))), t)
    # 3) 졸업 시기
    grad: dict[str, Any] = {}

    def _before(m):
        grad["before"] = (int(m.group(1)), int(m.group(2)))
        enroll["allowed"].update({"졸업", "졸업예정"})

    def _within(m):
        grad["within_years"] = int(m.group(1))
        enroll["allowed"].add("졸업")  # '졸업 후 N년 이내'는 졸업생 대상(재학생이 함께 적혀 있으면 합집합)
    t = sub(r"(\d{4})\s*년\s*(\d{1,2})\s*월\s*(?:이전|까지)\s*졸업\s*\(?\s*예정\s*\)?\s*자?", _before, t)
    t = sub(r"졸업\s*후\s*(\d+)\s*년\s*이내(?:인\s*자)?", _within, t)

    def _exact(m):
        grad["exact"] = (int(m.group(1)), int(m.group(2)))
        enroll["allowed"].update({"졸업", "졸업예정"} if m.group(3) else {"졸업예정"})
    t = sub(r"(\d{4})\s*년\s*(\d{1,2})\s*월\s*졸업\s*(\(\s*예정\s*\)\s*자|예정\s*자?)", _exact, t)
    # 4) 팀·참가 형태
    t = sub(r"팀원\s*중\s*(\d+)\s*명\s*이상은?\s*(\d)\s*학년\s*이상",
            lambda m: reqs.append(Req("team_year", {"min": int(m.group(2)), "role": "member"}, m.group(0))), t)
    t = sub(r"팀\s*대표자?\s*(?:는|은)?\s*(\d)\s*학년\s*이상",
            lambda m: reqs.append(Req("team_year", {"min": int(m.group(1)), "role": "leader"}, m.group(0))), t)
    if school_re:
        t = sub(rf"팀원\s*전원\s*(?:{school_re})\s*소속", lambda m: (
            reqs.append(Req("school", {}, m.group(0))),
            reqs.append(Req("team", {"note": "팀원 전원이 본교 소속이어야 함"}, m.group(0))))[0], t)
    t = sub(r"개인\s*참가만\s*가능", lambda m: reqs.append(Req("info", {"note": "개인 참가만 가능"}, m.group(0))), t)
    t = sub(r"개인\s*또는\s*(?:(\d+)\s*(?:명|인)\s*이내\s*)?팀(?:\s*\(\s*최대\s*(\d+)\s*(?:명|인)\s*\))?", lambda m: reqs.append(
        Req("info", {"note": "개인 또는 팀 참가 가능" + (f"(팀은 최대 {m.group(1) or m.group(2)}명)"
                                                   if (m.group(1) or m.group(2)) else "")}, m.group(0))), t)
    t = sub(r"(\d+)\s*~\s*(\d+)\s*명\s*으로\s*구성된\s*팀", lambda m: reqs.append(
        Req("team", {"note": f"{m.group(1)}~{m.group(2)}명 팀 구성 필요"}, m.group(0))), t)
    t = sub(r"으로\s*구성된\s*팀\s*\(\s*(\d+)\s*~\s*(\d+)\s*명\s*\)", lambda m: reqs.append(
        Req("team", {"note": f"{m.group(1)}~{m.group(2)}명 팀 구성 필요"}, m.group(0))), t)
    t = sub(r"(\d+)\s*명\s*이상\s*으로\s*구성된", lambda m: reqs.append(
        Req("team", {"note": f"{m.group(1)}명 이상 단체 구성 필요"}, m.group(0))), t)
    t = sub(r"\(\s*1인\s*1작품\s*\)", lambda m: reqs.append(Req("info", {"note": "1인 1작품"}, m.group(0))), t)
    t = sub(r"개인\s*참가(?:\s*가능)?", lambda m: reqs.append(Req("info", {"note": "개인 참가"}, m.group(0))), t)
    # 5) 학과·단과대학
    t = sub(r"\(?\s*([가-힣A-Za-z·\s]+?)\s*관련\s*학과\s*제외\s*\)?", lambda m: reqs.append(
        Req("department", {"exclude": m.group(1).strip()}, m.group(0))), t)
    t = sub(r"([가-힣A-Za-z·]+?)\s*관련\s*학과", lambda m: reqs.append(
        Req("department", {"include": m.group(1).strip(), "fuzzy": True}, m.group(0))), t)
    t = sub(r"([가-힣·]+?)\s*계열", lambda m: reqs.append(
        Req("department", {"include": m.group(1).strip(), "fuzzy": False}, m.group(0))), t)
    # 학과 이름을 직접 쓴 대상('컴퓨터공학과 재학생', 'A학과 및 B학과'): 학과 조건만 판정한다(다른 조건은 따로 AND).
    # 뒤에 제외·불가가 붙으면 여기서 읽지 않는다(해석 못 한 제외로 남아 단정하지 않음).
    _DEPT = r"[가-힣A-Za-z]{2,}(?:학과|학부)(?!생)"
    t = sub(rf"((?<![가-힣A-Za-z]){_DEPT}(?:\s*(?:및|,|·|/|와|과|또는|혹은)\s*{_DEPT})*)"
            r"(?!\s*(?:학생|재학생)?\s*(?:은|는|의)?\s*(?:제외|불가|지원\s*불가|참여\s*불가))",
            lambda m: reqs.append(Req("department", {"names": re.findall(_DEPT, m.group(1))}, m.group(0))), t)

    colleges: list[str] = []
    _COL = r"(?:[가-힣]+대학(?!교|원)|공대)"

    def _college(m):
        # '공과대학 및 경상대학', '공과대학 또는 경상대학'은 같은 종류 대상의 나열이므로 합집합이다.
        names = re.findall(_COL, m.group(0))
        known = [known_college(n) for n in names]
        if not all(known):
            return m.group(0)  # 표에 없는 단과대학이 있으면 해석하지 않고 남긴다(→ 확인할 수 없는 조건)
        colleges.extend(k for k in known if k not in colleges)
        return None
    t = sub(rf"{_COL}(?:\s*(?:및|또는|혹은|,|·|와|과|/)\s*{_COL})*(?:\s*소속)?", _college, t)
    if colleges:
        reqs.append(Req("college", {"colleges": colleges}, " 또는 ".join(colleges)))
    # 6) 학년 — 제외를 먼저 해석한다('4학년 제외'를 '4학년만'으로 읽지 않기 위함)
    t = sub(r"신입생\s*\(\s*1\s*학년\s*\)", lambda m: "1학년", t)
    t = sub(rf"({_YEARLIST})\s*(?:재학생|학생)?\s*(?:은|는|을|를)?\s*{_NEG}", lambda m: reqs.append(
        Req("year", {"exclude": _years(m.group(1))}, m.group(0))), t)
    t = sub(r"(\d)\s*~\s*(\d)\s*학년", lambda m: reqs.append(
        Req("year", {"min": int(m.group(1)), "max": int(m.group(2))}, m.group(0))), t)
    t = sub(r"(\d)\s*학년\s*이상", lambda m: reqs.append(Req("year", {"min": int(m.group(1)), "max": None}, m.group(0))), t)
    t = sub(r"(\d)\s*학년\s*이하", lambda m: reqs.append(Req("year", {"min": None, "max": int(m.group(1))}, m.group(0))), t)
    t = sub(_YEARLIST, lambda m: reqs.append(Req("year", {"set": _years(m.group(0))}, m.group(0))), t)
    # 7) 성적·학점·어학
    t = sub(r"(?:직전\s*학기|누적)?\s*(?:이수\s*학점\s*)?(\d+)\s*학점\s*이상(?:\s*이수)?", lambda m: reqs.append(
        Req("credits", {"min": int(m.group(1))}, m.group(0))), t)

    def _gpa(m):
        scope_word = re.sub(r"\s+", "", m.group("scope") or "")
        scope = ("last_term" if scope_word in ("직전학기", "전학기", "직전")
                 else "total" if scope_word else "unspecified")
        value = float(m.group("v"))
        scale_raw = m.group("scale") or m.group("scale2") or m.group("scale3")
        scale = float(scale_raw) if scale_raw else None
        if value > 4.5:
            return m.group(0)
        reqs.append(Req("gpa", {"min": value, "scope": scope, "scale": scale}, m.group(0)))
        return None
    t = sub(r"(?P<scope>직전\s*학기|전\s*학기|전체|누적|총|졸업)?\s*(?:성적\s*)?"
            r"(?:평점\s*평균|평균\s*평점|평점|학점|성적|평균)\s*(?:평균)?\s*(?P<v>\d(?:\.\d+)?)\s*점?"
            r"\s*(?:/\s*(?P<scale>4\.\d)\s*)?(?:\(\s*(?P<scale2>4\.\d)\s*만점\s*\)\s*)?이상"
            r"(?:\s*\(\s*(?P<scale3>4\.\d)\s*만점\s*\))?",
            _gpa, t)
    langs: list[tuple[str, float | None, str]] = []
    joiners: set[str] = set()
    lang_equiv = {"v": False}

    def _lang_clause(m):
        clause = m.group(0)
        for tm in re.finditer(_LANG_TERM, clause):
            raw = tm.group(2)
            score = float(raw) if re.fullmatch(r"\d+(?:\.\d+)?", raw) else None
            langs.append((_lang(tm.group(1)), score, f"{_lang(tm.group(1))} {raw}"))
        parts = re.split(_LANG_TERM, clause)
        for i in range(0, len(parts), 3):
            seg = (parts[i] or "").strip()
            if seg:
                joiners.add(seg)
    t = sub(rf"{_LANG_TERM}(?:\s*(?:및|와|과|그리고|,|또는|혹은|/|이나)\s*{_LANG_TERM})*", _lang_clause, t)
    t = sub(r"또는\s*이에\s*준하는\s*(?:공인\s*)?(?:영어\s*)?(?:성적|점수)(?:\s*보유)?",
            lambda m: lang_equiv.__setitem__("v", True), t)
    generic_lang = {"v": False}
    t = sub(r"(?:공인\s*)?(?:영어|어학)?\s*(?:공인\s*)?(?:영어|어학)?\s*(?:성적|점수)\s*(?:보유|소지|제출\s*가능)\s*자?",
            lambda m: generic_lang.__setitem__("v", True) if re.search(r"공인|영어|어학", m.group(0)) else m.group(0), t)
    if langs:
        # 시험명이 적힌 경우 '공인 영어 성적' 같은 머리말은 같은 조건의 설명이다
        t = sub(r"(?:공인\s*)?(?:영어|어학)\s*(?:공인\s*)?(?:성적|점수)|공인\s*(?:성적|점수)", lambda m: None, t)
        if joiners & _AND_WORDS and joiners & _OR_WORDS:
            unresolved.append("어학 조건의 '및'과 '또는'이 섞여 있음")
        mode = "all" if joiners & _AND_WORDS and not joiners & _OR_WORDS else "any"
        sep = " 그리고 " if mode == "all" else " 또는 "
        reqs.append(Req("language", {"alternatives": langs, "mode": mode, "equivalent_ok": lang_equiv["v"]},
                        sep.join(f"{lab} 이상" for _, _, lab in langs)))
    elif generic_lang["v"]:
        reqs.append(Req("language", {"alternatives": [], "mode": "any", "equivalent_ok": True, "generic": True},
                        "공인 어학 성적 보유"))
    # 8) 학위 과정·재학 상태 — 제외·'~도'(포함)를 먼저 해석한다
    #    '교직원 및 학생': 학생 = 재학생(휴학생이 포함되는지는 불명확 → 휴학생은 판단 불가)
    def _staff_students(m):
        enroll["allowed"].update({"교직원", "재학"})
        enroll["generic_student"] = True
    t = sub(r"교직원\s*(?:및|과|와|,|·|또는)\s*(?:재학\s*)?학생(?!회)|(?<![가-힣])학생\s*(?:및|과|와|,|·|또는)\s*교직원", _staff_students, t)
    _plain_q = {"본교", "및", "또는", "혹은", "단", "다만", "모든", "전체", *school_names}

    def _qualified_neg(m):
        if m.group(1) in _plain_q:
            return m.group(0)
        unresolved.append(f"단서가 붙은 제외 대상({m.group(1)} {m.group(2)})은 범위를 확인할 수 없음")
        return None
    t = sub(rf"([가-힣]{{2,}})\s+({_POPLIST})\s*(?:은|는|의)?\s*{_NEG}", _qualified_neg, t)
    t = sub(rf"({_POPLIST})\s*(?:은|는|의)?\s*{_NEG}", lambda m: add_pops(_pops(m.group(1)), "excluded"), t)
    t = sub(rf"\(\s*({_POPLIST})\s*포함\s*\)", lambda m: add_pops(_pops(m.group(1)), "also"), t)
    t = sub(rf"({_POPLIST})\s*도\s*(?:(?:지원|신청|참가|참여|응모)\s*)?가능(?:함|합니다)?",
            lambda m: add_pops(_pops(m.group(1)), "also"), t)
    t = sub(rf"({_POPLIST})\s*(?:(?:지원|신청|참가|참여|응모)\s*)?가능(?:함|합니다)?",
            lambda m: add_pops(_pops(m.group(1)), "listed"), t)
    t = sub(r"만\s*(?:지원|신청|참가|참여|응모)\s*가능(?:함|합니다)?|(?:지원|신청|참가|참여|응모)\s*가능(?:함|합니다)?",
            lambda m: None, t)
    t = sub(rf"{_POP}\s*또는\s*{_POP}", lambda m: m.group(0).replace("또는", " 및 "), t)
    def _grad_level(m):
        degrees["allowed"].add("대학원")
        word = re.sub(r"\s+", "", m.group(0))
        if word.startswith(("석사과정", "박사과정")) and "·" not in word:
            degrees.setdefault("levels", set()).add(word[:2])
    t = sub(r"석사\s*·\s*박사\s*과정|석사\s*과정|박사\s*과정|대학원생|대학원", _grad_level, t)
    t = sub(r"학부생|학부", lambda m: degrees["allowed"].add("학부"), t)
    t = sub(r"졸업\s*\(\s*예정\s*\)\s*자", lambda m: enroll["allowed"].update({"졸업", "졸업예정"}), t)
    t = sub(r"졸업\s*예정자", lambda m: enroll["allowed"].add("졸업예정"), t)
    t = sub(r"재학생|재학", lambda m: enroll["allowed"].add("재학"), t)
    t = sub(r"휴학생", lambda m: enroll["allowed"].add("휴학"), t)
    t = sub(r"졸업생", lambda m: enroll["allowed"].add("졸업"), t)
    t = sub(r"교직원", lambda m: enroll["allowed"].add("교직원"), t)
    if school_re:
        t = sub(rf"(?:{school_re})", lambda m: reqs.append(Req("school", {}, m.group(0))), t)

    if enroll["also"]:
        # '휴학생도 신청 가능' = 기본 대상(재학생)에 더해 휴학생도 가능. '휴학생만'으로 읽지 않는다.
        enroll["allowed"] |= enroll["also"] | {"재학"}
    inclusion_only = False
    if enroll["listed"]:
        # '재학생, 휴학생 가능'은 대상 나열. 재학생 없이 '휴학생 가능'만 있으면 다른 항목의 기본 대상에 더하는 말이다
        # (evaluate에서 다른 항목의 대상과 합친다. 기본 대상이 없으면 나열되지 않은 상태는 판단 불가).
        inclusion_only = not enroll["allowed"] and "재학" not in enroll["listed"]
        enroll["allowed"] |= enroll["listed"]
    if enroll["allowed"] or enroll["excluded"] or grad:
        reqs.append(Req("enrollment", {"allowed": enroll["allowed"], "excluded": enroll["excluded"], **grad,
                                       "inclusion_only": inclusion_only,
                                       "generic_student": enroll["generic_student"]}, "재학 상태"))
    if degrees["allowed"] or degrees["excluded"]:
        reqs.append(Req("degree", {"allowed": degrees["allowed"], "excluded": degrees["excluded"],
                                   "levels": degrees.get("levels", set())}, "학위 과정"))

    # 9) 해석하지 못한 나머지 → '확인할 수 없는 조건'. 숫자가 남아도 버리지 않는다(조건 누락 방지).
    toks = []
    for raw in re.split(r"[\s()\[\],·/~]+", t):
        tok = _PARTICLE.sub("", raw) if len(raw) > 1 else raw
        if tok and tok not in _FILLER and re.search(r"[가-힣A-Za-z0-9]", tok):
            toks.append(raw)
    leftover = " ".join(toks) or None
    ambiguous = None
    if leftover:
        reqs.append(Req("other", {"leftover": leftover}, _norm(text)))
        if _MODIFIER.search(leftover) or _MODIFIER.search(t):
            unresolved.append(f"제외·부정·예외 표현을 해석하지 못함({leftover})")
    kinds = {r.kind for r in reqs if r.kind not in ("school", "info", "no_limit")}
    if _OR_RE.search(t) and len(kinds) >= 2:
        ambiguous = "서로 다른 조건이 '또는'으로 이어져 AND/OR 해석이 불명확함"
    elif unresolved:
        ambiguous = "; ".join(unresolved)
    return ParsedItem(text=_norm(text), reqs=reqs, preferences=prefs, ambiguous=ambiguous, leftover=leftover)


# ── 판정 ─────────────────────────────────────────────────────────────────────

def _ym_to_int(y: int, m: int) -> int:
    return y * 12 + (m - 1)


def _check(req: Req, item: ParsedItem, p: UserProfile, ref: date, source: str | None) -> Check:
    k, d = req.kind, req.data

    def mk(cond: str, result: str, reason: str, needs: list[str] | None = None, uv: Any = None) -> Check:
        return Check(item=item.text, condition=cond, result=result, reason=reason, needs=needs or [],
                     user_value=None if uv is None else str(uv), source=source)

    if k == "school":
        if p.school_member is True:
            return mk("본교 소속", PASS, "본교 소속이라고 밝힘", uv="본교")
        if p.school_member is False:
            return mk("본교 소속", FAIL, "본교 소속이 아니라고 밝힘", uv="타교")
        return mk("본교 소속", UNKNOWN, "본교(가상대학교) 소속 여부를 알려주지 않음", ["school_member"])

    if k == "enrollment":
        allowed, excluded = set(d["allowed"]), set(d["excluded"])
        cond = "재학 상태: " + ("·".join(sorted(allowed)) or "제한 없음") + \
               (f" (제외: {'·'.join(sorted(excluded))})" if excluded else "")
        if d.get("before"):
            cond += f" / {d['before'][0]}년 {d['before'][1]}월 이전 졸업(예정)"
        if d.get("within_years"):
            cond += f" / 졸업 후 {d['within_years']}년 이내"
        if d.get("exact"):
            cond += f" / {d['exact'][0]}년 {d['exact'][1]}월 졸업(예정)"
        e = p.enrollment
        if e is None:
            return mk(cond, UNKNOWN, "재학 상태를 알려주지 않음", ["enrollment"])
        if e in excluded:
            return mk(cond, FAIL, f"{e} 상태는 제외 대상", uv=e)
        if not allowed:
            return mk(cond, PASS, "제외 대상이 아님", uv=e)
        ref_i = _ym_to_int(ref.year, ref.month)
        grad_i = None
        if p.graduation:
            gy, gm = map(int, p.graduation.split("-"))
            grad_i = _ym_to_int(gy, gm)
        if e == "졸업" and "졸업" in allowed:
            if d.get("within_years"):
                if grad_i is None:
                    return mk(cond, UNKNOWN, "졸업 시기를 알려주지 않음", ["graduation"], e)
                if grad_i > ref_i:
                    return mk(cond, UNKNOWN, "졸업했다고 했지만 졸업 시기가 기준일 이후임", ["graduation"], e)
                ok = ref_i - grad_i <= d["within_years"] * 12
                return mk(cond, PASS if ok else FAIL, f"졸업 시기 {p.graduation}", uv=f"졸업({p.graduation})")
            if d.get("before"):
                bound = _ym_to_int(*d["before"])
                if grad_i is None:
                    return (mk(cond, PASS, "이미 졸업했고 기한이 기준일 이후임", uv=e) if bound >= ref_i
                            else mk(cond, UNKNOWN, "졸업 시기를 알려주지 않음", ["graduation"], e))
                return mk(cond, PASS if grad_i <= bound else FAIL, f"졸업 시기 {p.graduation}",
                          uv=f"졸업({p.graduation})")
            return mk(cond, PASS, "졸업생 포함", uv=e)
        if e in ("재학", "휴학") and e in allowed:
            return mk(cond, PASS, f"{e}생 포함", uv=e)
        if e == "휴학" and d.get("generic_student"):
            return mk(cond, UNKNOWN, "'학생'에 휴학생이 포함되는지 원문에서 확인되지 않음", [f"조건 확인: {item.text}"], e)
        if d.get("inclusion_only"):
            return mk(cond, UNKNOWN, "추가로 가능한 대상만 적혀 있어 기본 대상인지 확인할 수 없음",
                      [f"조건 확인: {item.text}"], e)
        if d.get("exact") and (e in ("재학", "휴학") and "졸업예정" in allowed or e == "졸업" and "졸업" in allowed):
            if grad_i is None:
                return mk(cond, UNKNOWN, "졸업(예정) 시기를 알려주지 않음(학년으로 추정하지 않음)", ["graduation"], e)
            ok = grad_i == _ym_to_int(*d["exact"])
            return mk(cond, PASS if ok else FAIL, f"졸업(예정) 시기 {p.graduation}", uv=f"{e}({p.graduation})")
        if e in ("재학", "휴학") and "졸업예정" in allowed:
            if not d.get("before"):
                return mk(cond, UNKNOWN, "졸업예정자 범위가 명시되지 않아 판단할 수 없음", ["graduation"], e)
            if grad_i is None:
                return mk(cond, UNKNOWN, "졸업 예정 시기를 알려주지 않음(학년으로 추정하지 않음)", ["graduation"], e)
            bound = _ym_to_int(*d["before"])
            return mk(cond, PASS if grad_i <= bound else FAIL, f"졸업 예정 시기 {p.graduation}",
                      uv=f"{e}(졸업 예정 {p.graduation})")
        return mk(cond, FAIL, f"{e} 상태는 대상({'·'.join(sorted(allowed))})에 없음", uv=e)

    if k == "degree":
        allowed, excluded = set(d["allowed"]), set(d.get("excluded", ()))
        cond = "학위 과정: " + ("·".join(sorted(allowed)) or "제한 없음") + \
               (f" (제외: {'·'.join(sorted(excluded))})" if excluded else "")
        if p.degree is None:
            return mk(cond, UNKNOWN, "학위 과정(학부·대학원)을 알려주지 않음", ["degree"])
        if p.degree in excluded:
            return mk(cond, FAIL, f"{p.degree} 과정은 제외 대상", uv=p.degree)
        if not allowed:
            return mk(cond, PASS, "제외 대상 과정이 아님", uv=p.degree)
        levels = set(d.get("levels") or ())
        if p.degree == "대학원" and levels and len(levels) == 1:
            # 원문은 석사 또는 박사 과정만 대상인데 사용자 조건은 '대학원'만 알려 줌(석사·박사 구분 불가)
            return mk(cond + f" ({next(iter(levels))} 과정)", UNKNOWN,
                      f"{next(iter(levels))} 과정만 대상이라 대학원 과정 중 어느 과정인지 확인이 필요함", ["degree"], p.degree)
        return mk(cond, PASS if p.degree in allowed else FAIL,
                  "대상 과정" if p.degree in allowed else f"{p.degree} 과정은 대상이 아님", uv=p.degree)

    if k == "year":
        if d.get("any"):
            return mk("학년: 전 학년", PASS, "학년 제한 없음")
        lo, hi = d.get("min"), d.get("max")
        allowed_years, excluded_years = d.get("set"), d.get("exclude")
        if excluded_years:
            cond = "학년: " + "·".join(f"{y}" for y in excluded_years) + "학년 제외"
        elif allowed_years:
            cond = "학년: " + "·".join(f"{y}" for y in allowed_years) + "학년"
        else:
            cond = "학년: " + (f"{lo}~{hi}학년" if lo and hi and lo != hi else f"{lo}학년" if lo == hi else
                             f"{lo}학년 이상" if lo else f"{hi}학년 이하")
        enroll_req = next((r for r in item.reqs if r.kind == "enrollment"), None)
        if p.enrollment == "졸업" and enroll_req and "졸업" in enroll_req.data["allowed"]:
            return mk(cond, PASS, "졸업생은 학년 조건 해당 없음", uv="졸업")
        if p.degree == "대학원":
            return mk(cond, UNKNOWN, "학부 학년 기준을 대학원 과정에 적용할 수 있는지 불명확", uv="대학원")
        if p.year is None:
            return mk(cond, UNKNOWN, "학년을 알려주지 않음", ["year"])
        if excluded_years:
            ok = p.year not in excluded_years
        elif allowed_years:
            ok = p.year in allowed_years
        else:
            ok = (lo is None or p.year >= lo) and (hi is None or p.year <= hi)
        return mk(cond, PASS if ok else FAIL, f"{p.year}학년", uv=f"{p.year}학년")

    if k == "college":
        cond = "소속 단과대학: " + "·".join(d["colleges"])
        if p.department is None:
            return mk(cond, UNKNOWN, "학과를 알려주지 않음", ["department"])
        mine = college_of_department(p.department)
        if mine is None:
            return mk(cond, UNKNOWN, f"학과 표에 없는 학과라 판단 불가({MOCK_TABLE_NOTE})", uv=p.department)
        return mk(cond, PASS if mine in d["colleges"] else FAIL,
                  f"{mine} 소속({MOCK_TABLE_NOTE})", uv=p.department)

    if k == "team_year":
        who = "팀원 중 1명 이상" if d["role"] == "member" else "팀 대표자"
        cond = f"{who} {d['min']}학년 이상"
        if p.year is not None and p.year >= d["min"]:
            return mk(cond, PASS, f"본인이 {p.year}학년이므로 충족 가능", uv=f"{p.year}학년")
        return mk(cond, UNCONFIRMED, f"팀 구성 요건을 확인하지 못함: {cond}" +
                  ("" if p.year is None else f"(본인 {p.year}학년)"), uv=None if p.year is None else f"{p.year}학년")

    if k == "team":
        return mk(d["note"], UNCONFIRMED, f"필수 팀 구성 요건을 확인하지 못함: {d['note']}")

    if k == "info":
        return mk(d["note"], INFO, "참가 형태 안내(개인 자격 판정 대상 아님)")

    if k == "no_limit":
        return mk("전공 제한 없음", PASS, "전공 무관")

    if k == "department" and "names" in d:
        names = d["names"]
        cond = "대상 학과: " + ", ".join(names)
        if p.department is None:
            return mk(cond, UNKNOWN, "학과를 알려주지 않음", ["department"])
        if re.sub(r"\s+", "", p.department) in {re.sub(r"\s+", "", x) for x in names}:
            return mk(cond, PASS, "대상 학과와 같음(학과 조건만 충족, 다른 조건은 따로 판정)", uv=p.department)
        return mk(cond, UNKNOWN, "대상 학과가 아님. 복수·연계 전공 등으로 인정되는지는 원문·주관 부서 확인 필요",
                  [f"조건 확인: {req.text}"], p.department)

    if k == "department":
        user_groups = groups_of_department(p.department)
        if "exclude" in d:
            ex, unk = groups_of_phrase(d["exclude"])
            cond = f"제외 학과: {d['exclude']} 관련 학과"
            if p.department is None:
                return mk(cond, UNKNOWN, "학과를 알려주지 않음", ["department"])
            if unk or not ex:
                return mk(cond, UNKNOWN, f"학과 표현을 해석할 수 없음({MOCK_TABLE_NOTE})", uv=p.department)
            if not user_groups:
                return mk(cond, UNKNOWN, f"학과군 표에 없는 학과라 판단 불가({MOCK_TABLE_NOTE})", uv=p.department)
            if user_groups & ex:
                return mk(cond, FAIL, "제외 대상 학과에 해당", uv=p.department)
            return mk(cond, PASS, "제외 대상 학과가 아님", uv=p.department)
        inc, unk = groups_of_phrase(d["include"])
        cond = f"대상 학과: {d['include']}" + (" 관련 학과" if d.get("fuzzy") else "계열")
        if p.department is None:
            return mk(cond, UNKNOWN, "학과를 알려주지 않음", ["department"])
        if unk or not inc:
            return mk(cond, UNKNOWN, f"학과 표현을 해석할 수 없음({MOCK_TABLE_NOTE})", uv=p.department)
        if not user_groups:
            return mk(cond, UNKNOWN, f"학과군 표에 없는 학과라 판단 불가({MOCK_TABLE_NOTE})", uv=p.department)
        if user_groups & inc:
            return mk(cond, PASS, "대상 학과군에 해당", uv=p.department)
        if d.get("fuzzy"):
            return mk(cond, UNKNOWN, "'관련 학과'의 범위가 불명확해 주관 부서 확인 필요", uv=p.department)
        return mk(cond, FAIL, "대상 계열에 해당하지 않음", uv=p.department)

    if k == "gpa":
        scope = d.get("scope", "last_term")
        label = {"last_term": "직전 학기 ", "total": "누적(전체) ", "unspecified": ""}[scope]
        cond = f"{label}평점 {d['min']:g} 이상" + (f" ({d['scale']:g} 만점)" if d.get("scale") else "")
        if d.get("scale") and d["scale"] != 4.5:
            return mk(cond, UNKNOWN, "4.5 만점이 아닌 기준이라 입력한 평점과 비교할 수 없음", [f"조건 확인: {req.text}"])
        if scope == "total":
            return mk(cond, UNKNOWN, "누적(전체) 평점 조건이지만 입력값은 직전 학기 평점뿐", [f"조건 확인: {req.text}"])
        if scope == "unspecified":
            return mk(cond, UNKNOWN, "직전 학기 평점인지 누적 평점인지 원문에서 확인되지 않음(추정하지 않음)",
                      [f"조건 확인: {req.text}"])
        if p.gpa is None:
            return mk(cond, UNKNOWN, "직전 학기 평점을 알려주지 않음", ["gpa"])
        return mk(cond, PASS if p.gpa >= d["min"] else FAIL, "4.5 만점 기준으로 비교", uv=p.gpa)

    if k == "credits":
        return mk(f"이수학점 {d['min']}학점 이상", UNKNOWN, "이수학점은 이 서비스에서 받지 않는 정보", ["credits"])

    if k == "language":
        alts, mode = d["alternatives"], d.get("mode", "any")
        sep = " 그리고 " if mode == "all" else " 또는 "
        cond = (sep.join(f"{lab} 이상" for _, _, lab in alts) or "공인 어학 성적 보유") + \
               (" (상응 성적 인정)" if d["equivalent_ok"] and alts else "")
        if not p.language_scores:
            return mk(cond, UNKNOWN, "어학 성적을 알려주지 않음", ["language_scores"])
        mine = {_lang(s.test): s.score for s in p.language_scores}
        uv = ", ".join(f"{t} {s:g}" for t, s in mine.items())
        if d.get("generic"):
            return mk(cond, PASS, "공인 어학 성적이 있다고 밝힘", uv=uv)
        # 시험별 결과: True(충족)·False(미달)·None(점수 없음 또는 비교 불가)
        res = [None if score is None or test not in mine else mine[test] >= score for test, score, _ in alts]
        if mode == "all":
            if res and all(r is True for r in res):
                return mk(cond, PASS, "모든 기준 시험을 충족", uv=uv)
            if any(r is False for r in res):
                return mk(cond, FAIL, "함께 요구된 시험 중 기준에 못 미치는 시험이 있음", uv=uv)
            return mk(cond, UNKNOWN, "함께 요구된 시험 중 점수를 알 수 없는 시험이 있음", ["language_scores"], uv)
        if any(r is True for r in res):
            return mk(cond, PASS, "기준 시험 중 하나를 충족", uv=uv)
        if res and all(r is False for r in res) and not d["equivalent_ok"]:
            return mk(cond, FAIL, "제시한 어학 성적이 기준에 못 미침", uv=uv)
        return mk(cond, UNKNOWN, "기준 시험 점수가 없거나 미달이며, 상응 성적 인정 범위는 공고 확인 필요",
                  ["language_scores"], uv)

    # other: 해석하지 못한 조건
    return mk(req.text, UNKNOWN, "사용자 정보로 확인할 수 없는 조건", [f"조건 확인: {req.text}"])


def evaluate(items: list[dict[str, Any]], profile: UserProfile, *, ref: date, school_names: tuple[str, ...],
             limits: list[str] | None = None) -> EligibilityResult:
    """items: notice_meta.eligibility['items'] ({text, source, quote}). limits: 판정을 제한하는 사유(있으면 단정 금지)."""
    limits = list(limits or [])
    seen: set[str] = set()
    parsed: list[tuple[ParsedItem, str | None]] = []
    for it in items:
        key = re.sub(r"\s+", "", _norm(it.get("text", "")))
        if not key or key in seen:
            continue
        seen.add(key)
        parsed.append((parse_item(it["text"], school_names), it.get("source")))

    # 별도 항목의 대상 나열('재학생' + '휴학생 가능')은 다른 항목의 기본 대상에 더한다(같은 종류 대상의 합집합).
    enroll_reqs = [r for pi, _ in parsed for r in pi.reqs if r.kind == "enrollment"]
    extra = set().union(*(r.data["allowed"] for r in enroll_reqs if r.data.get("inclusion_only")))
    bases = [r for r in enroll_reqs if not r.data.get("inclusion_only") and r.data["allowed"]]
    if extra and bases:
        for r in bases:
            r.data["allowed"] = set(r.data["allowed"]) | extra
        for pi, _ in parsed:
            pi.reqs = [r for r in pi.reqs if not (r.kind == "enrollment" and r.data.get("inclusion_only"))]

    checks: list[Check] = []
    prefs: list[str] = []
    notes: list[str] = []
    for pi, src in parsed:
        prefs += pi.preferences
        item_checks = []
        for r in pi.reqs:
            c = _check(r, pi, profile, ref, src)
            c.scope = "team" if r.kind in TEAM_KINDS else "personal"
            item_checks.append(c)
        if pi.ambiguous:
            item_checks = [Check(item=pi.text, condition=pi.text, result=UNKNOWN, reason=pi.ambiguous, source=src)]
        checks += item_checks
    if any("학과" in c.condition and "판단 불가" in c.reason for c in checks):
        notes.append(MOCK_TABLE_NOTE)

    missing = sorted({FIELD_LABELS.get(n, n) for c in checks for n in c.needs if c.result == UNKNOWN})
    if not parsed:
        limits.append("지원 자격 정보가 없음")
    elif not checks and prefs:
        # 우대 조건만 있고 필수 조건을 하나도 확인하지 못했으면 '조건 없음(지원 가능)'으로 보지 않는다
        checks.append(Check(item=" / ".join(pi.text for pi, _ in parsed), condition="필수 지원 자격",
                            result=UNKNOWN, reason="우대 조건만 확인되고 필수 지원 자격은 확인하지 못함"))
    personal = {c.result for c in checks if c.scope == "personal"}
    team = [c for c in checks if c.scope == "team"]
    if limits:
        personal_verdict = "unknown"
    elif FAIL in personal:
        personal_verdict = "ineligible"
    elif UNKNOWN in personal:
        personal_verdict = "unknown"
    else:
        personal_verdict = "eligible"
    team_status = "none" if not team else ("unconfirmed" if any(c.result != PASS for c in team) else "confirmed")
    if personal_verdict == "eligible" and team_status == "unconfirmed":
        verdict = "unknown"
        missing = sorted(set(missing) | {"팀 구성 요건"})
    else:
        verdict = personal_verdict
    team_requirements = [{"condition": c.condition, "result": c.result, "reason": c.reason} for c in team]
    return EligibilityResult(verdict=verdict, reliable=not limits, checks=checks, missing_info=missing,
                             personal_verdict=personal_verdict, team_status=team_status,
                             team_requirements=team_requirements, preferences=prefs, limits=limits, notes=notes)
