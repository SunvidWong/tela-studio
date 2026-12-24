<#
.SYNOPSIS
    建立 <tela-root>（Tela Studio MVP）目錄結構；可重複執行（idempotent）。

.DESCRIPTION
    只建立目錄：不改 ACL、不改系統／使用者環境變數、不寫入 C:。
    建立 Tela Studio 在本機工作根目錄下的標準目錄結構。
    已存在的目錄會保留，不會被刪除或覆寫。

.PARAMETER Root
    專案根目錄，預設 <tela-root>。

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File .\setup-p-dirs.ps1
    powershell -NoProfile -ExecutionPolicy Bypass -File .\setup-p-dirs.ps1 -Root '<tela-root>'
#>
[CmdletBinding()]
param(
    [string]$Root = $(if ($env:TELA_WORKBENCH_ROOT) { $env:TELA_WORKBENCH_ROOT } else { Join-Path $env:LOCALAPPDATA 'TelaStudio' })
)

$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

$drive = [System.IO.Path]::GetPathRoot($Root)
if (-not $drive -or -not (Test-Path -LiteralPath $drive)) {
    Write-Output "[FAIL] 找不到磁碟根: $drive（Root=$Root）"
    exit 1
}

# 相對路徑清單；'' 代表 Root 本身。
$relativeDirs = @(
    '',
    # 第八節／第十九節主要目錄
    'app',
    'config',
    'scripts',
    'tools',
    'models',
    'models\ollama',        # OLLAMA_MODELS（migrate-ollama-models.ps1 的目標）
    'models\loras',         # 訓練 Skill／LoRA（promoted）
    'models\h3',            # H3_MODELS / TELA_MODELS（tela 0.5.20 的實際變數）
    'secrets',              # API key／token（ACL 限制；上線前收緊，見 README）
    'cache',
    'cache\pip',            # PIP_CACHE_DIR
    'cache\npm',            # npm_config_cache
    'cache\node-compile-cache',  # NODE_COMPILE_CACHE（Node 24 npm 的編譯快取）
    'cache\hf',             # HF_HOME
    'cache\torch',          # TORCH_HOME
    'cache\cuda',           # CUDA_CACHE_PATH
    'cache\triton',         # TRITON_CACHE_DIR
    'cache\pycache',        # PYTHONPYCACHEPREFIX
    'cache\h3',             # H3_CACHE
    'cache\tela',           # TELA_CACHE（tela 0.5.20）
    'cache\tela\spill',     # TELA_SPILL_DIR（tela 0.5.20）
    'temp',                 # TMP/TEMP
    'logs',
    'projects',
    'projects\tela-output', # TELA_OUTPUT_DIR（tela 未指定 -o 時的預設輸出）
    'library',
    'library\music',
    'library\voices',
    'library\sfx',
    'training',
    'training\datasets',
    'training\runs',
    'training\evals',
    'training\exports'
)

$created = 0
$existed = 0
$failed = 0
$rows = New-Object System.Collections.Generic.List[object]

foreach ($rel in $relativeDirs) {
    if ($rel -eq '') { $path = $Root } else { $path = Join-Path $Root $rel }
    $wasThere = Test-Path -LiteralPath $path -PathType Container
    try {
        if (-not $wasThere) {
            New-Item -ItemType Directory -Force -Path $path -ErrorAction Stop | Out-Null
        }
        $ok = Test-Path -LiteralPath $path -PathType Container
        if (-not $ok) { throw '建立後仍不存在' }
        if ($wasThere) { $status = 'EXISTS'; $existed++ } else { $status = 'CREATED'; $created++ }
    }
    catch {
        $status = 'FAIL'
        $failed++
        Write-Output ("[FAIL] {0} :: {1}" -f $path, $_.Exception.Message)
    }
    $rows.Add([pscustomobject]@{ Status = $status; Path = $path })
}

Write-Output ("Root: {0}" -f $Root)
Write-Output ''
$rows | Format-Table -AutoSize | Out-String -Width 250 | Write-Output
Write-Output ("Summary: total={0} created={1} existed={2} failed={3}" -f $rows.Count, $created, $existed, $failed)

$driveInfo = Get-PSDrive -Name ($drive.TrimEnd('\').TrimEnd(':')) -ErrorAction SilentlyContinue
if ($driveInfo -and $driveInfo.Free) {
    Write-Output ("{0} free: {1} GB" -f $drive.TrimEnd('\'), [math]::Round($driveInfo.Free / 1GB, 2))
}

if ($failed -gt 0) { exit 1 }
exit 0
