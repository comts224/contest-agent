"""분석 입력 해시 단위 테스트(DB 불필요)."""

import pytest

from backend.db.hashing import (analysis_input, analysis_input_hash, diff_analysis_input, notice_content_hash,
                                sha256_bytes)

H = notice_content_hash("제목", "<p>본문</p>")
A = {"filename": "a.pdf", "source_url": "http://x/a.pdf", "download_status": "ok", "sha256": sha256_bytes(b"A")}
B = {"filename": "b.hwpx", "source_url": "http://x/b.hwpx", "download_status": "ok", "sha256": sha256_bytes(b"B")}


def test_order_is_fixed():
    assert analysis_input_hash(analysis_input(H, [A, B])) == analysis_input_hash(analysis_input(H, [B, A]))


def test_same_input_same_hash_and_no_diff():
    x, y = analysis_input(H, [A, B]), analysis_input(H, [B, A])
    assert diff_analysis_input(x, y) == []


def test_content_change_with_same_name_and_url():
    new = dict(A, sha256=sha256_bytes(b"A2"))
    old_s, new_s = analysis_input(H, [A]), analysis_input(H, [new])
    assert analysis_input_hash(old_s) != analysis_input_hash(new_s)
    assert diff_analysis_input(old_s, new_s) == ["attachment_content_changed:a.pdf"]


def test_download_failure_is_distinguished():
    failed = dict(A, download_status="failed", sha256=None)
    old_s, new_s = analysis_input(H, [A]), analysis_input(H, [failed])
    assert analysis_input_hash(old_s) != analysis_input_hash(new_s)
    assert diff_analysis_input(old_s, new_s) == ["attachment_download_status_changed:a.pdf:ok->failed"]


def test_failed_entries_ignore_stale_sha():
    f1 = dict(A, download_status="failed", sha256="0" * 64)
    f2 = dict(A, download_status="failed", sha256=None)
    assert analysis_input_hash(analysis_input(H, [f1])) == analysis_input_hash(analysis_input(H, [f2]))


def test_added_and_removed():
    assert diff_analysis_input(analysis_input(H, [A]), analysis_input(H, [A, B])) == ["attachment_added:b.hwpx"]
    assert diff_analysis_input(analysis_input(H, [A, B]), analysis_input(H, [A])) == ["attachment_removed:b.hwpx"]


def test_notice_change():
    h2 = notice_content_hash("제목", "<p>본문 수정</p>")
    assert diff_analysis_input(analysis_input(H, [A]), analysis_input(h2, [A])) == ["notice_changed"]


def test_whitespace_only_change_is_ignored():
    assert notice_content_hash("제목", "<p>본문</p>\r\n") == notice_content_hash("제목 ", "  <p>본문</p>")


def test_duplicate_attachment_key_rejected():
    with pytest.raises(ValueError):
        analysis_input(H, [A, dict(A)])


def test_snapshot_v2_tracks_parse_status_and_text():
    from backend.db.hashing import SNAPSHOT_VERSION, text_hash

    assert SNAPSHOT_VERSION == 2
    pending = dict(A, parse_status="pending", text_sha256=None)
    parsed = dict(A, parse_status="ok", text_sha256=text_hash("본문"))
    reparsed_same = dict(A, parse_status="ok", text_sha256=text_hash("본문"))
    reparsed_diff = dict(A, parse_status="ok", text_sha256=text_hash("본문 수정"))
    partial = dict(A, parse_status="partial", text_sha256=text_hash("본문"))
    s = lambda a: analysis_input(H, [a])
    assert diff_analysis_input(s(pending), s(parsed)) == ["attachment_parse_status_changed:a.pdf:pending->ok"]
    assert diff_analysis_input(s(parsed), s(reparsed_same)) == []  # 파서 버전만 바뀌고 텍스트가 같으면 최신
    assert diff_analysis_input(s(parsed), s(reparsed_diff)) == ["attachment_text_changed:a.pdf"]
    assert diff_analysis_input(s(parsed), s(partial)) == ["attachment_parse_status_changed:a.pdf:ok->partial"]


def test_v1_snapshot_is_reported_as_old_version():
    old = {"version": 1, "notice_content_hash": H,
           "attachments": [{"filename": "a.pdf", "source_url": A["source_url"], "download_status": "ok",
                            "sha256": A["sha256"]}]}
    assert "snapshot_version_changed" in diff_analysis_input(old, analysis_input(H, [A]))
