"""수집한 HTML·텍스트 정제: 실행 가능한 요소 제거와 개인정보 제거.

- 허용 목록(whitelist) 방식: 문서 구조 태그만 남기고 그 밖의 태그는 내용만 남긴다.
  script·iframe·object·form 등 실행/삽입 요소는 내용째 제거한다.
- 속성은 a[href](http/https/상대 경로만), td/th[colspan,rowspan]만 남긴다. on* 이벤트·style 등은 모두 제거.
- 개인정보: 이메일·전화번호(부서 대표 번호 포함)·주민등록번호 형식을 치환 문구로 바꾼다.
  mailto:/tel: 링크는 href를 지운다. HTML 주석도 지운다.
- 태그로 쪼개진 개인정보(예: 010-<b>1234</b>-5678)는 해당 요소를 평문으로 바꿔 제거한다.
- 저장 전 HTML과 본문 텍스트 모두에 적용한다.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from bs4 import BeautifulSoup, Comment, NavigableString
from bs4.element import CData, Declaration, Doctype, ProcessingInstruction, Tag

EMAIL_MASK = "[이메일 비공개]"
PHONE_MASK = "[전화번호 비공개]"
RRN_MASK = "[주민등록번호 비공개]"

RRN_RE = re.compile(r"(?<!\d)\d{6}-[1-4]\d{6}(?!\d)")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
PHONE_RES = (
    # +82 10-1234-5678, +82-2-123-4567
    re.compile(r"\+82[ .-]?\(?0?\d{1,2}\)?[ .-]?\d{3,4}[ .-]?\d{4}(?![\d])"),
    # 010-1234-5678, 02-123-4567, 063 270 0000, (063)270-0000, 000-0000-0000
    re.compile(r"(?<![\d-])(?:\(0\d{1,2}\)|0\d{1,2})[ .-]?\d{3,4}[ .-]\d{4}(?![\d-])"),
    # 01012345678, 0632700000 (구분자 없음)
    re.compile(r"(?<!\d)0\d{9,10}(?!\d)"),
    # 대표번호 1588-0000
    re.compile(r"(?<![\d-])1[5-9]\d{2}-\d{4}(?![\d-])"),
)

ALLOWED_TAGS = {
    "p", "br", "ul", "ol", "li", "h1", "h2", "h3", "h4", "h5", "h6", "strong", "b", "em", "i", "u", "s",
    "sub", "sup", "span", "div", "table", "thead", "tbody", "tfoot", "tr", "th", "td", "caption",
    "blockquote", "pre", "code", "hr", "a", "dl", "dt", "dd",
}
# 내용째 제거(실행·삽입·입력 요소, 외부 리소스)
DROP_TAGS = {
    "script", "style", "iframe", "frame", "frameset", "object", "embed", "applet", "noscript", "template",
    "svg", "math", "form", "input", "button", "textarea", "select", "option", "link", "meta", "base", "head",
    "title", "img", "video", "audio", "source", "track", "picture", "canvas", "portal", "dialog",
}
ALLOWED_ATTRS = {"a": {"href"}, "td": {"colspan", "rowspan"}, "th": {"colspan", "rowspan"}}
SAFE_SCHEMES = {"", "http", "https"}


def scrub_text(text: str) -> str:
    text = RRN_RE.sub(RRN_MASK, text)
    text = EMAIL_RE.sub(EMAIL_MASK, text)
    for rx in PHONE_RES:
        text = rx.sub(PHONE_MASK, text)
    return text


def has_pii(text: str) -> bool:
    return scrub_text(text) != text


def _safe_href(href: str) -> bool:
    compact = re.sub(r"[\x00-\x20]", "", href)
    scheme = urlsplit(compact).scheme.lower()
    return scheme in SAFE_SCHEMES and not has_pii(href)


def clean_html(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for node in soup.find_all(string=lambda s: isinstance(s, (Comment, CData, Declaration, Doctype,
                                                               ProcessingInstruction))):
        node.extract()
    for tag in soup.find_all(list(DROP_TAGS)):
        if not tag.decomposed:
            tag.decompose()
    for tag in list(soup.find_all(True)):
        if tag.name not in ALLOWED_TAGS:
            tag.unwrap()
            continue
        allowed = ALLOWED_ATTRS.get(tag.name, set())
        for attr in list(tag.attrs):
            if attr.lower() not in allowed:
                del tag.attrs[attr]
        if tag.name == "a" and "href" in tag.attrs and not _safe_href(str(tag["href"])):
            del tag.attrs["href"]
        for attr in ("colspan", "rowspan"):
            if attr in tag.attrs and not str(tag[attr]).isdigit():
                del tag.attrs[attr]
    for s in list(soup.find_all(string=True)):
        if isinstance(s, NavigableString):
            masked = scrub_text(str(s))
            if masked != str(s):
                s.replace_with(masked)
    # 태그 경계로 쪼개진 개인정보: 가장 안쪽 요소부터 평문으로 바꾼다.
    for tag in reversed(soup.find_all(True)):
        if isinstance(tag, Tag) and has_pii(tag.get_text("")):
            text = scrub_text(tag.get_text(""))
            tag.clear()
            tag.append(text)
    return str(soup).strip()


BLOCK_TAGS = {"p", "div", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "table", "blockquote",
              "pre", "dl", "dt", "dd", "hr", "caption", "thead", "tbody", "tfoot"}


def html_to_text(html: str) -> str:
    """검색·분석용 본문 텍스트. 줄 단위로 정리하고 개인정보를 다시 한 번 제거한다."""
    soup = BeautifulSoup(html, "html.parser")
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for tag in soup.find_all(list(BLOCK_TAGS)):
        tag.insert_before("\n")
        tag.insert_after("\n")
    for cell in soup.find_all(["td", "th"]):
        cell.insert_after(" ")
    raw = soup.get_text("").replace("\xa0", " ")
    lines = [re.sub(r"[ \t\r\f\v]+", " ", ln).strip() for ln in raw.split("\n")]
    return scrub_text("\n".join(ln for ln in lines if ln))
