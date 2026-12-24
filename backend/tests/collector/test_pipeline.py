"""수집 시나리오 통합 테스트: 실제 HTTP(테스트용 가상 서버) → 정제 → 테스트 DB."""

from __future__ import annotations

import hashlib
import json
import re

import pytest
from sqlalchemy import func, select

from backend.collector.pipeline import SourceNotEnabled
from backend.collector.sanitize import EMAIL_MASK, EMAIL_RE, PHONE_MASK, PHONE_RES, RRN_RE
from backend.db import hashing
from backend.db.models import Attachment, CrawlRun, Notice, NoticeMeta
from backend.db.repository import current_analysis_input, meta_staleness
from backend.tests.collector.conftest import (MOCK_DATA, PUBLIC_BASE, T1, T2, FaultTransport, edit_notices,
                                              mock_server)

pytestmark = pytest.mark.usefixtures("migrated")


def notices(s):
    return {n.source_id: n for n in s.execute(select(Notice).where(Notice.source == "mock_site")).scalars()}


def attachments(s):
    q = select(Notice.source_id, Attachment).join(Notice, Notice.id == Attachment.notice_id)
    return {(sid, a.filename): a for sid, a in s.execute(q)}


def expected_files():
    """비교용: 가상 서버가 제공하는 첨부(테스트 코드만 원본 데이터를 읽는다)."""
    items = json.loads((MOCK_DATA / "notices.json").read_text(encoding="utf-8"))
    out = {}
    for n in items:
        for a in n["attachments"]:
            data = (MOCK_DATA / "files" / str(n["id"]) / a["filename"]).read_bytes()
            out[(str(n["id"]), a["filename"])] = hashlib.sha256(data).hexdigest()
    return out


# ---- 최초 수집 · 재수집 · 변경 시나리오 ---------------------------------------------------------------

def test_initial_collect_saves_30_notices_and_14_attachments(collect, session_factory, storage):
    with mock_server() as base:
        report, source = collect(base, at=T1)
    assert report.status == "succeeded", report.errors
    assert (report.listed, report.notices_new, report.notices_changed, report.notices_unchanged) == (30, 30, 0, 0)
    assert (report.attachments_downloaded, report.attachments_failed, report.errors) == (14, 0, [])
    assert report.pages_fetched == 3 + 30  # 목록 3페이지 + 상세 30건

    with session_factory() as s:
        ns = notices(s)
        assert len(ns) == 30
        for sid, n in ns.items():
            assert n.url == f"{PUBLIC_BASE}/notices/{sid}"  # 내부 수집 주소가 아니라 원본 링크
            assert n.title.startswith("[가상]") and n.body_html and n.body_text
            assert n.site_category in {"공모전", "장학", "비교과", "취업", "교육"}
            assert n.posted_at is not None and n.department
            assert n.first_seen_at == n.last_seen_at == n.last_changed_at == T1

        atts = attachments(s)
        exp = expected_files()
        assert set(atts) == set(exp) and len(atts) == 14
        for key, a in atts.items():
            assert a.download_status == "ok" and a.sha256 == exp[key]
            assert a.parse_status == "pending"  # 다운로드 성공 ≠ 문서 정상(파싱은 다음 단계)
            assert a.source_url.startswith(f"{PUBLIC_BASE}/files/{key[0]}/")
            path = storage.resolve(a.storage_path)
            assert path.name == f"{a.sha256}{path.suffix}" and hashlib.sha256(path.read_bytes()).hexdigest() == a.sha256
            assert a.size_bytes == path.stat().st_size
        assert {a.file_type for a in atts.values()} == {"pdf", "hwpx"}
        # 의도적 손상 PDF도 다운로드는 성공하지만 정상 문서로 판정하지 않는다.
        broken = atts[("1009", "지원기준.pdf")]
        assert broken.download_status == "ok" and broken.parse_status == "pending" and broken.extracted_text is None

        run = s.get(CrawlRun, report.run_id)
        assert run.status == "succeeded" and run.finished_at is not None
        assert (run.pages_fetched, run.notices_new, run.attachments_downloaded, run.errors) == (33, 30, 14, [])
    assert not list(storage.tmp_dir.glob("*.part"))


