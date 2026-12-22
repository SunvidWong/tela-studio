<#
.SYNOPSIS
    輪替 Ollama launcher 的日誌（<tela-root>\logs\ollama\*.log）；加 -IncludeDeployLogs 亦輪替一次性部署／
    runner 日誌（logs\*.log、logs\w*\*.log、logs\deploy-*\*.log），與後端 log rotation 用同一組 TELA_LOG_* 門檻。

.DESCRIPTION
    Ollama 由 TelaOllama 工作排程的 start-tela-ollama.cmd 啟動，日誌以 cmd `>>` 重導到
    logs\ollama\{launcher.log, ollama-serve.out.log, ollama-serve.err.log}，不經過 Python
    logging。由於 cmd 持有檔案 handle 時 Windows 不允許改名，本腳本應在 launcher「啟動
    ollama 之前」執行（apply-owner-m0-decisions.ps1 產生的 launcher 已加入呼叫）。

    行為（與 backend/app/core/logging_config.py 相同語義）：
      - 大小模式：*.log >= MaxBytes（預設 10 MiB，TELA_LOG_MAX_BYTES）時，保留目前檔並輪替為
        <name>.log.1 … <name>.log.N（N = Keep，預設 5，TELA_LOG_BACKUP_COUNT）；超過 N 的舊輪替檔刪除。
      - 保留天數：輪替檔（<name>.log.<數字>）mtime 早於 RetentionDays（預設 14，TELA_LOG_RETENTION_DAYS）即刪除。
      - -IncludeDeployLogs（一次性部署／runner 日誌）：
          範圍＝<Root>\logs\*.log（根層部署日誌，例 w2-pytest.log）、<Root>\logs\w*\**\*.log
          （w4final／w5final 等部署驗證日誌）、<Root>\logs\deploy-*\**\*.log（runner 日誌，例
          deploy-1010\*-runner-*.log）。只處理 *.log 與其 *.log.N 輪替檔；.json／.txt／.out／
          .err／.pid 等證據或狀態檔不動；不跨 reparse point。一次性日誌 >= MaxBytes 時同樣輪替，
          未達門檻但 mtime 早於 RetentionDays 的原檔直接刪除（expired；一次性日誌不會再被輪替），
          輪替檔超過 Keep 或早於 RetentionDays 亦刪除。不處理 logs\ollama（由主範圍負責）、
          logs\backend、logs\engine、logs\backups、logs\daily-report、logs\m0-*、logs\mopup、
          logs\ops-smoke、logs\real-smoke、logs\tela-probe。
      - 只處理目錄下直接子檔；不跨 reparse point；目錄不存在時 exit 0。
      - 單檔輪替失敗（例如 Ollama 正在執行、handle 被佔用）不會中斷其他檔案；輸出 warning 並回 exit 1。
      - -WhatIf 只列出將輪替／刪除的檔案，不改檔。

.PARAMETER Root
    P: 專案根目錄，預設 <tela-root>（Ollama 日誌目錄 <Root>\logs\ollama；-IncludeDeployLogs 掃 <Root>\logs）。

.PARAMETER LogDir
    覆寫 Ollama launcher 日誌目錄（測試／隔離冒煙用）。-IncludeDeployLogs 仍以 <Root>\logs 為準。

.PARAMETER MaxBytes
    輪替門檻 bytes；<=0 時讀 TELA_LOG_MAX_BYTES，否則預設 10485760（10 MiB）。

.PARAMETER Keep
    保留輪替檔份數；<=0 時讀 TELA_LOG_BACKUP_COUNT，否則預設 5（clamp >=1）。

.PARAMETER RetentionDays
    輪替檔保留天數；<=0 時讀 TELA_LOG_RETENTION_DAYS，否則預設 14（clamp >=1）。

.PARAMETER IncludeDeployLogs
    一併輪替一次性部署／runner 日誌（見 DESCRIPTION）。launcher（start-tela-ollama.cmd 模板）啟動時會帶此參數。

.PARAMETER Quiet
    不輸出摘要（仍會輸出 warning）。

.PARAMETER WhatIf
    只列出將輪替／刪除的檔案，不改檔。

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File <tela-root>\scripts\windows\rotate-logs.ps1 -Root '<tela-root>' -WhatIf
    powershell -NoProfile -ExecutionPolicy Bypass -File <tela-root>\scripts\windows\rotate-logs.ps1 -Root '<tela-root>' -IncludeDeployLogs
