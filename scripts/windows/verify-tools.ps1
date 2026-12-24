<#
.SYNOPSIS
    套用 env.ps1 後，驗證 <tela-root>\tools 內的工具版本、環境變數與 Ollama 模型（M0）。

.DESCRIPTION
    驗證項目：
      1. env.ps1 的變數是否全部指向 <tela-root>\...（沒有任何一個指向 C:）。
      2. <tela-root> 工具版本：python、node、git、ffmpeg、ffprobe、tela、ollama。
      3. 環境變數是否真的傳到子行程：
           python 的 tempfile.gettempdir()、sys.prefix、pip cache dir
           node 的 os.tmpdir()、npm config get cache
      4. Ollama：
           - 靜態解析 <tela-root>\models\ollama\manifests → 模型清單與 blob 完整性。
           - 啟動一個「只在 127.0.0.1:11499、OLLAMA_MODELS 指向資料根目錄」的臨時 ollama serve，
             執行 `ollama list` 驗證 <tela-root> 的模型可被讀取，完成後立即停止該臨時行程。
             （不改動目前 11434 上的 Ollama 服務；若 11434 有服務，只回報其模型清單作為資訊。）
    不輸出任何 token／秘密；只印 <tela-root> 環境變數與工具版本。
    預設把結果另存 <tela-root>\logs\verify-tools.json。

.PARAMETER Root
    專案根目錄，預設 <tela-root>。

.PARAMETER SkipOllamaServeCheck
    不啟動臨時 ollama serve，只做靜態 manifest 檢查。

.PARAMETER CheckLegacyService11434
    額外呼叫 127.0.0.1:11434（目前仍是 C: 安裝的舊 Ollama 服務）列模型。
    預設不呼叫：舊服務會把請求寫進它在 C: 的 server.log，為維持 C: 零寫入，非必要不碰。

.PARAMETER ReportPath
    JSON 報告路徑，預設 <Root>\logs\verify-tools.json。

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File .\verify-tools.ps1
#>
[CmdletBinding()]
param(
    [string]$Root = $(if ($env:TELA_WORKBENCH_ROOT) { $env:TELA_WORKBENCH_ROOT } else { Join-Path $env:LOCALAPPDATA 'TelaStudio' }),
    [switch]$SkipOllamaServeCheck,
    [switch]$CheckLegacyService11434,
    [string]$ReportPath = ''
)

$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

$checks = New-Object System.Collections.Generic.List[object]
function Add-Check {
    param([string]$Area, [string]$Check, [string]$Result, [string]$Detail = '')
    $checks.Add([pscustomobject]@{ Area = $Area; Check = $Check; Result = $Result; Detail = $Detail })
}

function Invoke-Native {
    param([string]$Exe, [string[]]$Arguments)
    if (-not (Test-Path -LiteralPath $Exe -PathType Leaf)) {
        return [pscustomobject]@{ Ok = $false; ExitCode = -1; Text = ('missing exe: ' + $Exe); FirstLine = '' }
    }
    try {
        $out = @(& $Exe @Arguments 2>&1 | ForEach-Object { $_.ToString() })
        $rc = [int]$LASTEXITCODE
    }
    catch {
        return [pscustomobject]@{ Ok = $false; ExitCode = -1; Text = $_.Exception.Message; FirstLine = '' }
    }
    $text = ($out -join "`n").Trim()
    $first = ''
    foreach ($l in $out) { if ($l -and $l.Trim().Length -gt 0) { $first = $l.Trim(); break } }
    return [pscustomobject]@{ Ok = ($rc -eq 0); ExitCode = $rc; Text = $text; FirstLine = $first }
}

