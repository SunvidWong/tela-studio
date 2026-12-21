<#
.SYNOPSIS
    每日備份 <tela-root> 關鍵資料到 B:（含還原驗證與保留策略）。

.DESCRIPTION
    在 gpu-host（Windows 11 Pro for Workstations，Windows PowerShell 5.1）上執行。

    備份範圍（不抄大模型／工具／快取／輸出）：
      - studio.db：以 Python sqlite3 online backup API 做一致性快照（含 WAL 已提交內容），
        快照轉 journal_mode=DELETE（單檔可還原），來源以唯讀 URI 開啟。
      - config\**：設定、presets、zero-c-scan baseline、ollama-service home/金鑰等。
      - secrets\**：金鑰檔（ACL 已收緊；回執只記檔名／大小／SHA-256，不含內容）。
      - skills\**：Skill metadata。
      - app\deploy.json：部署版本資訊。
      - models\h3\*manifest*.json：模型來源 manifest（只抄 JSON，不抄 safetensors 權重）。
    排除：models\** 權重（~125 GB）、tools\**、cache\**、temp\**、renders\**、projects\**、
          library\**、training\**、logs\**（回執另寫 logs\backups）、app 原始碼、
          studio.db-wal / studio.db-shm（已併入快照）。

    流程：
      1) 建立備份根目錄（預設 <backup-root>\<tela-root>；B: 不可用時退回 <Root>\backups 並標記
         degraded（除非 -AllowLocalFallback）；可用 -BackupRoot 或環境變數 TELA_BACKUP_ROOT
         覆寫；先做安全防呆，拒絕盤根／源根及其祖先／子路徑）並收緊 ACL（只留目前使用者、
         <tela-root> owner、SYSTEM、Administrators；移除 Everyone/Authenticated Users/Users）。
      2) 每日一次：今天已有非降級成功回執（status=completed、restore_verify.status=passed）則
         跳過（-Force 可強制再跑；completed_degraded 不會擋當日重試）。
      3) 複製上述範圍到 <BackupRoot>\<yyyyMMdd-HHmmss>\files\，計算每個檔案 SHA-256 寫入
         manifest.json（UTF-8 無 BOM）。
      4) 還原驗證：**原地**逐檔比對備份 manifest SHA-256／大小（不把 secrets 明文複製到 temp），
         只把 studio.db 複製到 ACL 已收緊的 <Root>\temp\backup-verify-<stamp>\ 做 sqlite
         PRAGMA integrity_check＋quick_check 與 SHA 對比；完成後刪除臨時目錄
         （清理失敗會記入 restore_verify.temp_cleanup_failed 與 warnings；-KeepVerifyTemp 保留）。
      5) 寫回執 json 到 <Root>\logs\backups\backup-<stamp>.json（同時在備份目錄留 receipt.json）；
         後端 GET /api/v1/system/backups 會讀到（logs 深度 ≤2、檔名含 backup）。
      6) 保留策略：刪除 <BackupRoot> 下早於 -RetentionDays（預設 14 天）的舊備份目錄
         （只刪符合 yyyyMMdd-HHmmss 且含 manifest.json 的目錄；-KeepMin 預設至少保留最新 3 份）。

    其他：
      - 臨時檔一律在 <tela-root>\temp；Python 用 <tela-root>\tools\python\python.exe -B。
      - -VerifyOnly -BackupDir <dir>：只對既有備份重跑還原驗證（還原前可先驗證最新備份）。
      - 不含任何密鑰內容輸出；回執／manifest 只記 SHA-256 與檔名。
      - 單實例鎖：<Root>\temp\tela-backup.lock；同時啟動時第二個回 SKIP（exit 0）。
      - 退出碼：0 成功（或今日已備份／鎖忙碌跳過）／1 失敗或 degraded（completed_degraded）。

.PARAMETER Root
    P: 專案根目錄，預設 <tela-root>。
.PARAMETER BackupRoot
    備份根目錄；未指定時讀環境變數 TELA_BACKUP_ROOT；再無則 <backup-root>\<tela-root>；
    若 D:\ 不存在則退到 <Root>\backups 並標記 degraded（除非 -AllowLocalFallback）。
.PARAMETER AllowLocalFallback
    D:\ 不存在而退到同卷 <Root>\backups 時，仍視為 completed（不標 degraded）；預設不允許。
.PARAMETER RetentionDays
    保留天數，預設 14（未指定時讀 TELA_BACKUP_RETENTION_DAYS）。
.PARAMETER KeepMin
    至少保留最新 N 份備份（預設 3；未指定時讀 TELA_BACKUP_KEEP_MIN）。
.PARAMETER MaxTotalBytes
    備份範圍總大小上限（預設 2 GiB＝2147483648；未指定時讀 TELA_BACKUP_MAX_TOTAL_BYTES；
    超過即失敗，避免 config 等目錄誤放大型檔被抄進備份）。
.PARAMETER Force
    忽略「每日一次」，今天已備份仍再跑一次。
.PARAMETER SkipRestoreVerify
    跳過還原驗證（不建議；回執會記 restore_verify.status=skipped）。
.PARAMETER SkipAcl
    跳過備份根目錄與驗證 temp 目錄的 ACL 收緊（不建議；備份含 secrets，僅供 ACL 已自行處理時使用）。
.PARAMETER KeepVerifyTemp
    驗證後保留下載驗證臨時目錄（<Root>\temp\backup-verify-<stamp>）。
.PARAMETER VerifyOnly
    不建立新備份，只驗證既有備份（-BackupDir 或最新 completed 備份）。
.PARAMETER BackupDir
    搭配 -VerifyOnly 指定要驗證的備份目錄。
.PARAMETER Stamp
    備份目錄時間戳（預設 yyyyMMdd-HHmmss）。

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File .\backup-tela-workbench.ps1
    powershell -NoProfile -ExecutionPolicy Bypass -File .\backup-tela-workbench.ps1 -Force
    powershell -NoProfile -ExecutionPolicy Bypass -File .\backup-tela-workbench.ps1 -VerifyOnly
    powershell -NoProfile -ExecutionPolicy Bypass -File .\backup-tela-workbench.ps1 -RetentionDays 30
    powershell -NoProfile -ExecutionPolicy Bypass -File .\backup-tela-workbench.ps1 -AllowLocalFallback
