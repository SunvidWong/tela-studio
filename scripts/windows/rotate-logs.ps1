<#
.SYNOPSIS
    輪替 Ollama launcher 的日誌（<tela-root>\logs\ollama\*.log）；加 -IncludeDeployLogs 亦輪替
    logs\deploy-*\**\*.log 的 runner 日誌（過期原檔先歸檔不刪除），與後端 log rotation 用同一組
    TELA_LOG_* 大小／份數門檻（保留天數可用 -DeployRetentionDays 分開設定）。

.DESCRIPTION
    Ollama 由 TelaOllama 工作排程的 start-tela-ollama.cmd 啟動，日誌以 cmd `>>` 重導到
    logs\ollama\{launcher.log, ollama-serve.out.log, ollama-serve.err.log}，不經過 Python
    logging。由於 cmd 持有檔案 handle 時 Windows 不允許改名，本腳本應在 launcher「啟動
    ollama 之前」執行（可由 Ollama launcher 在啟動前呼叫）。

    行為（與 backend/app/core/logging_config.py 相同語義）：
      - 主範圍（<LogDir>，預設 <Root>\logs\ollama）：只處理該目錄直接子檔 *.log。
        >= MaxBytes（預設 10 MiB，TELA_LOG_MAX_BYTES）時保留目前檔並輪替為
        <name>.log.1 … <name>.log.N（N = Keep，預設 5，TELA_LOG_BACKUP_COUNT）；超過 N 的舊輪替檔刪除。
        輪替檔（<name>.log.<數字>）mtime 早於 RetentionDays（預設 14，TELA_LOG_RETENTION_DAYS）即刪除。
        主範圍原檔永不因過期而刪除（PruneExpiredOriginals 不適用於主範圍）。
      - -IncludeDeployLogs（一次性部署／runner 日誌，僅 logs\deploy-*）：
          範圍＝<Root>\logs 下名稱符合 ^deploy-[A-Za-z0-9._-]+$ 的頂層目錄，逐一遞迴掃描其子目錄
          （深度上限 -MaxScanDepth，預設 3；最多掃 -MaxScanDirs 個目錄，預設 200；不跨 reparse point；
          跳過 node_modules／.venv／venv／site-packages／__pycache__／.git）。每個被掃到的目錄只處理
          該目錄直接子檔中的 *.log 與 *.log.<數字>：
            * 原檔 mtime 早於 DeployRetentionDays（預設 14，-DeployRetentionDays 或
              TELA_DEPLOY_LOG_RETENTION_DAYS；與主範圍的 TELA_LOG_RETENTION_DAYS 分開）→ **先歸檔**
              搬到 <Root>\logs\archive\deploy-logs\<相對 logs 的路徑>（同名衝突加 .1／.2…），不永久刪除。
            * 其餘 *.log >= MaxBytes → 輪替為 <name>.log.1..N（同主範圍）；輪替檔 index > Keep 或
              mtime 早於 DeployRetentionDays → 刪除。
            * 不動 .json／.txt／.out／.err（除非檔名以 .log 結尾）／.pid 等證據或狀態檔。
          明確不在此範圍：<Root>\logs\*.log（根層部署日誌，例 w2-*.log）、<Root>\logs\w*\
          （w4final／w5final 等被 docs 引用的驗證證據）、以及其他 logs 子目錄（backend／engine／ollama／
          backups／daily-report／m0-*／mopup／ops-smoke／real-smoke／tela-probe／archive）。
      - 目錄不存在時跳過；--IncludeDeployLogs 找不到 logs 或 deploy-* 時 exit 0。
      - 單檔失敗（例如 runner 仍持有 handle）只 warning 不中斷其他檔案；最後 exit 1。
      - -WhatIf 只列出將輪替／歸檔／刪除的檔案，不改檔。
      - 無硬性逾時：launcher 會忽略 rotate 的 exit code，rotate 失敗或變慢只會延遲 ollama 啟動、
        不會阻擋啟動；深度／目錄數上限用來限制最壞情況的掃描量。

