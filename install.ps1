param([switch]$TrueSota)
$ErrorActionPreference = 'Stop'
$python = (Get-Command python.exe -CommandType Application | Select-Object -First 1).Source
$codex = (Get-Command codex.exe -CommandType Application | Select-Object -First 1).Source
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
foreach ($name in @('lens.py','meter.py','ledger.py','quota.py','panel.html','preview.py','LUCIDE-LICENSE.txt')) {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot "plugins\token-lens\$name") -Destination $plugin -Force
}
$settings = Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $PSScriptRoot 'plugins\token-lens\.mcp.json') | ConvertFrom-Json
$server = $settings.mcpServers.'token-lens'
$server.command = $python
$server.args = @('-I','-B','-X','utf8',(Join-Path $plugin 'lens.py'))
if ($TrueSota) { $server.args += '--truesota' }
[IO.File]::WriteAllText((Join-Path $plugin '.mcp.json'), ($settings | ConvertTo-Json -Depth 8), [Text.UTF8Encoding]::new($false))
& $codex plugin marketplace add $root --json
if ($LASTEXITCODE) { throw 'Could not register local marketplace.' }
& $codex plugin add 'token-lens@local-token-lens' --json
if ($LASTEXITCODE) { throw 'Could not install the plugin.' }
Write-Output 'Open Token Lens in Codex. Restart Codex if an existing chat still has the old panel.'
