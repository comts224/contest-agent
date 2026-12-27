from datetime import date, datetime, time
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from backend.agent.clock import KST, ReferenceClock, recruit_status
from backend.agent.profile import UserProfile, grounded_fields

S = ("가상대학교", "본교")


def test_grounding_accepts_only_stated_values():
    texts = ["나는 컴퓨터공학과 3학년 재학생이야"]
    ok, rej = grounded_fields({"department": "컴퓨터공학과", "year": 3, "enrollment": "재학", "degree": "학부",
                               "school_member": True, "gpa": 4.0}, texts, S)
    assert ok == {"department": "컴퓨터공학과", "year": 3, "enrollment": "재학"}
    assert set(rej) == {"degree", "school_member", "gpa"}


def test_grounding_school_graduation_language():
    texts = ["가상대학교 학부생이고 2027년 2월 졸업 예정이야", "토익 800점 있어"]
    ok, rej = grounded_fields({"school_member": True, "degree": "학부", "graduation": "2027-02",
                               "language_scores": [{"test": "토익", "score": 800}], "enrollment": "졸업"}, texts, S)
    assert ok["school_member"] is True and ok["degree"] == "학부" and ok["graduation"] == "2027-02"
    assert ok["language_scores"] == [{"test": "토익", "score": 800}]
    assert "enrollment" in rej  # '졸업 예정'은 졸업 상태가 아님


def test_profile_rejects_extra_fields_and_bad_values():
    with pytest.raises(ValidationError):
        UserProfile(name="홍길동")
    with pytest.raises(ValidationError):
        UserProfile(gpa=5.0)
    assert UserProfile(graduation="2027-2").graduation == "2027-02"
    p = UserProfile(year=3).merged(UserProfile(department="경영학과"))
    assert p.year == 3 and p.department == "경영학과"


def meta(**kw):
    base = dict(extraction_status="ok", apply_type="period", apply_start_date=date(2026, 12, 1), apply_start_time=None,
                apply_end_date=date(2026, 12, 28), apply_end_at=datetime(2026, 12, 28, 18, 0, tzinfo=KST),
                field_status={"apply_period": {"status": "confirmed"}})
    base.update(kw)
    return SimpleNamespace(**base)


def at(h, m=0, d=28):
    return datetime(2026, 12, d, h, m, tzinfo=KST)


def test_status_respects_deadline_time():
    assert recruit_status(meta(), at(17, 59))[0] == "open"
    assert recruit_status(meta(), at(18, 1))[0] == "closed"
    assert recruit_status(meta(apply_start_date=date(2027, 1, 2)), at(12))[0] == "upcoming"
    assert recruit_status(meta(apply_type="rolling", apply_end_date=None, apply_end_at=None), at(12))[0] == "rolling"
    assert recruit_status(meta(apply_start_date=None), at(12)) == ("open", "시작일 미확인")
    assert recruit_status(meta(field_status={"apply_period": {"status": "conflict", "reason": "x"}}), at(12))[0] == \
        "unknown_period"
    assert recruit_status(None, at(12))[0] == "unknown_period"
    assert recruit_status(meta(extraction_status="failed"), at(12))[0] == "unknown_period"


def test_clock_modes():
    demo = ReferenceClock("demo", datetime(2026, 12, 28, 12, 0, tzinfo=KST))
    assert demo.now() == at(12) and demo.describe()["demo_mode"] is True
    assert "시연" in demo.describe()["label"]
    real = ReferenceClock("real", at(12), _now=lambda: datetime(2027, 1, 1, 0, 0, tzinfo=KST))
    assert real.now().year == 2027 and real.describe()["demo_mode"] is False


def test_clock_from_settings():
    st = SimpleNamespace(reference_date="2026-12-28", reference_time="12:00", clock_mode="demo")
    assert ReferenceClock.from_settings(st).now().time() == time(12, 0)
