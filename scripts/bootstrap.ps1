param(
    [string]$PythonExecutable = "python",
    [string]$VenvDir = ".venv"
)

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$venvPath = Join-Path $repoRoot $VenvDir

Write-Host "[bootstrap] repo: $repoRoot"
Write-Host "[bootstrap] python: $PythonExecutable"
Write-Host "[bootstrap] venv: $venvPath"

if (-not (Test-Path $venvPath)) {
    & $PythonExecutable -m venv $venvPath
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

$venvPython = Join-Path $venvPath "Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    Write-Error "venv python not found: $venvPython"
    exit 1
}

& $venvPython -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

& $venvPython -m pip install -r (Join-Path $repoRoot "requirements.txt")
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "[bootstrap] done."
Write-Host "[bootstrap] test: $venvPython -m app.debug_tools.diagnose --profile quick --base-url http://127.0.0.1:5000/v1"
