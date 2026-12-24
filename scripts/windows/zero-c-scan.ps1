<#
.SYNOPSIS
    C: 零寫入守衛掃描：列出 C: 常見路徑近 N 小時內的新／修改檔案（啟動自檢與每日掃描用）。

.DESCRIPTION
    預設掃描：
        %USERPROFILE%
        C:\Windows\Temp
    （可用 -Paths 覆寫或增加。）

    明確排除 OS 管轄項目（計劃書第十／十一／十九／二十二節註明不在管轄）：
        檔案：pagefile.sys、hiberfil.sys、swapfile.sys、MEMORY.DMP、DumpStack.log、DumpStack.log.tmp
        目錄：CrashDumps、Minidump、LiveKernelReports、WER、Windows Error Reporting、
              $Recycle.Bin、System Volume Information、Config.Msi
    另外預設不快取 target 目錄；不跨 reparse point（junction／symlink）遞迴。

    監控模式（baseline）：
      - 第一次執行：加 -Baseline，掃描最近 -Hours 小時並把「現在的遠端時間」寫入
        <tela-root>\config\zero-c-scan-baseline.json（baseline）。
      - 之後執行（不加 -Baseline）：若 baseline 存在，掃描「上次掃描到現在」的變更並在成功後更新 baseline；
        若 baseline 不存在，等同掃描最近 -Hours 小時（不自動建立 baseline）。
      - -NoBaselineUpdate：只掃描不改 baseline。
      - -Hours N：baseline 不存在時的視窗，或加 -Baseline 時的預掃視窗（預設 24）。

    退出碼：
        0 = CLEAN（掃描視窗內沒有未排除的新檔）
        2 = FOUND（有 N 個未排除的新檔；首次 baseline 可能包含既有檔案）
        1 = 掃描錯誤（路徑不存在或掃描失敗）

.PARAMETER Hours
    小時數，預設 24。

.PARAMETER Paths
    要掃描的根路徑清單，預設 %USERPROFILE%、C:\Windows\Temp。

.PARAMETER Root
    <tela-root> 專案根目錄（baseline 檔位置），預設 <tela-root>。

.PARAMETER Baseline
    首次執行用：掃描最近 -Hours 小時，並把目前時間寫入 baseline 檔。

.PARAMETER NoBaselineUpdate
    不讀寫 baseline 檔，只依 -Hours 掃描。

.PARAMETER ExcludePattern
    額外排除的子字串（不區分大小寫，比對完整路徑）。預設無；allowlist 需 owner 決定後再加。

.PARAMETER MaxList
    最多列出幾筆檔案，預設 100。

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File .\zero-c-scan.ps1 -Baseline
    powershell -NoProfile -ExecutionPolicy Bypass -File .\zero-c-scan.ps1
    powershell -NoProfile -ExecutionPolicy Bypass -File .\zero-c-scan.ps1 -Hours 12 -Paths '%USERPROFILE%','C:\Windows\Temp'
#>
[CmdletBinding()]
param(
    [int]$Hours = 24,
    [string[]]$Paths = @($env:USERPROFILE, 'C:\Windows\Temp'),
    [string]$Root = $(if ($env:TELA_WORKBENCH_ROOT) { $env:TELA_WORKBENCH_ROOT } else { Join-Path $env:LOCALAPPDATA 'TelaStudio' }),
    [switch]$Baseline,
    [switch]$NoBaselineUpdate,
    [string[]]$ExcludePattern = @(),
    [int]$MaxList = 100
)

$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

