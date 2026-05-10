param(
    [string]$BaseUrl = "http://127.0.0.1:5000/v1",
    [string]$PythonExecutable = "python",
    [switch]$SkipLlmCheck
)

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path

if (-not $SkipLlmCheck) {
    Write-Host "[smoke] checking LLM endpoint: $BaseUrl/models"
    Invoke-RestMethod -Uri ($BaseUrl.TrimEnd("/") + "/models") -Method GET | Out-Null
} else {
    Write-Host "[smoke] skipping LLM endpoint check (--SkipLlmCheck)"
}

Push-Location $repoRoot
try {
    $argsList = @("-m", "app.debug_tools.diagnose", "--profile", "quick", "--base-url", $BaseUrl)
    if ($SkipLlmCheck) { $argsList += "--skip-llm-check" }
    & $PythonExecutable @argsList
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
