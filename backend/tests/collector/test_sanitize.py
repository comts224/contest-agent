"""HTML 정제·개인정보 제거 단위 테스트."""

from __future__ import annotations

import pytest

from backend.collector.sanitize import EMAIL_MASK, PHONE_MASK, RRN_MASK, clean_html, html_to_text, scrub_text


@pytest.mark.parametrize("tag", ["script", "style", "iframe", "object", "form", "noscript", "template",
                                 "svg", "textarea", "select"])
def test_dangerous_elements_removed_with_content(tag):
    out = clean_html(f"<p>앞</p><{tag}>alert('위험')</{tag}><p>뒤</p>")
    assert f"<{tag}" not in out and "위험" not in out and "앞" in out and "뒤" in out


def test_void_and_resource_tags_removed():
    out = clean_html('<p>a<embed src="x.swf"><img src="x" onerror="e()"><input value="v"><link rel="x"><meta charset="u">b</p>')
    assert out == "<p>ab</p>"


def test_event_and_style_attributes_removed():
    out = clean_html('<p onclick="x()" onmouseover="y()" style="c" class="k" id="i" data-x="1">본문</p>'
                     '<td colspan="2" onclick="z()" rowspan="x">c</td>')
    assert out.startswith("<p>본문</p>") and "on" not in out.replace("본문", "")
    assert 'colspan="2"' in out and "rowspan" not in out


@pytest.mark.parametrize("href", ["javascript:alert(1)", " JaVaScRiPt:alert(1)", "java\tscript:alert(1)",
                                  "data:text/html;base64,PHNjcmlwdD4=", "vbscript:x", "mailto:a@example.com",
                                  "tel:000-0000-0000", "https://x.example/?mail=a@example.com"])
def test_unsafe_or_personal_hrefs_dropped(href):
    out = clean_html(f'<a href="{href}">링크</a>')
    assert out == "<a>링크</a>"


@pytest.mark.parametrize("href", ["https://www.example.org/a", "/files/1001/a.pdf", "notices?page=2"])
def test_safe_hrefs_kept(href):
    assert f'href="{href}"' in clean_html(f'<a href="{href}" target="_blank">링크</a>')


def test_unknown_tags_unwrapped_and_comments_removed():
    out = clean_html("<custom-box><font color=red>내용</font></custom-box><!-- 담당 010-1234-5678 -->")
    assert out == "내용"


@pytest.mark.parametrize("text", [
    "a@example.com", "first.last+tag@dept.example.ac.kr", "010-1234-5678", "010 1234 5678", "01012345678",
    "063-270-0000", "(063)270-0000", "02-123-4567", "000-0000-0101", "+82 10-1234-5678", "+82-63-270-0000",
    "1588-1234", "063.270.0000", "0632700000",
])
def test_personal_info_masked(text):
    out = scrub_text(f"문의: {text} 끝")
    assert text not in out and (EMAIL_MASK in out or PHONE_MASK in out) and out.endswith(" 끝")


def test_resident_number_masked():
    assert scrub_text("주민번호 900101-1234567") == f"주민번호 {RRN_MASK}"


@pytest.mark.parametrize("text", [
    "2026-12-01", "2026. 12. 1.(화) 17:00", "2027.01.07 ~ 2027.01.14 18:00", "정원 60명", "상금 100만 원",
    "TOEIC 750점 이상", "학점 3.5/4.5", "학번 202412345", "12월 22일(화)부터 1월 10일(일)까지", "1층 101호",
    "공지 번호 1001", "평점 0.5 이상",
])
def test_ordinary_text_not_masked(text):
    assert scrub_text(text) == text


def test_split_personal_info_across_tags_removed():
    out = clean_html("<p>담당 010-<b>1234</b>-5678 입니다</p><p>다른 <b>강조</b> 문단</p>")
    assert "1234" not in out and PHONE_MASK in out
    assert "<b>강조</b>" in out  # 개인정보가 없는 문단의 서식은 유지


def test_html_to_text_lines_and_masking():
    html = clean_html("<h3>지원 대상</h3><ul><li>재학생</li><li>문의&nbsp;a@example.com</li></ul>"
                      "<p>1행<br>2행</p><table><tr><td>A</td><td>B</td></tr></table>")
    assert html_to_text(html) == f"지원 대상\n재학생\n문의 {EMAIL_MASK}\n1행\n2행\nA B"
