[CmdletBinding()]
param(
    [string]$Image = $env:SCHWAB_MCP_IMAGE,
    [string]$ContainerName = $env:SCHWAB_MCP_CONTAINER_NAME
)

$ErrorActionPreference = "Stop"

if ([string]::IsNullOrWhiteSpace($Image)) {
    $Image = "ghcr.io/dhirup/schwab-mcp:latest"
}
if ([string]::IsNullOrWhiteSpace($ContainerName)) {
    $ContainerName = "schwab-mcp-control-panel"
}

$runtime = if (Get-Command docker -ErrorAction SilentlyContinue) {
    "docker"
} elseif (Get-Command podman -ErrorAction SilentlyContinue) {
    "podman"
} else {
    throw "Docker or Podman is required."
}

$uiPort = if ($env:SCHWAB_MCP_UI_PORT) { $env:SCHWAB_MCP_UI_PORT } else { "8888" }
$mcpPort = if ($env:SCHWAB_MCP_SERVER_PORT) { $env:SCHWAB_MCP_SERVER_PORT } else { "8000" }
$callbackPort = if ($env:SCHWAB_MCP_CALLBACK_PORT) { $env:SCHWAB_MCP_CALLBACK_PORT } else { "8443" }
$callbackUrl = if ($env:SCHWAB_CALLBACK_URL) {
    $env:SCHWAB_CALLBACK_URL
} else {
    "https://127.0.0.1:$callbackPort/callback"
}

if ($env:SCHWAB_MCP_DATA_DIR) {
    $dataDir = $env:SCHWAB_MCP_DATA_DIR
} elseif ($env:LOCALAPPDATA) {
    $dataDir = Join-Path $env:LOCALAPPDATA "schwab-mcp"
} else {
    $dataDir = Join-Path $HOME ".local/share/schwab-mcp"
}

$containerExists = $false
try {
    & $runtime container inspect $ContainerName *> $null
    $containerExists = $LASTEXITCODE -eq 0
} catch {
    $containerExists = $false
}
if ($containerExists) {
    throw "Container '$ContainerName' already exists. Stop it first with: $runtime stop $ContainerName"
}

New-Item -ItemType Directory -Force -Path $dataDir | Out-Null
$dataDir = (Resolve-Path $dataDir).Path

& $runtime pull $Image
if ($LASTEXITCODE -ne 0) {
    throw "Could not pull container image '$Image'."
}

$runArgs = @(
    "run", "--rm", "-it",
    "--name", $ContainerName,
    "-p", "127.0.0.1:${uiPort}:8888",
    "-p", "127.0.0.1:${mcpPort}:8000",
    "-p", "127.0.0.1:${callbackPort}:8443",
    "-e", "SCHWAB_CALLBACK_URL=$callbackUrl",
    "-v", "${dataDir}:/root/.local/share/schwab-mcp"
)

if ($env:SCHWAB_CLIENT_ID) {
    $runArgs += @("-e", "SCHWAB_CLIENT_ID=$env:SCHWAB_CLIENT_ID")
}
if ($env:SCHWAB_CLIENT_SECRET) {
    $runArgs += @("-e", "SCHWAB_CLIENT_SECRET=$env:SCHWAB_CLIENT_SECRET")
}
if ($env:SCHWAB_MCP_AUTH_TOKEN) {
    $runArgs += @("-e", "SCHWAB_MCP_AUTH_TOKEN=$env:SCHWAB_MCP_AUTH_TOKEN")
}
if ($env:SCHWAB_MCP_AUTO_STOP_TIME) {
    $runArgs += @("-e", "SCHWAB_MCP_AUTO_STOP_TIME=$env:SCHWAB_MCP_AUTO_STOP_TIME")
}
if ($env:SCHWAB_MCP_AUTO_STOP_TIMEZONE) {
    $runArgs += @("-e", "SCHWAB_MCP_AUTO_STOP_TIMEZONE=$env:SCHWAB_MCP_AUTO_STOP_TIMEZONE")
}

Write-Host "Starting Schwab MCP control panel at http://localhost:$uiPort"
Write-Host "OAuth callback URL: $callbackUrl"
Write-Host "Persistent data directory: $dataDir"

& $runtime @runArgs $Image
exit $LASTEXITCODE
