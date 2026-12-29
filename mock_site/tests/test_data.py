"""가상 서버 공개 데이터 검증 (정답 데이터는 사용하지 않음)."""

import json

import pytest
from pydantic import ValidationError

from mock_site.data_store import CATEGORIES, DATA_DIR, Attachment, Notice, NoticeStore


def test_base_loads_30_notices(store):
    assert len(store.listed()) == 30


def test_all_titles_marked_mock(store, store_updated):
    for s in (store, store_updated):
        for n in s.listed():
            assert n.title.startswith("[가상]"), n.id


def test_categories_valid_and_all_present(store):
    assert {n.category for n in store.listed()} == set(CATEGORIES)


def test_listed_sorted_newest_first(store):
    keys = [(n.posted_at, n.id) for n in store.listed()]
    assert keys == sorted(keys, reverse=True)


def test_contacts_are_fake(store):
    import re
    for n in store.listed():
        for email in re.findall(r"[\w.-]+@[\w.-]+", n.body_text):
            assert email.endswith("@example.com"), (n.id, email)
        for phone in re.findall(r"\d{2,4}-\d{3,4}-\d{4}", n.body_text):
            assert phone.startswith("000-0000-"), (n.id, phone)


def test_extra_fields_rejected():
    raw = json.loads((DATA_DIR / "notices.json").read_text(encoding="utf-8"))[0]
    raw["eligibility"] = ["정답이 섞이면 안 됨"]
    with pytest.raises(ValidationError):
        Notice.model_validate(raw)


@pytest.mark.parametrize("bad", ["../x.pdf", "a/b.pdf", "a\\b.pdf", ".hidden", ""])
def test_unsafe_attachment_names_rejected(bad):
    with pytest.raises(ValidationError):
        Attachment(filename=bad, type="pdf")


def test_unknown_scenario_rejected():
    with pytest.raises(ValueError):
        NoticeStore(DATA_DIR, "nope")


def test_updated_scenario(store_updated):
    ids = [n.id for n in store_updated.listed()]
    assert 1031 in ids and 1032 in ids          # 신규
    assert 1003 not in ids                      # 목록에서만 사라짐
    assert store_updated.get(1003) is not None  # 상세는 유지(삭제 아님)
    assert "[마감연장]" in store_updated.get(1001).title
    assert "60명" in store_updated.get(1014).body_text
    assert len(ids) == 31


def test_day2_scenario_changes_and_attachment_override(store):
    day2 = NoticeStore(DATA_DIR, "day2")
    ids = [n.id for n in day2.listed()]
    assert 1033 in ids and 1034 in ids and 1003 not in ids and 1031 not in ids and len(ids) == 31
    assert "2027. 1. 16." in day2.get(1001).body_text
    assert "휴학생도 참가 가능" in day2.get(1006).body_text and "기여 계획서" in day2.get(1006).body_text
    assert day2.get(1004).views != store.get(1004).views and day2.get(1004).body_html == store.get(1004).body_html
    # 바뀐 첨부만 시나리오 폴더에서, 나머지는 기본 files/에서 제공
    p_new, p_base = day2.attachment_path(1001, "공고문.pdf"), store.attachment_path(1001, "공고문.pdf")
    assert p_new != p_base and p_new.read_bytes() != p_base.read_bytes() and "day2_files" in str(p_new)
    assert day2.attachment_path(1001, "참가신청서.hwpx") == store.attachment_path(1001, "참가신청서.hwpx")
    assert day2.attachment_path(1001, "../../notices.json") is None
