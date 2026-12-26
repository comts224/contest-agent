"""문서 파서 계층(수집 계층의 일부): 저장된 첨부파일에서 텍스트를 추출해 attachments에 저장한다.

- 수집기와 독립 실행한다(python -m backend.parser.run).
- 서비스 계층(검색·Agent)은 이 패키지를 import하지 않고 DB의 extracted_text·parse_status만 쓴다.
- 평가용 정답 데이터와 가상 데이터 생성 코드는 읽지 않는다.
- 문서 안의 매크로·스크립트·JavaScript는 읽지도 실행하지도 않는다. 내용을 추정하거나 생성하지 않는다.
"""
