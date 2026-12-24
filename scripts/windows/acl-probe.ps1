<#
.SYNOPSIS
    驗證目前 SSH 使用者對 <tela-root> 關鍵目錄的讀寫／執行權限（acl-probe，M0）。

.DESCRIPTION
    對 secrets、temp、tools、logs 四個目錄：
      - 列出 ACL 摘要（Identity / Rights / Type / Inherited）。
      - 實際建立測試檔 → 讀回 → 刪除（只寫入測試字串，不讀取 secrets 目錄內既有檔案內容）。
      - tools 額外測試可執行（tela / git，若已遷移）。
    另外測試：
      - 中文與空格路徑（<tela-root>\temp\中文 空格\...）。
      - 超過 260 字元的長路徑（Windows 長路徑支援；失敗時改用 \\?\ 前綴並回報）。
      - <tela-root> 根目錄可讀寫。
      - 目前身分（whoami）與是否為系統管理員。
    只印結果與 ACL 摘要，不印任何 secrets 內容；不修改任何 ACL。

.PARAMETER Root
    專案根目錄，預設 <tela-root>。

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File .\acl-probe.ps1
#>
[CmdletBinding()]
param(
    [string]$Root = $(if ($env:TELA_WORKBENCH_ROOT) { $env:TELA_WORKBENCH_ROOT } else { Join-Path $env:LOCALAPPDATA 'TelaStudio' })
)

$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

$checks = New-Object System.Collections.Generic.List[object]
function Add-Check {
    param([string]$Area, [string]$Check, [string]$Result, [string]$Detail = '')
    $checks.Add([pscustomobject]@{ Area = $Area; Check = $Check; Result = $Result; Detail = $Detail })
}

function Get-AclRules {
    param([string]$Path)
    $rules = @()
    try {
        $acl = Get-Acl -LiteralPath $Path
        $rules = @($acl.Access | ForEach-Object {
                [pscustomobject]@{
                    Identity  = $_.IdentityReference.ToString()
                    Rights    = $_.FileSystemRights.ToString()
                    Type      = $_.AccessControlType.ToString()
                    Inherited = $_.IsInherited
                }
            })
    }
    catch {
        $rules = @([pscustomobject]@{ Identity = '(無法讀取 ACL)'; Rights = $_.Exception.Message; Type = ''; Inherited = $false })
    }
    return $rules
}

function Test-WriteReadDelete {
    param([string]$Dir)
    $name = '_aclprobe_' + [guid]::NewGuid().ToString('N').Substring(0, 12) + '.tmp'
    $file = Join-Path $Dir $name
    $payload = 'tela-studio-acl-probe:' + $name
    try {
        Set-Content -LiteralPath $file -Value $payload -Encoding ASCII -ErrorAction Stop
        $back = (Get-Content -LiteralPath $file -Raw -ErrorAction Stop).Trim()
        if ($back -ne $payload) { throw 'read-back mismatch' }
        Remove-Item -LiteralPath $file -Force -ErrorAction Stop
        if (Test-Path -LiteralPath $file) { throw 'cleanup failed' }
        return [pscustomobject]@{ Ok = $true; Detail = 'create/read/delete OK' }
    }
    catch {
        try { if (Test-Path -LiteralPath $file) { Remove-Item -LiteralPath $file -Force -ErrorAction SilentlyContinue } } catch { }
        return [pscustomobject]@{ Ok = $false; Detail = $_.Exception.Message }
    }
}

# --- 身分 -------------------------------------------------------------------
$who = ''
try { $who = (& whoami 2>&1 | Out-String).Trim() } catch { $who = $env:USERNAME }
$isAdmin = $false
try {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    $pr = New-Object Security.Principal.WindowsPrincipal($id)
    $isAdmin = $pr.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}
catch { }

Write-Output 'Tela Studio M0：acl-probe'
Write-Output ("  Root    : {0}" -f $Root)
Write-Output ("  Whoami  : {0}" -f $who)
Write-Output ("  IsAdmin : {0}" -f $isAdmin)
Write-Output ''

$longPathsEnabled = $null
try {
    $longPathsEnabled = (Get-ItemProperty -LiteralPath 'HKLM:\SYSTEM\CurrentControlSet\Control\FileSystem' -Name LongPathsEnabled -ErrorAction Stop).LongPathsEnabled
}
catch { $longPathsEnabled = $null }
Write-Output ("  LongPathsEnabled (HKLM, 唯讀檢查): {0}" -f $(if ($null -eq $longPathsEnabled) { '(讀取失敗)' } else { $longPathsEnabled }))
Write-Output ''