#>
[CmdletBinding()]
param(
    [string]$Root = '<tela-root>',
    [string]$LogDir = '',
    [long]$MaxBytes = 0,
    [int]$Keep = 0,
    [int]$RetentionDays = 0,
    [switch]$IncludeDeployLogs,
    [switch]$Quiet,
    [switch]$WhatIf
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

if ([string]::IsNullOrWhiteSpace($LogDir)) { $LogDir = Join-Path $Root 'logs\ollama' }
if ($MaxBytes -le 0) {
    $envBytes = [long]0
    if (-not [string]::IsNullOrWhiteSpace($env:TELA_LOG_MAX_BYTES)) {
        [void][long]::TryParse($env:TELA_LOG_MAX_BYTES.Trim(), [ref]$envBytes)
    }
    if ($envBytes -gt 0) { $MaxBytes = $envBytes } else { $MaxBytes = 10485760 }
}
if ($Keep -le 0) {
    $envKeep = 0
    if (-not [string]::IsNullOrWhiteSpace($env:TELA_LOG_BACKUP_COUNT)) {
        [void][int]::TryParse($env:TELA_LOG_BACKUP_COUNT.Trim(), [ref]$envKeep)
    }
    if ($envKeep -gt 0) { $Keep = $envKeep } else { $Keep = 5 }
}
if ($Keep -lt 1) { $Keep = 1 }
if ($Keep -gt 100) { $Keep = 100 }
if ($RetentionDays -le 0) {
    $envDays = 0
    if (-not [string]::IsNullOrWhiteSpace($env:TELA_LOG_RETENTION_DAYS)) {
        [void][int]::TryParse($env:TELA_LOG_RETENTION_DAYS.Trim(), [ref]$envDays)
    }
    if ($envDays -gt 0) { $RetentionDays = $envDays } else { $RetentionDays = 14 }
}
if ($RetentionDays -lt 1) { $RetentionDays = 1 }

$warnings = New-Object System.Collections.Generic.List[string]

function Invoke-LogDirRotation {
    param(
        [string]$Dir,
        [bool]$PruneExpiredOriginals = $false
    )
    $stats = @{ missing = $false; listError = $false; rotated = 0; pruned = 0; removedExtra = 0; expired = 0; failures = 0; lines = (New-Object System.Collections.Generic.List[string]) }
    if (-not (Test-Path -LiteralPath $Dir -PathType Container)) { $stats.missing = $true; return $stats }
    try {
        $entries = @(Get-ChildItem -LiteralPath $Dir -File -ErrorAction Stop)
    } catch {
        $stats.lines.Add(("[rotate-logs] cannot list {0}: {1}" -f $Dir, $_.Exception.Message))
        $stats.listError = $true
        $stats.failures++
        return $stats
    }

    # 1) Size-based rotation for the active *.log files (not already rotated .log.N).
    foreach ($file in @($entries | Where-Object { $_.Name -match '\.log$' })) {
        try {
            if ($file.Length -lt $MaxBytes) { continue }
            if ($WhatIf) {
                $stats.lines.Add(("[rotate-logs] would rotate {0} ({1} bytes >= {2})" -f $file.FullName, $file.Length, $MaxBytes))
                continue
            }
            $oldest = Join-Path $Dir ($file.Name + '.' + $Keep)
            if (Test-Path -LiteralPath $oldest) { Remove-Item -LiteralPath $oldest -Force }
            for ($i = $Keep - 1; $i -ge 1; $i--) {
                $src = Join-Path $Dir ($file.Name + '.' + $i)
                $dst = Join-Path $Dir ($file.Name + '.' + ($i + 1))
                if (Test-Path -LiteralPath $src) { Move-Item -LiteralPath $src -Destination $dst -Force }
            }
            Move-Item -LiteralPath $file.FullName -Destination ($file.FullName + '.1') -Force
            $stats.rotated++
        } catch {
            $stats.failures++
            $warnings.Add(("{0}: {1}" -f $file.FullName, $_.Exception.Message))
        }
    }

    # 2) Retention + max-copy enforcement for rotated files (<name>.log.<digits>).
    # Re-list the directory: step 1 shifted/renamed files, so the initial snapshot
    # is stale (an old x.log.1 may now hold the freshly rotated current log).
    try {
        $entriesNow = @(Get-ChildItem -LiteralPath $Dir -File -ErrorAction Stop)
    } catch {
        $stats.lines.Add(("[rotate-logs] cannot re-list {0}: {1}" -f $Dir, $_.Exception.Message))
        $stats.listError = $true
        $stats.failures++
        return $stats
    }
    $cutoff = (Get-Date).AddDays(-1 * $RetentionDays)
    foreach ($item in @($entriesNow | Where-Object { $_.Name -match '\.log\.\d+$' })) {
        $index = -1
        if ($item.Name -match '\.log\.(\d+)$') { $index = [int]$Matches[1] }
        $tooOld = ($item.LastWriteTime -lt $cutoff)
        $tooMany = ($index -gt $Keep)
        if (-not ($tooOld -or $tooMany)) { continue }
        if ($WhatIf) {
            $stats.lines.Add(("[rotate-logs] would remove {0} ({1})" -f $item.FullName, $(if ($tooMany) { 'beyond keep' } else { 'older than retention' })))
            continue
        }
        try {
            Remove-Item -LiteralPath $item.FullName -Force
            if ($tooMany) { $stats.removedExtra++ } else { $stats.pruned++ }
        } catch {
            $stats.failures++
            $warnings.Add(("{0}: {1}" -f $item.FullName, $_.Exception.Message))
        }
    }

    # 3) One-off deploy/runner logs never get rotated again once below MaxBytes, so
    #    prune originals older than RetentionDays (only when explicitly requested).
    if ($PruneExpiredOriginals) {
        foreach ($item in @($entriesNow | Where-Object { $_.Name -match '\.log$' })) {
            if ($item.LastWriteTime -ge $cutoff) { continue }
            if ($WhatIf) {
                $stats.lines.Add(("[rotate-logs] would remove {0} ({1})" -f $item.FullName, 'expired one-off log'))
                continue
            }
            try {
                Remove-Item -LiteralPath $item.FullName -Force
                $stats.expired++
            } catch {
                $stats.failures++
                $warnings.Add(("{0}: {1}" -f $item.FullName, $_.Exception.Message))
            }
        }
    }
    return $stats
}

function Get-DeployLogDirectories {
    param([string]$LogsRoot)
    $dirs = New-Object System.Collections.Generic.List[string]
    if (-not (Test-Path -LiteralPath $LogsRoot -PathType Container)) { return $dirs }
    # Root-level logs\*.log (one-off deployment logs) -> scan the root dir itself only.
    $dirs.Add($LogsRoot)
    $tops = @()
    try { $tops = @(Get-ChildItem -LiteralPath $LogsRoot -Directory -ErrorAction Stop) } catch { return $dirs }
    foreach ($top in $tops) {
        if ($top.Name -notmatch '^(w.*|deploy-.*)$') { continue }
        if ($top.Attributes -band [System.IO.FileAttributes]::ReparsePoint) { continue }
        $stack = New-Object System.Collections.Generic.Stack[string]
        $stack.Push($top.FullName)
        while ($stack.Count -gt 0) {
            $cur = $stack.Pop()
            $dirs.Add($cur)
            try {
                foreach ($child in @(Get-ChildItem -LiteralPath $cur -Directory -ErrorAction Stop)) {
                    if ($child.Attributes -band [System.IO.FileAttributes]::ReparsePoint) { continue }
                    $stack.Push($child.FullName)
                }
            } catch {
                $warnings.Add(("{0}: {1}" -f $cur, $_.Exception.Message))
            }
        }
    }
    return $dirs
}

# --- 1) Ollama launcher logs (always) ---
$mainStats = Invoke-LogDirRotation -Dir $LogDir -PruneExpiredOriginals $false
foreach ($ln in @($mainStats.lines)) { Write-Output $ln }
if ($mainStats.missing) {
    if (-not $Quiet) { Write-Output ("[rotate-logs] dir missing, skipped: {0}" -f $LogDir) }
}
if ($mainStats.listError) { exit 1 }

# --- 2) One-off deploy/runner logs (opt-in: -IncludeDeployLogs) ---
$logsRoot = Join-Path $Root 'logs'
$deployStats = @{ scopes = 0; rotated = 0; pruned = 0; removedExtra = 0; expired = 0; failures = 0 }
if ($IncludeDeployLogs) {
    foreach ($dir in @(Get-DeployLogDirectories -LogsRoot $logsRoot)) {
        $st = Invoke-LogDirRotation -Dir $dir -PruneExpiredOriginals $true
        foreach ($ln in @($st.lines)) { Write-Output $ln }
        if ($st.missing) { continue }
        $deployStats.scopes++
        $deployStats.rotated += $st.rotated
        $deployStats.pruned += $st.pruned
        $deployStats.removedExtra += $st.removedExtra
        $deployStats.expired += $st.expired
        $deployStats.failures += $st.failures
    }
}

$totalFailures = $mainStats.failures + $deployStats.failures
if (-not $Quiet) {
    Write-Output ("[rotate-logs] dir={0} max_bytes={1} keep={2} retention_days={3} rotated={4} pruned={5} removed_extra={6} warnings={7}" -f $LogDir, $MaxBytes, $Keep, $RetentionDays, $mainStats.rotated, $mainStats.pruned, $mainStats.removedExtra, $mainStats.failures)
    if ($IncludeDeployLogs) {
        Write-Output ("[rotate-logs] deploy dir={0} scopes={1} max_bytes={2} keep={3} retention_days={4} rotated={5} expired={6} pruned={7} removed_extra={8} warnings={9}" -f $logsRoot, $deployStats.scopes, $MaxBytes, $Keep, $RetentionDays, $deployStats.rotated, $deployStats.expired, $deployStats.pruned, $deployStats.removedExtra, $deployStats.failures)
    }
}
foreach ($w in $warnings) { Write-Output ("[rotate-logs] warn: " + $w) }
if ($totalFailures -gt 0 -and -not $WhatIf) { exit 1 }
exit 0
