param(
    [string]$TexFile = "main.tex"
)

$xe = Get-Command xelatex -ErrorAction SilentlyContinue
if (-not $xe) {
    $fallback = Join-Path $env:LOCALAPPDATA "Programs\\MiKTeX\\miktex\\bin\\x64\\xelatex.exe"
    if (Test-Path $fallback) {
        $xelatexPath = $fallback
    } else {
        Write-Error "xelatex not found. Install MiKTeX/TeX Live first."
        exit 1
    }
} else {
    $xelatexPath = $xe.Source
}

if (-not (Test-Path $TexFile)) {
    Write-Error "TeX file not found: $TexFile"
    exit 1
}

for ($i = 1; $i -le 2; $i++) {
    Write-Host "XeLaTeX pass $i/2 ..."
    & $xelatexPath -interaction=nonstopmode -halt-on-error -file-line-error $TexFile
    if ($LASTEXITCODE -ne 0) {
        Write-Error "Compile failed at pass $i."
        exit $LASTEXITCODE
    }
}

Write-Host "Compile validation passed: $TexFile"