if (-not (Test-Path -LiteralPath $Root -PathType Container)) {
    Write-Output ("[FAIL] 找不到 {0}，請先執行 setup-p-dirs.ps1" -f $Root)
    exit 1
}

# --- 四個關鍵目錄 -----------------------------------------------------------
$targets = @(
    [pscustomobject]@{ Name = 'secrets'; Path = (Join-Path $Root 'secrets'); NeedWrite = $true }
    [pscustomobject]@{ Name = 'temp';    Path = (Join-Path $Root 'temp');    NeedWrite = $true }
    [pscustomobject]@{ Name = 'tools';   Path = (Join-Path $Root 'tools');   NeedWrite = $true }
    [pscustomobject]@{ Name = 'logs';    Path = (Join-Path $Root 'logs');    NeedWrite = $true }
)

$aclDump = New-Object System.Collections.Generic.List[string]
$broadAceWarnings = New-Object System.Collections.Generic.List[string]

foreach ($t in $targets) {
    $exists = Test-Path -LiteralPath $t.Path -PathType Container
    Add-Check -Area $t.Name -Check 'exists' -Result $(if ($exists) { 'PASS' } else { 'FAIL' }) -Detail $t.Path
    if (-not $exists) { continue }

    $rw = Test-WriteReadDelete -Dir $t.Path
    Add-Check -Area $t.Name -Check 'create/read/delete test file' -Result $(if ($rw.Ok) { 'PASS' } else { 'FAIL' }) -Detail $rw.Detail

    $aclDump.Add(("--- ACL: {0} ---" -f $t.Path))
    $rules = Get-AclRules -Path $t.Path
    foreach ($r in $rules) {
        $aclDump.Add(("  {0} | {1} | {2} | inherited={3}" -f $r.Identity, $r.Rights, $r.Type, $r.Inherited))
        if ($r.Type -eq 'Allow' -and ($r.Rights -match 'Modify|FullControl|Write') -and
            ($r.Identity -match 'Everyone|BUILTIN\\Users|Authenticated Users')) {
            $msg = ("{0}: {1} 有 {2}" -f $t.Name, $r.Identity, $r.Rights)
            if (-not $broadAceWarnings.Contains($msg)) { $broadAceWarnings.Add($msg) }
        }
    }
}

# secrets 目錄：只印存在檔案數，不讀內容、不印檔名
$secretsPath = Join-Path $Root 'secrets'
if (Test-Path -LiteralPath $secretsPath) {
    $secretFiles = @(Get-ChildItem -LiteralPath $secretsPath -File -Force -ErrorAction SilentlyContinue)
    Add-Check -Area 'secrets' -Check 'directory listing' -Result 'PASS' -Detail ("top-level files={0}（不輸出檔名／內容）" -f $secretFiles.Count)
}

# tools 可執行測試（若已遷移）
$telaExe = Join-Path $Root 'tools\tela\bin\tela.exe'
$gitExe = Join-Path $Root 'tools\git\cmd\git.exe'
foreach ($pair in @(@('tela', $telaExe), @('git', $gitExe))) {
    $label = $pair[0]; $exe = $pair[1]
    if (Test-Path -LiteralPath $exe) {
        try {
            $ver = @(& $exe --version 2>&1 | ForEach-Object { $_.ToString() })
            $rc = $LASTEXITCODE
            $first = ($ver | Select-Object -First 1)
            Add-Check -Area 'tools' -Check ("execute {0}" -f $label) -Result $(if ($rc -eq 0) { 'PASS' } else { 'FAIL' }) -Detail ("rc={0} :: {1}" -f $rc, $first)
        }
        catch {
            Add-Check -Area 'tools' -Check ("execute {0}" -f $label) -Result 'FAIL' -Detail $_.Exception.Message
        }
    }
    else {
        Add-Check -Area 'tools' -Check ("execute {0}" -f $label) -Result 'SKIP' -Detail ("尚未遷移: {0}" -f $exe)
    }
}

# --- <tela-root> 根目錄 --------------------------------------------------------------
$rootRw = Test-WriteReadDelete -Dir $Root
Add-Check -Area 'root' -Check 'P root create/read/delete' -Result $(if ($rootRw.Ok) { 'PASS' } else { 'FAIL' }) -Detail $rootRw.Detail

