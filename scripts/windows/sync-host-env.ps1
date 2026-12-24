<#
.SYNOPSIS
    比對／重導 Tela Studio 的 Windows 主機環境變數（Machine／User 與 env.ps1 的差異）。

.DESCRIPTION
    預設模式 Verify 是**唯讀稽核**：
      - 只 dot-source 本腳本旁的 env.ps1（或 -Root 下的 scripts\windows\env.ps1）
        取得「期望值」；dot-source 只影響目前這個 PowerShell 行程，結束即消失。
      - 讀 Machine／User 環境變數（[Environment]::GetEnvironmentVariable），逐 key 比對
        env.ps1 的 19 個路徑重導 key，輸出 ok／drift／missing 表格（-Json 可輸出純 JSON）。
      - 不呼叫 setx、不呼叫 SetEnvironmentVariable、不改登錄檔、不寫任何檔案
        （除非明確指定 -JsonPath 或 -Mode Apply）。
      - 退出碼：0 = 全部一致；2 = 有 drift／missing（需重導或人工決定）；1 = 腳本錯誤。

    Mode Apply（需明確指定，且**預設不執行**）：
      - 把 19 個路徑 key 寫入 **User** 環境變數（新行程生效；目前行程已被 dot-source 覆寫）；
        寫入前先把舊 User 值備份到 <Root>\logs\host-env\host-env-backup-<stamp>.json。
      - 不會改 Machine 環境變數，除非同時加 -IncludeMachine（需管理員權限）。
      - 可用 -ExcludeKeys TMP,TEMP 排除不想重導的 key（例如 TMP/TEMP 會影響所有以
        the local user 登入的程式與 SSH 工作階段，建議由 owner 決定）。
      - 注意：這會改變 the local user 使用者的全域環境變數，**必須由 owner 明確同意後才可執行**；
        本腳本預設只跑 Verify 模式（未執行 Apply）。
      - 退出碼：0 = 套用後全部一致；2 = 套用後仍有差異；1 = 參數／權限錯誤。

    -RestorePath <backup.json>：讀 Apply 產生的備份 JSON，把 User（及 -IncludeMachine 的
    Machine）值還原；還原前會先把目前值備份成 host-env-pre-restore-<stamp>.json；
    非 env.ps1 的 key 會被略過；未設定（null）的值會刪除該變數。

    Apply／Restore 支援 PowerShell 標準 -WhatIf／-Confirm（SupportsShouldProcess）；
    -WhatIf 只顯示預計動作，不寫備份、不改任何環境變數；非 -WhatIf 時若 -Confirm
    拒絕備份步驟（Apply 備份或 Restore 還原前備份），立即 exit 1 中止，不寫任何 key。

    輸出遮罩：未被 env.ps1 管理的全域 TELA_* 只輸出 key 名、value_set 與 value_length，
    永不輸出原值（名稱含 TOKEN／KEY／SECRET／PASSWORD／PASS／CRED 者另標 sensitive_name）；
    feature env 的 desired／machine／user 值也會對敏感名稱套用 [REDACTED]。

.PARAMETER Root
    專案根目錄，預設 <tela-root>（只用來找 env.ps1 與寫備份檔；Verify 不寫檔）。

.PARAMETER Mode
    Verify（預設，唯讀）或 Apply（寫入 User 環境變數）。

.PARAMETER RestorePath
    由先前 Apply 產生的 host-env-backup-*.json；提供時只執行還原並結束。

.PARAMETER ExcludeKeys
    只在 Apply 生效：不寫入的 env.ps1 key（逗號分隔字串或字串陣列）。

.PARAMETER IncludeMachine
    Apply／Restore 時也處理 Machine 環境變數（需要管理員權限）。

.PARAMETER JsonPath
    把結果 JSON 寫到指定檔案（UTF-8）；Verify 預設不寫任何檔案。

.PARAMETER Json
    只在 stdout 輸出 JSON（不輸出表格）；適合 SSH 遠端稽核。

