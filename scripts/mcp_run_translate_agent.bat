@echo off
setlocal EnableExtensions

if "%~1"=="" goto :usage

set "PDF_PATH=%~1"
set "OUT_DIR=%~2"
set "MCP_SERVER=%~3"
set "BASE_URL=%~4"

if not defined MCP_SERVER set "MCP_SERVER=http://127.0.0.1:8787"
if not defined BASE_URL set "BASE_URL=http://127.0.0.1:5000/v1"

set "SCRIPT_DIR=%~dp0"

powershell -NoProfile -ExecutionPolicy Bypass -File "%SCRIPT_DIR%mcp_run_translate_agent.ps1" -PdfPath "%PDF_PATH%" -OutDir "%OUT_DIR%" -McpServer "%MCP_SERVER%" -BaseUrl "%BASE_URL%" -SkipCompile
exit /b %ERRORLEVEL%

:usage
echo Usage: scripts\mcp_run_translate_agent.bat ^<pdf_path^> [out_dir] [mcp_server] [base_url]
echo Example: scripts\mcp_run_translate_agent.bat papers_repo\sample.pdf artifacts\mcp_sample http://127.0.0.1:8787 http://127.0.0.1:5000/v1
exit /b 2
