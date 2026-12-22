# Tela Studio — Windows M0 遷移腳本（<tela-root>）

本目錄是 Tela Studio MVP 第 1 週 **Windows M0** 的遷移與驗證腳本，對應 `docs/tela-h3-development-plan.md`（v4.7）第三、八、十、十一、十九、二十二節。

所有腳本都是 **可重複執行（idempotent）** 的 PowerShell 腳本，設計在 `gpu-host`（127.0.0.1，Windows 11 Pro for Workstations，SSH 使用者 `gpu-host\user`）上以 Windows PowerShell 5.1 執行。

> **核心規則**：專案所有東西都在 `<tela-root>`，不再寫入 `C:`。
> `C:` 只當作 **唯讀來源**（複製既有工具／模型），不刪除、不搬移、不改寫 C: 原有檔案；不改 Windows 系統設定／登錄檔／全域 PATH；不輸出或提交任何密鑰。

---

## 檔案清單

| 腳本 | 用途 |
| --- | --- |
| `setup-p-dirs.ps1` | 建立 `<tela-root>\{app,config,scripts,tools,models,secrets,cache,temp,logs,projects,library,training}` 及子目錄（`models\ollama`、`models\loras`、`models\h3`、`cache\pip`…、`training\{datasets,runs,evals,exports}`、`library\{music,voices,sfx}`）。只建目錄，不改 ACL。 |
| `env.ps1` | 以 dot-source 套用 **19 個** P: 路徑重導行程內環境變數（`TELA_WORKBENCH_ROOT`、`TMP`/`TEMP`、`HF_HOME`、`TORCH_HOME`、`CUDA_CACHE_PATH`、`TRITON_CACHE_DIR`、`PYTHONPYCACHEPREFIX`、`PIP_CACHE_DIR`、`npm_config_cache`、`NODE_COMPILE_CACHE`、`OLLAMA_MODELS`、`H3_MODELS`、`H3_CACHE`、`TELA_OUTPUT_DIR`，及 M0 補上的 `TELA_MODELS`/`TELA_CACHE`/`TELA_SPILL_DIR`/`COMFYUI_MODELS=off`），除 `COMFYUI_MODELS=off` 外全部指向 `<tela-root>\...`；另套用第二段 `$featureMap`（近期新增功能 env，見下方）。**不改系統／使用者環境變數**。 |
| `sync-host-env.ps1` | 可重複執行的**主機環境變數稽核／重導**（2026-12-22 新增；見 `docs/HOST_ENV_REDIRECT.md`）。預設 `-Mode Verify` **只讀**：dot-source `env.ps1`（只影響本行程）取得期望值，讀 Machine/User 逐 key 比對 19 個路徑 key，輸出表格或 `-Json`／`-JsonPath`；列出來自 `env.ps1` 以外的全域 `TELA_*`、feature env 是否被設成全域、PATH 的 C: 條目（資訊性）；**不呼叫 setx／SetEnvironmentVariable、不改 Machine/User、不寫檔**；退出碼 0 一致／2 有 drift 或 missing／1 錯誤。`-Mode Apply`（需明確 opt-in、owner 同意）先備份舊 User 值到 `<Root>\logs\host-env\host-env-backup-<stamp>.json` 再寫入 **User** 環境變數（`-ExcludeKeys TMP,TEMP` 可排除；`-IncludeMachine` 才碰 Machine 且需管理員）；`-RestorePath <backup.json>` 會先寫 `host-env-pre-restore-<stamp>.json` 再還原；Apply／Restore 支援 `-WhatIf`／`-Confirm`（`-WhatIf` 不寫備份、不改環境；非 `-WhatIf` 時 `-Confirm` 拒絕備份步驟即 exit 1 中止、不寫任何 key）；未被 `env.ps1` 管理的全域 `TELA_*` 只輸出 key 名／`value_set`／`value_length`（永不輸出原值，敏感名稱標 `sensitive_name`），feature env 值對敏感名稱套 `[REDACTED]`。gpu-host 只讀稽核（未執行 Apply；`-WhatIf -Json` 驗過 applied=0／skipped=18、stdout 純 JSON）：19 key 中 ok 0／drift 6／missing 13、feature env 27、無全域 `TELA_*`（詳見 `docs/HOST_ENV_REDIRECT.md` §3；PR #107 後續 repo `$featureMap` 為 30 項，該次主機稽核時為 27）。 |
| `rotate-logs.ps1` | 輪替 Ollama launcher 日誌（`<Root>\logs\ollama\*.log`）：`*.log` 大於 `-MaxBytes`（預設 `TELA_LOG_MAX_BYTES` 或 10 MiB）輪替為 `.log.1..N`（`-Keep`，預設 `TELA_LOG_BACKUP_COUNT` 或 5），重新列目錄後清除超過 keep 或早於 `-RetentionDays`（預設 `TELA_LOG_RETENTION_DAYS` 或 14 天）的輪替檔；`-LogDir`、`-IncludeDeployLogs`、`-Quiet`、`-WhatIf`。由 launcher 在啟動 ollama 前呼叫（避免 handle 佔用）：輸出先到 `rotate.out`（非 `*.log`），完成後才附加到 `launcher.log`（避免 cmd 持有 `launcher.log` handle 令其無法輪替）；單檔失敗只 warning、exit 1。**`-IncludeDeployLogs`** 只額外處理 `<Root>\logs\deploy-*\**\*.log` runner 日誌：原檔 mtime 早於 `-DeployRetentionDays`（預設讀 `TELA_DEPLOY_LOG_RETENTION_DAYS`，否則 14；與 `TELA_LOG_RETENTION_DAYS` 分開）→ **先歸檔**搬到 `<Root>\logs\archive\deploy-logs\<相對 logs 路徑>`（同名衝突加 `.1`…）不刪除；其餘 `*.log` ≥ MaxBytes 輪替、輪替檔依 Keep／DeployRetentionDays 清理；只處理 `*.log`／`*.log.N`，`.json`／`.txt`／`.out`／`.err`（除非結尾 `.log`）／`.pid` 不動；不跨 reparse point；跳過 `node_modules`／`.venv`／`venv`／`site-packages`／`__pycache__`／`.git`，深度上限 `-MaxScanDepth`（預設 3）、目錄數上限 `-MaxScanDirs`（預設 200）；**不動**根層 `logs\*.log`（`w2-*.log` 等）、`logs\w*\`（`w4final`／`w5final` 等被 docs 引用的驗證證據）及其他 logs 子目錄。無硬性逾時（launcher 忽略 rotate exit code，變慢只延遲 ollama 啟動）。repo 內建離線冒煙 `scripts/windows/tests/rotate-logs.smoke.ps1`（CI windows-scripts job 執行；gpu-host PS 5.1 **57/57 checks PASS**）。2026-12-22 主機 launcher 已重建（模板含此呼叫）並實測 `deploy dir=… archive_dir=… scopes=1 skipped_dirs=0 … archived=0 warnings=0`。 |
| `migrate-tools.ps1` | 從 C: 以 robocopy **複製** tela、ffmpeg（WinGet Gyan.FFmpeg）、git、Python、Node、Ollama 到 `<tela-root>\tools\{tela,ffmpeg,git,python,node,ollama}`；不刪來源；來源不存在則 `SKIPPED_MISSING`。工具完成後預設呼叫 `migrate-ollama-models.ps1`；可加 `-SkipModels` 跳過。 |
| `migrate-ollama-models.ps1` | 把 `C:\Users\user\.ollama\models` 複製到 `<tela-root>\models\ollama`（robocopy `/Z` 可續傳）；只複製 `models`，不複製 `.ollama\id_ed25519` 等金鑰；複製後解析 manifests 驗證每個 blob 存在且大小相符。`-VerifyOnly` 只驗證不複製。 |
| `acl-probe.ps1` | 驗證目前使用者對 `secrets`、`temp`、`tools`、`logs` 的建立／讀回／刪除測試檔（tools 另測 tela/git 可執行）、列出 ACL 摘要、測試中文空格路徑與 >260 字元長路徑、檢查 `LongPathsEnabled`。**不讀 secrets 內容**、不改 ACL。 |
| `zero-c-scan.ps1` | C: 零寫入守衛掃描：列出 `C:\Users\user`、`C:\Users\user`、`C:\Windows\Temp` 近 N 小時（`-Hours`，預設 24）新／修改檔案，明確排除 OS pagefile/hiberfil/swapfile/MEMORY.DMP/DumpStack.log 與 CrashDumps/Minidump/WER 等。第一次用 `-Baseline` 記錄 baseline，之後每次掃「上次掃描到現在」並更新 baseline。結尾輸出穩定機器行 `RESULT_JSON: {...}`（`verdict/recent/dirs_scanned/files_scanned/errors/elapsed_sec/baseline_updated/mode/since/scanned_at/max_list/truncated`），後端優先解析。 |
| `verify-tools.ps1` | 先 dot-source `env.ps1`，驗證 `env.ps1` 全部 **19 個 key**（除 `COMFYUI_MODELS=off` 外都指向 P:）、P: 工具版本（python/node/git/ffmpeg/ffprobe/tela/ollama）、子行程實際看到的 temp／cache 路徑，以及 Ollama：靜態解析 P: manifests，並啟動一個臨時隔離的 `ollama serve`（127.0.0.1:11499、`OLLAMA_MODELS` 指向 P:）跑 `ollama list`，完成後立即停止。報告存 `<tela-root>\logs\verify-tools.json`。預設不呼叫 11434 上的 Ollama 服務；要檢查可加 `-CheckLegacyService11434`，要跳過臨時 serve 可加 `-SkipOllamaServeCheck`。 |
| `probe-tela.ps1` | tela 0.5.20 能力探測（唯讀 CLI/doctor＋臨時 `tela serve --listen 127.0.0.1:18765`＋binary 字串掃描＋C: 前後比對）；`-ServePort`、`-SkipServe`、`-SkipBinaryScan`、`-SkipRenderPost`、`-UserScan`、`-SkipCSnapshot`；輸出在 `<tela-root>\logs\tela-probe\<timestamp>\` 與 `latest-summary.json`（結果摘要見 `TELA-0.5.20-PROBE.md`）。 |
| `apply-owner-m0-decisions.ps1` | M0 後續收緊（owner 2026-12-19 item 5）：搬 `C:\Users\user\.tela\models` → `<tela-root>\models\h3`（robocopy + symlink 保留 + 全檔 SHA256 manifest，驗證通過才移除 C: 來源）；收緊 `<tela-root>\secrets` ACL（只留 user/SYSTEM/Administrators，block inheritance）；Ollama 切 P:（停止舊 C: process、停用 Startup shortcut、P: `start-tela-ollama.cmd` + 工作排程 `TelaOllama` AtStartup/SYSTEM，11434）；停用指向 C:\Users\user／舊 ComfyUI/tela 的 19 個舊工作排程（保留 XML 備份、不卸載）。可分段：`-SkipModelMove`／`-SkipAcl`／`-SkipOllama`／`-SkipServices`／`-SkipVerify`，可加 `-RunZeroCScan`。 |
| `M0-DECISIONS-REPORT.md` | 上述執行的實際盤點、動作、驗證結果、C: 掃描觀察、待 owner 決策與回溯方式（不含敏感內容）。 |
| `apply-owner-m0-final.ps1` | M0 最終補齊／清理（owner 2026-12-19 item 6）：補齊 H3 text encoder 與 checkpoint/LoRA（P: 自包含、symlink 轉實檔、SHA256 manifest、P: preset）；舊 C: Ollama/tela/ai-film-studio 等資料先備份到 `<archive-root>\c-drive-cleanup-<stamp>` 並驗證（大小＋大檔 SHA256）後才清理；收緊整個 `<tela-root>` ACL（只留 user/SYSTEM/Administrators，secrets 不放大）；停用 cua-driver-serve／NmemMcpGuard-Logon／Parsec Watch／agent-b_*／Redfinger/rf* 等非必要背景任務（備份 XML）；產生 `<tela-root>\config\c-write-allowlist.json`；最終驗證 `tela doctor`、ACL、Ollama 重啟、C: 磁碟。可分段：`-SkipModels`／`-SkipCBackup`／`-SkipCCleanup`／`-SkipAcl`／`-SkipServices`／`-SkipAllowlist`／`-SkipVerify`，可加 `-RunZeroCScan`。 |
| `c-write-allowlist.json` | 上述 allowlist 的 repo 版本（執行時另寫入 `<tela-root>\config\c-write-allowlist.json`）；列出仍會寫 C: 的 OS／桌面程式與允許的 C: 路徑、已停用的背景項目，以及最終收尾（item 17）清理/PATH/背景驗證摘要與保留的 C: 目錄原因。不含密鑰。 |
| `M0-FINAL-REPORT.md` | 上述執行的實際盤點、模型/備份/ACL/服務/allowlist 動作、驗證結果、C: 觀察、回溯與待決策（不含敏感內容）。 |
| `apply-owner-m0-cleanup.ps1` | M0 最終收尾清理（item 17，2026-12-20）：盤點剩餘 C: 舊工具／代理／快取並先 robocopy 備份到 `<archive-root>\c-drive-cleanup-final-<stamp>`（檔數/bytes/≥100MB 大檔 SHA-256 驗證後才刪除 C: 來源）；備份原 Machine/User PATH 後把專案工具 PATH 改指 `<tela-root>\tools\...`（tela/ffmpeg/git/python/node/ollama）並清理舊 C: PATH 條目；確認先前停用的 36 個舊排程仍 Disabled、掃描新殘留服務/Startup/process；更新 allowlist（含 Agent A Agent C runtime）；驗證 where.exe/版本/`tela doctor`/Ollama 3 模型/TelaOllama 重啟/磁碟。可分段：`-SkipInventory`／`-SkipCBackup`／`-SkipCCleanup`／`-SkipPath`／`-SkipBackground`／`-SkipAllowlist`／`-SkipVerify`，可加 `-RunZeroCScan`。 |
| `M0-CLEANUP-REPORT.md` | 上述收尾執行的盤點、備份路徑/manifest、清理清單、PATH 前後與新 session 解析結果、C: free 前後、allowlist/保留項目、回溯方式（不含敏感內容）。 |
| `deploy-app.ps1` | 把原始碼封存檔（zip／tar／tar.gz／tgz）或目錄安全部署到 `<tela-root>\app`：解壓到 `<tela-root>\temp\deploy-app-*`、驗證（`backend\pyproject.toml` marker、無路徑穿越）、保留 `.venv` 更新 `app`、寫 `app\deploy.json`；參數見 `README-deploy.md`（`-Source`、`-Target`、`-Root`、`-CommitSha`、`-Branch`、`-Preserve`、`-WhatIf` 等）。 |
| `README-deploy.md` | `deploy-app.ps1` 的部署說明、封存檔格式與部署後驗證步驟。 |
| `backup-tela-workbench.ps1` | （2026-12-22 起排程 `TelaBackupDaily` 已在 gpu-host 登記並觸發驗證；admin 亦可用 `POST /api/v1/system/backups:run` 背景觸發，見 `docs/OPERATIONS-P-WORKBENCH.md` §9.1／§9.4）每日備份 `<tela-root>` 關鍵資料到 `<backup-root>\<tela-root>\<yyyyMMdd-HHmmss>\`（`studio.db` SQLite 在線快照、`config`／`secrets`／`skills`／`app\deploy.json`／模型 manifest；**不抄** models 權重／tools／cache／logs）：每日一次（`-Force` 可強制）、保留天數 `-RetentionDays`（預設 14，`TELA_BACKUP_RETENTION_DAYS`）＋keep-min `-KeepMin`（預設 3，`TELA_BACKUP_KEEP_MIN`）、總量上限 `-MaxTotalBytes`（預設 2 GiB，`TELA_BACKUP_MAX_TOTAL_BYTES`）、單實例鎖、BackupRoot 防呆（拒盤根／源根及其祖先／子路徑）、ACL 收緊（精確 user／SYSTEM／Administrators）、還原驗證（原地 SHA 比對、只把 studio.db 複製到 3-principal temp 跑 `PRAGMA integrity_check`／quick_check、清理失敗記錄）、回執寫 `logs\backups\backup-<stamp>.json`；`-VerifyOnly` 可只驗證既有備份；B: 不存在回退同卷 `<tela-root>\backups` 並標記 `completed_degraded`（除非 `-AllowLocalFallback`）；`-BackupRoot`／`TELA_BACKUP_ROOT` 可覆寫。排程與還原步驟見 `OPS-BACKUP-GPU-LOGS-REPORT.md`／`docs/OPERATIONS-P-WORKBENCH.md` §9.1。 |
| `daily-report.ps1` | （2026-12-22 起排程 `TelaDailyReport` 已在 gpu-host 登記並觸發 `LastTaskResult=0`，見 `docs/OPERATIONS-P-WORKBENCH.md` §9.5）每日營運報表 wrapper：dot-source `env.ps1`、預設跑昨天 UTC（`-Day YYYY-MM-DD` 可覆寫）、呼叫 `python -m app.library.reports --data-root <Root> --day <day> [-Push]`；code root 優先 `<Root>\app\backend`（若已有 `app\library\reports.py`）否則 fallback `<Root>\ops\daily-report\backend`；日誌寫 `<Root>\logs\daily-report\daily-report-<day>.log`，exit code 沿用 CLI；不會動部署 app（見 `docs/OPS3-CLOSE-OUT-REPORT.md` §1）。 |
| `start-strata-desktop.ps1` | （2026-12-23 新增；排程 `StrataDesktopAutostart`，見 `docs/OPERATIONS-P-WORKBENCH.md` §9.7）冪等啟動 Strata desktop：先 `Get-Process -Name strata-desktop`，已有行程即記錄 skip 並 `exit 0`（不開第二實例）；否則 `Start-Process <local-llm-root>\Strata\strata-desktop.exe`（WorkingDirectory `<local-llm-root>\Strata`）後 `exit 0`，exe 不存在 `exit 1`；日誌 `logs\strata\start-strata-desktop-YYYYMMDD.log`。 |
| `start-strata.ps1` | （2026-12-23 新增；排程 `StrataModelAutoload`，見 `docs/OPERATIONS-P-WORKBENCH.md` §9.7）Strata 模型自動載入（登入後）：等 8081／8080 監聽（`-WaitHostSeconds`，預設 300）→ 讀 `state.json` 的 `serving.apiKey`（`%USERPROFILE%\.strata\data\state.json`，在 gpu-host 為 `C:\Users\user\.strata\data\state.json`）→ `GET /v1/models` 已載入即冪等跳過（不重複 load）→ 已有同模型 running load job（相容頂層 `model`／`args.model`）只等不重送 → 否則 `POST /api/native/operations {"kind":"load","args":{"model":"qwen4-35b-a3b-ultra"}}` → 輪詢 `/v1/models`／`/api/native` job 到 loaded（`-LoadTimeoutSeconds`，預設 900）；exit 0 成功／2 host 逾時／3 state 讀不到 key／4 load 被拒或 job error／5 載入逾時；日誌 `logs\strata\start-strata-YYYYMMDD.log`（不輸出 key）；離線冒煙 `tests/start-strata.smoke.ps1`＋`tests/mock_strata_server.py`。 |
| `register-strata-autostart.ps1` | （2026-12-23 新增）冪等登記／移除兩個持久排程（`-Force` accepted no-op；重跑本身即以 `Register-ScheduledTask -Force` 覆寫）：`StrataDesktopAutostart`（`AtLogOn` `gpu-host\user` +15 s，InteractiveToken／Limited，執行 `start-strata-desktop.ps1`；時限 5 分、重試 3×1 分）與 `StrataModelAutoload`（`AtLogOn` +60 s，執行 `start-strata.ps1`；時限 30 分、重試 3×5 分）；`-TaskUser` 預設 `gpu-host\user`；`-WhatIf` 只輸出設定、`-Unregister` 移除；不啟動／停止任何 Strata 行程。 |
| `DEPLOY-VERIFY-W2.md`／`DEPLOY-VERIFY-FINAL.md` | 各次部署到 gpu-host 後的實際驗證紀錄（ruff／pytest／Job Object smoke／uvicorn smoke／前端 build／C: 掃描）；`DEPLOY-VERIFY-FINAL.md` 以最新節為準。 |
| `REAL-SMOKE-REPORT.md` | W4 真機 smoke：真實 tela 首幀／短片、Ollama `qwen3-vl:8b` chat/vision、Whisper／cancel 修正與主機數字。 |
| `TELA-0.5.20-PROBE.md` | tela 0.5.20 能力探測結果（CLI／doctor／serve 端點／環境變數／模型與 adapter 對齊結論）。 |
| `OPS-BACKUP-GPU-LOGS-REPORT.md` | 本分支 Ops 三件（`GET /system/gpu` 即時指標、每日備份＋還原驗證腳本、backend／engine log rotation）的實作、env、排程、保留策略、還原步驟與 gpu-host 真機冒煙結果。 |

> 註：`apply-owner-m0-decisions.ps1`（item 5）、`apply-owner-m0-final.ps1`（item 6）與 `apply-owner-m0-cleanup.ps1`（item 17 最終收尾）依 owner 授權，是會移除 C: 舊資料（先備份驗證才刪除）／停用舊背景排程／更新 Machine+User PATH 的例外（其餘 M0 腳本仍只唯讀 C:）；詳細結果與回溯見 `M0-DECISIONS-REPORT.md`、`M0-FINAL-REPORT.md`、`M0-CLEANUP-REPORT.md`。

---

## M0 執行步驟（在 gpu-host 上）

腳本隨 repo 放在 `<tela-root>\scripts\windows\`（或從 repo 複製到該目錄）；以下用 PowerShell。若從 Mac 透過 SSH，建議先把整個 `scripts\windows` 目錄 `scp` 到 `<tela-root>\scripts\windows\` 再執行。

```powershell
Set-Location '<tela-root>\scripts\windows'