.PARAMETER Quiet
    不輸出表格（-Json 時自動安靜）。

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File .\sync-host-env.ps1
    powershell -NoProfile -ExecutionPolicy Bypass -File .\sync-host-env.ps1 -Json
    powershell -NoProfile -ExecutionPolicy Bypass -File .\sync-host-env.ps1 -Root '<tela-root>' -ExcludeKeys TMP,TEMP
    # 以上都不改任何系統設定；Apply 需 owner 同意：
    # .\sync-host-env.ps1 -Mode Apply -ExcludeKeys TMP,TEMP
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$Root = $(if ($env:TELA_WORKBENCH_ROOT) { $env:TELA_WORKBENCH_ROOT } else { Join-Path $env:LOCALAPPDATA 'TelaStudio' }),
    [ValidateSet('Verify', 'Apply')]
    [string]$Mode = 'Verify',
    [string]$RestorePath = '',
    [string[]]$ExcludeKeys = @(),
    [switch]$IncludeMachine,
    [string]$JsonPath = '',
    [switch]$Json,
    [switch]$Quiet
)

$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

$scriptCmdlet = $PSCmdlet

function Write-Info {
    param([string]$Message)
    if (-not $Json -and -not $Quiet) { Write-Output $Message }
}

function Test-ShouldProcess {
    param([string]$Target, [string]$Action)
    # With -Json + -WhatIf keep stdout pure JSON: skip silently instead of
    # letting ShouldProcess print "What if" lines into the JSON stream.
    if ($Json -and [bool]$WhatIfPreference) { return $false }
    return $scriptCmdlet.ShouldProcess($Target, $Action)
}

function Flatten-Keys {
    param([string[]]$Values)
    $result = New-Object System.Collections.Generic.List[string]
    foreach ($value in @($Values)) {
        if ($null -eq $value) { continue }
        foreach ($part in ([string]$value -split ',')) {
            $trimmed = $part.Trim()
            if ($trimmed.Length -gt 0) { $result.Add($trimmed) }
        }
    }
    return $result.ToArray()
}

function Protect-EnvValue {
    param([string]$Name, $Value)
    if ($null -eq $Value) { return $null }
    $text = [string]$Value
    if ($text.Length -eq 0) { return '' }
    if ($Name -match '(?i)(TOKEN|KEY|SECRET|PASSWORD|PASS|CRED)') { return '[REDACTED]' }
    return $text
}

