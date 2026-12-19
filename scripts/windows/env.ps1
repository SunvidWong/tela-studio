<#
.SYNOPSIS
    定義 Tela Studio 的 P: 環境變數（只影響目前這個 PowerShell 行程與其子行程）。

.DESCRIPTION
    以 dot-source 套用到目前 PowerShell：
        . <tela-root>\scripts\windows\env.ps1

    本腳本「不會」呼叫 setx、不寫 Machine／User 環境變數、不改登錄檔；關掉視窗即失效。
    所有路徑都指向 <tela-root>\...，避免 python／node／pip／npm／HuggingFace／torch／CUDA／triton／Ollama／tela
    把暫存、快取、模型或輸出寫到 C:。

    對應計劃書第十／十一／十九／二十二節要求的變數：
        TMP, TEMP, HF_HOME, TORCH_HOME, CUDA_CACHE_PATH, TRITON_CACHE_DIR, PYTHONPYCACHEPREFIX,
        PIP_CACHE_DIR, npm_config_cache, OLLAMA_MODELS, H3_MODELS, H3_CACHE, TELA_OUTPUT_DIR

    M0 實測 tela 0.5.20 的 `tela --help` 顯示它實際讀的是：
        TELA_MODELS（預設 ~/.tela/models）、TELA_CACHE（預設 ~/.cache/tela）、TELA_SPILL_DIR、
        TELA_OUTPUT_DIR（預設 ~/tela-output）、COMFYUI_MODELS（預設 ~/ComfyUI/models）
    這些預設值全部在 C:，所以本腳本一併重導到 P:，並把 COMFYUI_MODELS 設為 off（停用 C: 的唯讀 fallback）。
    計劃書的 H3_MODELS／H3_CACHE 也保留設定（供工作台與後續引擎 adapter 使用）。

.PARAMETER Root
    專案根目錄，預設 <tela-root>。

.PARAMETER Quiet
    不輸出環境變數對照表。

.PARAMETER PassThru
    輸出 [ordered] 對照表（dot-source 時可用：$map = . .\env.ps1 -Quiet -PassThru）。

.EXAMPLE
    . .\env.ps1
    . .\env.ps1 -Quiet
#>
[CmdletBinding()]
param(
    [string]$Root = '<tela-root>',
    [switch]$Quiet,
    [switch]$PassThru
)

$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'

function Join-Root {
    param([string]$Base, [string]$Child)
    return (Join-Path $Base $Child)
}

$map = [ordered]@{
    'TELA_WORKBENCH_ROOT' = $Root
    'TMP'                 = (Join-Root $Root 'temp')
    'TEMP'                = (Join-Root $Root 'temp')
    'HF_HOME'             = (Join-Root $Root 'cache\hf')
    'TORCH_HOME'          = (Join-Root $Root 'cache\torch')
    'CUDA_CACHE_PATH'     = (Join-Root $Root 'cache\cuda')
    'TRITON_CACHE_DIR'    = (Join-Root $Root 'cache\triton')
    'PYTHONPYCACHEPREFIX' = (Join-Root $Root 'cache\pycache')
    'PIP_CACHE_DIR'       = (Join-Root $Root 'cache\pip')
    'npm_config_cache'    = (Join-Root $Root 'cache\npm')
    'NODE_COMPILE_CACHE'  = (Join-Root $Root 'cache\node-compile-cache')
    'OLLAMA_MODELS'       = (Join-Root $Root 'models\ollama')
    'H3_MODELS'           = (Join-Root $Root 'models\h3')
    'H3_CACHE'            = (Join-Root $Root 'cache\h3')
    'TELA_OUTPUT_DIR'     = (Join-Root $Root 'projects\tela-output')
    # tela 0.5.20 實際讀的變數（計劃書未列，M0 實測補上）
    'TELA_MODELS'         = (Join-Root $Root 'models\h3')
    'TELA_CACHE'          = (Join-Root $Root 'cache\tela')
    'TELA_SPILL_DIR'      = (Join-Root $Root 'cache\tela\spill')
    'COMFYUI_MODELS'      = 'off'
}

$missingDirs = New-Object System.Collections.Generic.List[string]
foreach ($key in $map.Keys) {
    $value = [string]$map[$key]
    Set-Item -Path ('Env:' + $key) -Value $value
    if ($key -ne 'COMFYUI_MODELS') {
        if (-not (Test-Path -LiteralPath $value -PathType Container)) { $missingDirs.Add($value) }
    }
}

# 供其他腳本（verify-tools／acl-probe）檢查期望值用；只是行程內變數。
$global:TelaWorkbenchEnv = $map
$global:TelaWorkbenchRoot = $Root

if (-not $Quiet) {
    Write-Output ("Tela Studio env -> {0}（僅目前 PowerShell 行程，未改系統環境變數）" -f $Root)
    $rows = foreach ($key in $map.Keys) {
        [pscustomobject]@{ Name = $key; Value = [string]$map[$key] }
    }
    $rows | Format-Table -AutoSize | Out-String -Width 250 | Write-Output
    if ($missingDirs.Count -gt 0) {
        Write-Output ("[WARN] 以下目錄不存在，請先執行 setup-p-dirs.ps1：")
        foreach ($d in $missingDirs) { Write-Output ("  - {0}" -f $d) }
    }
}

if ($PassThru) { return $map }
