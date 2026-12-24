<#
.SYNOPSIS
    安全部署 Tela Studio 原始碼封存檔（zip / tar / tar.gz / tgz / 目錄）到 <tela-root>\app。

.DESCRIPTION
    Windows 部署輔助腳本：
      - 所有專案檔案只寫入 <tela-root>，不寫 C:。
      - dot-source M0 的 env.ps1，讓本行程與子行程的 TMP/TEMP、pip 快取、pycache 等全部指向資料根目錄。
      - 先解壓／複製到 <tela-root>\temp 下的暫存目錄，檢查無誤才更新 <tela-root>\app。
      - 更新 app 時「保留」既有 .venv（預設；可用 -Preserve 調整），清除其餘舊原始碼檔，再移入新檔；
        不触碰 app 以外的目錄（projects、config、models、tools…）。
      - 寫入 <tela-root>\app\deploy.json（branch、commit SHA、部署時間、來源與 SHA256、檔案數）。
      - 可重複執行（idempotent）；不加 -WhatIf 時會實際更新 app。

    PowerShell 5.1 執行需求：本檔以 UTF-8 with BOM 儲存（中文路徑 <tela-root>）。

.PARAMETER Source
    必要。來源封存檔路徑（.zip、.tar、.tar.gz、.tgz）或已展開的原始碼目錄。
    相對路徑以「目前 PowerShell 位置」解析。

.PARAMETER Target
    部署目標目錄，預設 <tela-root>\app。必須位於 -Root 之下，且不可等於 -Root。

.PARAMETER Root
    專案根目錄，預設 <tela-root>（同時傳給 env.ps1）。

.PARAMETER CommitSha
    選填。要寫入 deploy.json 的 git commit SHA（例如 git rev-parse FETCH_HEAD 的結果）。

.PARAMETER Branch
    選填。要寫入 deploy.json 的 branch 名稱（例如 main）。

.PARAMETER EnvScript
    選填。env.ps1 路徑。預設依序找 <tela-root>\scripts\windows\env.ps1、$PSScriptRoot\env.ps1。

.PARAMETER Preserve
    選填。更新 app 時要保留的頂層項目名稱，預設 @('.venv')。

.PARAMETER RequireMarker
    選填。解壓後必須存在的相對檔案，預設 backend\pyproject.toml；可用 -SkipLayoutCheck 停用。

.PARAMETER SkipLayoutCheck
    停用 -RequireMarker 檢查（僅在部署非 Tela Studio 佈局時使用）。

.PARAMETER BuildFrontend
    在 staging（更新 Target 之前）的 `frontend` 目錄執行 `npm ci` 與
    `npm run build`，確認 `frontend\dist\index.html` 後才替換 Target；
    建置失敗時 Target 完全不動（舊 dist／deploy.json 保留）。npm 優先使用
    <Root>\tools\node\npm.cmd，其次 PATH；建置後移除 staging 的 node_modules
    不搬入 Target。未指定時不建置前端。

.PARAMETER KeepStaging
    完成後保留 <tela-root>\temp\deploy-app-* 暫存目錄（除錯用）。

.PARAMETER PassThru
    輸出部署摘要物件。

.PARAMETER WhatIf
    CmdletBinding 內建：只驗證與列出變更計畫，不修改 app。

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File .\deploy-app.ps1 `
        -Source '<tela-root>\temp\tela-w2-integration.tar.gz' `
        -CommitSha '8fb42f5...' -Branch 'main'

.EXAMPLE
    # 目錄來源 + 預覽
    .\deploy-app.ps1 -Source '<tela-root>\temp\src' -WhatIf

.NOTES
    結束碼：0 = 成功；1 = 參數／來源／解壓／部署失敗。
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [Parameter(Mandatory = $true, Position = 0)]
    [string]$Source,

    [string]$Target = '',

    [string]$Root = $(if ($env:TELA_WORKBENCH_ROOT) { $env:TELA_WORKBENCH_ROOT } else { Join-Path $env:LOCALAPPDATA 'TelaStudio' }),

    [string]$CommitSha = '',

    [string]$Branch = '',

    [string]$EnvScript = '',

    [string[]]$Preserve = @('.venv'),

    [string]$RequireMarker = 'backend\pyproject.toml',

    [switch]$SkipLayoutCheck,

    [switch]$BuildFrontend,

    [switch]$KeepStaging,

    [switch]$PassThru
)

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