function Get-EnvAudit {
    param(
        [System.Collections.Specialized.OrderedDictionary]$Desired,
        [System.Collections.Specialized.OrderedDictionary]$FeatureDesired
    )
    $rows = New-Object System.Collections.Generic.List[object]
    $okCount = 0
    $driftCount = 0
    $missingCount = 0
    foreach ($key in $Desired.Keys) {
        $desiredValue = [string]$Desired[$key]
        $machineValue = [Environment]::GetEnvironmentVariable([string]$key, 'Machine')
        $userValue = [Environment]::GetEnvironmentVariable([string]$key, 'User')
        $effective = $machineValue
        if ($null -ne $userValue -and $userValue -ne '') { $effective = $userValue }
        $status = 'ok'
        if (($null -eq $machineValue -or $machineValue -eq '') -and ($null -eq $userValue -or $userValue -eq '')) {
            $status = 'missing'
            $missingCount++
        }
        elseif (-not [string]::Equals([string]$effective, $desiredValue, [System.StringComparison]::OrdinalIgnoreCase)) {
            $status = 'drift'
            $driftCount++
        }
        else {
            $okCount++
        }
        $rows.Add([pscustomobject][ordered]@{
                key       = [string]$key
                desired   = $desiredValue
                machine   = $machineValue
                user      = $userValue
                effective = $effective
                status    = $status
            })
    }
    $featureRows = New-Object System.Collections.Generic.List[object]
    $known = @{}
    foreach ($key in $Desired.Keys) { $known[([string]$key).ToLowerInvariant()] = $true }
    if ($null -ne $FeatureDesired) {
        foreach ($key in $FeatureDesired.Keys) {
            $name = [string]$key
            $known[$name.ToLowerInvariant()] = $true
            $machineValue = [Environment]::GetEnvironmentVariable($name, 'Machine')
            $userValue = [Environment]::GetEnvironmentVariable($name, 'User')
            $featureRows.Add([pscustomobject][ordered]@{
                    key           = $name
                    desired       = (Protect-EnvValue -Name $name -Value ([string]$FeatureDesired[$key]))
                    machine       = (Protect-EnvValue -Name $name -Value $machineValue)
                    user          = (Protect-EnvValue -Name $name -Value $userValue)
                    desired_set   = ([string]$FeatureDesired[$key]).Length -gt 0
                    machine_set   = ($null -ne $machineValue -and ([string]$machineValue).Length -gt 0)
                    user_set      = ($null -ne $userValue -and ([string]$userValue).Length -gt 0)
                    globally_set  = (($null -ne $machineValue -and $machineValue -ne '') -or ($null -ne $userValue -and $userValue -ne ''))
                })
        }
    }
    $extras = New-Object System.Collections.Generic.List[object]
    foreach ($scope in @('Machine', 'User')) {
        $variables = [Environment]::GetEnvironmentVariables($scope)
        foreach ($name in @($variables.Keys)) {
            $text = [string]$name
            if ($text -match '^TELA_' -and -not $known.ContainsKey($text.ToLowerInvariant())) {
                $rawValue = $variables[$name]
                $rawText = ''
                if ($null -ne $rawValue) { $rawText = [string]$rawValue }
                $extras.Add([pscustomobject][ordered]@{
                        scope          = $scope
                        key            = $text
                        value_set      = ($rawText.Length -gt 0)
                        value_length   = $rawText.Length
                        sensitive_name = [bool]($text -match '(?i)(TOKEN|KEY|SECRET|PASSWORD|PASS|CRED)')
                    })
            }
        }
    }
    $pathEntries = @()
    foreach ($scope in @('Machine', 'User')) {
        $raw = [Environment]::GetEnvironmentVariable('Path', $scope)
        if ($null -ne $raw) {
            foreach ($entry in @(([string]$raw) -split ';')) {
                $trimmed = $entry.Trim()
                if ($trimmed.Length -eq 0) { continue }
                if ($trimmed -match '^[Cc]:\\') {
                    $pathEntries += [pscustomobject][ordered]@{ scope = $scope; entry = $trimmed }
                }
            }
        }
    }
    return [pscustomobject][ordered]@{
        rows                        = $rows.ToArray()
        feature_env                 = $featureRows.ToArray()
        extra_global_tela_keys      = $extras.ToArray()
        path_c_entries              = $pathEntries
        summary                     = [ordered]@{
            total_keys                  = $rows.Count
            ok                          = $okCount
            drift                       = $driftCount
            missing                     = $missingCount
            extra_global_tela_keys      = $extras.Count
            feature_env_globally_set    = @($featureRows | Where-Object { $_.globally_set }).Count
            path_c_entries              = $pathEntries.Count
        }
    }
}

# --- locate env.ps1 (next to this script first, then <Root>\scripts\windows) ---
$scriptEnv = Join-Path $PSScriptRoot 'env.ps1'
$rootEnv = Join-Path $Root 'scripts\windows\env.ps1'
$envScript = $null
if (Test-Path -LiteralPath $scriptEnv -PathType Leaf) { $envScript = $scriptEnv }
elseif (Test-Path -LiteralPath $rootEnv -PathType Leaf) { $envScript = $rootEnv }
if ($null -eq $envScript) {
    Write-Output ('[FAIL] 找不到 env.ps1（嘗試過 {0} 與 {1}）' -f $scriptEnv, $rootEnv)
    exit 1
}