def test_recollect_creates_no_duplicates(collect, session_factory):
    with mock_server() as base:
        collect(base, at=T1)
        with session_factory() as s:
            before = {sid: n.id for sid, n in notices(s).items()}
            att_before = {k: (a.id, a.sha256) for k, a in attachments(s).items()}
        report, _ = collect(base, at=T2)
    assert report.status == "succeeded"
    assert (report.notices_new, report.notices_changed, report.notices_unchanged) == (0, 0, 30)
    with session_factory() as s:
        ns = notices(s)
        assert {sid: n.id for sid, n in ns.items()} == before
        assert {k: (a.id, a.sha256) for k, a in attachments(s).items()} == att_before
        assert all(n.last_seen_at == T2 and n.last_changed_at == T1 for n in ns.values())
        assert s.scalar(select(func.count()).select_from(CrawlRun)) == 2


def test_updated_scenario_adds_2_changes_2_keeps_hidden(collect, session_factory):
    with mock_server() as base:
        collect(base, at=T1)
    with mock_server(scenario="updated") as base:
        report, _ = collect(base, at=T2)
    assert report.status == "succeeded", report.errors
    assert report.listed == 31
    assert (report.notices_new, report.notices_changed, report.notices_unchanged) == (2, 2, 27)
    with session_factory() as s:
        ns = notices(s)
        assert len(ns) == 32
        assert {"1031", "1032"} <= set(ns) and ns["1031"].first_seen_at == T2
        for sid in ("1001", "1014"):
            assert ns[sid].last_changed_at == T2 and ns[sid].first_seen_at == T1
        # 목록에서 빠진 1003은 삭제·비활성화하지 않는다. last_seen_at만 이전 값.
        assert ns["1003"].last_seen_at == T1 and ns["1003"].body_html
        assert sum(n.last_changed_at == T2 for n in ns.values()) == 4  # 신규 2 + 변경 2


# ---- 정제(개인정보 · 실행 요소) ------------------------------------------------------------------------

def test_personal_info_removed_from_html_and_text(collect, session_factory):
    with mock_server() as base:
        collect(base, at=T1)
    with session_factory() as s:
        ns = notices(s).values()
        for n in ns:
            for field in (n.title, n.department, n.body_html, n.body_text):
                assert not EMAIL_RE.search(field) and not RRN_RE.search(field), (n.source_id, field[:80])
                assert not any(rx.search(field) for rx in PHONE_RES), (n.source_id, field[:80])
                assert "example.com" not in field and "mailto:" not in field and "tel:" not in field
        assert sum(EMAIL_MASK in n.body_text for n in ns) == 30
        assert sum(PHONE_MASK in n.body_html for n in ns) == 30


def test_executable_html_removed_before_saving(collect, session_factory, data_copy):
    def inject(by_id):
        by_id[1001]["body_html"] = (
            '<p onclick="steal()" style="color:red">안내 <a href="javascript:alert(1)">링크</a> '
            '<a href="mailto:x@example.com">메일</a> <a href="https://www.example.org/a">외부 안내</a></p>'
            '<script>alert("x")</script><iframe src="https://evil.example/"></iframe>'
            '<img src="https://evil.example/t.gif" onerror="x()"><!-- 담당 010-1234-5678 -->'
            '<p>담당자 010-<b>9876</b>-5432</p>' + by_id[1001]["body_html"])
    edit_notices(data_copy, inject)
    with mock_server(data_copy) as base:
        collect(base, at=T1)
    with session_factory() as s:
        n = notices(s)["1001"]
    html = n.body_html.lower()
    for bad in ("<script", "<iframe", "<img", "onclick", "onerror", "style=", "javascript:", "<!--", "mailto:"):
        assert bad not in html, bad
    assert '<a href="https://www.example.org/a">' in n.body_html  # 안전한 링크는 유지(요청하지는 않음)
    assert "9876" not in n.body_html and "9876" not in n.body_text and PHONE_MASK in n.body_text