# 0. 建立 P: 目錄結構（可重複執行）
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup-p-dirs.ps1

# 1. 套用 env（dot-source 到目前 PowerShell；之後的子行程都會繼承）
. .\env.ps1

# 2. 複製工具（tela/ffmpeg/git/python/node/ollama）＋ Ollama 模型
powershell -NoProfile -ExecutionPolicy Bypass -File .\migrate-tools.ps1
#   只搬工具、不搬模型（模型另跑）：加上 -SkipModels
#   只盤點不複製：加上 -DryRun

# 3. 只驗證 Ollama 模型（搬完或中斷後可單獨重跑）
powershell -NoProfile -ExecutionPolicy Bypass -File .\migrate-ollama-models.ps1 -VerifyOnly

# 4. 權限與路徑探測（不讀 secrets 內容）
powershell -NoProfile -ExecutionPolicy Bypass -File .\acl-probe.ps1

# 5. 工具與環境變數驗證（含 P: Ollama 模型清單）
powershell -NoProfile -ExecutionPolicy Bypass -File .\verify-tools.ps1

# 6. C: 零寫入掃描：第一次記錄 baseline，之後用於每日監控
powershell -NoProfile -ExecutionPolicy Bypass -File .\zero-c-scan.ps1 -Baseline
powershell -NoProfile -ExecutionPolicy Bypass -File .\zero-c-scan.ps1            # 之後：掃「上次 baseline 到現在」
#    指定視窗：.\zero-c-scan.ps1 -Hours 24
#    只掃不改 baseline：.\zero-c-scan.ps1 -NoBaselineUpdate