# Dot-sourcing env.ps1 only sets process-local variables (never Machine/User).
# Disable WhatIf while dot-sourcing so env.ps1's process-local Set-Item calls
# really populate $desired and do not print WhatIf noise (our own ShouldProcess
# guards below still honor the caller's -WhatIf/-Confirm).
$savedWhatIfPreference = $WhatIfPreference
$WhatIfPreference = $false
$desired = $null
try {
    $desired = . $envScript -Root $Root -Quiet -PassThru
}
catch {
    Write-Output ('[FAIL] dot-source env.ps1 失敗: {0}' -f $_.Exception.Message)
    exit 1
}
finally {
    $WhatIfPreference = $savedWhatIfPreference
}
if ($null -eq $desired -or $desired.Count -eq 0) {
    Write-Output '[FAIL] env.ps1 沒有回傳期望值對照表'
    exit 1
}
$featureDesired = $null
if ($null -ne $global:TelaWorkbenchFeatureEnv) {
    $featureDesired = $global:TelaWorkbenchFeatureEnv
}
$pathKeys = @($desired.Keys)
$excludeList = Flatten-Keys -Values $ExcludeKeys

# --- restore-only mode ---------------------------------------------------------
$whatIfSkipped = New-Object System.Collections.Generic.List[string]
if ($RestorePath -ne '') {
    if ($Mode -eq 'Apply') {
        Write-Output '[FAIL] -RestorePath 不能與 -Mode Apply 同時使用'
        exit 1
    }
    if (-not (Test-Path -LiteralPath $RestorePath -PathType Leaf)) {
        Write-Output ('[FAIL] 找不到備份檔: {0}' -f $RestorePath)
        exit 1
    }
    try {
        $backupDoc = Get-Content -LiteralPath $RestorePath -Raw -Encoding UTF8 | ConvertFrom-Json
    }
    catch {
        Write-Output ('[FAIL] 備份檔解析失敗: {0}' -f $_.Exception.Message)
        exit 1
    }
    if ($backupDoc.schema -ne 'tela-host-env-backup/1') {
        Write-Output '[FAIL] 備份檔 schema 不符（需要 tela-host-env-backup/1）'
        exit 1
    }
    $allowed = @{}
    foreach ($key in $pathKeys) { $allowed[([string]$key).ToLowerInvariant()] = $true }
    $isAdmin = $false
    try {
        $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
        $principal = New-Object Security.Principal.WindowsPrincipal($identity)
        $isAdmin = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    }
    catch { $isAdmin = $false }
    if ($IncludeMachine -and -not $isAdmin) {
        Write-Output '[FAIL] -IncludeMachine 還原 Machine 環境變數需要管理員權限；未做任何修改'
        exit 1
    }
    $userValues = @{}
    $machineValues = @{}
    $restoreUserKeys = @()
    $restoreMachineKeys = @()
    if ($null -ne $backupDoc.user_env) {
        foreach ($prop in $backupDoc.user_env.PSObject.Properties) {
            if ($allowed.ContainsKey($prop.Name.ToLowerInvariant())) {
                $restoreUserKeys += $prop.Name
                $userValues[$prop.Name] = $prop.Value
            }
            else {
                Write-Info ('[WARN] 略過非 env.ps1 key: {0}' -f $prop.Name)
            }
        }
    }
    if ($IncludeMachine -and $null -ne $backupDoc.machine_env) {
        foreach ($prop in $backupDoc.machine_env.PSObject.Properties) {
            if ($allowed.ContainsKey($prop.Name.ToLowerInvariant())) {
                $restoreMachineKeys += $prop.Name
                $machineValues[$prop.Name] = $prop.Value
            }
        }
    }
    # Pre-restore backup of the *current* values so a wrong restore file can be undone.
    $preBackupDir = Join-Path $Root 'logs\host-env'
    $restoreStamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $preBackupPath = Join-Path $preBackupDir ('host-env-pre-restore-' + $restoreStamp + '.json')
    $preBackup = [ordered]@{
        schema        = 'tela-host-env-backup/1'
        kind          = 'pre-restore'
        created_at    = (Get-Date).ToString('o')
        source_backup = $RestorePath
        root          = $Root
        host          = $env:COMPUTERNAME
        user          = $env:USERNAME
        keys          = @($restoreUserKeys + $restoreMachineKeys)
        user_env      = [ordered]@{}
        machine_env   = [ordered]@{}
    }
    foreach ($key in $restoreUserKeys) {
        $preBackup.user_env[$key] = [Environment]::GetEnvironmentVariable($key, 'User')
    }
    foreach ($key in $restoreMachineKeys) {
        $preBackup.machine_env[$key] = [Environment]::GetEnvironmentVariable($key, 'Machine')
    }
    if (Test-ShouldProcess -Target $preBackupPath -Action 'Write pre-restore backup of current values') {
        try {
            if (-not (Test-Path -LiteralPath $preBackupDir -PathType Container)) {
                New-Item -ItemType Directory -Force -Path $preBackupDir | Out-Null
            }
            $preBackup | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $preBackupPath -Encoding UTF8
        }
        catch {
            Write-Output ('[FAIL] 無法寫入還原前備份檔，未做任何修改: {0}' -f $_.Exception.Message)
            exit 1
        }
        Write-Info ('已備份目前值到 {0}' -f $preBackupPath)
    }
    else {
        if (-not [bool]$WhatIfPreference) {
            Write-Output '[FAIL] 還原前備份步驟被拒絕（-Confirm），未還原任何環境變數'
            exit 1
        }
        $whatIfSkipped.Add('backup:' + $preBackupPath)
    }
    $restored = New-Object System.Collections.Generic.List[string]
    foreach ($key in $restoreUserKeys) {
        if (-not (Test-ShouldProcess -Target ('User:' + $key) -Action 'Restore environment variable')) {
            $whatIfSkipped.Add('User:' + $key)
            continue
        }
        if ($null -eq $userValues[$key]) {
            [Environment]::SetEnvironmentVariable($key, $null, 'User')
        }
        else {
            [Environment]::SetEnvironmentVariable($key, [string]$userValues[$key], 'User')
        }
        $restored.Add($key)
    }
    foreach ($key in $restoreMachineKeys) {
        if (-not (Test-ShouldProcess -Target ('Machine:' + $key) -Action 'Restore environment variable')) {
            $whatIfSkipped.Add('Machine:' + $key)
            continue
        }
        if ($null -eq $machineValues[$key]) {
            [Environment]::SetEnvironmentVariable($key, $null, 'Machine')
        }
        else {
            [Environment]::SetEnvironmentVariable($key, [string]$machineValues[$key], 'Machine')
        }
        $restored.Add('Machine:' + $key)
    }
    if ([bool]$WhatIfPreference) {
        Write-Output ('WhatIf：未修改任何環境變數、未寫備份；預計還原 {0} 項（略過 {1} 項）' -f (@($restoreUserKeys).Count + @($restoreMachineKeys).Count), $whatIfSkipped.Count)
    }
    Write-Output ('已還原 {0} 個環境變數：{1}；還原前備份：{2}' -f $restored.Count, ($restored -join ', '), $preBackupPath)
    exit 0
}