# ---- 첨부 변경 · 삭제 ---------------------------------------------------------------------------------

def test_attachment_content_change_detected_by_sha256(collect, session_factory, data_copy, storage):
    target = data_copy / "files" / "1001" / "참가신청서.hwpx"
    with mock_server(data_copy) as base:
        collect(base, at=T1)
        with session_factory() as s:
            nid = notices(s)["1001"].id
            old = attachments(s)[("1001", "참가신청서.hwpx")]
            old_sha, old_path = old.sha256, old.storage_path
            snap = current_analysis_input(s, nid)
            s.add(NoticeMeta(notice_id=nid, category="공모전", apply_type="unknown", apply_end_time_specified=False, extraction_status="ok", extractor="test",
                             analysis_input=snap, analysis_input_hash=hashing.analysis_input_hash(snap)))
            s.commit()
            assert meta_staleness(s, nid) == []
        target.write_bytes(target.read_bytes() + b"\n")  # 이름·URL은 그대로, 내용만 변경
        report, _ = collect(base, at=T2)
    assert report.notices_unchanged == 30 and report.status == "succeeded"
    with session_factory() as s:
        a = attachments(s)[("1001", "참가신청서.hwpx")]
        assert a.sha256 != old_sha and a.sha256 == hashlib.sha256(target.read_bytes()).hexdigest()
        assert a.parse_status == "pending" and a.storage_path != old_path
        assert storage.resolve(old_path).exists()  # 이전 버전 파일은 보존
        assert meta_staleness(s, nid) == ["attachment_content_changed:참가신청서.hwpx"]


def test_missing_attachment_row_deleted_when_list_parsed(collect, session_factory, data_copy, storage):
    with mock_server(data_copy) as base:
        collect(base, at=T1)
    with session_factory() as s:
        kept_file = storage.resolve(attachments(s)[("1001", "참가신청서.hwpx")].storage_path)

    def drop(by_id):
        by_id[1001]["attachments"] = [a for a in by_id[1001]["attachments"] if a["filename"] != "참가신청서.hwpx"]
    edit_notices(data_copy, drop)
    with mock_server(data_copy) as base:
        report, _ = collect(base, at=T2)
    assert report.attachments_deleted == 1 and report.status == "succeeded"
    with session_factory() as s:
        atts = attachments(s)
        assert ("1001", "참가신청서.hwpx") not in atts and len(atts) == 13
    assert kept_file.exists()  # 저장소 파일은 지우지 않음


def test_failed_detail_never_deletes_attachments(collect, session_factory):
    with mock_server() as base:
        collect(base, at=T1)
        t = FaultTransport()
        t.always["/notices/1001"] = 500
        report, _ = collect(base, at=T2, transport=t)
    assert report.status == "partial" and report.notices_failed == 1 and report.notices_unchanged == 29
    err = next(e for e in report.errors if e["stage"] == "detail")
    assert err["source_id"] == "1001" and err["attempts"] == 4  # 첫 요청 1 + 재시도 3
    assert sum(1 for u in t.requests if u.path == "/notices/1001") == 4
    with session_factory() as s:
        assert sum(1 for k in attachments(s) if k[0] == "1001") == 2
        assert notices(s)["1001"].last_seen_at == T1
        run = s.get(CrawlRun, report.run_id)
        assert run.status == "partial" and run.errors and run.finished_at is not None


