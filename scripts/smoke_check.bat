@echo off
setlocal EnableExtensions

set "BASE_URL=%~1"
if not defined BASE_URL set "BASE_URL=http://127.0.0.1:5000/v1"
set "SKIP_LLM_CHECK=%~2"

set "SCRIPT_DIR=%~dp0"
if /I "%SKIP_LLM_CHECK%"=="true" (
  powershell -NoProfile -ExecutionPolicy Bypass -File "%SCRIPT_DIR%smoke_check.ps1" -BaseUrl "%BASE_URL%" -SkipLlmCheck
) else (
  powershell -NoProfile -ExecutionPolicy Bypass -File "%SCRIPT_DIR%smoke_check.ps1" -BaseUrl "%BASE_URL%"
)
exit /b %ERRORLEVEL%
