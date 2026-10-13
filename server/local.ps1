# MAD on this PC against NVIDIA's hosted API: no GPU and no Docker. SQLite, embedded Qdrant
# and artifacts live in %LOCALAPPDATA%\MAD\server. The NVIDIA key is asked for (or taken from
# $env:MAD_VLLM_API_KEY) and only lives in this process; it is never written to disk.
#
#   .\local.ps1                                   # start the API on http://127.0.0.1:8080
#   .\local.ps1 admin create-department "Demo"    # then: admin create-employee <id> "Tu nombre"
#
# The code agent stays off here: by the owner's decision it only runs on the organization's
# own model (MAD_CODE_REPO on the GPU server).
param(
    [Parameter(Position = 0)][string]$Command = "serve",
    [Parameter(Position = 1, ValueFromRemainingArguments = $true)][string[]]$Rest = @(),
    [int]$Port = 8080
)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$data = Join-Path $env:LOCALAPPDATA "MAD\server"
New-Item -ItemType Directory -Force $data | Out-Null
$env:MAD_DATABASE_URL = "sqlite:///" + ((Join-Path $data "mad.db") -replace "\\", "/")
$env:MAD_QDRANT_PATH = Join-Path $data "qdrant"
$env:MAD_ARTIFACTS_DIR = Join-Path $data "artifacts"
# One process on this PC: a fixed id lets it take back its goals right after a restart
# (with host:pid they would wait for their leases to expire).
$env:MAD_INSTANCE_ID = "local-$env:COMPUTERNAME"

$nv = "https://integrate.api.nvidia.com/v1"
$env:MAD_PLAN__URL = $nv
$env:MAD_PLAN__MODEL = "nvidia/nemotron-3-super-120b-a12b"
$env:MAD_PLAN__API = "nvidia"
$env:MAD_PLAN__THINKING_SWITCH = "true"
$env:MAD_WORK__URL = $nv
$env:MAD_WORK__MODEL = "nvidia/nemotron-3.5-lightning-30b-a3b"
$env:MAD_WORK__API = "nvidia"
$env:MAD_WORK__THINKING_SWITCH = "true"
$env:MAD_GUARD__URL = $nv
$env:MAD_GUARD__MODEL = "nvidia/nemotron-3.5-content-safety"
$env:MAD_GUARD__API = "nvidia"
$env:MAD_GUARD__MAX_TOKENS = "100"
$env:MAD_GUARD_REQUIRED = "true"
$env:MAD_EMBED__URL = $nv
$env:MAD_EMBED__MODEL = "nvidia/nemotron-3-embed-1b"
$env:MAD_EMBED__API = "nvidia"
$env:MAD_CODE_ENABLED = "false"
# Vision and media (phase 11.4) on NVIDIA's hosted API, with the same key.
$env:MAD_VISION__URL = $nv
$env:MAD_VISION__MODEL = "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning"
$env:MAD_VISION__API = "nvidia"
$env:MAD_MEDIA_ENABLED = "true"
# MCP servers (phase 11.2): same file as Docker; their secrets come from this process's environment.
$env:MAD_MCP_CONFIG = Join-Path $PSScriptRoot "..\mcp\servers.json"
$env:MAD_MCP_WORKDIR = Join-Path $data "mcp"

if ($Command -eq "admin") {
    uv run python -m mad_api.admin @Rest
    exit $LASTEXITCODE
}

if (-not $env:MAD_VLLM_API_KEY) {
    $secure = Read-Host "NVIDIA API key (nvapi-...)" -AsSecureString
    $env:MAD_VLLM_API_KEY = [Net.NetworkCredential]::new("", $secure).Password
}
Write-Host "MAD: http://127.0.0.1:$Port  (datos: $data)"
uv run uvicorn --factory mad_api.main:app --host 127.0.0.1 --port $Port