# -WhatIf 會透過 $WhatIfPreference 傳染給內部 staging 操作與 dot-source 的 env.ps1；
# 這裡先記住計畫模式，再停用偏好變數，只在最後更新 Target 時依 $planOnly 決定。
$planOnly = [bool]$WhatIfPreference
$WhatIfPreference = $false
# dot-source env.ps1 會在其作用域（即本腳本）綁定同名 [switch]$PassThru，
# 先保存呼叫端是否要求 PassThru，避免被 env.ps1 預設 $false 覆寫。
$passThruRequested = [bool]$PassThru

function Write-Step {
    param([string]$Message)
    Write-Output ("[deploy-app] {0}" -f $Message)
}

function Fail {
    param([string]$Message)
    throw ("[deploy-app] ERROR: {0}" -f $Message)
}

function Get-NormalizedPath {
    param([string]$Path)
    if ([string]::IsNullOrWhiteSpace($Path)) { Fail 'Path 不可為空。' }
    $full = [System.IO.Path]::GetFullPath($Path)
    if ($full.Length -gt 3) { $full = $full.TrimEnd('\') }
    return $full
}

function Test-IsUnderPath {
    param([string]$Child, [string]$Parent)
    $c = Get-NormalizedPath $Child
    $p = Get-NormalizedPath $Parent
    if ($c.Equals($p, [System.StringComparison]::OrdinalIgnoreCase)) { return $false }
    return $c.StartsWith($p + '\', [System.StringComparison]::OrdinalIgnoreCase)
}

function Get-Sha256 {
    param([string]$Path)
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Get-TreeStats {
    param([string]$Path)
    $files = @(Get-ChildItem -LiteralPath $Path -Recurse -Force -File -ErrorAction Stop)
    $bytes = [int64]0
    foreach ($f in $files) { $bytes += $f.Length }
    return [pscustomobject]@{ FileCount = $files.Count; TotalBytes = $bytes }
}

function Resolve-NpmCommand {
    param([string]$RootPath)
    $candidates = @(
        (Join-Path $RootPath 'tools\node\npm.cmd'),
        (Join-Path $RootPath 'tools\node\npm')
    )
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate -PathType Leaf) { return $candidate }
    }
    $cmd = Get-Command npm.cmd -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $cmd = Get-Command npm -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    return $null
}

function Invoke-Npm {
    param([string]$Npm, [string[]]$NpmArgs, [string]$WorkDir)
    # Windows PowerShell 5.1 turns native stderr lines from `2>&1` into
    # terminating ErrorRecords while the script-level EAP is Stop; keep the
    # function-local EAP Continue so npm/vite warnings do not abort a
    # successful build and the real exit code is checked below.
    $ErrorActionPreference = 'Continue'
    Push-Location -LiteralPath $WorkDir
    try {
        & $Npm @NpmArgs 2>&1 | ForEach-Object { Write-Host $_ }
        $code = $LASTEXITCODE
    } finally {
        Pop-Location
    }
    if ($code -ne 0) {
        Fail ("npm {0} 失敗，exit={1}" -f ($NpmArgs -join ' '), $code)
    }
}

$failed = $false
$staging = $null
$result = $null
$srcPath = $null
$srcType = $null
$srcSha = $null
$srcSize = [int64]0
$tarTempCopy = $null

try {
    # ---------- 1. 路徑驗證 ----------
    $rootPath = Get-NormalizedPath $Root
    $rootDrive = [System.IO.Path]::GetPathRoot($rootPath).TrimEnd('\').ToUpperInvariant()
    if ($rootDrive -eq 'C:') { Fail 'Root 不可在 C:（本專案不使用 C:）。' }

    if ([string]::IsNullOrWhiteSpace($Target)) {
        $targetPath = Join-Path $rootPath 'app'
    } else {
        $targetPath = Get-NormalizedPath $Target
    }
    if (-not (Test-IsUnderPath -Child $targetPath -Parent $rootPath)) {
        Fail ("Target 必須位於 Root 之下且不等於 Root：Target={0} Root={1}" -f $targetPath, $rootPath)
    }
    $targetDrive = [System.IO.Path]::GetPathRoot($targetPath).TrimEnd('\').ToUpperInvariant()
    if ($targetDrive -eq 'C:') { Fail 'Target 不可在 C:。' }

    # 來源：目錄或封存檔
    $srcResolved = (Resolve-Path -LiteralPath $Source -ErrorAction Stop).ProviderPath
    $srcPath = Get-NormalizedPath $srcResolved
    if (Test-IsUnderPath -Child $srcPath -Parent $targetPath) {
        Fail 'Source 不可位於 Target 之內（更新時會清除 Target 舊檔）。'
    }
    if (Test-Path -LiteralPath $srcPath -PathType Container) {
        $srcType = 'directory'
    } elseif (Test-Path -LiteralPath $srcPath -PathType Leaf) {
        $ext = [System.IO.Path]::GetExtension($srcPath).ToLowerInvariant()
        if ($ext -eq '.zip') {
            $srcType = 'zip'
        } elseif ($ext -in @('.tar', '.tgz', '.gz', '.bz2', '.xz')) {
            $srcType = 'tar'
        } else {
            Fail ("不支援的來源副檔名：{0}（支援 .zip/.tar/.tar.gz/.tgz 或目錄）" -f $ext)
        }
        $srcSha = Get-Sha256 $srcPath
        $srcSize = (Get-Item -LiteralPath $srcPath).Length
    } else {
        Fail ("找不到來源：{0}" -f $Source)
    }

    # ---------- 2. dot-source env.ps1 ----------
    if ([string]::IsNullOrWhiteSpace($EnvScript)) {
        $candidates = @(
            (Join-Path $rootPath 'scripts\windows\env.ps1')
        )
        if ($PSScriptRoot) { $candidates += (Join-Path $PSScriptRoot 'env.ps1') }
        foreach ($c in $candidates) {
            if (Test-Path -LiteralPath $c -PathType Leaf) { $EnvScript = $c; break }
        }
    }
    if ([string]::IsNullOrWhiteSpace($EnvScript) -or -not (Test-Path -LiteralPath $EnvScript -PathType Leaf)) {
        Fail ("找不到 env.ps1（預設 {0}\scripts\windows\env.ps1，可用 -EnvScript 指定）。" -f $rootPath)
    }
    $envScriptPath = (Resolve-Path -LiteralPath $EnvScript).ProviderPath
    Write-Step ("dot-source env: {0}" -f $envScriptPath)
    . $envScriptPath -Root $rootPath -Quiet
    if (-not $env:TMP -or -not ([System.IO.Path]::GetFullPath($env:TMP)).StartsWith($rootPath, [System.StringComparison]::OrdinalIgnoreCase)) {
        Fail ("env 未生效：TMP={0} 未指向 {1}" -f $env:TMP, $rootPath)
    }

    # ---------- 3. 準備目錄與暫存 ----------
    $tempDir = Join-Path $rootPath 'temp'
    if (-not (Test-Path -LiteralPath $tempDir -PathType Container)) {
        New-Item -ItemType Directory -Path $tempDir -Force | Out-Null
    }
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $suffix = [System.Guid]::NewGuid().ToString('N').Substring(0, 8)
    $staging = Join-Path $tempDir ("deploy-app-{0}-{1}" -f $stamp, $suffix)
    New-Item -ItemType Directory -Path $staging -Force | Out-Null
    Write-Step ("staging: {0}" -f $staging)

    # ---------- 4. 解壓／複製到 staging ----------
    switch ($srcType) {
        'directory' {
            $robo = Get-Command robocopy.exe -ErrorAction SilentlyContinue
            if ($robo) {
                $roboArgs = @($srcPath, $staging, '/E', '/COPY:DAT', '/R:1', '/W:1', '/NFL', '/NDL', '/NJH', '/NJS', '/NP')
                & $robo.Source @roboArgs | Out-Null
                if ($LASTEXITCODE -ge 8) { Fail ("robocopy 複製目錄失敗，exit={0}" -f $LASTEXITCODE) }
            } else {
                Get-ChildItem -LiteralPath $srcPath -Force | ForEach-Object {
                    Copy-Item -LiteralPath $_.FullName -Destination $staging -Recurse -Force
                }
            }
        }
        'zip' {
            Expand-Archive -LiteralPath $srcPath -DestinationPath $staging -Force
        }
        'tar' {
            $tarExe = Join-Path $env:SystemRoot 'System32\tar.exe'
            if (-not (Test-Path -LiteralPath $tarExe -PathType Leaf)) { $tarExe = 'tar.exe' }
            # Windows bsdtar 對含中文（非 ANSI）的絕對路徑參數會失敗；改成 Push-Location 到 <tela-root>\temp
            # 後只傳 ASCII 相對檔名與 ASCII staging 目錄名（子行程繼承 PowerShell 設定的工作目錄）。
            $tempPrefix = (Join-Path $rootPath 'temp').TrimEnd('\') + '\'
            $tarWorkName = $null
            if ($srcPath.StartsWith($tempPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
                $candidate = $srcPath.Substring($tempPrefix.Length)
                if ($candidate -notmatch '[\\]' -and $candidate -notmatch '[^\x20-\x7E]') {
                    $tarWorkName = $candidate
                }
            }
            if (-not $tarWorkName) {
                $lower = $srcPath.ToLowerInvariant()
                $suffixExt = '.tar'
                foreach ($pair in @(@('.tar.gz', '.tar.gz'), @('.tar.bz2', '.tar.bz2'), @('.tar.xz', '.tar.xz'), @('.tgz', '.tgz'), @('.tar', '.tar'))) {
                    if ($lower.EndsWith($pair[0])) { $suffixExt = $pair[1]; break }
                }
                $tarWorkName = "deploy-src-{0}{1}" -f $suffix, $suffixExt
                $tarTempCopy = Join-Path $tempDir $tarWorkName
                Copy-Item -LiteralPath $srcPath -Destination $tarTempCopy -Force
            }
            $stagingName = Split-Path -Leaf $staging
            Push-Location -LiteralPath $tempDir
            try {
                & $tarExe -xf $tarWorkName -C $stagingName
                $tarExit = $LASTEXITCODE
            } finally {
                Pop-Location
                if ($tarTempCopy -and (Test-Path -LiteralPath $tarTempCopy)) {
                    Remove-Item -LiteralPath $tarTempCopy -Force -ErrorAction SilentlyContinue
                }
            }
            if ($tarExit -ne 0) { Fail ("tar 解壓失敗，exit={0}" -f $tarExit) }
        }
    }

    $stats = Get-TreeStats $staging
    if ($stats.FileCount -le 0) { Fail '來源解壓後沒有任何檔案。' }
    Write-Step ("解壓完成：{0} 個檔案、{1:N0} bytes" -f $stats.FileCount, $stats.TotalBytes)

    # 確認解壓結果沒有跳出 staging（基本路徑穿越檢查）
    $stagingFull = (Get-NormalizedPath $staging)
    foreach ($f in (Get-ChildItem -LiteralPath $staging -Recurse -Force)) {
        $fp = Get-NormalizedPath $f.FullName
        if (-not ($fp.Equals($stagingFull, [System.StringComparison]::OrdinalIgnoreCase) -or $fp.StartsWith($stagingFull + '\', [System.StringComparison]::OrdinalIgnoreCase))) {
            Fail ("解壓結果有路徑穿越：{0}" -f $fp)
        }
    }

    if (-not $SkipLayoutCheck -and -not [string]::IsNullOrWhiteSpace($RequireMarker)) {
        $marker = Join-Path $staging $RequireMarker
        if (-not (Test-Path -LiteralPath $marker -PathType Leaf)) {
            Fail ("來源缺少必要檔案 {0}（可用 -SkipLayoutCheck 停用檢查）。" -f $RequireMarker)
        }
    }

    # staging 不應自帶要保留的目錄（例如 .venv）
    foreach ($p in $Preserve) {
        $sp = Join-Path $staging $p
        if (Test-Path -LiteralPath $sp) {
            Write-Output ("[deploy-app] WARN: 來源包含保留項目 {0}，將忽略來源版本、保留 Target 既有內容。" -f $p)
            Remove-Item -LiteralPath $sp -Recurse -Force
        }
    }

    $topLevel = @(Get-ChildItem -LiteralPath $staging -Force | ForEach-Object { $_.Name } | Sort-Object)

    $frontendBuild = [ordered]@{
        requested    = [bool]$BuildFrontend
        built        = $false
        dist         = $null
        index_sha256 = $null
        file_count   = 0
        total_bytes  = 0
    }

    # ---------- 5. 更新 Target ----------
    $preservedExisting = @()
    $removedCount = 0
    $existing = @(Get-ChildItem -LiteralPath $targetPath -Force -ErrorAction SilentlyContinue)
    $toRemove = @($existing | Where-Object { $Preserve -notcontains $_.Name })
    $preservedExisting = @($existing | Where-Object { $Preserve -contains $_.Name } | ForEach-Object { $_.Name } | Sort-Object)
    $updateDesc = "更新原始碼（移除 {0} 個舊項目、移入 {1} 個頂層項目；保留 {2}）" -f $toRemove.Count, $topLevel.Count, ($(if ($preservedExisting) { $preservedExisting -join ', ' } else { '無' }))

    $proceed = $false
    if ($planOnly) {
        Write-Output ("WhatIf: 將在 {0} {1}" -f $targetPath, $updateDesc)
        if ($BuildFrontend) {
            Write-Output ("WhatIf: 將先在 staging\frontend 執行 npm ci／npm run build 並確認 dist\index.html（失敗則不動 {0}）" -f $targetPath)
        }
    } elseif ($PSCmdlet.ShouldProcess($targetPath, $updateDesc)) {
        $proceed = $true
    }
    if (-not $proceed) {
        Write-Step 'WhatIf／未確認：未修改 Target。'
        return
    }

    # 先在前端 staging 建置，成功才替換 Target；失敗時 Target 保持原狀
    # （舊 dist 與 deploy.json 不會被破壞）。
    if ($BuildFrontend) {
        $stagingFrontend = Join-Path $staging 'frontend'
        $packageJson = Join-Path $stagingFrontend 'package.json'
        if (-not (Test-Path -LiteralPath $packageJson -PathType Leaf)) {
            Fail ("找不到前端 package.json：{0}" -f $packageJson)
        }
        $npm = Resolve-NpmCommand $rootPath
        if (-not $npm) {
            Fail '找不到 npm（請確認 <Root>\tools\node\npm.cmd 或 PATH；可先 dot-source env.ps1）。'
        }
        Write-Step ("建置前端（staging）：{0}" -f $stagingFrontend)
        Invoke-Npm -Npm $npm -NpmArgs @('ci', '--no-audit', '--no-fund') -WorkDir $stagingFrontend
        Invoke-Npm -Npm $npm -NpmArgs @('run', 'build') -WorkDir $stagingFrontend
        $stagingDist = Join-Path $stagingFrontend 'dist'
        $stagingDistIndex = Join-Path $stagingDist 'index.html'
        if (-not (Test-Path -LiteralPath $stagingDistIndex -PathType Leaf)) {
            Fail ("前端建置後缺少 {0}" -f $stagingDistIndex)
        }
        $distStats = Get-TreeStats $stagingDist
        $frontendBuild = [ordered]@{
            requested    = $true
            built        = $true
            dist         = (Join-Path $targetPath 'frontend\dist')
            index_sha256 = (Get-Sha256 $stagingDistIndex)
            file_count   = $distStats.FileCount
            total_bytes  = $distStats.TotalBytes
        }
        Write-Step ("前端建置完成：{0} 個檔案、{1:N0} bytes（{2}）" -f $distStats.FileCount, $distStats.TotalBytes, $stagingDist)
        $stagingNodeModules = Join-Path $stagingFrontend 'node_modules'
        if (Test-Path -LiteralPath $stagingNodeModules) {
            Remove-Item -LiteralPath $stagingNodeModules -Recurse -Force
        }
    } else {
        $stagingDistIndex = Join-Path $staging 'frontend\dist\index.html'
        if (-not (Test-Path -LiteralPath $stagingDistIndex -PathType Leaf)) {
            $oldDistIndex = Join-Path $targetPath 'frontend\dist\index.html'
            if (Test-Path -LiteralPath $oldDistIndex -PathType Leaf) {
                Write-Output '[deploy-app] WARN: 未指定 -BuildFrontend 且來源不含 frontend\dist；Target 既有 frontend\dist 將被移除，部署後 GET / 會回 503 frontend_not_built。'
            } else {
                Write-Output '[deploy-app] WARN: 來源不含 frontend\dist 且未指定 -BuildFrontend；部署後 GET / 將回 503 frontend_not_built。'
            }
        }
    }

    if (-not (Test-Path -LiteralPath $targetPath -PathType Container)) {
        New-Item -ItemType Directory -Path $targetPath -Force | Out-Null
    }
    foreach ($item in $toRemove) {
        Remove-Item -LiteralPath $item.FullName -Recurse -Force
        $removedCount++
    }
    foreach ($name in $topLevel) {
        $from = Join-Path $staging $name
        $to = Join-Path $targetPath $name
        try {
            Move-Item -LiteralPath $from -Destination $to -Force
        } catch {
            # 跨磁碟區或搬移失敗時退回複製
            Copy-Item -LiteralPath $from -Destination $to -Recurse -Force
            Remove-Item -LiteralPath $from -Recurse -Force
        }
    }

    # ---------- 6. 寫 deploy.json ----------
    $nowUtc = (Get-Date).ToUniversalTime()
    $deploy = [ordered]@{
        schema_version   = 1
        app              = 'tela-studio'
        root             = $rootPath
        target           = $targetPath
        branch           = $Branch
        commit_sha       = $CommitSha
        deployed_at      = $nowUtc.ToString('yyyy-MM-ddTHH:mm:ssZ')
        deployed_at_local = (Get-Date).ToString('yyyy-MM-ddTHH:mm:ssK')
        source           = [ordered]@{
            path       = $srcPath
            name       = [System.IO.Path]::GetFileName($srcPath)
            type       = $srcType
            sha256     = $srcSha
            size_bytes = $srcSize
        }
        source_type      = $srcType
        source_path      = $srcPath
        source_sha256    = $srcSha
        file_count       = $stats.FileCount
        total_bytes      = $stats.TotalBytes
        top_level        = $topLevel
        preserved        = $preservedExisting
        preserved_policy = @($Preserve)
        frontend         = $frontendBuild
        host             = $env:COMPUTERNAME
        user             = $env:USERNAME
        deploy_script    = $PSCommandPath
    }
    $json = $deploy | ConvertTo-Json -Depth 6
    $deployFile = Join-Path $targetPath 'deploy.json'
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($deployFile, $json + [Environment]::NewLine, $utf8NoBom)
    $result = [pscustomobject]@{
        Target         = $targetPath
        Branch         = $Branch
        CommitSha      = $CommitSha
        DeployedAt     = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
        Source         = $srcPath
        SourceType     = $srcType
        SourceSha256   = $srcSha
        FileCount      = $stats.FileCount
        TotalBytes     = $stats.TotalBytes
        RemovedItems   = $removedCount
        Preserved      = $preservedExisting
        TopLevel       = $topLevel
        FrontendBuilt  = [bool]$frontendBuild.built
        DeployJson     = (Join-Path $targetPath 'deploy.json')
    }

    Write-Step '部署完成。'
    Write-Output ("  Target      : {0}" -f $result.Target)
    Write-Output ("  Branch      : {0}" -f $(if ($result.Branch) { $result.Branch } else { '(未指定)' }))
    Write-Output ("  CommitSha   : {0}" -f $(if ($result.CommitSha) { $result.CommitSha } else { '(未指定)' }))
    Write-Output ("  Source      : {0} ({1})" -f $result.SourceType, $result.Source)
    if ($result.SourceSha256) { Write-Output ("  SourceSHA256: {0}" -f $result.SourceSha256) }
    Write-Output ("  Files       : {0}（{1:N0} bytes）" -f $result.FileCount, $result.TotalBytes)
    Write-Output ("  Removed     : {0} 個舊項目；Preserved: {1}" -f $result.RemovedItems, $(if ($result.Preserved) { $result.Preserved -join ', ' } else { '無' }))
    Write-Output ("  Frontend    : built={0}" -f $result.FrontendBuilt)
    Write-Output ("  DeployJson  : {0}" -f $result.DeployJson)
}
catch {
    $failed = $true
    [Console]::Error.WriteLine(("{0}" -f $_.Exception.Message))
}
finally {
    if ($staging -and (Test-Path -LiteralPath $staging)) {
        if ($KeepStaging) {
            Write-Output ("[deploy-app] 保留 staging：{0}" -f $staging)
        } else {
            try { Remove-Item -LiteralPath $staging -Recurse -Force -ErrorAction SilentlyContinue } catch { }
        }
    }
}

if ($failed) { exit 1 }
if ($passThruRequested -and $result) { $result }
exit 0