# 7.（選用）tela 0.5.20 能力探測（唯讀 CLI/doctor＋臨時 serve 18765，測完即停）
powershell -NoProfile -ExecutionPolicy Bypass -File .\probe-tela.ps1

# 8.（選用）部署 App 封存檔到 <tela-root>\app（保留 .venv；詳見 README-deploy.md）
powershell -NoProfile -ExecutionPolicy Bypass -File .\deploy-app.ps1 -Source <zip|tar|目錄> -CommitSha <sha> -Branch main
```

> `zero-c-scan.ps1` 掃 `C:\Users\user`（約 127 萬檔）在 `gpu-host` 實測約 **70 秒**（用 `DirectoryInfo.GetFiles()` 一次列舉取得時間／大小；逐檔 `File.GetLastWriteTime` 的版本約 267 秒）。baseline 檔在 `<tela-root>\config\zero-c-scan-baseline.json`。

### 從 Mac 透過 SSH 執行的小技巧

* 遠端 `ssh gpu-host 'powershell ...'` 的 shell 是 cmd.exe，直接塞含中文路徑的長命令容易超過 8191 字元或被引號截斷。
  建議把腳本 `scp` 到 `<tela-root>\scripts\windows\`，再用 **base64（UTF-16LE）** 傳給 `powershell -EncodedCommand`，例如：

  ```sh
  enc=$(python3 -c "import base64;print(base64.b64encode(\"& 'D:\\\\<tela-root>\\\\scripts\\\\windows\\\\verify-tools.ps1'\".encode('utf-16-le')).decode())")
  ssh gpu-host "powershell -NoProfile -ExecutionPolicy Bypass -EncodedCommand $enc"
  ```

* `scp` 到 Windows 時路徑可用正斜線：`scp verify-tools.ps1 'gpu-host:<tela-root>/scripts/windows/verify-tools.ps1'`。
* 以 `ssh gpu-host 'powershell ...'` 跑 `.ps1` 檔時，**檔案必須是 UTF-8 with BOM**（本目錄的 `.ps1` 都已加 BOM）；否則 Windows PowerShell 5.1 會用系統 ANSI（GBK）解讀，中文字串如 `<tela-root>` 會變亂碼而解析失敗。
* `-EncodedCommand` 的輸出若出現 `#< CLIXML`／`<Objs...>`，是 PowerShell 進度串流走 stderr，可用 `$ProgressPreference='SilentlyContinue'` 抑制；本目錄腳本已內建。

