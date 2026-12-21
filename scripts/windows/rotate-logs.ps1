<#
.SYNOPSIS
    輪替 Ollama launcher 的日誌（<tela-root>\logs\ollama\*.log），與後端 log rotation 用同一組 TELA_LOG_* 門檻。

.DESCRIPTION
    Ollama 由 TelaOllama 工作排程的 start-tela-ollama.cmd 啟動，日誌以 cmd `>>` 重導到
    logs\ollama\{launcher.log, ollama-serve.out.log, ollama-serve.err.log}，不經過 Python
    logging。由於 cmd 持有檔案 handle 時 Windows 不允許改名，本腳本應在 launcher「啟動
    ollama 之前」執行（apply-owner-m0-decisions.ps1 產生的 launcher 已加入呼叫）。

    行為（與 backend/app/core/logging_config.py 相同語義）：
      - 大小模式：*.log >= MaxBytes（預設 10 MiB，TELA_LOG_MAX_BYTES）時，保留目前檔並輪替為
        <name>.log.1 … <name>.log.N（N = Keep，預設 5，TELA_LOG_BACKUP_COUNT）；超過 N 的舊輪替檔刪除。
      - 保留天數：輪替檔（<name>.log.<數字>）mtime 早於 RetentionDays（預設 14，TELA_LOG_RETENTION_DAYS）即刪除。
      - 只處理 logs\ollama 目錄下直接子檔；不遞迴、不跨 reparse point；目錄不存在時 exit 0。
      - 單檔輪替失敗（例如 Ollama 正在執行、handle 被佔用）不會中斷其他檔案；輸出 warning 並回 exit 1。
      - -WhatIf 只列出將輪替／刪除的檔案，不改檔。

.PARAMETER Root
    P: 專案根目錄，預設 <tela-root>（日誌目錄 <Root>\logs\ollama）。

.PARAMETER LogDir
    覆寫日誌目錄（測試／隔離冒煙用）。

.PARAMETER MaxBytes
    輪替門檻 bytes；<=0 時讀 TELA_LOG_MAX_BYTES，否則預設 10485760（10 MiB）。

.PARAMETER Keep
    保留輪替檔份數；<=0 時讀 TELA_LOG_BACKUP_COUNT，否則預設 5（clamp >=1）。

.PARAMETER RetentionDays
    輪替檔保留天數；<=0 時讀 TELA_LOG_RETENTION_DAYS，否則預設 14（clamp >=1）。

.PARAMETER Quiet
    不輸出摘要（仍會輸出 warning）。

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File <tela-root>\scripts\windows\rotate-logs.ps1 -Root '<tela-root>' -WhatIf
    powershell -NoProfile -ExecutionPolicy Bypass -File <tela-root>\scripts\windows\rotate-logs.ps1 -Root '<tela-root>'
#>
[CmdletBinding()]
param(
    [string]$Root = '<tela-root>',
    [string]$LogDir = '',
    [long]$MaxBytes = 0,
    [int]$Keep = 0,
    [int]$RetentionDays = 0,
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

if (-not (Test-Path -LiteralPath $LogDir -PathType Container)) {
    if (-not $Quiet) { Write-Output ("[rotate-logs] dir missing, skipped: {0}" -f $LogDir) }
    exit 0
}

$rotated = 0
$pruned = 0
$removedExtra = 0
$failures = 0
$warnings = New-Object System.Collections.Generic.List[string]

try {
    $entries = @(Get-ChildItem -LiteralPath $LogDir -File -ErrorAction Stop)
} catch {
    Write-Output ("[rotate-logs] cannot list {0}: {1}" -f $LogDir, $_.Exception.Message)
    exit 1
}

# 1) Size-based rotation for the active *.log files (not already rotated .log.N).
foreach ($file in @($entries | Where-Object { $_.Name -match '\.log$' })) {
    try {
        if ($file.Length -lt $MaxBytes) { continue }
        if ($WhatIf) {
            Write-Output ("[rotate-logs] would rotate {0} ({1} bytes >= {2})" -f $file.Name, $file.Length, $MaxBytes)
            continue
        }
        $oldest = Join-Path $LogDir ($file.Name + '.' + $Keep)
        if (Test-Path -LiteralPath $oldest) { Remove-Item -LiteralPath $oldest -Force }
        for ($i = $Keep - 1; $i -ge 1; $i--) {
            $src = Join-Path $LogDir ($file.Name + '.' + $i)
            $dst = Join-Path $LogDir ($file.Name + '.' + ($i + 1))
            if (Test-Path -LiteralPath $src) { Move-Item -LiteralPath $src -Destination $dst -Force }
        }
        Move-Item -LiteralPath $file.FullName -Destination ($file.FullName + '.1') -Force
        $rotated++
    } catch {
        $failures++
        $warnings.Add(("{0}: {1}" -f $file.Name, $_.Exception.Message))
    }
}

# 2) Retention + max-copy enforcement for rotated files (<name>.log.<digits>).
# Re-list the directory: step 1 shifted/renamed files, so the initial snapshot
# is stale (an old x.log.1 may now hold the freshly rotated current log).
try {
    $entriesNow = @(Get-ChildItem -LiteralPath $LogDir -File -ErrorAction Stop)
} catch {
    Write-Output ("[rotate-logs] cannot re-list {0}: {1}" -f $LogDir, $_.Exception.Message)
    exit 1
}
$cutoff = (Get-Date).AddDays(-1 * $RetentionDays)
foreach ($item in @($entriesNow | Where-Object { $_.Name -match '\.log\.\d+$' })) {
    $index = -1
    if ($item.Name -match '\.log\.(\d+)$') { $index = [int]$Matches[1] }
    $tooOld = ($item.LastWriteTime -lt $cutoff)
    $tooMany = ($index -gt $Keep)
    if (-not ($tooOld -or $tooMany)) { continue }
    if ($WhatIf) {
        Write-Output ("[rotate-logs] would remove {0} ({1})" -f $item.Name, $(if ($tooMany) { 'beyond keep' } else { 'older than retention' }))
        continue
    }
    try {
        Remove-Item -LiteralPath $item.FullName -Force
        if ($tooMany) { $removedExtra++ } else { $pruned++ }
    } catch {
        $failures++
        $warnings.Add(("{0}: {1}" -f $item.Name, $_.Exception.Message))
    }
}

if (-not $Quiet) {
    Write-Output ("[rotate-logs] dir={0} max_bytes={1} keep={2} retention_days={3} rotated={4} pruned={5} removed_extra={6} warnings={7}" -f $LogDir, $MaxBytes, $Keep, $RetentionDays, $rotated, $pruned, $removedExtra, $failures)
}
foreach ($w in $warnings) { Write-Output ("[rotate-logs] warn: " + $w) }
if ($failures -gt 0 -and -not $WhatIf) { exit 1 }
exit 0
