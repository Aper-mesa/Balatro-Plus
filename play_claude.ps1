param(
    [ValidatePattern('^[A-Za-z0-9]{1,8}$')][string]$Seed,
    [switch]$Interactive,
    [string]$Prompt = 'Play one full Balatro run to beat the ante 8 Boss. Use the table returned by each move to make the next decision. Stop at victory or game over and report your result.'
)

$ErrorActionPreference = 'Stop'
$game = Join-Path $PSScriptRoot 'Balatro.exe'
$adapter = Join-Path $PSScriptRoot 'balatro_mcp.exe'
if (!(Test-Path -LiteralPath $game) -or !(Test-Path -LiteralPath $adapter)) {
    throw 'Place play_claude.ps1 beside Balatro.exe and balatro_mcp.exe.'
}
$claude = (Get-Command claude).Source
$serverArgs = @('--headless')
if ($Seed) { $serverArgs += @('--seed', $Seed) }
$config = @{mcpServers = @{'balatro-headless' = @{command = $adapter; args = $serverArgs; alwaysLoad = $true}}}
$configPath = Join-Path ([IO.Path]::GetTempPath()) ("balatro-mcp-" + [guid]::NewGuid().ToString("N") + ".json")
$base = 'https://api.deepseek.com/anthropic'
$saved = @{}
foreach ($name in 'ANTHROPIC_BASE_URL','ANTHROPIC_AUTH_TOKEN','ANTHROPIC_API_KEY','ENABLE_TOOL_SEARCH','MCP_CONNECTION_NONBLOCKING','CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC') {
    $saved[$name] = [Environment]::GetEnvironmentVariable($name)
}
try {
    $utf8 = New-Object Text.UTF8Encoding($false)
    [IO.File]::WriteAllText($configPath, ($config | ConvertTo-Json -Depth 5), $utf8)
    if ($env:ANTHROPIC_BASE_URL -ne $base -or !$env:ANTHROPIC_AUTH_TOKEN) {
        $secret = Read-Host 'DeepSeek API key' -AsSecureString
        $env:ANTHROPIC_AUTH_TOKEN = [Net.NetworkCredential]::new('', $secret).Password
        $secret.Dispose()
    }
    $env:ANTHROPIC_API_KEY = $null
    $env:ANTHROPIC_BASE_URL = $base
    $env:ENABLE_TOOL_SEARCH = 'false'
    $env:MCP_CONNECTION_NONBLOCKING = '0'
    $env:CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC = '1'
    $instructions = 'You are playing Balatro. Start by calling mcp__balatro-headless__get_state to read the current table and rules. Make moves through the supplied game tools. If they are unavailable, tell the player to check /mcp. Play the current run until victory or defeat unless the player asks you to stop.'
    if ($Interactive) { $instructions += " Before each play, discard or purchase, briefly explain your choice to the spectator in Chinese. Player's objective: $Prompt" }
    $options = @('--bare','--setting-sources=','--strict-mcp-config','--mcp-config',$configPath,'--tools=','--system-prompt',$instructions,
        '--allowedTools','mcp__balatro-headless__*','--model','deepseek-flash[1m]','--effort','max')
    if ($Interactive) {
        Write-Host 'In Claude Code, enter /balatro-headless:play to start the game.'
        $options += @('--name','Balatro - /balatro-headless:play')
    } else {
        $options += @('-p','--no-session-persistence','--',$Prompt)
    }
    $timer = [Diagnostics.Stopwatch]::StartNew()
    & $claude @options
    if ($LASTEXITCODE -ne 0) { throw "Claude Code exited with code $LASTEXITCODE." }
    if (!$Interactive) { Write-Host ('Claude Code elapsed time {0:g}' -f $timer.Elapsed) }
} finally {
    foreach ($name in $saved.Keys) { [Environment]::SetEnvironmentVariable($name, $saved[$name]) }
    Remove-Item -LiteralPath $configPath -ErrorAction SilentlyContinue
}
