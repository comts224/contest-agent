"""모집 취소 표시 판별·정규화(DB 불필요)."""

import pytest

from backend.changes.signals import detect_cancellation, norm_text, numbers_in


@pytest.mark.parametrize("title,body", [
    ("[취소] 겨울 캠프 참가자 모집", "본문"),
    ("(모집취소) 특강 안내", "본문"),
    ("겨울 캠프 참가자 모집", "■ 안내\n부득이하게 본 행사가 취소되었습니다."),
    ("특강 안내", "강사 사정으로 특강이 취소됩니다."),
    ("공모전", "공모전 모집이 전면 취소되었음을 알려드립니다."),
])
def test_cancellation_detected(title, body):
    c = detect_cancellation(title, body)
    assert c.cancelled and c.quote


@pytest.mark.parametrize("title,body", [
    ("겨울 캠프 참가자 모집", "중복 신청 시 신청을 취소합니다."),
    ("겨울 캠프 참가자 모집", "신청 취소는 1월 5일까지 가능합니다."),
    ("겨울 캠프", "무단 불참 시 다음 프로그램 신청이 취소될 수 있습니다."),
    ("겨울 캠프", "취소 및 환불 규정: 행사 3일 전까지 전액 환불"),
    ("취소선 디자인 공모전", "취소선 효과를 활용한 디자인"),
    ("겨울 캠프", "본문"),
])
def test_conditional_or_applicant_cancellation_is_not_cancellation(title, body):
    assert not detect_cancellation(title, body).cancelled


def test_norm_and_numbers():
    assert norm_text("- 가상대학교 학부 재학생 (휴학생 제외)") == norm_text("가상대학교  학부재학생(휴학생 제외).")
    assert numbers_in("선착순 1,200명 (팀당 4명)") == [4, 1200]
    assert numbers_in(None) == []
