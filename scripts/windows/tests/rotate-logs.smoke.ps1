# rotate-logs.smoke.ps1 - offline regression smoke for scripts/windows/rotate-logs.ps1
# Runs in a throw-away temp root; never touches the real project root (D:\Tela project root).
# Compatible with Windows PowerShell 5.1 and PowerShell 7 (CI windows-scripts job).
[CmdletBinding()]
param()

$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'

$scriptDir = $PSScriptRoot
if (-not $scriptDir) { $scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path }
$repoRoot = (Resolve-Path (Join-Path $scriptDir '..\..\..')).Path
$rotateScript = Join-Path $repoRoot 'scripts\windows\rotate-logs.ps1'
$applyScript = Join-Path $repoRoot 'scripts\windows\apply-owner-m0-decisions.ps1'

$checks = New-Object System.Collections.Generic.List[object]
function Add-Check {
    param([string]$Name, [bool]$Ok, [string]$Detail = '')
    $checks.Add(@{ name = $Name; ok = $Ok; detail = $Detail })
    if (-not $Ok) { Write-Output ("CHECK FAIL: {0} :: {1}" -f $Name, $Detail) }
}

if (-not (Test-Path -LiteralPath $rotateScript -PathType Leaf)) {
    Write-Host ("rotate-logs.ps1 not found: " + $rotateScript)
    exit 1
}
if (-not (Test-Path -LiteralPath $applyScript -PathType Leaf)) {
    Write-Host ("apply-owner-m0-decisions.ps1 not found: " + $applyScript)
    exit 1
}

$psExe = Join-Path $PSHOME $(if ($PSVersionTable.PSVersion.Major -ge 6) { 'pwsh.exe' } else { 'powershell.exe' })
if (-not (Test-Path -LiteralPath $psExe -PathType Leaf)) { $psExe = (Get-Process -Id $PID).Path }

function New-TestFile {
    param([string]$Path, [int]$Bytes, [double]$AgeDays = 0)
    $dir = Split-Path -Path $Path -Parent
    if (-not (Test-Path -LiteralPath $dir)) { [void][System.IO.Directory]::CreateDirectory($dir) }
    [System.IO.File]::WriteAllText($Path, ('x' * $Bytes), [System.Text.Encoding]::ASCII)
    if ($AgeDays -ne 0) { (Get-Item -LiteralPath $Path).LastWriteTime = (Get-Date).AddDays(-1 * $AgeDays) }
}

function Get-TreeSnapshot {
    param([string]$Base)
    $list = @()
    foreach ($f in @(Get-ChildItem -LiteralPath $Base -File -Recurse -Force -ErrorAction SilentlyContinue | Sort-Object FullName)) {
        $rel = $f.FullName.Substring($Base.Length).TrimStart('\')
        $hash = (Get-FileHash -LiteralPath $f.FullName -Algorithm SHA256).Hash
        $list += ("{0}|{1}|{2}" -f $rel, $f.Length, $hash)
    }
    return ($list -join "`n")
}

function Test-FileState {
    param([string]$Root, [string]$RelPath, [bool]$ExpectedExists, [int]$ExpectedBytes = -1)
    $p = Join-Path $Root $RelPath
    $exists = Test-Path -LiteralPath $p -PathType Leaf
    if ($exists -ne $ExpectedExists) {
        Add-Check ("exists:" + $RelPath) $false ("expected=" + $ExpectedExists + " got=" + $exists)
        return
    }
    if ($ExpectedExists -and $ExpectedBytes -ge 0) {
        $len = (Get-Item -LiteralPath $p).Length
        if ($len -ne $ExpectedBytes) {
            Add-Check ("size:" + $RelPath) $false ("expected=" + $ExpectedBytes + " got=" + $len)
            return
        }
    }
    Add-Check ("ok:" + $RelPath) $true
}

function Invoke-Rotate {
    param([string[]]$RotateArgs)
    $all = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $rotateScript) + $RotateArgs
    $out = @(& $psExe @all 2>&1 | ForEach-Object { $_.ToString() })
    return @{ rc = $LASTEXITCODE; lines = $out; text = ($out -join "`n") }
}

