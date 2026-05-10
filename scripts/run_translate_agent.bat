@echo off
setlocal EnableExtensions EnableDelayedExpansion

if "%~1"=="" goto :usage

set "PDF_PATH=%~1"
set "OUT_DIR=%~2"
set "BASE_URL=%~3"
set "MODEL=%~4"
set "SKIP_COMPILE=%~5"

if not defined BASE_URL set "BASE_URL=http://127.0.0.1:5000/v1"
if not defined MODEL set "MODEL=auto"

if not defined OUT_DIR (
  set "STEM=%~n1"
  set "SAFE=%STEM%"
  set "SAFE=!SAFE: =_!"
  set "OUT_DIR=artifacts\agent_!SAFE!"
)

if not exist "%PDF_PATH%" (
  echo [run_translate_agent] PDF not found: %PDF_PATH%
  exit /b 2
)

if not exist "%OUT_DIR%" mkdir "%OUT_DIR%"
set "JSON_REPORT=%OUT_DIR%\run_report.json"

set "SCRIPT_DIR=%~dp0"
set "REPO_ROOT=%SCRIPT_DIR%.."

if not defined PYTHON_EXE set "PYTHON_EXE=python"

echo [run_translate_agent] repo: %REPO_ROOT%
echo [run_translate_agent] pdf: %PDF_PATH%
echo [run_translate_agent] out: %OUT_DIR%
echo [run_translate_agent] base_url: %BASE_URL%

pushd "%REPO_ROOT%"
if /I "%SKIP_COMPILE%"=="true" (
  "%PYTHON_EXE%" -m app.debug_tools.local_translate_runner "%PDF_PATH%" --out-dir "%OUT_DIR%" --base-url "%BASE_URL%" --model "%MODEL%" --skip-compile --json-report "%JSON_REPORT%"
) else (
  "%PYTHON_EXE%" -m app.debug_tools.local_translate_runner "%PDF_PATH%" --out-dir "%OUT_DIR%" --base-url "%BASE_URL%" --model "%MODEL%" --json-report "%JSON_REPORT%"
)
set "RC=%ERRORLEVEL%"
popd
exit /b %RC%

:usage
echo Usage: scripts\run_translate_agent.bat ^<pdf_path^> [out_dir] [base_url] [model] [skip_compile_true_or_false]
echo Example: scripts\run_translate_agent.bat papers_repo\sample.pdf artifacts\agent_sample http://127.0.0.1:5000/v1 auto true
exit /b 2