# --- Apply (explicit opt-in only) ---------------------------------------------
$applied = New-Object System.Collections.Generic.List[string]
$backupPath = ''
$applyErrors = New-Object System.Collections.Generic.List[string]
if ($Mode -eq 'Apply') {
    $excludeSet = @{}
    foreach ($key in $excludeList) { $excludeSet[$key.ToLowerInvariant()] = $true }
    $applyKeys = @()
    foreach ($key in $pathKeys) {
        if (-not $excludeSet.ContainsKey(([string]$key).ToLowerInvariant())) { $applyKeys += [string]$key }
    }
    $isAdmin = $false
    try {
        $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
        $principal = New-Object Security.Principal.WindowsPrincipal($identity)
        $isAdmin = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    }
    catch { $isAdmin = $false }
    if ($IncludeMachine -and -not $isAdmin) {
        Write-Output '[FAIL] -IncludeMachine 需要管理員權限；未做任何修改'
        exit 1
    }
    if ($applyKeys.Count -eq 0) {
        Write-Output '[FAIL] -ExcludeKeys 排除了全部 key，沒有可套用的項目'
        exit 1
    }
    $backupDir = Join-Path $Root 'logs\host-env'
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $backupPath = Join-Path $backupDir ('host-env-backup-' + $stamp + '.json')
    $backup = [ordered]@{
        schema      = 'tela-host-env-backup/1'
        kind        = 'pre-apply'
        created_at  = (Get-Date).ToString('o')
        root        = $Root
        host        = $env:COMPUTERNAME
        user        = $env:USERNAME
        keys        = $applyKeys
        user_env    = [ordered]@{}
        machine_env = [ordered]@{}
    }
    foreach ($key in $applyKeys) {
        $backup.user_env[$key] = [Environment]::GetEnvironmentVariable($key, 'User')
        if ($IncludeMachine) {
            $backup.machine_env[$key] = [Environment]::GetEnvironmentVariable($key, 'Machine')
        }
    }
    if (Test-ShouldProcess -Target $backupPath -Action 'Write backup of current User values') {
        try {
            if (-not (Test-Path -LiteralPath $backupDir -PathType Container)) {
                New-Item -ItemType Directory -Force -Path $backupDir | Out-Null
            }
            $backup | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $backupPath -Encoding UTF8
        }
        catch {
            Write-Output ('[FAIL] 無法寫入備份檔，未做任何修改: {0}' -f $_.Exception.Message)
            exit 1
        }
        Write-Info ('已備份舊 User 值到 {0}' -f $backupPath)
    }
    else {
        if (-not [bool]$WhatIfPreference) {
            Write-Output '[FAIL] 備份步驟被拒絕（-Confirm），未修改任何環境變數'
            exit 1
        }
        $whatIfSkipped.Add('backup:' + $backupPath)
    }
    foreach ($key in $applyKeys) {
        $target = 'User:' + $key
        if (-not (Test-ShouldProcess -Target $target -Action ('Set environment variable to ' + [string]$desired[$key]))) {
            $whatIfSkipped.Add($target)
            continue
        }
        try {
            [Environment]::SetEnvironmentVariable($key, [string]$desired[$key], 'User')
            if ($IncludeMachine) {
                if (Test-ShouldProcess -Target ('Machine:' + $key) -Action ('Set environment variable to ' + [string]$desired[$key])) {
                    [Environment]::SetEnvironmentVariable($key, [string]$desired[$key], 'Machine')
                }
                else {
                    $whatIfSkipped.Add('Machine:' + $key)
                }
            }
            $applied.Add($key)
        }
        catch {
            $applyErrors.Add(('{0}: {1}' -f $key, $_.Exception.Message))
        }
    }
    if ([bool]$WhatIfPreference) {
        Write-Info ('WhatIf：未修改任何環境變數、未寫備份；略過 {0} 項' -f $whatIfSkipped.Count)
    }
    Write-Info ('已套用 {0} 個 key 到 User 環境變數（新行程生效）：{1}' -f $applied.Count, ($applied -join ', '))
    foreach ($errorText in $applyErrors) { Write-Info ('[WARN] 套用失敗 {0}' -f $errorText) }
}

