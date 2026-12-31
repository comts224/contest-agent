"""PR #1 리뷰 회귀: 두 자리 연도, 연말·연초 신청 기간, 날짜 역할(신청 마감으로 인정하지 않는 일정).

모델이 낸 날짜 후보를 검증기에 넣어 저장될 신청 기간을 본다(API 호출 없음).
"""

from datetime import date, time

import pytest

from backend.extractor.schema import Extraction
from backend.extractor.validate import validate


def run(body: str, start=(), end=(), posted=date(2026, 12, 15)):
    ex = Extraction.model_validate({
        "apply_type": "period",
        "apply_start_candidates": [{"source": "body", **c} for c in start],
        "apply_end_candidates": [{"source": "body", **c} for c in end]})
    return validate(ex, {"body": body}, {}, posted)


def rejected(v) -> list[str]:
    return v.field_status["apply_period"].get("date_roles_rejected", [])


# ── 두 자리 연도·연말연초 ──────────────────────────────────────────────────────

def test_two_digit_year_range_across_new_year():
    body = "[가상] 겨울 공모전\n- 신청 기간: 26. 12. 21.(월) ~ 27. 1. 9.(토)"
    v = run(body, start=[{"date": "2026-12-21", "quote": "신청 기간: 26. 12. 21.(월)"}],
            end=[{"date": "2027-01-09", "quote": "신청 기간: 26. 12. 21.(월) ~ 27. 1. 9.(토)"}])
    assert (v.apply_start_date, v.apply_end_date) == (date(2026, 12, 21), date(2027, 1, 9))
    assert v.field_status["apply_period"]["status"] == "confirmed"
    assert any("two_digit_year" in n for n in v.field_status["apply_period"]["year_inferred"])


def test_two_digit_year_compact_and_apostrophe_forms():
    v = run("- 접수: 26.12.21~27.01.09", end=[{"date": "2027-01-09", "quote": "접수: 26.12.21~27.01.09"}])
    assert v.apply_end_date == date(2027, 1, 9)
    v = run("- 신청 마감: '27. 1. 9.(토) 18:00",
            end=[{"date": "2027-01-09", "time": "18:00", "quote": "신청 마감: '27. 1. 9.(토) 18:00"}])
    assert (v.apply_end_date, v.apply_end_time) == (date(2027, 1, 9), time(18, 0))
    v = run("- 신청 기간: 26년 12월 21일 ~ 27년 1월 9일", end=[{"date": "2027-01-09", "quote": "27년 1월 9일"}])
    assert v.apply_end_date == date(2027, 1, 9)


def test_two_digit_year_is_not_replaced_by_posted_year():
    """'25년 12월 31일'을 게시일 기준 2026년으로 바꿔 확정하지 않는다."""
    body = "- 신청 마감: 25년 12월 31일"
    for model_date in ("2026-12-31", "2025-12-31"):
        v = run(body, end=[{"date": model_date, "quote": "신청 마감: 25년 12월 31일"}], posted=date(2026, 12, 20))
        assert v.apply_end_date is None, model_date
        assert v.field_status["apply_period"]["status"] == "unknown"
    assert any("two_digit_year_out_of_window" in i or "year_not_matching_quote" in i for i in v.issues)


def test_year_less_range_across_new_year():
    body = "- 신청 기간: 12. 21.(월) ~ 1. 9.(토)"
    v = run(body, start=[{"date": "12-21", "quote": "신청 기간: 12. 21.(월)"}],
            end=[{"date": "01-09", "quote": "신청 기간: 12. 21.(월) ~ 1. 9.(토)"}])
    assert (v.apply_start_date, v.apply_end_date) == (date(2026, 12, 21), date(2027, 1, 9))