# --- 中文與空格路徑 ---------------------------------------------------------
$tempPath = Join-Path $Root 'temp'
$cnDir = Join-Path $tempPath '中文 空格 測試\子目錄 一'
$cnOk = $false; $cnDetail = ''
try {
    if (-not (Test-Path -LiteralPath $cnDir)) { New-Item -ItemType Directory -Force -Path $cnDir -ErrorAction Stop | Out-Null }
    $cnFile = Join-Path $cnDir '測試 檔案.txt'
    Set-Content -LiteralPath $cnFile -Value '中文空格路徑測試 OK' -Encoding UTF8 -ErrorAction Stop
    $txt = (Get-Content -LiteralPath $cnFile -Raw -Encoding UTF8 -ErrorAction Stop).Trim()
    $cnOk = ($txt -like '*中文空格路徑測試 OK*')
    $cnDetail = $cnFile
    Remove-Item -LiteralPath $cnFile -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath (Join-Path $tempPath '中文 空格 測試') -Recurse -Force -ErrorAction SilentlyContinue
}
catch { $cnDetail = $_.Exception.Message }
Add-Check -Area 'paths' -Check 'Chinese + space path (temp)' -Result $(if ($cnOk) { 'PASS' } else { 'FAIL' }) -Detail $cnDetail

# --- 長路徑（>260 字元） ----------------------------------------------------
$segment = 'longpath-' + ('x' * 40)
$longDir = Join-Path $tempPath $segment
$longRel = $segment + '\' + $segment + '\' + $segment + '\' + $segment + '\' + $segment + '\' + $segment + '\deep.txt'
$longFile = Join-Path $tempPath $longRel
$longOk = $false; $longDetail = ''
try {
    $longDirFull = Join-Path $tempPath ($segment + '\' + $segment + '\' + $segment + '\' + $segment + '\' + $segment + '\' + $segment)
    New-Item -ItemType Directory -Force -Path $longDirFull -ErrorAction Stop | Out-Null
    Set-Content -LiteralPath $longFile -Value 'long-path-probe' -Encoding ASCII -ErrorAction Stop
    $readBack = (Get-Content -LiteralPath $longFile -Raw -ErrorAction Stop).Trim()
    $longOk = ($readBack -eq 'long-path-probe')
    $longDetail = ("len={0}" -f $longFile.Length)
    Remove-Item -LiteralPath $longFile -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $longDir -Recurse -Force -ErrorAction SilentlyContinue
}
catch {
    $longDetail = $_.Exception.Message
    # 嘗試 \\?\ 前綴
    try {
        $pref = '\\?\' + $longFile
        $prefDir = '\\?\' + (Join-Path $tempPath ($segment + '\' + $segment + '\' + $segment + '\' + $segment + '\' + $segment + '\' + $segment))
        New-Item -ItemType Directory -Force -Path $prefDir -ErrorAction Stop | Out-Null
        Set-Content -LiteralPath $pref -Value 'long-path-probe' -Encoding ASCII -ErrorAction Stop
        $rb = (Get-Content -LiteralPath $pref -Raw -ErrorAction Stop).Trim()
        $longOk = ($rb -eq 'long-path-probe')
        $longDetail = ("以 \\?\ 前綴成功（一般路徑失敗: {0}）" -f $longDetail)
        Remove-Item -LiteralPath $pref -Force -ErrorAction SilentlyContinue
    }
    catch {
        $longDetail = $longDetail + ' ; \\?\ fallback: ' + $_.Exception.Message
    }
}
Add-Check -Area 'paths' -Check 'long path >260 chars (temp)' -Result $(if ($longOk) { 'PASS' } else { 'FAIL' }) -Detail $longDetail

# --- 輸出 -------------------------------------------------------------------
Write-Output '--- Checks ---------------------------------------------------------------'
$checks | Format-Table -AutoSize -Wrap | Out-String -Width 220 | Write-Output

Write-Output '--- ACL 摘要 ---------------------------------------------------------------'
foreach ($line in $aclDump) { Write-Output $line }
Write-Output ''

if ($broadAceWarnings.Count -gt 0) {
    Write-Output '[WARN] 以下寬鬆 ACE 可能是繼承自 <tela-root>\ 根目錄；上線前應收緊（尤其 secrets），需 owner 決定是否改 ACL：'
    foreach ($w in ($broadAceWarnings | Sort-Object -Unique)) { Write-Output ("  - {0}" -f $w) }
    Write-Output ''
}

$fail = @($checks | Where-Object { $_.Result -eq 'FAIL' })
$skip = @($checks | Where-Object { $_.Result -eq 'SKIP' })
Write-Output ("Summary: pass={0} fail={1} skip={2}" -f (@($checks | Where-Object { $_.Result -eq 'PASS' }).Count), $fail.Count, $skip.Count)
if ($fail.Count -gt 0) {
    foreach ($f in $fail) { Write-Output ("  [FAIL] {0} / {1} :: {2}" -f $f.Area, $f.Check, $f.Detail) }
    exit 1
}
exit 0