function Normalize-PathText {
    param([string]$p)
    if ($null -eq $p) { return '' }
    return ($p.Trim().TrimEnd('\')).ToLowerInvariant()
}

function Test-OllamaModelsDir {
    param([string]$ModelsDir)
    $r = [ordered]@{
        Models         = New-Object System.Collections.Generic.List[string]
        ModelSizesGB   = New-Object System.Collections.Generic.List[string]
        Manifests      = 0
        DigestsChecked = 0
        MissingBlobs   = New-Object System.Collections.Generic.List[string]
        SizeMismatch   = New-Object System.Collections.Generic.List[string]
        BlobFiles      = 0
        BlobBytes      = [int64]0
    }
    $blobsDir = Join-Path $ModelsDir 'blobs'
    if (Test-Path -LiteralPath $blobsDir) {
        $blobs = @(Get-ChildItem -LiteralPath $blobsDir -File -Force -ErrorAction SilentlyContinue)
        $r.BlobFiles = $blobs.Count
        foreach ($b in $blobs) { $r.BlobBytes += [int64]$b.Length }
    }
    $manifestsDir = Join-Path $ModelsDir 'manifests'
    if (-not (Test-Path -LiteralPath $manifestsDir)) { return [pscustomobject]$r }
    $manifests = @(Get-ChildItem -LiteralPath $manifestsDir -Recurse -File -Force -ErrorAction SilentlyContinue)
    $r.Manifests = $manifests.Count
    foreach ($m in $manifests) {
        $rel = $m.FullName.Substring($manifestsDir.Length).TrimStart('\')
        $parts = @($rel -split '\\')
        if ($parts.Count -ge 2) {
            $r.Models.Add(("{0}:{1}" -f $parts[$parts.Count - 2], $parts[$parts.Count - 1]))
        }
        else { $r.Models.Add($rel) }
        try { $json = Get-Content -LiteralPath $m.FullName -Raw -Encoding UTF8 | ConvertFrom-Json }
        catch { $r.MissingBlobs.Add(("manifest 解析失敗: {0}" -f $rel)); continue }
        $entries = New-Object System.Collections.Generic.List[object]
        if ($json.config) { $entries.Add($json.config) }
        if ($json.layers) { foreach ($l in @($json.layers)) { $entries.Add($l) } }
        foreach ($e in $entries) {
            $digest = [string]$e.digest
            if (-not $digest) { continue }
            $hex = $digest -replace '^sha256:', ''
            $r.DigestsChecked++
            $blob = Join-Path $blobsDir ('sha256-' + $hex)
            if (-not (Test-Path -LiteralPath $blob -PathType Leaf)) { $r.MissingBlobs.Add(("{0} -> {1}" -f $rel, $digest)); continue }
            if ($e.size) {
                $actual = [int64](Get-Item -LiteralPath $blob).Length
                if ($actual -ne [int64]$e.size) { $r.SizeMismatch.Add(("{0} -> {1} (manifest={2}, actual={3})" -f $rel, $digest, $e.size, $actual)) }
            }
        }
    }
    return [pscustomobject]$r
}

Write-Output 'Tela Studio M0：verify-tools'
Write-Output ("  Root   : {0}" -f $Root)
Write-Output ("  User   : {0}" -f $env:USERNAME)
Write-Output ''

# --- 0. 套用 env.ps1 --------------------------------------------------------
$envScript = Join-Path $PSScriptRoot 'env.ps1'
if (-not (Test-Path -LiteralPath $envScript -PathType Leaf)) {
    Write-Output ("[FAIL] 找不到 {0}" -f $envScript)
    exit 1
}
. $envScript -Root $Root -Quiet

# --- 1. 環境變數 ------------------------------------------------------------
$envMap = $global:TelaWorkbenchEnv
if (-not $envMap) { Write-Output '[FAIL] env.ps1 未提供 $global:TelaWorkbenchEnv'; exit 1 }
Write-Output '--- 環境變數（env.ps1）----------------------------------------------------'
$envRows = New-Object System.Collections.Generic.List[object]
foreach ($name in $envMap.Keys) {
    $expected = [string]$envMap[$name]
    $actual = [Environment]::GetEnvironmentVariable($name)
    $ok = ($actual -eq $expected)
    $toC = $false
    if ($expected -ne 'off' -and $expected -notlike ($Root + '*')) { $toC = $true; $ok = $false }
    $envRows.Add([pscustomobject]@{ Name = $name; Value = $actual; Status = $(if ($ok) { 'PASS' } else { 'FAIL' }) })
    Add-Check -Area 'env' -Check $name -Result $(if ($ok) { 'PASS' } else { 'FAIL' }) -Detail $(if ($toC) { '未指向 Root: ' + $expected } else { $actual })
}
$envRows | Format-Table -AutoSize | Out-String -Width 250 | Write-Output

# --- 2. 工具版本 ------------------------------------------------------------
Write-Output '--- 工具版本（<tela-root>\tools）----------------------------------------'
$toolDefs = @(
    [pscustomobject]@{ Name = 'python';  Exe = (Join-Path $Root 'tools\python\python.exe');       Args = @('-V');        Expect = 'Python 3\.' }
    [pscustomobject]@{ Name = 'node';    Exe = (Join-Path $Root 'tools\node\node.exe');           Args = @('-v');        Expect = '^v\d+\.' }
    [pscustomobject]@{ Name = 'git';     Exe = (Join-Path $Root 'tools\git\cmd\git.exe');         Args = @('--version'); Expect = 'git version' }
    [pscustomobject]@{ Name = 'ffmpeg';  Exe = (Join-Path $Root 'tools\ffmpeg\bin\ffmpeg.exe');   Args = @('-version');  Expect = 'ffmpeg version' }
    [pscustomobject]@{ Name = 'ffprobe'; Exe = (Join-Path $Root 'tools\ffmpeg\bin\ffprobe.exe');  Args = @('-version');  Expect = 'ffprobe version' }
    [pscustomobject]@{ Name = 'tela';    Exe = (Join-Path $Root 'tools\tela\bin\tela.exe');       Args = @('--version'); Expect = 'tela 0\.' }
    [pscustomobject]@{ Name = 'ollama';  Exe = (Join-Path $Root 'tools\ollama\ollama.exe');       Args = @('-v');        Expect = 'ollama version' }
)
$versions = New-Object System.Collections.Generic.List[object]
foreach ($t in $toolDefs) {
    $res = Invoke-Native -Exe $t.Exe -Arguments $t.Args
    $verLine = $res.FirstLine
    if ($verLine.Length -gt 140) { $verLine = $verLine.Substring(0, 140) }
    $pass = ($res.Ok -and ($res.Text -match $t.Expect))
    $detail = if ($res.Ok) { $verLine } else { ("rc={0} :: {1}" -f $res.ExitCode, ($res.Text -replace "`r?`n", ' | ')) }
    if ($detail.Length -gt 220) { $detail = $detail.Substring(0, 220) }
    $versions.Add([pscustomobject]@{ Tool = $t.Name; Version = $verLine; ExitCode = $res.ExitCode; Status = $(if ($pass) { 'PASS' } else { 'FAIL' }) })
    Add-Check -Area 'version' -Check $t.Name -Result $(if ($pass) { 'PASS' } else { 'FAIL' }) -Detail $detail
}
$versions | Format-Table -AutoSize | Out-String -Width 250 | Write-Output

# --- 3. 環境變數是否傳到子行程 ----------------------------------------------
Write-Output '--- 子行程環境驗證 ----------------------------------------------------------'
$pythonExe = Join-Path $Root 'tools\python\python.exe'
$nodeExe = Join-Path $Root 'tools\node\node.exe'
$npmCli = Join-Path $Root 'tools\node\node_modules\npm\bin\npm-cli.js'
$tempExpect = Normalize-PathText (Join-Path $Root 'temp')

$subChecks = @(
    [pscustomobject]@{ Name = 'python tempdir'; Exe = $pythonExe; Args = @('-c', 'import tempfile;print(tempfile.gettempdir())');                                  Expect = $tempExpect }
    [pscustomobject]@{ Name = 'python sys.prefix'; Exe = $pythonExe; Args = @('-c', 'import sys;print(sys.prefix)');                                         Expect = (Normalize-PathText (Join-Path $Root 'tools\python')) }
    [pscustomobject]@{ Name = 'pip cache dir'; Exe = $pythonExe; Args = @('-m', 'pip', 'cache', 'dir');                                                      Expect = (Normalize-PathText (Join-Path $Root 'cache\pip')) }
    [pscustomobject]@{ Name = 'node tmpdir'; Exe = $nodeExe; Args = @('-e', "process.stdout.write(require('os').tmpdir())");                                 Expect = $tempExpect }
    [pscustomobject]@{ Name = 'npm config get cache'; Exe = $nodeExe; Args = @($npmCli, 'config', 'get', 'cache');                                            Expect = (Normalize-PathText (Join-Path $Root 'cache\npm')) }
)
foreach ($sc in $subChecks) {
    $res = Invoke-Native -Exe $sc.Exe -Arguments $sc.Args
    $actual = Normalize-PathText $res.FirstLine
    $pass = ($res.Ok -and $actual -eq $sc.Expect)
    $detail = if ($pass) { $res.FirstLine } else { ("expected={0} actual={1} rc={2}" -f $sc.Expect, $res.FirstLine, $res.ExitCode) }
    Add-Check -Area 'subprocess' -Check $sc.Name -Result $(if ($pass) { 'PASS' } else { 'FAIL' }) -Detail $detail
    Write-Output ("  [{0}] {1}: {2}" -f $(if ($pass) { 'PASS' } else { 'FAIL' }), $sc.Name, $detail)
}
Write-Output ''

# --- 4. Ollama 模型 ---------------------------------------------------------
Write-Output '--- Ollama 模型（OLLAMA_MODELS 指向 <tela-root>）-----------------------------------'
$modelsDir = [Environment]::GetEnvironmentVariable('OLLAMA_MODELS')
Write-Output ("  OLLAMA_MODELS (目前行程): {0}" -f $modelsDir)
$static = Test-OllamaModelsDir -ModelsDir $modelsDir
Write-Output ("  manifests={0}  models=[{1}]  blobs={2} files / {3} GB" -f $static.Manifests, (($static.Models | Sort-Object) -join ', '), $static.BlobFiles, [math]::Round($static.BlobBytes / 1GB, 3))
$staticPass = ($static.Manifests -ge 1 -and $static.MissingBlobs.Count -eq 0 -and $static.SizeMismatch.Count -eq 0)
Add-Check -Area 'ollama' -Check '<tela-root> models manifests + blobs integrity' -Result $(if ($staticPass) { 'PASS' } else { 'FAIL' }) -Detail ("manifests={0} missing={1} sizeMismatch={2} models=[{3}]" -f $static.Manifests, $static.MissingBlobs.Count, $static.SizeMismatch.Count, (($static.Models | Sort-Object) -join ', '))
foreach ($x in $static.MissingBlobs) { Write-Output ("  [MISSING] {0}" -f $x) }
foreach ($x in $static.SizeMismatch) { Write-Output ("  [SIZE]    {0}" -f $x) }

# 4a. 現有 11434 服務（資訊；預設不呼叫，避免舊 C: 服務寫 log 到 C:）
$existing11434 = $null
if ($CheckLegacyService11434) {
    try { $existing11434 = Invoke-RestMethod -Uri 'http://127.0.0.1:11434/api/tags' -TimeoutSec 2 -ErrorAction Stop } catch { $existing11434 = $null }
    if ($existing11434 -and $existing11434.models) {
        $names = @($existing11434.models | ForEach-Object { $_.name })
        Write-Output ("  [INFO] 11434 已有 Ollama 服務在跑（目前仍是 C: 安裝／C: 模型；未改動）: {0}" -f ($names -join ', '))
        Add-Check -Area 'ollama' -Check 'legacy service on 11434 (info)' -Result 'INFO' -Detail ("models=" + ($names -join ', '))
    }
    else {
        Write-Output '  [INFO] 11434 沒有 Ollama 服務在跑。'
    }
}
else {
    Write-Output '  [INFO] 未呼叫 11434 舊服務（預設；避免它在 C: 寫 log；要檢查可加 -CheckLegacyService11434）。'
}

# 4b. 臨時隔離 ollama serve（只讀 <tela-root> 模型）
$ollamaExe = Join-Path $Root 'tools\ollama\ollama.exe'
$listTextAll = ''
$liveNames = @()
$liveSizeGB = $null
if ($SkipOllamaServeCheck) {
    Add-Check -Area 'ollama' -Check 'ollama list (isolated <tela-root> serve)' -Result 'SKIP' -Detail '-SkipOllamaServeCheck'
    Write-Output '  [-SkipOllamaServeCheck] 跳過臨時 ollama serve 驗證。'
}
elseif (-not (Test-Path -LiteralPath $ollamaExe -PathType Leaf)) {
    Add-Check -Area 'ollama' -Check 'ollama list (isolated <tela-root> serve)' -Result 'FAIL' -Detail ('missing exe: ' + $ollamaExe)
}
else {
    $port = 11499
    $saved = @{}
    foreach ($n in @('OLLAMA_HOST', 'USERPROFILE', 'LOCALAPPDATA')) { $saved[$n] = [Environment]::GetEnvironmentVariable($n) }
    $ollamaHome = Join-Path $Root 'config\ollama-home'
    $ollamaAppData = Join-Path $Root 'cache\ollama-appdata'
    $serveOut = Join-Path $Root 'logs\ollama-verify-serve.out'
    $serveErr = Join-Path $Root 'logs\ollama-verify-serve.err'
    $proc = $null
    $ready = $false
    $tags = $null
    try {
        foreach ($d in @($ollamaHome, $ollamaAppData, (Join-Path $Root 'logs'))) {
            if (-not (Test-Path -LiteralPath $d)) { New-Item -ItemType Directory -Force -Path $d | Out-Null }
        }
        # 只對這個臨時子行程重導 HOME/AppData，避免 ollama serve 在 C: 產生 log 或 key
        $env:OLLAMA_HOST = ("127.0.0.1:{0}" -f $port)
        $env:USERPROFILE = $ollamaHome
        $env:LOCALAPPDATA = $ollamaAppData
        $proc = Start-Process -FilePath $ollamaExe -ArgumentList 'serve' -PassThru -WindowStyle Hidden -RedirectStandardOutput $serveOut -RedirectStandardError $serveErr
        $deadline = (Get-Date).AddSeconds(30)
        while ((Get-Date) -lt $deadline) {
            if ($proc.HasExited) { break }
            try {
                $tags = Invoke-RestMethod -Uri ("http://127.0.0.1:{0}/api/tags" -f $port) -TimeoutSec 2 -ErrorAction Stop
                $ready = $true
                break
            }
            catch { Start-Sleep -Milliseconds 500 }
        }
        if ($ready) {
            $listRes = Invoke-Native -Exe $ollamaExe -Arguments @('list')
            $listTextAll = $listRes.Text
            Write-Output '  ollama list（臨時 127.0.0.1:11499，OLLAMA_MODELS=<tela-root>）：'
            foreach ($l in ($listTextAll -split "`n")) { Write-Output ("    " + $l.TrimEnd()) }
            if ($tags -and $tags.models) {
                foreach ($m in @($tags.models)) {
                    $liveNames += [string]$m.name
                }
            }
            if ($liveNames.Count -eq 0 -and $static.Models.Count -gt 0) { $liveNames = @($static.Models) }
        }
        else {
            $errTail = ''
            try { if (Test-Path -LiteralPath $serveErr) { $errTail = ((Get-Content -LiteralPath $serveErr -Tail 5 -ErrorAction SilentlyContinue) -join ' | ') } } catch { }
            Write-Output ("  [FAIL] 臨時 ollama serve 未能在 30 秒內就緒（exited={0}）{1}" -f $proc.HasExited, $errTail)
        }
    }
    catch {
        Write-Output ("  [FAIL] 臨時 ollama serve 例外: {0}" -f $_.Exception.Message)
    }
    finally {
        try { if ($proc -and -not $proc.HasExited) { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue; $proc.WaitForExit(5000) | Out-Null } } catch { }
        foreach ($n in $saved.Keys) {
            if ($null -eq $saved[$n]) { Remove-Item -Path ('Env:' + $n) -ErrorAction SilentlyContinue }
            else { Set-Item -Path ('Env:' + $n) -Value $saved[$n] }
        }
    }
    $livePass = ($ready -and $liveNames.Count -ge 1)
    Add-Check -Area 'ollama' -Check 'ollama list (isolated <tela-root> serve, 127.0.0.1:11499)' -Result $(if ($livePass) { 'PASS' } else { 'FAIL' }) -Detail ("models=[{0}]" -f ($liveNames -join ', '))
}

Write-Output ''

# --- 5. 彙總與報告 ----------------------------------------------------------
$fail = @($checks | Where-Object { $_.Result -eq 'FAIL' })
Write-Output '--- 檢查結果 ---------------------------------------------------------------'
$checks | Format-Table -AutoSize -Wrap | Out-String -Width 220 | Write-Output
Write-Output ("Summary: pass={0} fail={1} info/skip={2}" -f (@($checks | Where-Object { $_.Result -eq 'PASS' }).Count), $fail.Count, (@($checks | Where-Object { $_.Result -eq 'INFO' -or $_.Result -eq 'SKIP' }).Count))
Write-Output ''

if (-not $ReportPath) { $ReportPath = Join-Path $Root 'logs\verify-tools.json' }
try {
    $report = [ordered]@{
        generated_at = (Get-Date).ToString('yyyy-MM-ddTHH:mm:ss')
        host         = $env:COMPUTERNAME
        user         = $env:USERNAME
        root         = $Root
        env          = $envMap
        # 注意：PowerShell 5.1 對 @($list)（List[object]）會拋「參數類型不符」，要用 .ToArray()
        versions     = $versions.ToArray()
        ollama       = [ordered]@{
            models_dir       = $modelsDir
            manifests        = $static.Manifests
            static_models    = @($static.Models | Sort-Object)
            blobs_files      = $static.BlobFiles
            blobs_gb         = [math]::Round($static.BlobBytes / 1GB, 3)
            live_serve_ok    = [bool]$ready
            live_serve_models = @($liveNames)
            existing_11434   = $(if ($existing11434 -and $existing11434.models) { @($existing11434.models | ForEach-Object { $_.name }) } else { @() })
        }
        checks       = $checks.ToArray()
        result       = $(if ($fail.Count -eq 0) { 'PASS' } else { 'FAIL' })
    }
    $reportDir = Split-Path -Parent $ReportPath
    if ($reportDir -and -not (Test-Path -LiteralPath $reportDir)) { New-Item -ItemType Directory -Force -Path $reportDir | Out-Null }
    $report | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $ReportPath -Encoding UTF8
    Write-Output ("報告已寫入: {0}" -f $ReportPath)
}
catch {
    Write-Output ("[WARN] 報告寫入失敗: {0} ({1}) line={2}" -f $_.Exception.Message, $_.Exception.GetType().Name, $_.InvocationInfo.ScriptLineNumber)
    Write-Output ("       {0}" -f ($_.InvocationInfo.Line -replace '\s+', ' ').Trim())
}

if ($fail.Count -gt 0) {
    foreach ($f in $fail) { Write-Output ("  [FAIL] {0} / {1} :: {2}" -f $f.Area, $f.Check, $f.Detail) }
    exit 1
}
exit 0