# --- audit (Verify, or post-Apply verification) -------------------------------
$audit = Get-EnvAudit -Desired $desired -FeatureDesired $featureDesired
$summary = $audit.summary
$ok = ($summary.drift -eq 0 -and $summary.missing -eq 0 -and $applyErrors.Count -eq 0)
$result = [ordered]@{
    schema           = 'tela-host-env-audit/1'
    generated_at     = (Get-Date).ToString('o')
    host             = $env:COMPUTERNAME
    user             = $env:USERNAME
    root             = $Root
    mode             = $Mode
    env_script       = $envScript
    read_only        = ($Mode -eq 'Verify')
    ok               = $ok
    summary          = $summary
    path_keys        = $audit.rows
    feature_env      = $audit.feature_env
    extra_global_tela_keys = $audit.extra_global_tela_keys
    path_c_entries   = $audit.path_c_entries
    applied          = $applied.ToArray()
    backup_path      = $backupPath
    apply_errors     = $applyErrors.ToArray()
    what_if          = [bool]$WhatIfPreference
    what_if_skipped  = $whatIfSkipped.ToArray()
    notes            = @(
        'env.ps1 的 19 個路徑 key 仍以 dot-source 注入行程；本稽核只讀 Machine/User。',
        'verify 模式不呼叫 setx / SetEnvironmentVariable，不改 Machine/User，不寫檔（-JsonPath 除外）。',
        'PATH 不在本腳本管理範圍（M0 cleanup 已把專案工具指向 <tela-root>）；path_c_entries 僅資訊性列出 C: 條目。',
        '未被 env.ps1 管理的全域 TELA_* 只輸出 key 名、value_set 與 value_length，永不輸出原值；feature env 值對敏感名稱套用 [REDACTED]。',
        'Apply/Restore 支援 -WhatIf/-Confirm；Restore 前會先寫 host-env-pre-restore-<stamp>.json。'
    )
}

