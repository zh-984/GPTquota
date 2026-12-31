param([switch]$TrueSota, [switch]$Offline, [string]$TrustedHosts)
$ErrorActionPreference = 'Stop'
if ($TrueSota -and $Offline) { throw 'Specify either -TrueSota or -Offline, not both.' }
$python = (Get-Command python.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1).Source
$codex = (Get-Command codex.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1).Source
if (!$codex) {
    $codexHome = if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $env:USERPROFILE '.codex' }
    $candidates = @()
    $pkgs = @(Get-AppxPackage -Name 'OpenAI.Codex*' -ErrorAction SilentlyContinue | Sort-Object { $_.Name -ne 'OpenAI.Codex' })
    foreach ($pkg in $pkgs) { $candidates += (Join-Path $pkg.InstallLocation 'app\resources\codex.exe') }
    $candidates += (Join-Path $codexHome 'plugins\.plugin-appserver\codex.exe')
    $codex = $candidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
}
if (!$python -or !$codex) { throw 'Python 3.11+ and the Codex CLI are required.' }
& $python -I -B -c 'import tomllib, sqlite3'
if ($LASTEXITCODE) { throw 'Python 3.11+ with sqlite3 is required.' }
$root = Join-Path $env:LOCALAPPDATA 'TokenLens'
$plugin = Join-Path $root 'plugins\token-lens'
$market = '.agents\plugins\marketplace.json'
if (Test-Path -LiteralPath $root) {
    $existing = Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $root $market) | ConvertFrom-Json
    if ($existing.name -ne 'local-token-lens') { throw 'Unexpected destination.' }
    $backup = Join-Path $env:LOCALAPPDATA ('TokenLens-backups\' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
    New-Item -ItemType Directory -Path $backup -Force | Out-Null
    foreach ($folder in @('plugins','.agents')) {
        Copy-Item -LiteralPath (Join-Path $root $folder) -Destination $backup -Recurse
    }
}
foreach ($file in @($market,'plugins\token-lens\.codex-plugin\plugin.json')) {
    $dest = Join-Path $root $file
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $dest) | Out-Null
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot $file) -Destination $dest -Force
}
foreach ($name in @('lens.py','meter.py','ledger.py','quota.py','updater.py','panel.html','preview.py','LUCIDE-LICENSE.txt')) {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot "plugins\token-lens\$name") -Destination $plugin -Force
}
$settings = Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $PSScriptRoot 'plugins\token-lens\.mcp.json') | ConvertFrom-Json
$server = $settings.mcpServers.'token-lens'
$server.command = $python
$server.args = @('-I','-B','-X','utf8',(Join-Path $plugin 'lens.py'))
if (!$Offline) { $server.args += '--truesota' }
$server.args += @('--codex', $codex)
if ($TrustedHosts) {
    $codexHome = if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $env:USERPROFILE '.codex' }
    New-Item -ItemType Directory -Force -Path $codexHome | Out-Null
    $hostsFile = Join-Path $codexHome 'token-lens-hosts.txt'
    $existingHosts = @()
    if (Test-Path -LiteralPath $hostsFile) {
        $existingHosts = Get-Content -LiteralPath $hostsFile -Encoding UTF8 | ForEach-Object { $_.Trim() } | Where-Object { $_ }
    }
    $newHosts = $TrustedHosts -split '[,;\s]+' | ForEach-Object { $_.Trim() } | Where-Object { $_ }
    $merged = @($existingHosts + $newHosts | Select-Object -Unique)
    [IO.File]::WriteAllText($hostsFile, (($merged -join "`n") + "`n"), [Text.UTF8Encoding]::new($false))
}
[IO.File]::WriteAllText((Join-Path $plugin '.mcp.json'), ($settings | ConvertTo-Json -Depth 8), [Text.UTF8Encoding]::new($false))
& $codex plugin marketplace add $root --json
if ($LASTEXITCODE) { throw 'Could not register local marketplace.' }
& $codex plugin add 'token-lens@local-token-lens' --json
if ($LASTEXITCODE) { throw 'Could not install the plugin.' }
Write-Output 'Open Token Lens in Codex. Restart Codex if an existing chat still has the old panel.'
