<#
.SYNOPSIS
    Daily Tela Studio operations report runner (Task Scheduler wrapper).

.DESCRIPTION
    Runs the backend CLI ``python -m app.library.reports`` against the Tela data
    root, persists the report row (``ops_daily_report``) and, with -Push, pushes
    it to configured legacy/managed ``report.daily`` webhooks.  A readable log
    is written to ``<Root>\logs\daily-report\daily-report-<day>.log``.

    The CLI lives in the deployed app (``<Root>\app\backend``) once that build
    contains ``app/library/reports.py``; until then this wrapper falls back to
    the pinned ops bundle at ``<Root>\ops\daily-report\backend``.

    Default day is *yesterday* in UTC: when run shortly after 00:00 UTC
    (after 08:00 local time) it summarizes the UTC day that just ended.
    Override with -Day YYYY-MM-DD (UTC).

.PARAMETER Root
    Tela data root (default <tela-root>).

.PARAMETER Day
    UTC day YYYY-MM-DD. Defaults to yesterday UTC.

.PARAMETER Push
    Also push the report to legacy env and managed report.daily webhooks.

.PARAMETER CodeRoot
    Optional override for the backend code root (directory containing app\).
#>
[CmdletBinding()]
param(
    [string]$Root = $(if ($env:TELA_WORKBENCH_ROOT) { $env:TELA_WORKBENCH_ROOT } else { Join-Path $env:LOCALAPPDATA 'TelaStudio' }),
    [string]$Day = '',
    [switch]$Push,
    [string]$CodeRoot = ''
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

$envScript = Join-Path $Root 'scripts\windows\env.ps1'
if (Test-Path -LiteralPath $envScript) {
    try { . $envScript -Root $Root -Quiet } catch { Write-Output ("[WARN] env.ps1 load failed: {0}" -f $_.Exception.Message) }
}

if (-not $Day) {
    $Day = [DateTime]::UtcNow.AddDays(-1).ToString('yyyy-MM-dd')
}
$parsedDay = [DateTime]::MinValue
if ($Day -notmatch '^\d{4}-\d{2}-\d{2}$' -or -not [DateTime]::TryParseExact(
        $Day,
        'yyyy-MM-dd',
        [Globalization.CultureInfo]::InvariantCulture,
        [Globalization.DateTimeStyles]::None,
        [ref]$parsedDay)) {
    Write-Output ('[FAIL] invalid -Day (expected YYYY-MM-DD): ' + $Day)
    exit 2
}

$candidates = New-Object System.Collections.Generic.List[string]
if ($CodeRoot) { $candidates.Add($CodeRoot) }
$candidates.Add((Join-Path $Root 'app\backend'))
$candidates.Add((Join-Path $Root 'ops\daily-report\backend'))
$selected = $null
foreach ($candidate in $candidates) {
    if (Test-Path -LiteralPath (Join-Path $candidate 'app\library\reports.py')) {
        $selected = $candidate
        break
    }
}
if (-not $selected) {
    Write-Output '[FAIL] app.library.reports CLI not found in deployed app or ops bundle'
    exit 1
}

$python = Join-Path $Root 'app\.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    $python = Join-Path $Root 'tools\python\python.exe'
}
if (-not (Test-Path -LiteralPath $python)) {
    Write-Output '[FAIL] python executable not found'
    exit 1
}

$logDir = Join-Path $Root 'logs\daily-report'
if (-not (Test-Path -LiteralPath $logDir)) {
    New-Item -ItemType Directory -Force -Path $logDir | Out-Null
}
$logFile = Join-Path $logDir ("daily-report-{0}.log" -f $Day)
$cliArgs = @('-m', 'app.library.reports', '--data-root', $Root, '--day', $Day)
if ($Push) { $cliArgs += '--push' }
$stamp = (Get-Date).ToString('yyyy-MM-ddTHH:mm:ssK')
$header = "[{0}] code_root={1} day={2} push={3}" -f $stamp, $selected, $Day, [bool]$Push

Push-Location $selected
$output = @()
$rc = 1
$previousEap = $ErrorActionPreference
try {
    # PS 5.1 turns native stderr redirected via 2>&1 into NativeCommandError
    # when EAP=Stop (ssh/remote runs can abort on harmless RuntimeWarning).
    # Run with Continue and rely solely on $LASTEXITCODE.
    $ErrorActionPreference = 'Continue'
    $env:TELA_DATA_ROOT = $Root
    $env:PYTHONPATH = $selected
    $env:PYTHONIOENCODING = 'utf-8'
    $output = @(& $python @cliArgs 2>&1 | ForEach-Object { "$_" })
    $rc = $LASTEXITCODE
}
catch {
    $output = @('[FAIL] ' + $_.Exception.Message)
    $rc = 1
}
finally {
    $ErrorActionPreference = $previousEap
    Pop-Location
}

$body = @($header) + $output
Add-Content -LiteralPath $logFile -Encoding UTF8 -Value $body
Write-Output ($body -join [Environment]::NewLine)
exit $rc