.PARAMETER Root
    <tela-root> 專案根目錄，預設 <tela-root>（Ollama 日誌目錄 <Root>\logs\ollama；-IncludeDeployLogs 掃 <Root>\logs\deploy-*）。

.PARAMETER LogDir
    覆寫 Ollama launcher 日誌目錄（測試／隔離冒煙用）。-IncludeDeployLogs 仍以 <Root>\logs 為準。

.PARAMETER MaxBytes
    輪替門檻 bytes；<=0 時讀 TELA_LOG_MAX_BYTES，否則預設 10485760（10 MiB）。

.PARAMETER Keep
    保留輪替檔份數；<=0 時讀 TELA_LOG_BACKUP_COUNT，否則預設 5（clamp 1..100）。

.PARAMETER RetentionDays
    主範圍（ollama）輪替檔保留天數；<=0 時讀 TELA_LOG_RETENTION_DAYS，否則預設 14（clamp >=1）。

.PARAMETER DeployRetentionDays
    -IncludeDeployLogs 範圍的保留天數（原檔歸檔門檻與輪替檔清理）；<=0 時讀
    TELA_DEPLOY_LOG_RETENTION_DAYS（不讀 TELA_LOG_RETENTION_DAYS），否則預設 14（clamp >=1）。

.PARAMETER MaxScanDepth
    -IncludeDeployLogs 由每個 deploy-* 頂層目錄起算的最大遞迴深度（預設 3；0 只掃頂層目錄）。

.PARAMETER MaxScanDirs
    -IncludeDeployLogs 最多掃描的目錄數（預設 200；超過的目錄計入 skipped_dirs）。

.PARAMETER IncludeDeployLogs
    一併輪替 logs\deploy-*\**\*.log（見 DESCRIPTION）。launcher（start-tela-ollama.cmd 模板）啟動時會帶此參數。

.PARAMETER Quiet
    不輸出摘要（仍會輸出 warning）。

.PARAMETER WhatIf
    只列出將輪替／歸檔／刪除的檔案，不改檔。

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File <tela-root>\scripts\windows\rotate-logs.ps1 -Root '<tela-root>' -WhatIf
    powershell -NoProfile -ExecutionPolicy Bypass -File <tela-root>\scripts\windows\rotate-logs.ps1 -Root '<tela-root>' -IncludeDeployLogs