#>
[CmdletBinding()]
param(
    [string]$Root = '<tela-root>',
    [string]$BackupRoot = '',
    [int]$RetentionDays = 0,
    [switch]$AllowLocalFallback,
    [int]$KeepMin = 0,
    [long]$MaxTotalBytes = 0,
    [switch]$Force,
    [switch]$SkipRestoreVerify,
    [switch]$SkipAcl,
    [switch]$KeepVerifyTemp,
    [switch]$VerifyOnly,
    [string]$BackupDir = '',
    [string]$Stamp = ''
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

# Keep every temp / bytecode write inside <tela-root> even when started by a
# scheduler without dot-sourcing env.ps1.
$TempRoot = Join-Path $Root 'temp'
$LogDir = Join-Path $Root 'logs\backups'
foreach ($d in @($Root, $TempRoot, $LogDir)) {
    if (-not (Test-Path -LiteralPath $d)) { New-Item -ItemType Directory -Force -Path $d | Out-Null }
}
$env:TMP = $TempRoot
$env:TEMP = $TempRoot
$env:TMPDIR = $TempRoot
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUTF8 = '1'

if ($PSBoundParameters.ContainsKey('BackupRoot') -eq $false) {
    if (-not [string]::IsNullOrWhiteSpace($env:TELA_BACKUP_ROOT)) {
        $BackupRoot = $env:TELA_BACKUP_ROOT.Trim()
    }
}
if ($PSBoundParameters.ContainsKey('RetentionDays') -eq $false) {
    $envDays = 0
    if (-not [string]::IsNullOrWhiteSpace($env:TELA_BACKUP_RETENTION_DAYS)) {
        [void][int]::TryParse($env:TELA_BACKUP_RETENTION_DAYS.Trim(), [ref]$envDays)
    }
    if ($envDays -ge 1) { $RetentionDays = $envDays }
}
if ($RetentionDays -lt 1) { $RetentionDays = 14 }
if ($PSBoundParameters.ContainsKey('KeepMin') -eq $false) {
    $envKeepMin = 0
    if (-not [string]::IsNullOrWhiteSpace($env:TELA_BACKUP_KEEP_MIN)) {
        [void][int]::TryParse($env:TELA_BACKUP_KEEP_MIN.Trim(), [ref]$envKeepMin)
    }
    if ($envKeepMin -ge 1) { $KeepMin = $envKeepMin }
}
if ($KeepMin -lt 1) { $KeepMin = 3 }
if ($PSBoundParameters.ContainsKey('MaxTotalBytes') -eq $false) {
    $envMaxBytes = [long]0
    if (-not [string]::IsNullOrWhiteSpace($env:TELA_BACKUP_MAX_TOTAL_BYTES)) {
        [void][long]::TryParse($env:TELA_BACKUP_MAX_TOTAL_BYTES.Trim(), [ref]$envMaxBytes)
    }
    if ($envMaxBytes -gt 0) { $MaxTotalBytes = $envMaxBytes }
}
if ($MaxTotalBytes -lt 1) { $MaxTotalBytes = 2147483648 }
$FallbackUsed = $false
if ([string]::IsNullOrWhiteSpace($BackupRoot)) {
    if (Test-Path -LiteralPath 'D:\') {
        $BackupRoot = '<backup-root>\<tela-root>'
    } else {
        $BackupRoot = Join-Path $Root 'backups'
        $FallbackUsed = $true
    }
}

$ScriptVersion = 2
$BackupId = if ([string]::IsNullOrWhiteSpace($Stamp)) { Get-Date -Format 'yyyyMMdd-HHmmss' } else { $Stamp }
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$Warnings = New-Object System.Collections.ArrayList
$DegradedReasons = New-Object System.Collections.ArrayList
$script:ScopeBytes = [int64]0
$script:MaxTotalBytes = [int64]$MaxTotalBytes
$CurrentUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$CurrentUserSid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User

function Write-Line([string]$Message) {
    Write-Output ("[backup] " + $Message)
}

function Write-JsonNoBom([string]$Path, $Object) {
    $parent = Split-Path -Parent $Path
    if ($parent -and (-not (Test-Path -LiteralPath $parent))) {
        New-Item -ItemType Directory -Force -Path $parent | Out-Null
    }
    $json = $Object | ConvertTo-Json -Depth 12
    [System.IO.File]::WriteAllText($Path, $json, $Utf8NoBom)
}

function Get-Sha256([string]$Path) {
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Get-ObjectProperty($Object, [string]$Name) {
    if ($null -eq $Object) { return $null }
    $prop = $Object.PSObject.Properties[$Name]
    if ($null -eq $prop) { return $null }
    return $prop.Value
}

function Resolve-Python {
    $candidates = @(
        (Join-Path $Root 'tools\python\python.exe'),
        (Join-Path $Root 'tools\python\Scripts\python.exe')
    )
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate) { return $candidate }
    }
    $cmd = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($null -ne $cmd -and $cmd.Source) { return $cmd.Source }
    throw 'python.exe not found (expected <tela-root>\tools\python\python.exe)'
}

function Get-BackupPrincipals {
    $sids = New-Object System.Collections.ArrayList
    [void]$sids.Add($CurrentUserSid)
    try {
        $owner = (Get-Acl -LiteralPath $Root).Owner
        if ($owner) {
            $ownerSid = (New-Object System.Security.Principal.NTAccount($owner)).Translate([System.Security.Principal.SecurityIdentifier])
            if ($null -ne $ownerSid) { [void]$sids.Add($ownerSid) }
        }
    } catch {
        [void]$Warnings.Add("root_owner_sid_lookup_failed")
    }
    [void]$sids.Add((New-Object System.Security.Principal.SecurityIdentifier('S-1-5-18')))
    [void]$sids.Add((New-Object System.Security.Principal.SecurityIdentifier('S-1-5-32-544')))
    $unique = @()
    $seen = @{}
    foreach ($sid in $sids) {
        if (-not $seen.ContainsKey($sid.Value)) {
            $seen[$sid.Value] = $true
            $unique += $sid
        }
    }
    return ,$unique
}

