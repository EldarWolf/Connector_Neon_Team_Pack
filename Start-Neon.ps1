param(
    [int]$Port = 18735,
    [string]$Campaign = "fodlan-oc-slice-01"
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$py = Join-Path $env:USERPROFILE ".cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
if (-not (Test-Path $py)) {
    $py = (Get-Command python -ErrorAction Stop).Source
}
Push-Location $root
try {
    & $py -m connector_neon.connector --port $Port --campaign $Campaign
} finally {
    Pop-Location
}
