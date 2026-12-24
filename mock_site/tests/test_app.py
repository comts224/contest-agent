"""가상 서버 화면·라우트 검증."""

import re
from urllib.parse import quote

import pytest

from mock_site.data_store import DATA_DIR, NoticeStore

BANNER = 'data-mock="true"'


def row_ids(html: str) -> list[int]:
    return [int(x) for x in re.findall(r'<tr data-notice-id="(\d+)"', html)]


# ───────── 배너 ─────────
@pytest.mark.parametrize("url", ["/notices", "/notices?page=2", "/notices?category=장학",
                                 "/notices/1001", "/notices/9999", "/files/1001/없는파일.pdf"])
def test_mock_banner_on_every_page(client, url):
    r = client.get(url)
    assert BANNER in r.text
    assert "가상 공지 사이트" in r.text


# ───────── 목록 ─────────
def test_root_redirects(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code in (302, 307) and r.headers["location"] == "/notices"


def test_list_pagination(client, store):
    expected = [n.id for n in store.listed()]
    p1, p2, p3 = (client.get(f"/notices?page={p}").text for p in (1, 2, 3))
    assert row_ids(p1) + row_ids(p2) + row_ids(p3) == expected
    assert len(row_ids(p1)) == 10
    assert 'data-total="30"' in p1
    assert 'rel="next"' in p1 and 'rel="prev"' not in p1
    assert 'rel="next"' not in p3 and 'rel="prev"' in p3


def test_page_beyond_range_is_empty(client):
    r = client.get("/notices?page=4")
    assert r.status_code == 200 and row_ids(r.text) == [] and "조건에 맞는 공지가 없습니다" in r.text


def test_invalid_page_rejected(client):
    assert client.get("/notices?page=0").status_code == 422


def test_category_filter(client, store):
    r = client.get("/notices?category=장학")
    ids = row_ids(r.text)
    assert len(ids) == 6
    assert all(store.get(i).category == "장학" for i in ids)
    assert row_ids(client.get("/notices?category=없는분류").text) == []


def test_keyword_search_title_and_body(client):
    assert row_ids(client.get("/notices?q=슬로건").text) == [1004]          # 제목
    assert row_ids(client.get("/notices?q=pandas").text) == []               # 첨부(커리큘럼)에만 있음
    assert row_ids(client.get("/notices?q=일회용품").text) == [1004]        # 본문
    assert 1021 in row_ids(client.get("/notices?q=ncs").text)                # 대소문자 무시


def test_search_does_not_see_attachment_only_text(client):
    # 1016의 어학성적 조건은 첨부파일에만 있으므로 페이지 검색에 걸리지 않아야 함
    assert row_ids(client.get("/notices?q=TOEIC").text) == []


def test_pagination_links_keep_filters(client):
    r = client.get("/notices?q=가상")  # 30건 모두 일치 → 3페이지
    nxt = re.search(r'rel="next" href="([^"]+)"', r.text).group(1).replace("&amp;", "&")
    assert nxt == "/notices?q=" + quote("가상") + "&page=2"
    assert 'data-total="30"' in r.text


# ───────── 상세 ─────────
def test_detail_fields(client, store):
    n = store.get(1001)
    r = client.get("/notices/1001")
    assert r.status_code == 200
    t = r.text
    assert 'data-notice-id="1001"' in t
    assert n.title in t
    assert '<dd class="category">공모전</dd>' in t
    assert '<dd class="department">가상SW교육센터</dd>' in t
    assert 'datetime="2026-12-01"' in t
    assert "신청 기간" in t and "2027. 1. 9.(토) 17:00" in t
    links = re.findall(r'class="attachment" data-type="(\w+)" href="([^"]+)"', t)
    assert [x[0] for x in links] == ["pdf", "hwpx"]
    assert links[0][1] == "/files/1001/" + quote("공고문.pdf")


def test_detail_without_attachments(client):
    assert "첨부파일 없음" in client.get("/notices/1003").text


def test_detail_not_found(client):
    r = client.get("/notices/9999")
    assert r.status_code == 404 and "찾을 수 없습니다" in r.text


# ───────── 첨부파일 ─────────
@pytest.mark.parametrize("url", [
    "/files/1001/없는파일.pdf",               # 등록되지 않은 파일
    "/files/9999/공고문.pdf",                 # 없는 공지
    "/files/1003/공고문.pdf",                 # 다른 공지의 파일명
    "/files/1001/..%2F..%2Fnotices.json",     # 경로 조작
    "/files/1001/%2E%2E%5Cnotices.json",
])
def test_download_rejects_unlisted_or_traversal(client, url):
    assert client.get(url).status_code == 404


def _all_attachments():
    s = NoticeStore(DATA_DIR, "base")
    return [(n.id, a.filename, a.type) for n in s.listed() for a in n.attachments]


@pytest.mark.parametrize("nid,filename,ftype", _all_attachments())
def test_download_listed_attachment(client, nid, filename, ftype):
    if not (DATA_DIR / "files" / str(nid) / filename).is_file():
        pytest.skip("첨부파일 생성 전(4단계)")
    r = client.get(f"/files/{nid}/{quote(filename)}")
    assert r.status_code == 200
    expected = {"pdf": "application/pdf", "hwpx": "application/hwp+zip", "hwp": "application/x-hwp"}[ftype]
    assert r.headers["content-type"].startswith(expected)
    assert "filename*=utf-8''" + quote(filename) in r.headers["content-disposition"]
    assert len(r.content) > 0


# ───────── 기타 ─────────
def test_robots_and_health(client):
    r = client.get("/robots.txt")
    assert r.status_code == 200 and "User-agent: *" in r.text and "Crawl-delay" in r.text
    h = client.get("/health").json()
    assert h == {"status": "ok", "scenario": "base", "listed": 30, "mock": True}


def test_updated_scenario_pages(client_updated):
    all_ids = sum((row_ids(client_updated.get(f"/notices?page={p}").text) for p in (1, 2, 3, 4)), [])
    assert 1031 in all_ids and 1032 in all_ids and 1003 not in all_ids
    assert client_updated.get("/notices/1003").status_code == 200
    assert "[마감연장]" in client_updated.get("/notices/1001").text


def test_crawl_delay_configurable(monkeypatch):
    from mock_site.app import robots_txt
    assert "Crawl-delay: 1\n" in robots_txt()          # 기본값
    assert "Crawl-delay: 0\n" in robots_txt("0")        # 테스트용 서버
    monkeypatch.setenv("MOCK_CRAWL_DELAY", "2.5")
    assert "Crawl-delay: 2.5\n" in robots_txt()
    with pytest.raises(ValueError):
        robots_txt("-1")