if (-not $Json -and -not $Quiet) {
    Write-Output ('Tela Studio host env audit（{0} 模式，唯讀={1}）host={2} user={3}' -f $Mode, $result.read_only, $result.host, $result.user)
    Write-Output ('env.ps1: {0}' -f $envScript)
    Write-Output ''
    $table = $audit.rows | Format-Table -AutoSize -Property key, status, desired, effective | Out-String -Width 260
    Write-Output $table
    Write-Output ('summary: total={0} ok={1} drift={2} missing={3} extra_TELA_keys={4} feature_env_globally_set={5} C_path_entries={6}' -f $summary.total_keys, $summary.ok, $summary.drift, $summary.missing, $summary.extra_global_tela_keys, $summary.feature_env_globally_set, $summary.path_c_entries)
    if ($summary.extra_global_tela_keys -gt 0) {
        Write-Output '未被 env.ps1 管理的全域 TELA_* key（資訊性）：'
        foreach ($extra in $audit.extra_global_tela_keys) {
            Write-Output ('  [{0}] {1} (set={2}, length={3})' -f $extra.scope, $extra.key, $extra.value_set, $extra.value_length)
        }
    }
    if ($summary.drift -gt 0 -or $summary.missing -gt 0) {
        Write-Output '結論：主機 Machine/User 環境變數與 env.ps1 有差異；未 dot-source env.ps1 的行程會沿用舊值（可能寫 C:/D:/A:）。'
        Write-Output '      重導需 owner 同意後執行：-Mode Apply（寫 User；-ExcludeKeys TMP,TEMP 可保留暫存設定）。'
    }
    else {
        Write-Output '結論：主機 Machine/User 環境變數與 env.ps1 一致。'
    }
}

if ($JsonPath -ne '') {
    # -JsonPath is an explicit report file, not an env change: write it even
    # when -WhatIf is set (Set-Content/New-Item honor $WhatIfPreference).
    $savedJsonWhatIf = $WhatIfPreference
    $WhatIfPreference = $false
    try {
        $jsonDir = Split-Path -Parent $JsonPath
        if ($jsonDir -and -not (Test-Path -LiteralPath $jsonDir -PathType Container)) {
            New-Item -ItemType Directory -Force -Path $jsonDir | Out-Null
        }
        $result | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $JsonPath -Encoding UTF8
        $WhatIfPreference = $savedJsonWhatIf
        Write-Info ('JSON 已寫入 {0}' -f $JsonPath)
    }
    catch {
        $WhatIfPreference = $savedJsonWhatIf
        Write-Output ('[FAIL] 無法寫入 JSON: {0}' -f $_.Exception.Message)
        exit 1
    }
}

if ($Json) {
    $result | ConvertTo-Json -Depth 8 | Write-Output
}

if ($ok) { exit 0 }
exit 2
