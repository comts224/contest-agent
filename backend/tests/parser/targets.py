"""별도 프로세스 제한 시간·비정상 종료 테스트용 대상 함수(가벼운 모듈: spawn 자식이 이름으로 import)."""

import os
import time


def slow_target(conn, kind, data, limits):
    time.sleep(60)


def crash_target(conn, kind, data, limits):
    os._exit(3)