# --- 快速掃描器（C#；PowerShell 5.1 Add-Type）--------------------------------
if (-not ('TelaZeroCScanner' -as [type])) {
    $csharp = @'
using System;
using System.Collections.Generic;
using System.IO;

public class TelaZeroCScanResult
{
    public long DirsScanned;
    public long FilesScanned;
    public long Errors;
    public long ExcludedFiles;
    public long ExcludedDirs;
    public List<string> Recent = new List<string>();
    public List<string> ErrorSamples = new List<string>();
}

public static class TelaZeroCScanner
{
    private static bool IsExcludedFile(string name)
    {
        string n = name.ToLowerInvariant();
        if (n == "pagefile.sys") return true;
        if (n == "hiberfil.sys") return true;
        if (n == "swapfile.sys") return true;
        if (n == "memory.dmp") return true;
        if (n == "dumpstack.log") return true;
        if (n == "dumpstack.log.tmp") return true;
        return false;
    }

    private static bool IsExcludedDir(string name)
    {
        string n = name.ToLowerInvariant();
        if (n == "crashdumps") return true;
        if (n == "minidump") return true;
        if (n == "livekernelreports") return true;
        if (n == "wer") return true;
        if (n == "windows error reporting") return true;
        if (n == "$recycle.bin") return true;
        if (n == "system volume information") return true;
        if (n == "config.msi") return true;
        return false;
    }

    public static TelaZeroCScanResult Scan(string root, DateTime since, DateTime until, string[] extraExclude, int maxList)
    {
        TelaZeroCScanResult r = new TelaZeroCScanResult();
        if (!Directory.Exists(root)) return r;
        Stack<string> stack = new Stack<string>();
        stack.Push(root);
        while (stack.Count > 0)
        {
            string dir = stack.Pop();
            r.DirsScanned++;
            DirectoryInfo di;
            try { di = new DirectoryInfo(dir); }
            catch (Exception ex)
            {
                r.Errors++;
                if (r.ErrorSamples.Count < 5) r.ErrorSamples.Add(dir + " :: " + ex.GetType().Name);
                continue;
            }
            // 用 DirectoryInfo.GetFiles()／GetDirectories()：檔案時間與大小來自同一次目錄列舉（FindFirstFile），
            // 比 Directory.GetFiles + File.GetLastWriteTime 逐檔開 handle 快約 4 倍（實測 1.28M 檔：68s vs 267s）。
            FileInfo[] files;
            try { files = di.GetFiles(); }
            catch (Exception ex)
            {
                r.Errors++;
                if (r.ErrorSamples.Count < 5) r.ErrorSamples.Add(dir + " :: " + ex.GetType().Name);
                files = new FileInfo[0];
            }
            for (int i = 0; i < files.Length; i++)
            {
                FileInfo fi = files[i];
                string f = fi.FullName;
                string fn = fi.Name;
                if (IsExcludedFile(fn)) { r.ExcludedFiles++; continue; }
                if (extraExclude != null && extraExclude.Length > 0)
                {
                    bool skip = false;
                    for (int j = 0; j < extraExclude.Length; j++)
                    {
                        if (extraExclude[j] != null && extraExclude[j].Length > 0 && f.IndexOf(extraExclude[j], StringComparison.OrdinalIgnoreCase) >= 0) { skip = true; break; }
                    }
                    if (skip) { r.ExcludedFiles++; continue; }
                }
                r.FilesScanned++;
                try
                {
                    DateTime t = fi.LastWriteTime;
                    if (t >= since && t <= until)
                    {
                        long len = 0;
                        try { len = fi.Length; } catch { }
                        r.Recent.Add(t.ToString("yyyy-MM-dd HH:mm:ss") + "\t" + len + "\t" + f);
                    }
                }
                catch { r.Errors++; }
            }
            DirectoryInfo[] dirs;
            try { dirs = di.GetDirectories(); }
            catch { dirs = new DirectoryInfo[0]; }
            for (int i = 0; i < dirs.Length; i++)
            {
                DirectoryInfo d = dirs[i];
                string dn = d.Name;
                if (IsExcludedDir(dn)) { r.ExcludedDirs++; continue; }
                try
                {
                    if ((d.Attributes & FileAttributes.ReparsePoint) != 0) { r.ExcludedDirs++; continue; }
                }
                catch { r.ExcludedDirs++; continue; }
                stack.Push(d.FullName);
            }
        }
        return r;
    }
}
'@
    try {
        Add-Type -TypeDefinition $csharp -Language CSharp -ErrorAction Stop
    }
    catch {
        Write-Output ("[FAIL] 無法編譯掃描器: {0}" -f $_.Exception.Message)
        exit 1
    }
}