---

## 環境變數對照表（`env.ps1`）

| 變數 | 值 | 說明 |
| --- | --- | --- |
| `TELA_WORKBENCH_ROOT` | `<tela-root>` | 專案根目錄（本專案自訂，方便子腳本引用） |
| `TMP` / `TEMP` | `<tela-root>\temp` | 子行程暫存 |
| `HF_HOME` | `<tela-root>\cache\hf` | HuggingFace 快取 |
| `TORCH_HOME` | `<tela-root>\cache\torch` | PyTorch 快取 |
| `CUDA_CACHE_PATH` | `<tela-root>\cache\cuda` | CUDA JIT 快取 |
| `TRITON_CACHE_DIR` | `<tela-root>\cache\triton` | Triton 快取 |
| `PYTHONPYCACHEPREFIX` | `<tela-root>\cache\pycache` | Python bytecode 快取 |
| `PIP_CACHE_DIR` | `<tela-root>\cache\pip` | pip 快取 |
| `npm_config_cache` | `<tela-root>\cache\npm` | npm 快取 |
| `NODE_COMPILE_CACHE` | `<tela-root>\cache\node-compile-cache` | Node.js module 編譯快取（實際在 `env.ps1` 的 19 個 key 內） |
| `OLLAMA_MODELS` | `<tela-root>\models\ollama` | Ollama 模型（Ollama server 讀這個變數） |
| `H3_MODELS` | `<tela-root>\models\h3` | 計劃書要求的 H3 模型根目錄 |
| `H3_CACHE` | `<tela-root>\cache\h3` | 計劃書要求的 H3 快取 |
| `TELA_OUTPUT_DIR` | `<tela-root>\projects\tela-output` | tela 未指定 `-o` 時的輸出目錄（預設 `~/tela-output` 在 C:） |
| `TELA_MODELS` | `<tela-root>\models\h3` | **M0 實測補上**：tela 0.5.20 實際讀的模型根目錄（預設 `~/.tela/models` 在 C:） |
| `TELA_CACHE` | `<tela-root>\cache\tela` | **M0 實測補上**：tela 0.5.20 快取（預設 `~/.cache/tela` 在 C:） |
| `TELA_SPILL_DIR` | `<tela-root>\cache\tela\spill` | **M0 實測補上**：tela spill 目錄 |
| `COMFYUI_MODELS` | `off` | **M0 實測補上**：tela 預設會唯讀 `~/ComfyUI/models`（C:），設 `off` 停用 |

