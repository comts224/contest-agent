"""중요 변경 감지(스냅샷 비교)와 신호 판별.

- signals: 순수 함수(정규화·모집 취소 표시 판별). 서비스 계층(Agent·API)도 읽기 용도로 쓴다.
- snapshot: 공지의 중요 항목을 정규화한 관측값을 만든다(읽기만).
- detect: 직전 값(notice_snapshots)과 비교해 중요 변경(notice_changes)을 기록한다(쓰기, 통합 갱신 명령이 호출).
"""