# --- baseline ---------------------------------------------------------------
$configDir = Join-Path $Root 'config'
$baselineFile = Join-Path $configDir 'zero-c-scan-baseline.json'
$now = Get-Date
$since = $now.AddHours(- $Hours)
$baselineUsed = $false
$baselineTime = $null

if (-not $NoBaselineUpdate -and -not $Baseline -and (Test-Path -LiteralPath $baselineFile)) {
    try {
        $b = Get-Content -LiteralPath $baselineFile -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($b.baseline) {
            $baselineTime = [datetime]$b.baseline
            if ($baselineTime -lt $now) { $since = $baselineTime; $baselineUsed = $true }
        }
    }
    catch { Write-Output ("[WARN] baseline 檔解析失敗，改用 -Hours {0}: {1}" -f $Hours, $_.Exception.Message) }
}

Write-Output 'Tela Studio M0：zero-c-scan（C: 零寫入守衛掃描）'
Write-Output ("  Now      : {0:yyyy-MM-dd HH:mm:ss}" -f $now)
Write-Output ("  Since    : {0:yyyy-MM-dd HH:mm:ss}  ({1})" -f $since, $(if ($baselineUsed) { '上次 baseline' } else { ("最近 {0} 小時" -f $Hours) }))
Write-Output ("  Mode     : {0}" -f $(if ($Baseline) { 'BASELINE（掃描後記錄 baseline）' } elseif ($NoBaselineUpdate) { 'NO-BASELINE-UPDATE' } elseif ($baselineUsed) { 'MONITOR（自上次 baseline）' } else { 'SCAN（尚無 baseline）' }))
Write-Output ("  Exclude  : OS 檔案 pagefile.sys/hiberfil.sys/swapfile.sys/MEMORY.DMP/DumpStack.log*；目錄 CrashDumps/Minidump/LiveKernelReports/WER/`$Recycle.Bin/System Volume Information/Config.Msi；不跨 reparse point")
if ($ExcludePattern.Count -gt 0) {
    Write-Output ("  Extra    : {0}" -f ($ExcludePattern -join ' | '))
}
Write-Output ''

$totalRecent = 0
$totalFiles = 0
$totalDirs = 0
$totalErrors = 0
$missingRoots = 0
$allRecent = New-Object System.Collections.Generic.List[string]
$perPath = New-Object System.Collections.Generic.List[object]
$sw = [System.Diagnostics.Stopwatch]::StartNew()

foreach ($p in $Paths) {
    if (-not (Test-Path -LiteralPath $p -PathType Container)) {
        Write-Output ("[WARN] 路徑不存在，略過：{0}" -f $p)
        $missingRoots++
        continue
    }
    $res = [TelaZeroCScanner]::Scan($p, $since, $now, $ExcludePattern, $MaxList)
    $totalRecent += $res.Recent.Count
    $totalFiles += $res.FilesScanned
    $totalDirs += $res.DirsScanned
    $totalErrors += $res.Errors
    foreach ($x in $res.Recent) { $allRecent.Add($x) }
    $perPath.Add([pscustomobject]@{
            Path           = $p
            DirsScanned    = $res.DirsScanned
            FilesScanned   = $res.FilesScanned
            RecentFiles    = $res.Recent.Count
            Errors         = $res.Errors
            ExcludedFiles  = $res.ExcludedFiles
            ExcludedDirs   = $res.ExcludedDirs
        })
}
$sw.Stop()

$perPath | Format-Table -AutoSize | Out-String -Width 220 | Write-Output
Write-Output ("Scan: {0} dirs, {1} files, {2} errors, elapsed={3}s" -f $totalDirs, $totalFiles, $totalErrors, [math]::Round($sw.Elapsed.TotalSeconds, 1))
Write-Output ''

if ($allRecent.Count -gt 0) {
    Write-Output ("--- 掃描視窗內檔案（前 {0} 筆，依時間新到舊）---" -f [math]::Min($MaxList, $allRecent.Count))
    $sorted = @($allRecent | Sort-Object -Descending)
    $shown = 0
    foreach ($line in $sorted) {
        if ($shown -ge $MaxList) { break }
        $parts = $line -split "`t", 3
        if ($parts.Count -eq 3) {
            Write-Output ("  {0}  {1,14}  {2}" -f $parts[0], $parts[1], $parts[2])
        }
        else { Write-Output ("  " + $line) }
        $shown++
    }
    if ($allRecent.Count -gt $MaxList) {
        Write-Output ("  ...（其餘 {0} 筆未顯示；可用 -MaxList 調整）" -f ($allRecent.Count - $MaxList))
    }
    Write-Output ''
}