`env.ps1` 的 P: 路徑重導共 19 個 key，另加第二段 `$featureMap`（`$global:TelaWorkbenchFeatureEnv`，與程式預設一致或為 gpu-host 專案預設，只做 `Set-Item Env:...`，關掉 PowerShell 即失效；**不會**呼叫 `setx`、不寫 Machine/User 環境變數、不改登錄檔）；`tela-misc-api` 加入 GPU 歷史與 C: 掃描告警後為 27 項，PR #107 後續（`tela-strata-env`）再加 Strata 3 項共 **30 項**（19 個固定，含 GPU 歷史 4＋C: 掃描告警 1＋Strata 3＋條件式 Whisper 2＋voice clone 6）：

| 變數 | env.ps1 預設 | 說明 |
| --- | --- | --- |
| `TELA_SERVE_PREFLIGHT`／`TELA_GPU_METRICS`／`TELA_GPU_METRICS_TIMEOUT`／`TELA_GPU_METRICS_TTL` | `1`／`on`／`5`／`1.5` | tela serve 預檢與 `GET /system/gpu` 指標 |
| `TELA_GPU_HISTORY_RETENTION_HOURS`／`TELA_GPU_HISTORY_MAX_SAMPLES`／`TELA_GPU_HISTORY_INTERVAL_SEC`／`TELA_GPU_HISTORY_MIN_INTERVAL_SEC` | `24`／`5000`／`60`／`10` | GPU 指標歷史保留視窗（小時）／最多樣本數／lifespan 背景取樣間隔秒（`0` 停用，非 0 clamp 10–3600s）／成功 probe 寫入歷史的最小間隔秒（`0` 停用；超過 2 MiB 壓縮到 75% 低水位） |
| `TELA_CSCAN_ALERT_THRESHOLD` | `0` | C: 掃描歷史告警門檻（`findings_count > threshold`；0＝任何 finding 都 warning；`GET /system/c-scan/history` 與 `ops.c_scan.alert` 事件） |
| `TELA_LOG_ENABLED`／`TELA_LOG_LEVEL`／`TELA_LOG_ROTATION`／`TELA_LOG_MAX_BYTES`／`TELA_LOG_BACKUP_COUNT`／`TELA_LOG_RETENTION_DAYS` | `on`／`INFO`／`size`／`10485760`／`5`／`14` | log rotation（`TELA_LOG_DIR` 不設，保留 `<data_root>\logs`） |
| `TELA_BACKUP_RETENTION_DAYS`／`TELA_BACKUP_KEEP_MIN`／`TELA_BACKUP_MAX_TOTAL_BYTES` | `14`／`3`／`2147483648` | 每日備份保留策略（`TELA_BACKUP_ROOT` 不設，保留 B: 缺失回退） |
| `TORCHINDUCTOR_CACHE_DIR` | `<Root>\cache\torchinductor` | torch.compile 快取 |
| `TELA_STRATA_STATE_FILE`／`TELA_STRATA_THINK`／`TELA_STRATA_TIMEOUT` | `C:\Users\user\.strata\data\state.json`／`false`／`60` | 本地 LLM Strata（PR #107 後續）：唯讀 `state.json` 的 `serving.apiKey`（不寫 C:）；`THINK=false` 可選關 thinking；timeout 秒；`TELA_STRATA_BASE_URL` **不設**（只註解說明；程式預設 loopback `http://127.0.0.1:8080/v1`，只有顯式設定才走 LAN）；不設 `TELA_STRATA_MODELS`／`TELA_TRANSLATION_MODEL`／`TELA_TRANSLATION_ADAPTER_MODE`（動態模型／翻譯 opt-in） |
| `TELA_WHISPER_CMD`／`TELA_WHISPER_TIMEOUT` | 條件式設定（指令字串模板）／`300` | 僅當 S: ComfyUI `.venv` python 與 `$Root\app\scripts\adapters\whisper_faster.py` 存在才設；缺則 `[WARN]` 不設 |
| `TELA_VOICE_CLONE_ADAPTER_MODE`／`TELA_VOICE_CLONE_CMD`／`TELA_VOICE_CLONE_CMD_TIMEOUT`／`TELA_VOICE_CLONE_PROVIDER`／`TELA_VOICE_CLONE_MODEL`／`TELA_QWEN_TTS_CLONE_TEXT` | `command`／JSON argv／`900`／`command-qwen3-tts-clone`／`qwen3-tts-1.7b-base`／範例句 | 僅當 S: `tts_audio_suite` runtime python 與 `$Root\app\scripts\adapters\qwen3_tts_local.py` 存在才設；`TELA_VOICE_CLONE_CMD` 以 `ConvertTo-Json -Compress` 產生（正確轉義反斜線） |