function Get-NormalizedPath([string]$Path) {
    $full = [System.IO.Path]::GetFullPath($Path)
    if (Test-Path -LiteralPath $full) {
        try {
            $resolved = (Resolve-Path -LiteralPath $full).ProviderPath
            if (-not [string]::IsNullOrWhiteSpace($resolved)) { $full = $resolved }
        } catch { }
    }
    $trimmed = $full.TrimEnd('\')
    if ([string]::IsNullOrEmpty($trimmed)) { return $full }
    return $trimmed
}

function Assert-BackupRootSafe([string]$Path, [bool]$AllowBuiltInFallback) {
    if ([string]::IsNullOrWhiteSpace($Path)) { throw 'unsafe_backup_root:empty' }
    $normalized = Get-NormalizedPath $Path
    $rootNormalized = Get-NormalizedPath $Root
    $pathRoot = [System.IO.Path]::GetPathRoot($normalized)
    if (-not [string]::IsNullOrEmpty($pathRoot)) {
        $rootOfPath = [System.IO.Path]::GetFullPath($pathRoot).TrimEnd('\')
        if ([string]::IsNullOrEmpty($rootOfPath)) { $rootOfPath = $pathRoot }
        if ($normalized.Equals($rootOfPath, [System.StringComparison]::OrdinalIgnoreCase)) {
            throw ("unsafe_backup_root_drive_root: " + $normalized)
        }
    }
    if ($normalized.Equals($rootNormalized, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw ("unsafe_backup_root_is_source_root: " + $normalized)
    }
    if ($rootNormalized.StartsWith($normalized + '\', [System.StringComparison]::OrdinalIgnoreCase)) {
        throw ("unsafe_backup_root_contains_source_root: " + $normalized)
    }
    if ($normalized.StartsWith($rootNormalized + '\', [System.StringComparison]::OrdinalIgnoreCase)) {
        $builtInFallback = Join-Path $rootNormalized 'backups'
        if ((-not $AllowBuiltInFallback) -or (-not $normalized.Equals($builtInFallback, [System.StringComparison]::OrdinalIgnoreCase))) {
            throw ("unsafe_backup_root_inside_source_root: " + $normalized)
        }
    }
    return $normalized
}

function Set-BackupAcl([string]$Path) {
    $principals = Get-BackupPrincipals
    $expectedSids = @{}
    foreach ($sid in $principals) { $expectedSids[$sid.Value] = $true }
    $acl = New-Object System.Security.AccessControl.DirectorySecurity
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($sid in $principals) {
        $rule = New-Object System.Security.AccessControl.FileSystemAccessRule(
            $sid,
            [System.Security.AccessControl.FileSystemRights]::FullControl,
            [System.Security.AccessControl.InheritanceFlags]'ContainerInherit,ObjectInherit',
            [System.Security.AccessControl.PropagationFlags]::None,
            [System.Security.AccessControl.AccessControlType]::Allow
        )
        $acl.AddAccessRule($rule)
    }
    Set-Acl -LiteralPath $Path -AclObject $acl
    $applied = Get-Acl -LiteralPath $Path
    if (-not $applied.AreAccessRulesProtected) {
        throw "backup ACL inheritance is still enabled on $Path"
    }
    $actualSids = @{}
    $principalsOut = @()
    foreach ($rule in $applied.Access) {
        if ($rule.IsInherited) {
            throw ("backup ACL still has inherited rules on " + $Path)
        }
        if ($rule.AccessControlType -ne [System.Security.AccessControl.AccessControlType]::Allow) {
            throw ("backup ACL has a non-allow rule on " + $Path)
        }
        $sidValue = ''
        try {
            $sidValue = $rule.IdentityReference.Translate([System.Security.Principal.SecurityIdentifier]).Value
        } catch {
            throw ("backup ACL principal cannot be resolved on " + $Path + ": " + $rule.IdentityReference.Value)
        }
        if (-not $expectedSids.ContainsKey($sidValue)) {
            throw ("backup ACL contains unexpected principal on " + $Path + ": " + $rule.IdentityReference.Value)
        }
        if ($actualSids.ContainsKey($sidValue)) {
            throw ("backup ACL contains duplicate rules for " + $rule.IdentityReference.Value)
        }
        $actualSids[$sidValue] = $true
        $principalsOut += $rule.IdentityReference.Value
    }
    foreach ($sidValue in $expectedSids.Keys) {
        if (-not $actualSids.ContainsKey($sidValue)) {
            throw ("backup ACL is missing expected principal " + $sidValue + " on " + $Path)
        }
    }
    return [ordered]@{
        applied = $true
        protected = [bool]$applied.AreAccessRulesProtected
        principals = $principalsOut
        checked_at = (Get-Date).ToString('o')
    }
}

$SqliteToolText = @'
import json
import os
import sqlite3
import sys
from pathlib import Path


def _read_only_uri(path):
    return Path(path).resolve().as_uri() + "?mode=ro"


def snapshot(src_path, dst_path):
    os.makedirs(os.path.dirname(dst_path), exist_ok=True)
    if os.path.exists(dst_path):
        os.remove(dst_path)
    src = sqlite3.connect(_read_only_uri(src_path), uri=True, timeout=30)
    try:
        dst = sqlite3.connect(dst_path)
        try:
            src.backup(dst)
            dst.execute("PRAGMA journal_mode=DELETE")
            dst.commit()
        finally:
            dst.close()
    finally:
        src.close()
    return verify(dst_path)


def verify(path):
    conn = sqlite3.connect(_read_only_uri(path), uri=True, timeout=30)
    try:
        integrity = [row[0] for row in conn.execute("PRAGMA integrity_check").fetchall()]
        quick = [row[0] for row in conn.execute("PRAGMA quick_check").fetchall()]
        tables = conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table'"
        ).fetchone()[0]
    finally:
        conn.close()
    result = {
        "integrity_check": integrity,
        "quick_check": quick,
        "table_count": int(tables),
        "size_bytes": os.path.getsize(path),
    }
    ok = integrity == ["ok"] and quick == ["ok"]
    return result, ok


def main(argv):
    if len(argv) < 2:
        print(json.dumps({"error": "usage: snapshot|verify ..."}))
        return 2
    command = argv[0]
    try:
        if command == "snapshot" and len(argv) == 3:
            result, ok = snapshot(argv[1], argv[2])
        elif command == "verify" and len(argv) == 2:
            result, ok = verify(argv[1])
        else:
            print(json.dumps({"error": "invalid arguments"}))
            return 2
    except Exception as exc:
        print(json.dumps({"error": "%s: %s" % (type(exc).__name__, exc)}))
        return 3
    result["ok"] = bool(ok)
    print(json.dumps(result))
    return 0 if ok else 4


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
'@

function Invoke-SqliteTool([string]$Python, [string]$ToolPath, [string[]]$Arguments) {
    $output = & $Python -B $ToolPath @Arguments 2>&1
    $exitCode = $LASTEXITCODE
    $text = ($output | Out-String).Trim()
    $parsed = $null
    try { $parsed = $text | ConvertFrom-Json } catch { $parsed = $null }
    return [ordered]@{ exit_code = $exitCode; text = $text; json = $parsed }
}

function Add-ManifestEntry([System.Collections.ArrayList]$Entries, [string]$FilesRoot, [string]$SourcePath, [string]$RelativePath, [bool]$KeyFile) {
    $srcItem = Get-Item -LiteralPath $SourcePath
    if (($srcItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
        [void]$Warnings.Add("skipped_reparse_point:$RelativePath")
        return
    }
    $projected = $script:ScopeBytes + [int64]$srcItem.Length
    if (($script:MaxTotalBytes -gt 0) -and ($projected -gt $script:MaxTotalBytes)) {
        throw ("backup scope exceeds max total bytes (" + $projected + " > " + $script:MaxTotalBytes + ") at " + $RelativePath)
    }
    $destPath = Join-Path $FilesRoot $RelativePath
    $destParent = Split-Path -Parent $destPath
    if (-not (Test-Path -LiteralPath $destParent)) {
        New-Item -ItemType Directory -Force -Path $destParent | Out-Null
    }
    Copy-Item -LiteralPath $SourcePath -Destination $destPath -Force
    $srcHash = Get-Sha256 $SourcePath
    $destHash = Get-Sha256 $destPath
    if ($srcHash -ne $destHash) {
        Copy-Item -LiteralPath $SourcePath -Destination $destPath -Force
        $srcHash = Get-Sha256 $SourcePath
        $destHash = Get-Sha256 $destPath
    }
    $sourceMatched = $true
    if ($srcHash -ne $destHash) {
        $sourceMatched = $false
        [void]$Warnings.Add("source_changed_during_backup:$RelativePath")
    }
    $entry = [ordered]@{
        path = $RelativePath
        bytes = [int64]$srcItem.Length
        sha256 = $destHash
        key_file = [bool]$KeyFile
        source_sha256_matches = [bool]$sourceMatched
    }
    [void]$Entries.Add($entry)
    $script:ScopeBytes = $projected
}

function Add-DirectoryScope([System.Collections.ArrayList]$Entries, [string]$FilesRoot, [string]$SourceDir, [string]$Prefix, [bool]$KeyFile) {
    if (-not (Test-Path -LiteralPath $SourceDir)) {
        [void]$Warnings.Add("missing_scope:$Prefix")
        return
    }
    $resolved = (Resolve-Path -LiteralPath $SourceDir).ProviderPath
    $prefixTrim = $resolved.TrimEnd('\')
    $stack = New-Object System.Collections.Stack
    $stack.Push($resolved)
    $collected = New-Object System.Collections.ArrayList
    while ($stack.Count -gt 0) {
        $current = [string]$stack.Pop()
        $children = @(Get-ChildItem -LiteralPath $current -Force | Sort-Object Name)
        foreach ($child in $children) {
            if (($child.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
                $relWarn = $child.FullName.Substring($prefixTrim.Length).TrimStart('\')
                [void]$Warnings.Add("skipped_reparse_entry:" + $Prefix + "\" + $relWarn)
                continue
            }
            if ($child.PSIsContainer) {
                $stack.Push($child.FullName)
            } else {
                [void]$collected.Add($child)
            }
        }
    }
    foreach ($file in ($collected | Sort-Object FullName)) {
        $relative = $file.FullName.Substring($prefixTrim.Length).TrimStart('\')
        $combined = Join-Path $Prefix $relative
        Add-ManifestEntry -Entries $Entries -FilesRoot $FilesRoot -SourcePath $file.FullName -RelativePath $combined -KeyFile $KeyFile
    }
}

function Test-HasCompletedBackupToday([string]$RootDir, [string]$Today) {
    if (-not (Test-Path -LiteralPath $RootDir)) { return $null }
    $dirs = Get-ChildItem -LiteralPath $RootDir -Directory -Force -ErrorAction SilentlyContinue | Where-Object { $_.Name -like ($Today + '-*') } | Sort-Object Name -Descending
    foreach ($dir in $dirs) {
        $receipt = Join-Path $dir.FullName 'receipt.json'
        if (-not (Test-Path -LiteralPath $receipt)) { continue }
        try {
            $obj = [System.IO.File]::ReadAllText($receipt) | ConvertFrom-Json
            $status = Get-ObjectProperty $obj 'status'
            $degraded = Get-ObjectProperty $obj 'degraded'
            $verify = Get-ObjectProperty $obj 'restore_verify'
            $verifyStatus = Get-ObjectProperty $verify 'status'
            if (($status -eq 'completed') -and ($degraded -ne $true) -and ($verifyStatus -eq 'passed')) { return $dir.FullName }
        } catch {
            continue
        }
    }
    return $null
}

function Invoke-RestoreVerify([string]$SourceBackupDir, [string]$StampForTemp, [string]$Python, [string]$ToolPath) {
    $tempDir = Join-Path $Root ('temp\backup-verify-' + $StampForTemp)
    if (Test-Path -LiteralPath $tempDir) { Remove-Item -LiteralPath $tempDir -Recurse -Force }
    New-Item -ItemType Directory -Force -Path $tempDir | Out-Null
    $started = Get-Date
    $result = [ordered]@{
        status = 'failed'
        temp_dir = $tempDir
        temp_kept = $false
        temp_acl = $null
        temp_cleanup_failed = $false
        temp_cleanup_error = $null
        verification_mode = 'in_place_sha_plus_temp_db_copy'
        files_checked = 0
        key_files_checked = 0
        key_files_sha_match = $false
        sha_mismatches = @()
        missing_files = @()
        integrity_check = $null
        quick_check = $null
        table_count = $null
        database_sha_match = $false
        exit_code = 0
        duration_ms = 0
        error = $null
    }
    try {
        if ($SkipAcl) {
            $result.temp_acl = [ordered]@{ applied = $false; skipped = $true }
            [void]$Warnings.Add('verify_temp_acl_skipped')
        } else {
            $result.temp_acl = Set-BackupAcl $tempDir
        }
        $manifestPath = Join-Path $SourceBackupDir 'manifest.json'
        if (-not (Test-Path -LiteralPath $manifestPath)) { throw 'manifest.json missing' }
        $manifest = [System.IO.File]::ReadAllText($manifestPath) | ConvertFrom-Json
        $entries = Get-ObjectProperty $manifest 'files'
        if ($null -eq $entries) { throw 'manifest has no files list' }
        $filesRoot = Join-Path $SourceBackupDir 'files'
        $mismatches = New-Object System.Collections.ArrayList
        $missing = New-Object System.Collections.ArrayList
        $keyChecked = 0
        $keyMatch = $true
        $checked = 0
        foreach ($entry in $entries) {
            $relative = [string](Get-ObjectProperty $entry 'path')
            $expectedSha = [string](Get-ObjectProperty $entry 'sha256')
            $expectedBytes = Get-ObjectProperty $entry 'bytes'
            $keyFile = [bool](Get-ObjectProperty $entry 'key_file')
            $relWin = $relative -replace '/', '\'
            $srcFile = Join-Path $filesRoot $relWin
            if (-not (Test-Path -LiteralPath $srcFile)) {
                [void]$missing.Add($relative)
                if ($keyFile) { $keyMatch = $false }
                continue
            }
            # Hash the backup copy in place: never materialise secrets plaintext
            # into the verification temp directory.
            $actualSha = Get-Sha256 $srcFile
            $actualBytes = (Get-Item -LiteralPath $srcFile).Length
            $checked += 1
            if ($keyFile) { $keyChecked += 1 }
            if (($actualSha -ne $expectedSha) -or (($null -ne $expectedBytes) -and ([int64]$actualBytes -ne [int64]$expectedBytes))) {
                [void]$mismatches.Add($relative)
                if ($keyFile) { $keyMatch = $false }
            }
        }
        $result.files_checked = $checked
        $result.key_files_checked = $keyChecked
        $result.key_files_sha_match = [bool]($keyMatch -and ($mismatches.Count -eq 0) -and ($missing.Count -eq 0))
        $result.sha_mismatches = @($mismatches.ToArray())
        $result.missing_files = @($missing.ToArray())

        $backupDb = Join-Path $filesRoot 'studio.db'
        if (-not (Test-Path -LiteralPath $backupDb)) { throw 'backup studio.db missing' }
        $verifyDb = Join-Path $tempDir 'studio.db'
        Copy-Item -LiteralPath $backupDb -Destination $verifyDb -Force
        $dbCheck = Invoke-SqliteTool -Python $Python -ToolPath $toolPath -Arguments @('verify', $verifyDb)
        $result.exit_code = $dbCheck.exit_code
        if ($dbCheck.exit_code -ne 0 -or $null -eq $dbCheck.json) {
            $msg = $dbCheck.text
            if ($null -ne $dbCheck.json) { $msg = [string]$dbCheck.json.error }
            throw ('sqlite verify failed: ' + $msg)
        }
        $dbJson = $dbCheck.json
        $integrity = @(Get-ObjectProperty $dbJson 'integrity_check')
        $quick = @(Get-ObjectProperty $dbJson 'quick_check')
        $result.integrity_check = ($integrity -join ',')
        $result.quick_check = ($quick -join ',')
        $result.table_count = Get-ObjectProperty $dbJson 'table_count'
        $database = Get-ObjectProperty $manifest 'database'
        $expectedDbSha = [string](Get-ObjectProperty $database 'sha256')
        $restoredDbSha = Get-Sha256 $verifyDb
        $result.database_sha_match = [bool]($expectedDbSha -and ($expectedDbSha -eq $restoredDbSha))

        $ok = ($result.integrity_check -eq 'ok') -and ($result.quick_check -eq 'ok') -and
              ($mismatches.Count -eq 0) -and ($missing.Count -eq 0) -and
              $result.key_files_sha_match -and $result.database_sha_match
        $result.status = if ($ok) { 'passed' } else { 'failed' }
        if (-not $ok) { $result.error = 'restore verification mismatch' }
    } catch {
        $result.status = 'failed'
        $result.error = $_.Exception.Message
    } finally {
        $elapsed = [int]((Get-Date) - $started).TotalMilliseconds
        $result.duration_ms = $elapsed
        if (-not $KeepVerifyTemp) {
            if (Test-Path -LiteralPath $tempDir) {
                try {
                    Remove-Item -LiteralPath $tempDir -Recurse -Force -ErrorAction Stop
                } catch {
                    $result.temp_cleanup_failed = $true
                    $result.temp_cleanup_error = $_.Exception.Message
                    [void]$Warnings.Add('verify_temp_cleanup_failed')
                }
            }
        } else {
            $result.temp_kept = $true
        }
    }
    return $result
}

$exitCode = 0
$toolDir = Join-Path $TempRoot ('backup-tool-' + $BackupId)
$toolPath = Join-Path $toolDir 'tela_backup_sqlite.py'
$backupDirFinal = $null
$receipt = $null
$startedIso = (Get-Date).ToString('o')
$lockStream = $null

if (-not $VerifyOnly) {
    $lockPath = Join-Path $TempRoot 'tela-backup.lock'
    try {
        $lockStream = [System.IO.File]::Open($lockPath, [System.IO.FileMode]::OpenOrCreate, [System.IO.FileAccess]::ReadWrite, [System.IO.FileShare]::None)
    } catch [System.IO.IOException] {
        Write-Line 'SKIP another backup run is in progress'
        Write-Output '[backup] RESULT: SKIP'
        exit 0
    }
}

try {
    if (-not (Test-Path -LiteralPath $Root)) {
        throw ("root not found: " + $Root)
    }
    $Python = Resolve-Python
    $BackupRoot = Assert-BackupRootSafe -Path $BackupRoot -AllowBuiltInFallback ([bool]$FallbackUsed)

    if ($VerifyOnly) {
        if ([string]::IsNullOrWhiteSpace($BackupDir)) {
            $candidates = @()
            if (Test-Path -LiteralPath $BackupRoot) {
                $candidates = @(Get-ChildItem -LiteralPath $BackupRoot -Directory -Force | Where-Object { $_.Name -match '^\d{8}-\d{6}$' } | Sort-Object Name -Descending)
            }
            foreach ($candidate in $candidates) {
                $receiptPath = Join-Path $candidate.FullName 'receipt.json'
                if (Test-Path -LiteralPath $receiptPath) {
                    try {
                        $obj = [System.IO.File]::ReadAllText($receiptPath) | ConvertFrom-Json
                        if ((Get-ObjectProperty $obj 'status') -eq 'completed') {
                            $BackupDir = $candidate.FullName
                            break
                        }
                    } catch { }
                }
            }
        }
        if ([string]::IsNullOrWhiteSpace($BackupDir)) { throw 'no backup directory found to verify' }
        if (-not (Test-Path -LiteralPath $BackupDir)) { throw ("backup directory not found: " + $BackupDir) }
        New-Item -ItemType Directory -Force -Path $toolDir | Out-Null
        [System.IO.File]::WriteAllText($toolPath, $SqliteToolText, $Utf8NoBom)
        $verifyResult = Invoke-RestoreVerify -SourceBackupDir $BackupDir -StampForTemp ('verify-' + $BackupId) -Python $Python -ToolPath $toolPath
        $out = [ordered]@{
            mode = 'verify_only'
            backup_dir = $BackupDir
            restore_verify = $verifyResult
            checked_at = (Get-Date).ToString('o')
        }
        Write-Output ($out | ConvertTo-Json -Depth 10)
        if ($verifyResult.status -ne 'passed') { $exitCode = 1 }
    } else {
        if ($FallbackUsed) {
            [void]$Warnings.Add('backup_root_fallback_same_volume')
            if (-not $AllowLocalFallback) {
                [void]$DegradedReasons.Add('backup_root_fallback_same_volume')
            }
        }
        $today = Get-Date -Format 'yyyyMMdd'
        if (-not $Force) {
            $existing = Test-HasCompletedBackupToday -RootDir $BackupRoot -Today $today
            if ($existing) {
                Write-Line ("SKIP already backed up today: " + $existing)
                Write-Output ('[backup] RESULT: SKIP')
                exit 0
            }
        }

        if (-not (Test-Path -LiteralPath $BackupRoot)) {
            New-Item -ItemType Directory -Force -Path $BackupRoot | Out-Null
        }
        $BackupRoot = (Resolve-Path -LiteralPath $BackupRoot).ProviderPath.TrimEnd('\')

        $aclInfo = [ordered]@{ applied = $false; skipped = [bool]$SkipAcl; protected = $false; principals = @() }
        if ($SkipAcl) {
            [void]$Warnings.Add('acl_tightening_skipped')
        } else {
            $aclInfo = Set-BackupAcl $BackupRoot
        }

        $attempts = 0
        while ($true) {
            $candidateDir = Join-Path $BackupRoot $BackupId
            if (-not (Test-Path -LiteralPath $candidateDir)) { break }
            if ($PSBoundParameters.ContainsKey('Stamp')) { throw ("backup directory already exists: " + $candidateDir) }
            $attempts += 1
            if ($attempts -gt 5) { throw ("could not allocate a unique backup directory under " + $BackupRoot) }
            Start-Sleep -Milliseconds 1050
            $BackupId = Get-Date -Format 'yyyyMMdd-HHmmss'
        }
        $backupDirFinal = $candidateDir
        $filesRoot = Join-Path $backupDirFinal 'files'
        New-Item -ItemType Directory -Force -Path $filesRoot | Out-Null

        New-Item -ItemType Directory -Force -Path $toolDir | Out-Null
        [System.IO.File]::WriteAllText($toolPath, $SqliteToolText, $Utf8NoBom)

        $entries = New-Object System.Collections.ArrayList
        $sourceDb = Join-Path $Root 'studio.db'
        if (-not (Test-Path -LiteralPath $sourceDb)) { throw ("studio.db not found: " + $sourceDb) }

        # 1) Consistent SQLite snapshot (read-only source, journal_mode=DELETE).
        $snapshotDb = Join-Path $filesRoot 'studio.db'
        $snap = Invoke-SqliteTool -Python $Python -ToolPath $toolPath -Arguments @('snapshot', $sourceDb, $snapshotDb)
        if ($snap.exit_code -ne 0 -or $null -eq $snap.json) {
            $msg = $snap.text
            if ($null -ne $snap.json) { $msg = [string]$snap.json.error }
            throw ('sqlite snapshot failed: ' + $msg)
        }
        $snapJson = $snap.json
        $snapIntegrity = @(Get-ObjectProperty $snapJson 'integrity_check') -join ','
        $snapQuick = @(Get-ObjectProperty $snapJson 'quick_check') -join ','
        if ($snapIntegrity -ne 'ok' -or $snapQuick -ne 'ok') {
            throw ('sqlite snapshot integrity check failed: ' + $snapIntegrity + '/' + $snapQuick)
        }
        $dbSha = Get-Sha256 $snapshotDb
        $dbSize = (Get-Item -LiteralPath $snapshotDb).Length
        if (($MaxTotalBytes -gt 0) -and ($dbSize -gt $MaxTotalBytes)) {
            throw ("backup scope exceeds max total bytes (" + $dbSize + " > " + $MaxTotalBytes + ") at studio.db")
        }
        $script:ScopeBytes = [int64]$dbSize
        [void]$entries.Add([ordered]@{
            path = 'studio.db'
            bytes = [int64]$dbSize
            sha256 = $dbSha
            key_file = $true
            source_sha256_matches = $true
        })
        $dbTableCount = Get-ObjectProperty $snapJson 'table_count'

        # 2) Directory scopes (small config/state only).
        Add-DirectoryScope -Entries $entries -FilesRoot $filesRoot -SourceDir (Join-Path $Root 'config') -Prefix 'config' -KeyFile $true
        Add-DirectoryScope -Entries $entries -FilesRoot $filesRoot -SourceDir (Join-Path $Root 'secrets') -Prefix 'secrets' -KeyFile $true
        Add-DirectoryScope -Entries $entries -FilesRoot $filesRoot -SourceDir (Join-Path $Root 'skills') -Prefix 'skills' -KeyFile $false

        # 3) Small single files: deployment metadata + model manifests (no weights).
        $singleFiles = @(
            @{ rel = 'app\deploy.json'; key = $true },
            @{ rel = 'models\h3\final-manifest.json'; key = $true },
            @{ rel = 'models\h3\migrated-manifest.json'; key = $true },
            @{ rel = 'models\h3\migrated-manifest.pre-final.json'; key = $true }
        )
        foreach ($item in $singleFiles) {
            $sourcePath = Join-Path $Root $item.rel
            if (Test-Path -LiteralPath $sourcePath) {
                Add-ManifestEntry -Entries $entries -FilesRoot $filesRoot -SourcePath $sourcePath -RelativePath $item.rel -KeyFile ([bool]$item.key)
            } else {
                [void]$Warnings.Add('missing_optional_file:' + $item.rel)
            }
        }

        $totalBytes = [int64]0
        foreach ($entry in $entries) { $totalBytes += [int64]$entry.bytes }

        $manifest = [ordered]@{
            schema = 1
            kind = 'tela_workbench_backup'
            script_version = $ScriptVersion
            backup_id = $BackupId
            created_at = $startedIso
            source_root = $Root
            backup_dir = $backupDirFinal
            scope = [ordered]@{
                included = @(
                    'studio.db (SQLite online backup API snapshot; WAL committed data included; journal_mode=DELETE)',
                    'config\** (config, presets, zero-c-scan baseline, ollama-service home/keys)',
                    'secrets\** (ACL-restricted; receipts contain names/sizes/SHA-256 only)',
                    'skills\** (skill metadata)',
                    'app\deploy.json (deployment metadata)',
                    'models\h3\*manifest*.json (model provenance manifests only; weights excluded)'
                )
                excluded = @(
                    'models\**\*.safetensors weights (~125 GB)',
                    'tools\**', 'cache\**', 'temp\**', 'renders\**', 'projects\**',
                    'library\**', 'training\**', 'logs\**',
                    'app\backend + app\frontend source tree',
                    'studio.db-wal / studio.db-shm (merged into studio.db snapshot)'
                )
            }
            database = [ordered]@{
                path = 'studio.db'
                source_path = $sourceDb
                sha256 = $dbSha
                size_bytes = [int64]$dbSize
                integrity_check = $snapIntegrity
                quick_check = $snapQuick
                table_count = Get-ObjectProperty $snapJson 'table_count'
            }
            files = @($entries.ToArray())
            files_count = $entries.Count
            total_bytes = $totalBytes
            retention_days = $RetentionDays
            keep_min = $KeepMin
            max_total_bytes = $MaxTotalBytes
            warnings = @($Warnings.ToArray())
        }
        $manifestPath = Join-Path $backupDirFinal 'manifest.json'
        Write-JsonNoBom -Path $manifestPath -Object $manifest
        $manifestSha = Get-Sha256 $manifestPath

        $verifyResult = $null
        if ($SkipRestoreVerify) {
            $verifyResult = [ordered]@{
                status = 'skipped'
                temp_dir = $null
                temp_kept = $false
                temp_acl = $null
                temp_cleanup_failed = $false
                temp_cleanup_error = $null
                verification_mode = 'skipped'
                files_checked = 0
                key_files_checked = 0
                key_files_sha_match = $false
                sha_mismatches = @()
                missing_files = @()
                integrity_check = $null
                quick_check = $null
                table_count = $null
                database_sha_match = $false
                exit_code = 0
                duration_ms = 0
                error = $null
            }
        } else {
            $verifyResult = Invoke-RestoreVerify -SourceBackupDir $backupDirFinal -StampForTemp $BackupId -Python $Python -ToolPath $toolPath
        }
        $verifyOk = ($verifyResult.status -eq 'passed') -or ($SkipRestoreVerify -and ($verifyResult.status -eq 'skipped'))

        $pruned = @()
        $retentionError = $null
        if ($verifyOk) {
            $cutoff = (Get-Date).AddDays(-1 * $RetentionDays)
            $dirs = @(Get-ChildItem -LiteralPath $BackupRoot -Directory -Force -ErrorAction SilentlyContinue |
                Where-Object { $_.Name -match '^\d{8}-\d{6}$' } | Sort-Object Name -Descending)
            $kept = 0
            foreach ($dir in $dirs) {
                if (-not (Test-Path -LiteralPath (Join-Path $dir.FullName 'manifest.json'))) { continue }
                $kept += 1
                if ($dir.FullName -eq $backupDirFinal) { continue }
                if ($kept -le $KeepMin) { continue }
                $parsed = $null
                try {
                    $parsed = [datetime]::ParseExact($dir.Name, 'yyyyMMdd-HHmmss', [System.Globalization.CultureInfo]::InvariantCulture)
                } catch {
                    continue
                }
                if ($parsed -lt $cutoff) {
                    try {
                        Remove-Item -LiteralPath $dir.FullName -Recurse -Force
                        $pruned += $dir.Name
                    } catch {
                        $retentionError = $_.Exception.Message
                    }
                }
            }
        }

        $degraded = ($DegradedReasons.Count -gt 0)
        if ($verifyOk) {
            $status = if ($degraded) { 'completed_degraded' } else { 'completed' }
        } else {
            $status = 'verification_failed'
        }
        $receipt = [ordered]@{
            schema = 1
            kind = 'tela_workbench_backup_receipt'
            backup_id = $BackupId
            created_at = $startedIso
            completed_at = (Get-Date).ToString('o')
            status = $status
            source_root = $Root
            target = $backupDirFinal
            backup_root = $BackupRoot
            retention_days = $RetentionDays
            keep_min = $KeepMin
            max_total_bytes = $MaxTotalBytes
            degraded = [bool]$degraded
            degraded_reasons = @($DegradedReasons.ToArray())
            scope_files_count = $entries.Count
            scope_total_bytes = $totalBytes
            manifest_sha256 = $manifestSha
            db_sha256 = $dbSha
            db_size_bytes = [int64]$dbSize
            db_integrity_check = $snapIntegrity
            db_table_count = $dbTableCount
            restore_verify = $verifyResult
            retention = [ordered]@{
                pruned = @($pruned)
                pruned_count = $pruned.Count
                error = $retentionError
            }
            acl = $aclInfo
            warnings = @($Warnings.ToArray())
            script = 'scripts/windows/backup-tela-workbench.ps1'
            script_version = $ScriptVersion
            error = $null
        }

        $receiptPath = Join-Path $LogDir ('backup-' + $BackupId + '.json')
        Write-JsonNoBom -Path $receiptPath -Object $receipt
        Write-JsonNoBom -Path (Join-Path $backupDirFinal 'receipt.json') -Object $receipt

        Write-Line ("backup_id=" + $BackupId)
        Write-Line ("target=" + $backupDirFinal)
        Write-Line ("files=" + $entries.Count + " bytes=" + $totalBytes)
        Write-Line ("db_sha256=" + $dbSha + " integrity=" + $snapIntegrity + " tables=" + [string]$dbTableCount)
        Write-Line ("restore_verify=" + $verifyResult.status + " checked=" + $verifyResult.files_checked + " key_match=" + $verifyResult.key_files_sha_match)
        if ($degraded) { Write-Line ("degraded=" + ($DegradedReasons -join ',')) }
        Write-Line ("receipt=" + $receiptPath)
        if ($pruned.Count -gt 0) { Write-Line ("pruned=" + ($pruned -join ',')) }
        if ($verifyOk -and (-not $degraded)) {
            Write-Output '[backup] RESULT: PASS'
        } elseif ($verifyOk -and $degraded) {
            Write-Output '[backup] RESULT: DEGRADED'
            $exitCode = 1
        } else {
            Write-Output '[backup] RESULT: FAIL'
            $exitCode = 1
        }
    }
} catch {
    $message = $_.Exception.Message
    Write-Line ("FAIL: " + $message)
    if (-not $VerifyOnly) {
        $partialRemoved = $false
        if ($backupDirFinal -and (Test-Path -LiteralPath $backupDirFinal)) {
            $partialManifest = Join-Path $backupDirFinal 'manifest.json'
            if (-not (Test-Path -LiteralPath $partialManifest)) {
                try {
                    Remove-Item -LiteralPath $backupDirFinal -Recurse -Force -ErrorAction Stop
                    $partialRemoved = $true
                } catch {
                    [void]$Warnings.Add('partial_backup_cleanup_failed')
                    Write-Line ("partial backup cleanup failed: " + $_.Exception.Message)
                }
            }
        }
        $failedReceipt = [ordered]@{
            schema = 1
            kind = 'tela_workbench_backup_receipt'
            backup_id = $BackupId
            created_at = $startedIso
            completed_at = (Get-Date).ToString('o')
            status = 'failed'
            source_root = $Root
            target = $backupDirFinal
            backup_root = $BackupRoot
            retention_days = $RetentionDays
            keep_min = $KeepMin
            max_total_bytes = $MaxTotalBytes
            degraded = [bool]($DegradedReasons.Count -gt 0)
            degraded_reasons = @($DegradedReasons.ToArray())
            partial_backup_removed = [bool]$partialRemoved
            error = $message
            warnings = @($Warnings.ToArray())
            script = 'scripts/windows/backup-tela-workbench.ps1'
            script_version = $ScriptVersion
        }
        try {
            Write-JsonNoBom -Path (Join-Path $LogDir ('backup-' + $BackupId + '.json')) -Object $failedReceipt
        } catch {
            Write-Line ("failed to write failure receipt: " + $_.Exception.Message)
        }
        if ($backupDirFinal -and (Test-Path -LiteralPath $backupDirFinal)) {
            try {
                Write-JsonNoBom -Path (Join-Path $backupDirFinal 'receipt.json') -Object $failedReceipt
            } catch { }
        }
    }
    Write-Output '[backup] RESULT: FAIL'
    $exitCode = 1
} finally {
    if ($null -ne $lockStream) {
        try { $lockStream.Dispose() } catch { }
        $lockStream = $null
    }
    if (Test-Path -LiteralPath $toolDir) {
        Remove-Item -LiteralPath $toolDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}

exit $exitCode