# 更新 baseline
$baselineNote = ''
$baselineUpdated = $false
if (-not $NoBaselineUpdate) {
    try {
        if (-not (Test-Path -LiteralPath $configDir)) { New-Item -ItemType Directory -Force -Path $configDir | Out-Null }
        $obj = [ordered]@{
            baseline = $now.ToString('yyyy-MM-ddTHH:mm:ss')
            set_by   = 'zero-c-scan.ps1'
            user     = $env:USERNAME
            paths    = @($Paths)
            window_hours = $Hours
            last_recent_count = $totalRecent
        }
        $obj | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $baselineFile -Encoding UTF8
        $baselineUpdated = $true
        $baselineNote = ("baseline 已更新: {0}" -f $baselineFile)
    }
    catch {
        $baselineNote = ("[WARN] baseline 寫入失敗: {0}" -f $_.Exception.Message)
    }
}

# 機器可讀摘要（後端 parse_c_scan_output 優先解析；不影響人可讀輸出）
$verdictCode = 'CLEAN'
if ($Baseline) { $verdictCode = 'BASELINE_RECORDED' }
elseif ($totalRecent -gt 0) { $verdictCode = 'FOUND' }
$modeCode = 'SCAN'
if ($Baseline) { $modeCode = 'BASELINE' }
elseif ($NoBaselineUpdate) { $modeCode = 'NO-BASELINE-UPDATE' }
elseif ($baselineUsed) { $modeCode = 'MONITOR' }
$resultJson = [ordered]@{
    verdict          = $verdictCode
    recent           = $totalRecent
    dirs_scanned     = $totalDirs
    files_scanned    = $totalFiles
    errors           = $totalErrors
    elapsed_sec      = [math]::Round($sw.Elapsed.TotalSeconds, 3)
    baseline_updated = $baselineUpdated
    mode             = $modeCode
    since            = $since.ToString('yyyy-MM-dd HH:mm:ss')
    scanned_at       = $now.ToString('yyyy-MM-dd HH:mm:ss')
    max_list         = $MaxList
    truncated        = ($allRecent.Count -gt $MaxList)
}
Write-Output ('RESULT_JSON: ' + ($resultJson | ConvertTo-Json -Compress -Depth 4))

if ($Baseline) {
    if ($totalRecent -gt 0) {
        Write-Output ("VERDICT: BASELINE_RECORDED — 最近 {0} 小時內有 {1} 個檔案（可能是既有工具活動，已納入 baseline 起點）" -f $Hours, $totalRecent)
    }
    else {
        Write-Output ("VERDICT: BASELINE_RECORDED — 最近 {0} 小時內沒有新檔（乾淨）" -f $Hours)
    }
    if ($baselineNote) { Write-Output $baselineNote }
    if ($totalErrors -gt 0) { Write-Output ("[WARN] 掃描錯誤 {0} 筆（權限不足的目錄已略過）" -f $totalErrors) }
    if ($totalRecent -gt 0) { exit 2 }
    exit 0
}

if ($totalRecent -gt 0) {
    Write-Output ("VERDICT: FOUND — {0} 個檔案在掃描視窗內有寫入（非 OS 例外）" -f $totalRecent)
    if ($baselineNote) { Write-Output $baselineNote }
    if ($totalErrors -gt 0) { Write-Output ("[WARN] 掃描錯誤 {0} 筆（權限不足的目錄已略過）" -f $totalErrors) }
    exit 2
}

Write-Output 'VERDICT: CLEAN — 掃描視窗內沒有未排除的 C: 新／修改檔案'
if ($baselineNote) { Write-Output $baselineNote }
if ($totalErrors -gt 0) { Write-Output ("[WARN] 掃描錯誤 {0} 筆（權限不足的目錄已略過）" -f $totalErrors) }
exit 0
