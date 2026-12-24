# Tela Studio — Windows PowerShell 輔助腳本

本目錄提供可重複執行（idempotent）的 Windows PowerShell 5.1 腳本，協助在
Windows 工作站上建立專案目錄、集中環境變數、部署封存檔、備份、日誌輪替與
C: 寫入監控。所有路徑皆以 `-Root` 指定；未指定時讀 `TELA_WORKBENCH_ROOT`，
否則預設為 `%LOCALAPPDATA%\TelaStudio`。腳本只影響目前行程與其子行程，
不會修改系統登錄檔或全域環境變數（`sync-host-env.ps1 -Mode Apply` 除外，
需明確 opt-in）。

> 核心原則：專案資料（模型、快取、暫存、輸出、日誌、DB）集中在自訂資料根目錄；
> 系統磁碟 `C:` 只作唯讀來源與 OS 用途。不要把 token／密鑰寫入日誌或提交到 repo。

## 檔案清單

| 腳本 | 用途 |
| --- | --- |
| `setup-p-dirs.ps1` | 在 `-Root` 下建立標準目錄（`app`、`config`、`scripts`、`tools`、`models`、`secrets`、`cache`、`temp`、`logs`、`projects`、`library`、`training`）。只建目錄，不改 ACL。 |
| `env.ps1` | dot-source 後把 `TMP`／`TEMP`、`HF_HOME`、`TORCH_HOME`、`CUDA_CACHE_PATH`、`TRITON_CACHE_DIR`、`PYTHONPYCACHEPREFIX`、`PIP_CACHE_DIR`、`npm_config_cache`、`NODE_COMPILE_CACHE`、`OLLAMA_MODELS`、`H3_MODELS`、`H3_CACHE`、`TELA_OUTPUT_DIR`、`TELA_MODELS`、`TELA_CACHE`、`TELA_SPILL_DIR` 等指向 `-Root`，並設定可選功能 env（log rotation、備份保留、GPU 歷史、Strata 等）。不改系統／使用者環境變數。 |
| `acl-probe.ps1` | 驗證目前使用者對 `secrets`、`temp`、`tools`、`logs` 的讀寫／執行權限、中文與長路徑支援；只探測不改 ACL，不讀 secrets 內容。 |
| `verify-tools.ps1` | 套用 `env.ps1` 後驗證工具版本（python/node/git/ffmpeg/tela/ollama）與 Ollama 模型清單；報告寫 `<Root>\logs\verify-tools.json`。 |
| `zero-c-scan.ps1` | C: 寫入監控：列出 `%USERPROFILE%`、`C:\Windows\Temp` 近 N 小時新／修改檔案並產生 `RESULT_JSON` 機器行；可用 `-Paths` 自訂範圍、`-Baseline`／`-NoBaselineUpdate` 控制 baseline。 |
| `deploy-app.ps1` | 把原始碼封存檔（zip／tar／tar.gz／tgz）或目錄安全部署到 `<Root>\app`：解壓到暫存、驗證、保留 `.venv`、寫 `deploy.json`。參數：`-Source`、`-Target`、`-Root`、`-CommitSha`、`-Branch`、`-Preserve`、`-BuildFrontend`、`-WhatIf`。 |
| `backup-tela-workbench.ps1` | 備份 `<Root>` 關鍵資料（`studio.db` 在線快照、`config`、`secrets`、`skills`、`deploy.json`、模型 manifest；不含模型權重／tools／cache／logs）到 `-BackupRoot`（預設 `TELA_BACKUP_ROOT` 或 `%USERPROFILE%\TelaStudioBackup`）；含保留策略、還原驗證與回執。 |
| `rotate-logs.ps1` | 輪替 `<Root>\logs\ollama\*.log`；`-IncludeDeployLogs` 另處理 `logs\deploy-*` 日誌（過期先歸檔不刪除）；`-WhatIf` 可預演。 |
| `daily-report.ps1` | 每日營運報表 wrapper：dot-source `env.ps1`、呼叫 `python -m app.library.reports --data-root <Root> --day <day> [-Push]`，日誌寫 `<Root>\logs\daily-report\`。 |
| `sync-host-env.ps1` | 主機環境變數稽核：預設 `-Mode Verify` 只讀比對 Machine/User 與 `env.ps1` 期望值；`-Mode Apply`／`-RestorePath` 需明確 opt-in，先備份舊值，敏感 key 只輸出是否存在與長度。 |

## 快速開始

```powershell
Set-Location .\scripts\windows

# 0. 建立資料根目錄（可加 -Root D:\TelaStudio）
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup-p-dirs.ps1

# 1. 套用到目前 PowerShell（子行程繼承）
. .\env.ps1 -Quiet

# 2. 驗證工具與環境
powershell -NoProfile -ExecutionPolicy Bypass -File .\verify-tools.ps1

# 3. C: 寫入 baseline／監控
powershell -NoProfile -ExecutionPolicy Bypass -File .\zero-c-scan.ps1 -Baseline
powershell -NoProfile -ExecutionPolicy Bypass -File .\zero-c-scan.ps1

# 4. 部署封存檔
powershell -NoProfile -ExecutionPolicy Bypass -File .\deploy-app.ps1 -Source <zip|tar|目錄> -CommitSha <sha> -Branch main
```

## 注意事項

* 所有 `.ps1` 以 **UTF-8 with BOM** 儲存（Windows PowerShell 5.1 中文路徑需求）。
* 以 SSH 遠端執行時，建議先把腳本複製到目標機器，再用 `powershell -File` 或
  `-EncodedCommand`（UTF-16LE base64）執行，避免命令列長度與引號問題。
* `env.ps1` 中的 `TELA_WHISPER_RUNTIME`／`TELA_VOICE_CLONE_RUNTIME` 為可選路徑；
  未設定時使用 `%USERPROFILE%\ComfyUI` 下的通用位置，找不到就不啟用對應 adapter。
* 不要把任何 token／密鑰寫入腳本、日誌或 repo。
