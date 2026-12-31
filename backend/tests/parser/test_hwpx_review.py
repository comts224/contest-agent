"""PR #1 리뷰 회귀: HWPX 한 칸짜리 표의 문단·줄바꿈, 병합 셀, 표 안의 표, 그림(정보 손실은 partial)."""

from backend.parser.hwpx import parse_hwpx
from backend.tests.parser.conftest import make_hwpx, para, section

S0 = "Contents/section0.xml"


def tc(content: str, col: int | None = None, row: int | None = None, cs: int = 1, rs: int = 1) -> str:
    addr = f'<hp:cellAddr colAddr="{col}" rowAddr="{row}"/>' if col is not None else ""
    return f'<hp:tc><hp:subList>{content}</hp:subList>{addr}<hp:cellSpan colSpan="{cs}" rowSpan="{rs}"/></hp:tc>'


def tbl(rows: list[list[str]]) -> str:
    return "<hp:p><hp:run><hp:tbl>" + "".join("<hp:tr>" + "".join(r) + "</hp:tr>" for r in rows) + "</hp:tbl></hp:run></hp:p>"


def parse(body: str):
    return parse_hwpx(make_hwpx({S0: section(body)}))


def test_single_cell_table_keeps_paragraphs_and_line_breaks():
    box = tbl([[tc(para("지원 자격") + para("가상대학교 재학생")
                   + '<hp:p><hp:run><hp:t>휴학생 제외<hp:lineBreak/>(4학년은 가산점)</hp:t></hp:run></hp:p>', 0, 0)]])
    r = parse(para("안내") + box)
    assert r.status == "ok", r.reasons
    assert r.text.splitlines() == ["안내", "[표]", "지원 자격", "가상대학교 재학생", "휴학생 제외", "(4학년은 가산점)"]


def test_row_span_header_repeated_on_each_row():
    t = tbl([
        [tc(para("구분"), 0, 0), tc(para("일정"), 1, 0)],
        [tc(para("심사 일정"), 0, 1, rs=2), tc(para("2027. 1. 10. 서류 심사"), 1, 1)],
        [tc(para("2027. 1. 20. 결과 발표"), 1, 2)],
        [tc(para("비고: 일정은 변경될 수 있음"), 0, 3, cs=2)],
    ])
    r = parse(t)
    assert r.status == "ok", r.reasons
    assert r.text.splitlines() == ["[표]", "구분 | 일정", "심사 일정 | 2027. 1. 10. 서류 심사",
                                   "심사 일정 | 2027. 1. 20. 결과 발표", "비고: 일정은 변경될 수 있음"]


def test_row_span_without_cell_addresses():
    t = tbl([[tc(para("신청")), tc(para("2026. 12. 1. ~ 12. 20."))],
             [tc(para("제출 서류"), rs=2), tc(para("신청서"))],
             [tc(para("재학증명서"))]])
    r = parse(t)
    assert r.status == "ok"
    assert r.text.splitlines()[1:] == ["신청 | 2026. 12. 1. ~ 12. 20.", "제출 서류 | 신청서", "제출 서류 | 재학증명서"]


def test_nested_table_keeps_rows():
    inner = tbl([[tc(para("학년"), 0, 0), tc(para("3학년 이상"), 1, 0)],
                 [tc(para("평점"), 0, 1), tc(para("3.0 이상"), 1, 1)]])
    r = parse(tbl([[tc(para("세부 자격"), 0, 0), tc(inner, 1, 0)]]))
    assert r.status == "ok"
    assert r.text.splitlines() == ["[표]", "세부 자격 | [안쪽 표 1]", "[안쪽 표 1]", "[표]", "학년 | 3학년 이상", "평점 | 3.0 이상"]


def test_cell_address_mismatch_is_partial():
    t = tbl([[tc(para("A"), 0, 0), tc(para("B"), 1, 0)],
             [tc(para("C"), 0, 1, rs=2), tc(para("D"), 1, 1)],
             [tc(para("E"), 0, 2)]])  # (0,2)는 위 칸의 세로 병합 자리 → 주소가 구조와 맞지 않음
    r = parse(t)
    assert r.status == "partial" and "table_cell_address_mismatch" in r.reasons


def test_images_are_reported_not_dropped_silently():
    pic = '<hp:p><hp:run><hp:pic id="1"><hp:img binaryItemIDRef="image1"/></hp:pic></hp:run></hp:p>'
    r = parse(para("모집 요강") + pic + tbl([[tc(para("지원 자격"), 0, 0), tc(pic, 1, 0)]]))
    assert r.status == "partial"
    assert "images_not_extracted(2)" in r.reasons
    assert r.text.splitlines()[0] == "모집 요강"


def test_ragged_rows_without_addresses_is_partial():
    # 12/31 독립 검증: 칸 주소·병합 정보 없이 행마다 칸 수가 다르면 머리와 값의 짝이 어긋났을 수 있다
    r = parse(tbl([[tc(para("구분")), tc(para("내용")), tc(para("비고"))], [tc(para("자격")), tc(para("재학생"))]]))
    assert r.status == "partial" and "table_row_width_mismatch" in r.reasons
    assert "자격 | 재학생" in r.text.splitlines()  # 읽은 글은 남긴다


def test_merged_rows_keep_equal_width_and_stay_ok():
    r = parse(tbl([[tc(para("X"), 0, 0, cs=2, rs=2), tc(para("a"), 2, 0)], [tc(para("b"), 2, 1)],
                   [tc(para("c1"), 0, 2), tc(para("c2"), 1, 2), tc(para("c3"), 2, 2)]]))
    assert r.status == "ok", r.reasons
