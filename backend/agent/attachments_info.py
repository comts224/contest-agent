"""공지 첨부 목록(원본 링크·형식·분석 상태). 읽기 전용.

저장본(storage/)은 내려주지 않는다. 저장 파일에는 개인정보가 제거되지 않은 원문이 있으므로 서비스가 다시 배포하지 않고,
사용자는 원본 링크로 직접 확인한다.
"""

from __future__ import annotations

from typing import Any

from backend.agent.tools import NoticeView

PARSE_LABELS = {"ok": "분석 완료", "partial": "일부만 분석", "failed": "분석 실패", "unsupported": "지원하지 않는 형식",
                "pending": "분석 대기"}
_NOTICE = {
    "partial": "파일 일부만 분석했습니다(불완전한 정보). 지원 자격·제출 서류는 원문 파일을 직접 확인하세요.",
    "failed": "파일 내용을 분석하지 못했습니다. 지원 자격·제출 서류는 원문 파일을 직접 확인하세요.",
    "unsupported": "분석을 지원하지 않는 형식입니다. 원문 파일을 직접 확인하세요.",
}


def attachment_list(v: NoticeView) -> dict[str, Any]:
    items = []
    for a in v.attachments:
        downloaded = a.download_status == "ok"
        parse = a.parse_status if downloaded else "pending"
        label = PARSE_LABELS.get(parse, parse) if downloaded else "받지 못함"
        note = _NOTICE.get(parse) if downloaded else "수집 서버가 파일을 받지 못했습니다. 원문 링크로 확인하세요."
        items.append({"filename": a.filename, "file_type": a.file_type, "size_bytes": a.size_bytes,
                      "original_url": a.source_url, "download_status": a.download_status, "parse_status": parse,
                      "status_label": label, "notice": note})
    return {"notice_id": v.key, "attachments": items}