def test_unparseable_attachment_list_never_deletes(collect, session_factory):
    with mock_server() as base:
        collect(base, at=T1)
        t = FaultTransport()
        t.rewrite["/notices/1001"] = lambda html: re.sub(r'<section class="attachments">.*?</section>', "", html,
                                                         flags=re.S)
        report, _ = collect(base, at=T2, transport=t)
    assert report.attachments_deleted == 0 and report.status == "partial"
    with session_factory() as s:
        assert sum(1 for k in attachments(s) if k[0] == "1001") == 2


# ---- 실패 · 재시도 · 차단 -------------------------------------------------------------------------------

def test_attachment_retry_then_success(collect, session_factory):
    t = FaultTransport()
    path = "/files/1001/" + "%EC%B0%B8%EA%B0%80%EC%8B%A0%EC%B2%AD%EC%84%9C.hwpx"
    with mock_server() as base:
        t.faults[httpx_path(path)] = [503, "timeout"]
        report, _ = collect(base, at=T1, transport=t)
    assert report.status == "succeeded" and report.attachments_downloaded == 14
    assert sum(1 for u in t.requests if u.path == httpx_path(path)) == 3


def test_attachment_download_failure_recorded(collect, session_factory, storage):
    t = FaultTransport()
    with mock_server() as base:
        t.always[httpx_path("/files/1009/%EC%A7%80%EC%9B%90%EA%B8%B0%EC%A4%80.pdf")] = 503
        report, _ = collect(base, at=T1, transport=t)
    assert report.status == "partial" and report.attachments_failed == 1 and report.attachments_downloaded == 13
    err = next(e for e in report.errors if e["stage"] == "attachment")
    assert err["filename"] == "지원기준.pdf" and err["attempts"] == 4 and err["kind"] == "http_status"
    with session_factory() as s:
        a = attachments(s)[("1009", "지원기준.pdf")]
        assert a.download_status == "failed" and a.sha256 is None and a.storage_path is None
        assert a.parse_status == "pending"
    assert not list(storage.tmp_dir.glob("*.part"))  # 실패한 임시 파일 정리


def test_external_links_are_never_requested(collect, session_factory):
    with mock_server() as base:
        collect(base, at=T1)
        t = FaultTransport()
        t.rewrite["/notices/1001"] = lambda html: html.replace(
            "</ul>", '<li><a class="attachment" data-type="pdf" href="https://evil.example/x.pdf">x.pdf</a></li></ul>', 1)
        t.rewrite["/notices"] = lambda html: html.replace(
            '<a href="/notices/1030">', '<a href="https://www.jbnu.ac.kr/web/Board/1/detailView.do">', 1)
        report, _ = collect(base, at=T2, transport=t)
    hosts = {u.host for u in t.requests}
    assert hosts == {"127.0.0.1"}  # 외부·실제 학교 주소로는 요청이 나가지 않음
    kinds = [e["kind"] for e in report.errors]
    assert "blocked_url" in kinds and report.status == "partial"
    with session_factory() as s:
        assert sum(1 for k in attachments(s) if k[0] == "1001") == 2  # 목록 불완전 → 삭제 보류
        assert not any("evil.example" in a.source_url for a in attachments(s).values())


def test_server_down_marks_run_failed(collect, session_factory):
    with mock_server() as base:
        pass  # 서버를 띄웠다가 바로 내려서 사용하지 않는 포트를 얻는다
    report, _ = collect(base, at=T1)
    assert report.status == "failed"
    assert report.errors[0]["stage"] == "robots" and report.errors[0]["kind"] == "robots_unavailable"
    with session_factory() as s:
        assert notices(s) == {}
        run = s.get(CrawlRun, report.run_id)
        assert run.status == "failed" and run.finished_at is not None and run.errors


def test_source_not_in_enabled_sources_is_refused(collect, session_factory):
    with mock_server() as base:
        with pytest.raises(SourceNotEnabled):
            collect(base, enabled=("other_source",))
    with session_factory() as s:
        assert s.scalar(select(func.count()).select_from(CrawlRun)) == 0


def httpx_path(raw: str) -> str:
    import httpx

    return httpx.URL("http://h" + raw).path