def test_time_after_date_is_not_read_as_day():
    v = run("- 접수 마감: 12. 11. 18:00", end=[{"date": "2026-12-11", "time": "18:00", "quote": "접수 마감: 12. 11. 18:00"}],
            posted=date(2026, 12, 1))
    assert (v.apply_end_date, v.apply_end_time) == (date(2026, 12, 11), time(18, 0))


# ── 신청 기간으로 인정하는 항목명 ─────────────────────────────────────────────

@pytest.mark.parametrize("line", [
    "- 공모 기간: 2026. 12. 1.(화) ~ 2026. 12. 31.(목)",
    "- 신청 기간(심사 전): 2026. 12. 1.(화) ~ 2026. 12. 31.(목)",
    "- 신청 기간(서류 심사 전 접수) : 2026. 12. 1.(화) ~ 2026. 12. 31.(목)",
    "- 지원 기간: 2026. 12. 1.(화) ~ 2026. 12. 31.(목) (지원서 온라인 접수)",
])
def test_apply_labels_accepted(line):
    v = run(line, end=[{"date": "2026-12-31", "quote": line.lstrip("- ")}], posted=date(2026, 11, 25))
    assert v.apply_end_date == date(2026, 12, 31), rejected(v)


# ── 신청 마감으로 인정하지 않는 일정 ──────────────────────────────────────────

@pytest.mark.parametrize("line,label", [
    ("- 시상자 서류 제출: 2027. 1. 20.(수)까지", "선정 후"),
    ("- 수상자 서류 제출: 2027. 1. 20.(수)", "선정 후"),
    ("- 최종 합격자 서류 제출 기한: 2027. 1. 20.(수)", "선정 후"),
    ("- 신청 취소: 2027. 1. 20.(수)까지 가능", "선정 후"),
    ("- 등록금 납부(등록): 2027. 2. 24.(수)", "선정 후"),
    ("- 수강 신청 정정 기간: 2027. 1. 20.(수)", "선정 후"),
    ("- 모집 결과: 2027. 1. 5.(화) 개별 안내", "결과 발표"),
    ("- 신청자 사전모임: 2026. 12. 28.(월) 15:00", "행사"),
    ("- 지원 기간: 2027. 1. 20.(수) ~ 2027. 2. 24.(수) (월 50만 원 지급)", "지원금"),
    ("- 지원 기간: 2027. 1. 20.(수)", "역할 미확인"),
])
def test_non_apply_dates_rejected(line, label):
    body = "[가상] 공지\n- 참가 신청: 2026. 12. 1.(화) ~ 2026. 12. 20.(일)\n" + line
    end = {"2027-01-20": "2027. 1. 20.", "2027-02-24": "2027. 2. 24.", "2027-01-05": "2027. 1. 5.",
           "2026-12-28": "2026. 12. 28."}
    key = next(k for k, frag in end.items() if frag in line)
    v = run(body, end=[{"date": key, "quote": line.lstrip("- ")}], posted=date(2026, 11, 25))
    assert v.apply_end_date is None, line
    assert rejected(v) and label.split()[0] in rejected(v)[0], rejected(v)


def test_real_apply_deadline_kept_when_other_dates_offered():
    body = ("[가상] 공지\n- 참가 신청: 2026. 12. 1.(화) ~ 2026. 12. 20.(일)\n"
            "- 신청자 사전모임: 2026. 12. 28.(월)\n- 시상자 서류 제출: 2027. 1. 20.(수)")
    v = run(body, end=[{"date": "2026-12-20", "quote": "참가 신청: 2026. 12. 1.(화) ~ 2026. 12. 20.(일)"},
                       {"date": "2026-12-28", "quote": "신청자 사전모임: 2026. 12. 28.(월)"},
                       {"date": "2027-01-20", "quote": "시상자 서류 제출: 2027. 1. 20.(수)"}], posted=date(2026, 11, 25))
    assert v.apply_end_date == date(2026, 12, 20)
    assert v.field_status["apply_period"]["status"] == "confirmed"
    assert len(rejected(v)) == 2
