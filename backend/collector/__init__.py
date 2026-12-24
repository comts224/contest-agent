"""데이터 수집 계층.

- 수집기는 출처별 NoticeSource 구현(sources/)과 공통 처리(http·sanitize·storage·pipeline)로 나뉜다.
- 서비스 계층(검색·Agent)은 이 패키지를 import하지 않고 DB만 사용한다.
- 평가용 정답 데이터와 가상 서버의 원본 데이터 파일은 읽지 않는다.
  가상 공지 수집기도 HTTP로 받은 HTML만 사용한다.
"""
