# 통합 갱신 정기 실행 스크립트(Windows 작업 스케줄러용). 이 스크립트는 작업을 등록하지 않는다.
# - 수집·파싱·변경 감지만 한다(Gemini 호출 없음). 실제 호출이 필요하면 직접 --live로 실행한다.
# - 이미 실행 중이면 갱신 명령이 종료 코드 3으로 바로 끝난다(중복 실행 방지).
# - 가상 공지 서버(8100)가 켜져 있어야 한다. 실제 학교·외부 사이트는 수집하지 않는다.
#
# 등록 예(관리자 권한 불필요, 사용자가 직접 실행):
#   schtasks /Create /TN "contest-agent-refresh" /SC HOURLY /MO 6 /TR "powershell -NoProfile -ExecutionPolicy Bypass -File C:\Users\<사용자>\contest-agent\scripts\refresh_scheduled.ps1"
# 해제:
#   schtasks /Delete /TN "contest-agent-refresh" /F
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$logDir = Join-Path $root "storage\refresh_logs"
New-Item -ItemType Directory -Force $logDir | Out-Null
$log = Join-Path $logDir ("refresh_{0}.log" -f (Get-Date -Format "yyyyMMdd_HHmmss"))
& "$root\.venv\Scripts\python.exe" -m backend.refresh.run --source mock_site --trigger scheduled *> $log
$code = $LASTEXITCODE
Add-Content -Path $log -Value ("exit_code={0}" -f $code) -Encoding utf8
exit $code