$envNames = @('TELA_LOG_MAX_BYTES', 'TELA_LOG_BACKUP_COUNT', 'TELA_LOG_RETENTION_DAYS', 'TELA_DEPLOY_LOG_RETENTION_DAYS')
$savedEnv = @{}
foreach ($n in $envNames) { $savedEnv[$n] = [System.Environment]::GetEnvironmentVariable($n, 'Process') }
foreach ($n in $envNames) { [System.Environment]::SetEnvironmentVariable($n, $null, 'Process') }

$tempBase = [System.IO.Path]::GetTempPath()
$smoke = Join-Path $tempBase ('tela-rotate-smoke-' + [Guid]::NewGuid().ToString('N'))
$smokeB = Join-Path $tempBase ('tela-rotate-smoke-b-' + [Guid]::NewGuid().ToString('N'))

try {
    # ---------------- Case A: layout / rotation / evidence preservation / archive / walk limits ----------------
    New-TestFile (Join-Path $smoke 'logs\ollama\launcher.log') 500 0
    New-TestFile (Join-Path $smoke 'logs\ollama\launcher.log.1') 60 30
    New-TestFile (Join-Path $smoke 'logs\ollama\ollama-serve.out.log') 40 0
    New-TestFile (Join-Path $smoke 'logs\ollama\rotate.out') 20 30
    # Evidence logs cited by docs: root logs\*.log, logs\w*\ and non-deploy dirs must never be touched.
    New-TestFile (Join-Path $smoke 'logs\w2-pytest.log') 500 30
    New-TestFile (Join-Path $smoke 'logs\w4-keep.log') 50 30
    New-TestFile (Join-Path $smoke 'logs\w4final\pytest.log') 60 30
    New-TestFile (Join-Path $smoke 'logs\w4final\tela-doctor.json') 80 30
    New-TestFile (Join-Path $smoke 'logs\w5final\compileall.log') 50 30
    New-TestFile (Join-Path $smoke 'logs\w5final\tela-doctor.json') 70 30
    New-TestFile (Join-Path $smoke 'logs\worker\old.log') 30 30
    New-TestFile (Join-Path $smoke 'logs\webui\old.log') 30 30
    New-TestFile (Join-Path $smoke 'logs\node_modules\pkg.log') 30 30
    New-TestFile (Join-Path $smoke 'logs\deploy_bad\old.log') 50 30
    # deploy-* runner logs (narrowed scope).
    New-TestFile (Join-Path $smoke 'logs\deploy-1010\uvicorn-runner-x.log') 200 0
    New-TestFile (Join-Path $smoke 'logs\deploy-1010\old-runner.log') 30 30
    New-TestFile (Join-Path $smoke 'logs\deploy-1010\old-big.log') 200 30
    New-TestFile (Join-Path $smoke 'logs\deploy-1010\tela-serve-runner-y.err.log') 50 0
    New-TestFile (Join-Path $smoke 'logs\deploy-1010\tela-serve-runner-z.log.5') 30 0
    New-TestFile (Join-Path $smoke 'logs\deploy-1010\tela-serve-runner-w.log.2') 30 30
    New-TestFile (Join-Path $smoke 'logs\deploy-1010\tela-serve.pid') 7 30
    New-TestFile (Join-Path $smoke 'logs\deploy-1010\sub\runner-sub.log') 50 0
    New-TestFile (Join-Path $smoke 'logs\deploy-1010\node_modules\pkg.log') 50 30
    New-TestFile (Join-Path $smoke 'logs\deploy-1010\a\b\c\d\deep.log') 50 30

    $baseArgs = @('-Root', $smoke, '-MaxBytes', '100', '-Keep', '2', '-RetentionDays', '14', '-DeployRetentionDays', '14', '-IncludeDeployLogs')
    $before = Get-TreeSnapshot $smoke
    $whatif = Invoke-Rotate (@($baseArgs) + @('-WhatIf'))
    $after = Get-TreeSnapshot $smoke
    Add-Check 'whatif_exit0' ($whatif.rc -eq 0) ("rc=" + $whatif.rc + " out=" + $whatif.text)
    Add-Check 'whatif_no_changes' ($before -eq $after)
    Add-Check 'whatif_previews_rotate_archive_remove' ($whatif.text -match 'would rotate' -and $whatif.text -match 'would archive' -and $whatif.text -match 'would remove') $whatif.text
    Add-Check 'whatif_reports_deploy_scope' ($whatif.text -match '\[rotate-logs\] deploy dir=') $whatif.text

    $real = Invoke-Rotate $baseArgs
    Add-Check 'rotate_exit0' ($real.rc -eq 0) ("rc=" + $real.rc + " out=" + $real.text)
    Add-Check 'main_summary' ($real.text -match '\[rotate-logs\] dir=.* rotated=1 pruned=1 removed_extra=0 warnings=0') $real.text
    Add-Check 'deploy_summary_scopes_skipped' ($real.text -match 'scopes=5 skipped_dirs=2 ') $real.text
    Add-Check 'deploy_summary_counts' ($real.text -match 'retention_days=14 rotated=1 archived=2 pruned=1 removed_extra=1 warnings=0') $real.text

    # Ollama main scope
    Test-FileState $smoke 'logs\ollama\launcher.log' $false
    Test-FileState $smoke 'logs\ollama\launcher.log.1' $true 500
    Test-FileState $smoke 'logs\ollama\launcher.log.2' $false
    Test-FileState $smoke 'logs\ollama\ollama-serve.out.log' $true 40
    Test-FileState $smoke 'logs\ollama\rotate.out' $true 20
    # Evidence logs untouched (these are the files the review said would be deleted ~2027-01-03).
    Test-FileState $smoke 'logs\w2-pytest.log' $true 500
    Test-FileState $smoke 'logs\w4-keep.log' $true 50
    Test-FileState $smoke 'logs\w4final\pytest.log' $true 60
    Test-FileState $smoke 'logs\w4final\tela-doctor.json' $true 80
    Test-FileState $smoke 'logs\w5final\compileall.log' $true 50
    Test-FileState $smoke 'logs\w5final\tela-doctor.json' $true 70
    Test-FileState $smoke 'logs\worker\old.log' $true 30
    Test-FileState $smoke 'logs\webui\old.log' $true 30
    Test-FileState $smoke 'logs\node_modules\pkg.log' $true 30
    Test-FileState $smoke 'logs\deploy_bad\old.log' $true 50
    # Deploy scope
    Test-FileState $smoke 'logs\deploy-1010\uvicorn-runner-x.log' $false
    Test-FileState $smoke 'logs\deploy-1010\uvicorn-runner-x.log.1' $true 200
    Test-FileState $smoke 'logs\deploy-1010\old-runner.log' $false
    Test-FileState $smoke 'logs\deploy-1010\old-big.log' $false
    Test-FileState $smoke 'logs\deploy-1010\tela-serve-runner-y.err.log' $true 50
    Test-FileState $smoke 'logs\deploy-1010\tela-serve-runner-z.log.5' $false
    Test-FileState $smoke 'logs\deploy-1010\tela-serve-runner-w.log.2' $false
    Test-FileState $smoke 'logs\deploy-1010\tela-serve.pid' $true 7
    Test-FileState $smoke 'logs\deploy-1010\sub\runner-sub.log' $true 50
    Test-FileState $smoke 'logs\deploy-1010\node_modules\pkg.log' $true 50
    Test-FileState $smoke 'logs\deploy-1010\a\b\c\d\deep.log' $true 50
    # Expired deploy originals are archived instead of deleted.
    Test-FileState $smoke 'logs\archive\deploy-logs\deploy-1010\old-runner.log' $true 30
    Test-FileState $smoke 'logs\archive\deploy-logs\deploy-1010\old-big.log' $true 200

    # Second run must be a no-op (idempotent) and must not re-scan logs\archive.
    $second = Invoke-Rotate $baseArgs
    Add-Check 'second_run_exit0' ($second.rc -eq 0) ("rc=" + $second.rc + " out=" + $second.text)
    Add-Check 'second_run_noop' ($second.text -match '\[rotate-logs\] dir=.* rotated=0 pruned=0 removed_extra=0 warnings=0' -and $second.text -match 'retention_days=14 rotated=0 archived=0 pruned=0 removed_extra=0 warnings=0') $second.text
    Add-Check 'second_run_same_scopes' ($second.text -match 'scopes=5 skipped_dirs=2 ') $second.text
    Test-FileState $smoke 'logs\archive\deploy-logs\deploy-1010\old-runner.log' $true 30
    Test-FileState $smoke 'logs\archive\deploy-logs\deploy-1010\old-big.log' $true 200
    Test-FileState $smoke 'logs\ollama\launcher.log.1' $true 500
    Test-FileState $smoke 'logs\deploy-1010\uvicorn-runner-x.log.1' $true 200

    # ---------------- Case B: retention decoupling (TELA_LOG_* vs TELA_DEPLOY_LOG_*) ----------------
    New-TestFile (Join-Path $smokeB 'logs\ollama\app.log.1') 10 5
    New-TestFile (Join-Path $smokeB 'logs\deploy-1010\five-day.log') 20 5
    New-TestFile (Join-Path $smokeB 'logs\deploy-1010\two-day.log') 20 2
    [System.Environment]::SetEnvironmentVariable('TELA_LOG_RETENTION_DAYS', '1', 'Process')
    [System.Environment]::SetEnvironmentVariable('TELA_DEPLOY_LOG_RETENTION_DAYS', '3', 'Process')
    $caseB = Invoke-Rotate @('-Root', $smokeB, '-MaxBytes', '100', '-Keep', '2', '-IncludeDeployLogs')
    Add-Check 'caseB_exit0' ($caseB.rc -eq 0) ("rc=" + $caseB.rc + " out=" + $caseB.text)
    Add-Check 'caseB_main_uses_log_retention' ($caseB.text -match '\[rotate-logs\] dir=.* retention_days=1 .* pruned=1 ') $caseB.text
    Add-Check 'caseB_deploy_uses_deploy_retention' ($caseB.text -match 'retention_days=3 .* archived=1 ') $caseB.text
    Test-FileState $smokeB 'logs\ollama\app.log.1' $false
    Test-FileState $smokeB 'logs\deploy-1010\five-day.log' $false
    Test-FileState $smokeB 'logs\archive\deploy-logs\deploy-1010\five-day.log' $true 20
    Test-FileState $smokeB 'logs\deploy-1010\two-day.log' $true 20

    # ---------------- Template / syntax static checks ----------------
    $tokens = $null; $errors = $null
    [void][System.Management.Automation.Language.Parser]::ParseFile($rotateScript, [ref]$tokens, [ref]$errors)
    Add-Check 'rotate_ps_parse_ok' (-not ($errors -and $errors.Count -gt 0)) ("errors=" + @($errors).Count)
    $tokens2 = $null; $errors2 = $null
    [void][System.Management.Automation.Language.Parser]::ParseFile($applyScript, [ref]$tokens2, [ref]$errors2)
    Add-Check 'apply_owner_ps_parse_ok' (-not ($errors2 -and $errors2.Count -gt 0)) ("errors=" + @($errors2).Count)
    $tpl = [System.IO.File]::ReadAllText($applyScript)
    Add-Check 'template_calls_include_deploy' ($tpl.Contains('rotate-logs.ps1" -Root "%ROOT%" -IncludeDeployLogs >"%ROTATE_OUT%" 2>&1')) ''
    Add-Check 'template_appends_rotate_out_after' ($tpl.Contains('type "%ROTATE_OUT%" >>"%LAUNCH_LOG%"')) ''
    Add-Check 'template_rem_mentions_deploy_recursive' ($tpl.Contains('logs\deploy-*\**\*.log')) ''
    Add-Check 'template_rem_mentions_archive' ($tpl.Contains('logs\archive\deploy-logs')) ''
    $idxRotate = $tpl.IndexOf('-IncludeDeployLogs >"%ROTATE_OUT%"')
    $idxType = $tpl.IndexOf('type "%ROTATE_OUT%" >>"%LAUNCH_LOG%"')
    Add-Check 'template_ordering' ($idxRotate -gt 0 -and $idxType -gt $idxRotate) ''
} finally {
    foreach ($n in $envNames) { [System.Environment]::SetEnvironmentVariable($n, $savedEnv[$n], 'Process') }
    foreach ($d in @($smoke, $smokeB)) {
        if ($d -and (Test-Path -LiteralPath $d)) { Remove-Item -LiteralPath $d -Recurse -Force -ErrorAction SilentlyContinue }
    }
}

$failed = @($checks | Where-Object { -not $_.ok })
$totalChecks = [int]$checks.Count
$failedCount = [int]@($failed).Count
Write-Output ("rotate-logs smoke: {0}/{1} checks passed" -f ($totalChecks - $failedCount), $totalChecks)
if ($failedCount -gt 0) {
    foreach ($f in $failed) { Write-Output ("FAILED {0} :: {1}" -f $f.name, $f.detail) }
    exit 1
}
exit 0