`env.ps1` 與 `apply-owner-m0-decisions.ps1` 已於 2026-12-22 備份主機原檔（`<tela-root>\logs\mopup\backup-20261222-062435\`）後同步到主機 `scripts\windows\`；`verify-tools.ps1` 的 19-key 檢查不變（其後 `tela-misc-api` 的 5 個與 PR #107 後續 `tela-strata-env` 的 Strata 3 個 feature env 尚未同步主機；repo 版 `env.ps1` 已含，主機同步屬後續部署事項）。要讓 Windows 服務／工作排程長期使用，需另外由 owner 決定（見下方注意事項）。

---

## 注意事項

### 1. 不寫 C:；C: 只當唯讀來源
* 所有新檔案、依賴、模型、快取、暫存、log、DB、腳本一律在 `<tela-root>`。
* `migrate-tools.ps1`、`migrate-ollama-models.ps1` 只 **複製**（robocopy `/E`，不用 `/MIR`、不刪來源），可重複執行。
* `zero-c-scan.ps1` 用來監督 C: 是否有非預期的 24h 新檔；**OS 例外**（不在管轄）：`pagefile.sys`、`hiberfil.sys`、`swapfile.sys`、`MEMORY.DMP`、`DumpStack.log*`、`CrashDumps\`、`Minidump\`、`LiveKernelReports\`、`WER\`、`$Recycle.Bin`、`System Volume Information`。

### 2. 環境變數只在中介層注入，不改全域
* 目前機器上已有 Machine/User 層的舊變數（例如 `TMP/TEMP`、`HF_HOME`、`PIP_CACHE_DIR`、`npm_config_cache` 指向其他磁碟／使用者目錄）。本腳本 **不覆寫** 這些全域設定，只在執行 `env.ps1` 的 PowerShell 與其子行程中覆蓋。
* 例外：`apply-owner-m0-cleanup.ps1` 已把 Machine/User PATH 改指 `<tela-root>\tools\...` 並移除舊 C: 工具條目（新 SSH／新 session `where.exe` 驗證，見 `M0-CLEANUP-REPORT.md`）；其餘全域 `TELA_*`／`TMP` 等仍未重導，專案指令仍須先 dot-source `env.ps1`。
* **可重複稽核／重導**：`sync-host-env.ps1`（預設只讀 `Verify`）比對 Machine/User 與 `env.ps1` 的 19 個 key 並輸出表格／`-Json`；`-Mode Apply` 與 `-RestorePath` 需 owner 同意才可執行。2026-12-22 gpu-host 只讀核查：19 key `ok=0`／`drift=6`／`missing=13`、無全域 `TELA_*`、feature env 未被設成全域、PATH 有 15 條 C: 條目（資訊性）；主機環境**未修改**。詳見 [`../../docs/HOST_ENV_REDIRECT.md`](../../docs/HOST_ENV_REDIRECT.md)。
* 未來 Windows 服務（NSSM/WinSW）或工作排程啟動時，必須在服務／工作定義中注入同一組 P: 變數（或由工作台啟動子行程時統一注入，計劃第十節「子行程統一注入 P: 環境變數」）。
* **待 owner 決定／M0 未驗證**：`USERPROFILE`／`LOCALAPPDATA` 是否對服務全面重導。`verify-tools.ps1` 只在啟動臨時 `ollama serve` 時對該子行程重導（避免它把 log/key 寫到 C:），未改動全域。若某些工具無視上述變數仍寫 `%LOCALAPPDATA%`／`%USERPROFILE%`，需再逐項處理。

### 3. tela 0.5.20 的環境變數與計劃書不同（M0 實測）
* `tela --help` 顯示它讀的是 `TELA_MODELS`（預設 `~/.tela/models`）、`TELA_CACHE`（預設 `~/.cache/tela`）、`TELA_SPILL_DIR`、`TELA_OUTPUT_DIR`（預設 `~/tela-output`）、`COMFYUI_MODELS`（預設 `~/ComfyUI/models`），**不是** `H3_MODELS`／`H3_CACHE`。
* 因此 `env.ps1` 同時設定兩組：計劃書要求的 `H3_MODELS`／`H3_CACHE`，以及 tela 真正讀的 `TELA_MODELS`／`TELA_CACHE`／`TELA_SPILL_DIR`，並把 `COMFYUI_MODELS=off`。
* `TELA_MODELS` 目錄內容（H3 checkpoint／VAE／text encoder 佈局）不屬於本 M0 腳本範圍，需由上層（引擎適配層／M0 能力探測）決定後放入 `models\h3`。
* **M0 發現（已於 item 5／item 6 處理）**：`C:\Users\user\.tela\models` 的舊模型（約 6.3 GB）已由 `apply-owner-m0-decisions.ps1` 搬移，並以 symlink 轉實檔＋SHA256 manifest 驗證；`apply-owner-m0-final.ps1` 再補齊 text encoder／checkpoints／VAEs／LoRAs，`<tela-root>\models\h3` 已自包含（`tela doctor` `missing_components=[]`）。詳見 `M0-DECISIONS-REPORT.md`／`M0-FINAL-REPORT.md`。

### 4. 服務帳號 ACL（M0 final 已收緊）
* `acl-probe.ps1` 驗證目前 SSH 使用者 `user` 的實際權限並列出 ACL 摘要；**不改 ACL**（探測工具）。
* 實際收緊由 owner 授權的 `apply-owner-m0-final.ps1` 執行：`<tela-root>` 已 block inheritance（Protected=True），只留 `gpu-host\user`、`SYSTEM`、`Administrators`；12 個頂層子目錄與 15 個代表嵌套路徑同樣只留這 3 個 principal；`secrets` 維持 Protected=True／3 ACE 未放大；`D:\` 上其他專案目錄 ACL 0 變動（修改前 ACL 與回溯見 `M0-FINAL-REPORT.md`）。
* 上線前若要再調整（例如改由專用服務帳號執行），仍應先確認不影響 `D:\` 其他專案並備份 ACL。

### 5. Ollama 服務已切到 P:（item 5 切換、item 6／item 17 驗證）
* `apply-owner-m0-decisions.ps1` 已停止舊 C: Ollama、停用舊 Startup shortcut，建立工作排程 `TelaOllama`（AtStartup／SYSTEM）執行 `<tela-root>\scripts\windows\start-tela-ollama.cmd`，以 `OLLAMA_MODELS=<tela-root>\models\ollama` 啟動 `<tela-root>\tools\ollama\ollama.exe` 並監聽 11434。
* `apply-owner-m0-decisions.ps1` 的 launcher 模板已加入 `rotate-logs.ps1 -IncludeDeployLogs` 呼叫（啟動 ollama 前輪替 `logs\ollama\*.log` 與 `logs\deploy-*\**\*.log` runner 日誌；輸出寫 `rotate.out`、完成後才附加到 `launcher.log`，不再在 rotate 期間持有 `launcher.log`；rotate exit code 不阻擋 ollama 啟動）。主機 `start-tela-ollama.cmd` 已於 2026-12-22 重建並於 PR #100 復核修正後再重建（2,889 B、sha256 `7d5065eec3b4a090fcde0c1c567aaf78e920b725a4550fc0aebbe0fa20c38848`，與模板 `$cmdContent` 逐 byte 相同；舊 launcher 備份 `<tela-root>\logs\mopup\backup-20261222-101358\`，原始 launcher 備份 `backup-20261222-095933\`）；重建後 `Stop-ScheduledTask`／`Start-ScheduledTask` 中斷 7.53 s、恢復 3 模型並寫出新格式 rotate 摘要（`rotate.out`）。詳見 `docs/OPS4-LAUNCHER-REBOOT-LOGS-REPORT.md`。
* `apply-owner-m0-final.ps1` 與 `apply-owner-m0-cleanup.ps1` 驗證 `TelaOllama` stop→start 成功、`http://127.0.0.1:11434/api/tags` 回 3 個模型（`qwen3-vl:8b`、`qwen3.5:27b`、`qwen38-uncensored:27b`）、process 為 `<tela-root>\tools\ollama\ollama.exe`、systemprofile 0 新檔（見 `M0-FINAL-REPORT.md`／`M0-CLEANUP-REPORT.md`）。
* **仍待驗證**：`TelaOllama` 的 AtStartup 觸發未經實機 reboot 驗證（已驗證工作排程 stop→start）。
* `verify-tools.ps1` 仍會啟動一個臨時隔離的 `ollama serve`（127.0.0.1:11499）檢查 P: 模型；該子行程的 `USERPROFILE`／`LOCALAPPDATA` 指向 `<tela-root>\config\ollama-home` 與 `<tela-root>\cache\ollama-appdata`（腳本結束還原），第一次執行會在 `config\ollama-home\.ollama\` 產生該臨時 serve 的 host key（不是從 C: 複製的密鑰）。預設不呼叫 11434（`-CheckLegacyService11434` 才檢查），`-SkipOllamaServeCheck` 可跳過臨時 serve。
* 注意：Ollama 只複製 `models` 目錄，`.ollama\id_ed25519`（金鑰）等不搬；新服務以 SYSTEM 執行時會自行產生自己的 host key（不是專案密鑰）。

### 6. 工具複製後的可能相依
* Python（`C:\Python314` → `tools\python`）是目錄複製；`python.exe` 以自身位置決定 `sys.prefix`，本機 site-packages 只有 `pip` 等少量套件，M0 驗證會確認 `sys.prefix` 指向 P:（若未來用正式安裝器安裝的 Python 則不保證可攜，需改用 venv 或重裝到 P:）。
* Node（`C:\Program Files\nodejs` → `tools\node`）以 `node.exe` + 內建 npm 目錄複製，M0 用 `node_modules\npm\bin\npm-cli.js` 驗證 npm 快取路徑。
* Git（agent-c 可攜版 → `tools\git`）用 `cmd\git.exe` 驗證。
* ffmpeg（WinGet Gyan.FFmpeg 的 `ffmpeg-9.0-full_build` → `tools\ffmpeg`）用 `bin\ffmpeg.exe`、`bin\ffprobe.exe` 驗證。
* tela（`C:\Users\user\AppData\Local\tela` → `tools\tela`，含 `bin\tela.exe` + `tela.dll` + CUDA DLL + `assets`/`presets`/`include`/`lib`）用 `--version` 驗證。
* Ollama（`C:\Users\user\AppData\Local\Programs\Ollama` → `tools\ollama`）用 `-v` 驗證。

### 7. 其他
* 所有 `.ps1` 以 **UTF-8 with BOM** 儲存（PowerShell 5.1 中文路徑需求）。
* `robocopy` 退出碼：`0–7` 成功（0=無變更、1=已複製），`>=8` 失敗。
* `zero-c-scan.ps1` 退出碼：`0`=CLEAN、`2`=FOUND（有未排除新檔）、`1`=掃描錯誤／參數錯誤。
* `verify-tools.ps1`、`acl-probe.ps1` 退出碼：`0`=全部通過、`1`=有 FAIL。
* 不要把任何 token／秘密寫入 log 或 commit；`verify-tools.ps1` 只輸出 P: 環境變數與版本，不輸出其他環境變數的值。

---

## 已知預設 baseline（首次掃描）

> 註：以下為 M0 首次 baseline 觀察；後續 `apply-owner-m0-final.ps1`／`apply-owner-m0-cleanup.ps1` 已備份清理大部分 C: 舊資料並重設 baseline，最新 C: 掃描觀察見 `M0-FINAL-REPORT.md` 與 `M0-CLEANUP-REPORT.md`。

* 首次 `zero-c-scan.ps1 -Baseline` 若在 `C:\Users\user` 找到大量近期檔案（例如 `C:\Users\user\.cache\codex-runtimes\...` 的既有工具快取），代表 C: 上「user 既有工具」本來就在活動，不是本專案寫入。
* 是否要為這些既有路徑加 allowlist（`-ExcludePattern`）需 **owner 決定**；本 M0 預設只排除 OS 項目，不預設放寬，以免掩蓋真正的 C: 寫入。
* M0 首次 baseline（`-Hours 24`，掃 1,284,119 檔／220,146 目錄／71.6 秒，0 錯誤）實測：`C:\Users\user` **0** 個新檔；`C:\Windows\Temp` 3 個（Defender `MpSigStub.log`、`local\downloadCache*`，OS 活動）；`C:\Users\user` **2,644** 個（Chrome／Copilot／Firefox／百度網盤／Quark／Claude／Codex／agent-b 快取，以及舊 C: Ollama 服務的 `server.log`）。接著立刻跑監控模式（baseline 之後約 80 秒）也只在 `C:\Users\user` 看到 24 個 user 桌面程式寫入、`C:\Users\user` 與 `C:\Windows\Temp` 都是 0。也就是說：**`user` 與本專案 M0 動作沒有寫 C:；但 `user` 桌面工作階段與舊 C: Ollama 服務本身持續在寫 C:**，要讓掃描變成乾淨訊號，需 owner 決定 (a) 停用／移轉舊 C: 服務與 user 桌面工具，或 (b) 為 user 的 AppData 快取加 allowlist（不建議遮蔽 `C:\Users\user\AppData\Local\Ollama`）。
