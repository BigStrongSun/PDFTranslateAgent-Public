param(
    [Parameter(Mandatory = $true)]
    [string]$PdfPath,
    [string]$OutDir = "",
    [string]$McpServer = "http://127.0.0.1:8787",
    [string]$BaseUrl = "http://127.0.0.1:5000/v1",
    [string]$Model = "auto",
    [switch]$SkipCompile,
    [int]$LlmAttempts = 1,
    [int]$LlmBlockBudget = 12,
    [int]$LlmTimeoutSec = 30
)

if (-not $OutDir) {
    $stem = [System.IO.Path]::GetFileNameWithoutExtension($PdfPath)
    $safe = ($stem -replace "[^a-zA-Z0-9_-]", "_").Trim("_").ToLowerInvariant()
    if (-not $safe) { $safe = "paper" }
    $OutDir = "artifacts/agent_$safe"
}

$payload = @{
    name = "run_local_translate_agent"
    arguments = @{
        pdf_path = $PdfPath
        out_dir = $OutDir
        base_url = $BaseUrl
        model = $Model
        skip_compile = [bool]$SkipCompile
        llm_attempts = $LlmAttempts
        llm_block_budget = $LlmBlockBudget
        llm_timeout_sec = $LlmTimeoutSec
    }
} | ConvertTo-Json -Depth 8

$uri = ($McpServer.TrimEnd("/")) + "/tools/call"
Write-Host "[mcp_run_translate_agent] POST $uri"
Write-Host "[mcp_run_translate_agent] pdf=$PdfPath out_dir=$OutDir base_url=$BaseUrl"

$resp = Invoke-RestMethod -Uri $uri -Method POST -ContentType "application/json" -Body $payload
$resp | ConvertTo-Json -Depth 12
