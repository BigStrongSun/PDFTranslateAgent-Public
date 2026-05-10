param(
    [Parameter(Mandatory = $true)]
    [string]$PdfPath,
    [string]$OutDir = "",
    [string]$BaseUrl = "http://127.0.0.1:5000/v1",
    [string]$Model = "auto",
    [string]$Provider = "openai",
    [string]$ApiKey = "",
    [int]$LlmAttempts = 1,
    [int]$LlmBlockBudget = 12,
    [int]$LlmTimeoutSec = 30,
    [switch]$SkipCompile,
    [switch]$DisableVisionRepair,
    [switch]$NoIntermediateJson,
    [string]$CompileScript = "",
    [string]$JsonReport = "",
    [string]$PythonExecutable = "python"
)

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$resolvedPdf = (Resolve-Path $PdfPath).Path

if (-not $OutDir) {
    $stem = [System.IO.Path]::GetFileNameWithoutExtension($resolvedPdf)
    $safe = ($stem -replace "[^a-zA-Z0-9_-]", "_").Trim("_").ToLowerInvariant()
    if (-not $safe) { $safe = "paper" }
    $OutDir = Join-Path $repoRoot ("artifacts/agent_" + $safe)
}
$resolvedOutDir = (Resolve-Path -LiteralPath $OutDir -ErrorAction SilentlyContinue)
if (-not $resolvedOutDir) {
    New-Item -ItemType Directory -Path $OutDir -Force | Out-Null
    $resolvedOutDir = Resolve-Path -LiteralPath $OutDir
}

if (-not $JsonReport) {
    $JsonReport = Join-Path $resolvedOutDir.Path "run_report.json"
}

$argsList = @(
    "-m", "app.debug_tools.local_translate_runner",
    $resolvedPdf,
    "--out-dir", $resolvedOutDir.Path,
    "--base-url", $BaseUrl,
    "--model", $Model,
    "--provider", $Provider,
    "--llm-attempts", "$LlmAttempts",
    "--llm-block-budget", "$LlmBlockBudget",
    "--llm-timeout-sec", "$LlmTimeoutSec",
    "--json-report", $JsonReport
)

if ($ApiKey) { $argsList += @("--api-key", $ApiKey) }
if ($SkipCompile) { $argsList += "--skip-compile" }
if ($DisableVisionRepair) { $argsList += "--disable-vision-repair" }
if ($NoIntermediateJson) { $argsList += "--no-intermediate-json" }
if ($CompileScript) { $argsList += @("--compile-script", $CompileScript) }

Write-Host "[run_translate_agent] repo: $repoRoot"
Write-Host "[run_translate_agent] pdf: $resolvedPdf"
Write-Host "[run_translate_agent] out: $($resolvedOutDir.Path)"
Write-Host "[run_translate_agent] base_url: $BaseUrl"
Write-Host "[run_translate_agent] command: $PythonExecutable $($argsList -join ' ')"

Push-Location $repoRoot
try {
    & $PythonExecutable @argsList
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
