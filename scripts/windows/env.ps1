<#
.SYNOPSIS
    定義 Tela Studio 的 <tela-root> 環境變數（只影響目前這個 PowerShell 行程與其子行程）。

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
    這些預設值全部在 C:，所以本腳本一併重導到資料根目錄，並把 COMFYUI_MODELS 設為 off（停用 C: 的唯讀 fallback）。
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
    [string]$Root = $(if ($env:TELA_WORKBENCH_ROOT) { $env:TELA_WORKBENCH_ROOT } else { Join-Path $env:LOCALAPPDATA 'TelaStudio' }),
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

# --- 近期新增功能 env（非路徑重導；與程式預設值一致，僅集中列出便於覆寫） ----
# TELA_LOG_DIR 不在此設定：logging_config 預設 <data_root>\logs（Windows 即
# <tela-root>\logs），保留預設才能讓自訂 TELA_DATA_ROOT（測試／冒煙）寫到自己的 logs。
# TELA_BACKUP_ROOT 也不預設：backup-tela-workbench.ps1 預設 <backup-root>，
# 且備份根目錄不可用時才回退同卷（預設 degraded）；若這裡硬設值會繞過該回退。
$featureMap = [ordered]@{
    'TELA_SERVE_PREFLIGHT'        = '1'
    'TELA_GPU_METRICS'            = 'on'
    'TELA_GPU_METRICS_TIMEOUT'    = '5'
    'TELA_GPU_METRICS_TTL'        = '1.5'
    'TELA_GPU_HISTORY_RETENTION_HOURS' = '24'
    'TELA_GPU_HISTORY_MAX_SAMPLES' = '5000'
    'TELA_GPU_HISTORY_INTERVAL_SEC' = '60'
    'TELA_GPU_HISTORY_MIN_INTERVAL_SEC' = '10'
    'TELA_CSCAN_ALERT_THRESHOLD'  = '0'
    'TELA_LOG_ENABLED'            = 'on'
    'TELA_LOG_LEVEL'              = 'INFO'
    'TELA_LOG_ROTATION'           = 'size'
    'TELA_LOG_MAX_BYTES'          = '10485760'
    'TELA_LOG_BACKUP_COUNT'       = '5'
    'TELA_LOG_RETENTION_DAYS'     = '14'
    'TELA_BACKUP_RETENTION_DAYS'  = '14'
    'TELA_BACKUP_KEEP_MIN'        = '3'
    'TELA_BACKUP_MAX_TOTAL_BYTES' = '2147483648'
    'TORCHINDUCTOR_CACHE_DIR'     = (Join-Root $Root 'cache\torchinductor')
    # 本地 LLM Strata：唯讀本機 Strata state.json 的
    # serving.apiKey（不寫 C:）；模型與翻譯模型由啟動 probe /v1/models 動態發現，
    # 不預設 TELA_STRATA_MODELS／TELA_TRANSLATION_MODEL。
    'TELA_STRATA_STATE_FILE'      = (Join-Path $env:USERPROFILE '.strata\data\state.json')
    # TELA_STRATA_BASE_URL 不預設：程式預設 loopback http://127.0.0.1:8080/v1；
    # 只有顯式設定（例 http://<host>:8080/v1）才走 LAN（明文 HTTP 風險）。
    # TELA_STRATA_THINK 可選：false 關閉 thinking；移除即回模型預設 thinking。
    'TELA_STRATA_THINK'           = 'false'
    'TELA_STRATA_TIMEOUT'         = '60'
}

$featureWarnings = New-Object System.Collections.Generic.List[string]

# Whisper ASR（PR #85 真跑配置）：TELA_WHISPER_CMD 是指令字串模板（不是 JSON argv），
# 只有 ComfyUI .venv 的 python 與部署的 whisper_faster.py 都存在時才設定，避免指到不存在的執行檔。
$whisperRuntime = if ($env:TELA_WHISPER_RUNTIME) { $env:TELA_WHISPER_RUNTIME } else { Join-Path $env:USERPROFILE 'ComfyUI\.venv\Scripts\python.exe' }
$whisperScript = Join-Root $Root 'app\scripts\adapters\whisper_faster.py'
if ((Test-Path -LiteralPath $whisperRuntime -PathType Leaf) -and (Test-Path -LiteralPath $whisperScript -PathType Leaf)) {
    $featureMap['TELA_WHISPER_CMD'] = '"' + $whisperRuntime + '" "' + $whisperScript + '" --model small.en --audio {audio}'
    $featureMap['TELA_WHISPER_TIMEOUT'] = '300'
}
else {
    $featureWarnings.Add(('TELA_WHISPER_CMD 未設定（缺少 ComfyUI runtime 或 {0}）' -f $whisperScript))
}

# Voice clone（Qwen3-TTS Base）：JSON argv 字串；參考逐字稿由每次 POST /voices/{id}/clone
# 的 ref_text 帶入（不要在此設全域 TELA_QWEN_TTS_CLONE_REF_TEXT，裸 env 會被忽略）。
$cloneRuntime = if ($env:TELA_VOICE_CLONE_RUNTIME) { $env:TELA_VOICE_CLONE_RUNTIME } else { Join-Path $env:USERPROFILE 'ComfyUI\custom_nodes\tts_audio_suite\runtimes\shared_legacy_t4\Scripts\python.exe' }
$cloneScript = Join-Root $Root 'app\scripts\adapters\qwen3_tts_local.py'
if ((Test-Path -LiteralPath $cloneRuntime -PathType Leaf) -and (Test-Path -LiteralPath $cloneScript -PathType Leaf)) {
    $cloneArgv = @($cloneRuntime, $cloneScript, '--out-path', '{out_path}', '--capability', 'voice_clone') | ConvertTo-Json -Compress
    $featureMap['TELA_VOICE_CLONE_ADAPTER_MODE'] = 'command'
    $featureMap['TELA_VOICE_CLONE_CMD'] = $cloneArgv
    $featureMap['TELA_VOICE_CLONE_CMD_TIMEOUT'] = '900'
    $featureMap['TELA_VOICE_CLONE_PROVIDER'] = 'command-qwen3-tts-clone'
    $featureMap['TELA_VOICE_CLONE_MODEL'] = 'qwen3-tts-1.7b-base'
    $featureMap['TELA_QWEN_TTS_CLONE_TEXT'] = "Hello! I'm Ollie. Let's learn some English together today!"
}
else {
    $featureWarnings.Add(('TELA_VOICE_CLONE_CMD 未設定（缺少 ComfyUI runtime 或 {0}）' -f $cloneScript))
}

foreach ($key in $featureMap.Keys) {
    Set-Item -Path ('Env:' + $key) -Value ([string]$featureMap[$key])
}
$global:TelaWorkbenchFeatureEnv = $featureMap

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
    Write-Output ("近期新增功能 env（{0} 項；TELA_WHISPER_CMD／TELA_VOICE_CLONE_* 依 S: runtime 與部署腳本存在才設定）：" -f $featureMap.Count)
    $featureRows = foreach ($key in $featureMap.Keys) {
        [pscustomobject]@{ Name = $key; Value = [string]$featureMap[$key] }
    }
    $featureRows | Format-Table -AutoSize | Out-String -Width 250 | Write-Output
    foreach ($w in $featureWarnings) { Write-Output ("[WARN] {0}" -f $w) }
}

if ($PassThru) { return $map }