#>
[CmdletBinding()]
param(
    [string]$Root = $(if ($env:TELA_WORKBENCH_ROOT) { $env:TELA_WORKBENCH_ROOT } else { Join-Path $env:LOCALAPPDATA 'TelaStudio' }),
    [string]$LogDir = '',
    [long]$MaxBytes = 0,
    [int]$Keep = 0,
    [int]$RetentionDays = 0,
    [int]$DeployRetentionDays = 0,
    [int]$MaxScanDepth = 3,
    [int]$MaxScanDirs = 200,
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
if ($DeployRetentionDays -le 0) {
    $envDeployDays = 0
    if (-not [string]::IsNullOrWhiteSpace($env:TELA_DEPLOY_LOG_RETENTION_DAYS)) {
        [void][int]::TryParse($env:TELA_DEPLOY_LOG_RETENTION_DAYS.Trim(), [ref]$envDeployDays)
    }
    if ($envDeployDays -gt 0) { $DeployRetentionDays = $envDeployDays } else { $DeployRetentionDays = 14 }
}
if ($DeployRetentionDays -lt 1) { $DeployRetentionDays = 1 }
if ($MaxScanDepth -lt 0) { $MaxScanDepth = 0 }
if ($MaxScanDirs -lt 1) { $MaxScanDirs = 1 }

$warnings = New-Object System.Collections.Generic.List[string]
$script:HeavyDirNames = @('node_modules', '.venv', 'venv', 'site-packages', '__pycache__', '.git')

function Resolve-ArchiveDestination {
    param([string]$LogsRoot, [string]$ArchiveRoot, [string]$SourcePath)
    if (-not $SourcePath.StartsWith($LogsRoot, [System.StringComparison]::OrdinalIgnoreCase)) { return $null }
    $rel = $SourcePath.Substring($LogsRoot.Length).TrimStart('\')
    $dest = Join-Path $ArchiveRoot $rel
    if (Test-Path -LiteralPath $dest) {
        $i = 1
        while (Test-Path -LiteralPath ($dest + '.' + $i)) { $i++ }
        $dest = $dest + '.' + $i
    }
    return $dest
}

function Invoke-LogDirRotation {
    param(
        [string]$Dir,
        [int]$ScopeRetentionDays,
        [bool]$ArchiveExpiredOriginals = $false,
        [string]$LogsRoot = '',
        [string]$ArchiveRoot = ''
    )
    $stats = @{ missing = $false; listError = $false; rotated = 0; archived = 0; pruned = 0; removedExtra = 0; failures = 0; lines = (New-Object System.Collections.Generic.List[string]) }
    if (-not (Test-Path -LiteralPath $Dir -PathType Container)) { $stats.missing = $true; return $stats }
    try {
        $entries = @(Get-ChildItem -LiteralPath $Dir -File -ErrorAction Stop)
    } catch {
        $stats.lines.Add(("[rotate-logs] cannot list {0}: {1}" -f $Dir, $_.Exception.Message))
        $stats.listError = $true
        $stats.failures++
        return $stats
    }
    $cutoff = (Get-Date).AddDays(-1 * $ScopeRetentionDays)

    # 0) Deploy scope: archive expired originals BEFORE any rotation so nothing is
    #    permanently deleted just because its mtime is old.
    if ($ArchiveExpiredOriginals) {
        foreach ($item in @($entries | Where-Object { $_.Name -match '\.log$' })) {
            if ($item.LastWriteTime -ge $cutoff) { continue }
            $dest = Resolve-ArchiveDestination -LogsRoot $LogsRoot -ArchiveRoot $ArchiveRoot -SourcePath $item.FullName
            if (-not $dest) {
                $stats.failures++
                $warnings.Add(("{0}: outside logs root, cannot archive" -f $item.FullName))
                continue
            }
            if ($WhatIf) {
                $stats.lines.Add(("[rotate-logs] would archive {0} -> {1} (older than {2} days)" -f $item.FullName, $dest, $ScopeRetentionDays))
                continue
            }
            try {
                $parent = Split-Path -Path $dest -Parent
                if ($parent -and -not (Test-Path -LiteralPath $parent)) { [void][System.IO.Directory]::CreateDirectory($parent) }
                Move-Item -LiteralPath $item.FullName -Destination $dest -Force
                $stats.archived++
            } catch {
                $stats.failures++
                $warnings.Add(("{0}: {1}" -f $item.FullName, $_.Exception.Message))
            }
        }
        # Re-list after archives so the rotation step works from current files.
        try {
            $entries = @(Get-ChildItem -LiteralPath $Dir -File -ErrorAction Stop)
        } catch {
            $stats.lines.Add(("[rotate-logs] cannot re-list {0}: {1}" -f $Dir, $_.Exception.Message))
            $stats.listError = $true
            $stats.failures++
            return $stats
        }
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
    return $stats
}

function Get-DeployLogDirectories {
    param([string]$LogsRoot, [int]$MaxDepth, [int]$MaxDirs)
    $result = @{ dirs = (New-Object System.Collections.Generic.List[string]); skipped = 0 }
    if (-not (Test-Path -LiteralPath $LogsRoot -PathType Container)) { return $result }
    try {
        $tops = @(Get-ChildItem -LiteralPath $LogsRoot -Directory -ErrorAction Stop)
    } catch {
        $warnings.Add(("{0}: {1}" -f $LogsRoot, $_.Exception.Message))
        return $result
    }
    foreach ($top in @($tops | Where-Object { $_.Name -match '^deploy-[A-Za-z0-9._-]+$' })) {
        if ($top.Attributes -band [System.IO.FileAttributes]::ReparsePoint) { $result.skipped++; continue }
        $stack = New-Object 'System.Collections.Generic.Stack[object]'
        $stack.Push(@{ Path = $top.FullName; Depth = 0 })
        while ($stack.Count -gt 0) {
            $cur = $stack.Pop()
            if ($result.dirs.Count -ge $MaxDirs) { $result.skipped++; continue }
            $result.dirs.Add($cur.Path)
            try {
                $children = @(Get-ChildItem -LiteralPath $cur.Path -Directory -ErrorAction Stop)
            } catch {
                $warnings.Add(("{0}: {1}" -f $cur.Path, $_.Exception.Message))
                continue
            }
            foreach ($child in $children) {
                if ($child.Attributes -band [System.IO.FileAttributes]::ReparsePoint) { $result.skipped++; continue }
                if ($script:HeavyDirNames -contains $child.Name.ToLowerInvariant()) { $result.skipped++; continue }
                if ($cur.Depth -ge $MaxDepth) { $result.skipped++; continue }
                $stack.Push(@{ Path = $child.FullName; Depth = ($cur.Depth + 1) })
            }
        }
    }
    return $result
}

# --- 1) Ollama launcher logs (always) ---
$mainStats = Invoke-LogDirRotation -Dir $LogDir -ScopeRetentionDays $RetentionDays -ArchiveExpiredOriginals $false
foreach ($ln in @($mainStats.lines)) { Write-Output $ln }
if ($mainStats.missing) {
    if (-not $Quiet) { Write-Output ("[rotate-logs] dir missing, skipped: {0}" -f $LogDir) }
}
if ($mainStats.listError) { exit 1 }

# --- 2) One-off deploy/runner logs (opt-in: -IncludeDeployLogs; logs\deploy-* only) ---
$logsRoot = Join-Path $Root 'logs'
$archiveRoot = Join-Path $logsRoot 'archive\deploy-logs'
$deployStats = @{ scopes = 0; skippedDirs = 0; rotated = 0; archived = 0; pruned = 0; removedExtra = 0; failures = 0 }
if ($IncludeDeployLogs) {
    $walk = Get-DeployLogDirectories -LogsRoot $logsRoot -MaxDepth $MaxScanDepth -MaxDirs $MaxScanDirs
    $deployStats.skippedDirs = $walk.skipped
    foreach ($dir in @($walk.dirs)) {
        $st = Invoke-LogDirRotation -Dir $dir -ScopeRetentionDays $DeployRetentionDays -ArchiveExpiredOriginals $true -LogsRoot $logsRoot -ArchiveRoot $archiveRoot
        foreach ($ln in @($st.lines)) { Write-Output $ln }
        if ($st.missing) { continue }
        $deployStats.scopes++
        $deployStats.rotated += $st.rotated
        $deployStats.archived += $st.archived
        $deployStats.pruned += $st.pruned
        $deployStats.removedExtra += $st.removedExtra
        $deployStats.failures += $st.failures
    }
}

$totalFailures = $mainStats.failures + $deployStats.failures
if (-not $Quiet) {
    Write-Output ("[rotate-logs] dir={0} max_bytes={1} keep={2} retention_days={3} rotated={4} pruned={5} removed_extra={6} warnings={7}" -f $LogDir, $MaxBytes, $Keep, $RetentionDays, $mainStats.rotated, $mainStats.pruned, $mainStats.removedExtra, $mainStats.failures)
    if ($IncludeDeployLogs) {
        Write-Output ("[rotate-logs] deploy dir={0} archive_dir={1} scopes={2} skipped_dirs={3} max_bytes={4} keep={5} retention_days={6} rotated={7} archived={8} pruned={9} removed_extra={10} warnings={11}" -f $logsRoot, $archiveRoot, $deployStats.scopes, $deployStats.skippedDirs, $MaxBytes, $Keep, $DeployRetentionDays, $deployStats.rotated, $deployStats.archived, $deployStats.pruned, $deployStats.removedExtra, $deployStats.failures)
    }
}
foreach ($w in $warnings) { Write-Output ("[rotate-logs] warn: " + $w) }
if ($totalFailures -gt 0 -and -not $WhatIf) { exit 1 }
exit 0
