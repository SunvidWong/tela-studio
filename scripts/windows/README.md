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
| `env.ps1` | 以 dot-source 套用行程內環境變數（TMP/TEMP、HF_HOME、TORCH_HOME、CUDA_CACHE_PATH、TRITON_CACHE_DIR、PYTHONPYCACHEPREFIX、PIP_CACHE_DIR、npm_config_cache、OLLAMA_MODELS、H3_MODELS、H3_CACHE、TELA_OUTPUT_DIR，及 M0 補上的 TELA_MODELS/TELA_CACHE/TELA_SPILL_DIR/COMFYUI_MODELS），全部指向 `<tela-root>\...`。**不改系統／使用者環境變數**。 |
| `migrate-tools.ps1` | 從 C: 以 robocopy **複製** tela、ffmpeg（WinGet Gyan.FFmpeg）、git、Python、Node、Ollama 到 `<tela-root>\tools\{tela,ffmpeg,git,python,node,ollama}`；不刪來源；來源不存在則 `SKIPPED_MISSING`。工具完成後預設呼叫 `migrate-ollama-models.ps1`；可加 `-SkipModels` 跳過。 |
| `migrate-ollama-models.ps1` | 把 `C:\Users\user\.ollama\models` 複製到 `<tela-root>\models\ollama`（robocopy `/Z` 可續傳）；只複製 `models`，不複製 `.ollama\id_ed25519` 等金鑰；複製後解析 manifests 驗證每個 blob 存在且大小相符。`-VerifyOnly` 只驗證不複製。 |
| `acl-probe.ps1` | 驗證目前使用者對 `secrets`、`temp`、`tools`、`logs` 的建立／讀回／刪除測試檔（tools 另測 tela/git 可執行）、列出 ACL 摘要、測試中文空格路徑與 >260 字元長路徑、檢查 `LongPathsEnabled`。**不讀 secrets 內容**、不改 ACL。 |
| `zero-c-scan.ps1` | C: 零寫入守衛掃描：列出 `C:\Users\user`、`C:\Users\user`、`C:\Windows\Temp` 近 N 小時（`-Hours`，預設 24）新／修改檔案，明確排除 OS pagefile/hiberfil/swapfile/MEMORY.DMP/DumpStack.log 與 CrashDumps/Minidump/WER 等。第一次用 `-Baseline` 記錄 baseline，之後每次掃「上次掃描到現在」並更新 baseline。 |
| `verify-tools.ps1` | 先 dot-source `env.ps1`，驗證 13+ 個環境變數都指向 P:、P: 工具版本（python/node/git/ffmpeg/ffprobe/tela/ollama）、子行程實際看到的 temp／cache 路徑，以及 Ollama：靜態解析 P: manifests，並啟動一個臨時隔離的 `ollama serve`（127.0.0.1:11499、`OLLAMA_MODELS` 指向 P:）跑 `ollama list`，完成後立即停止。報告存 `<tela-root>\logs\verify-tools.json`。預設不呼叫 11434 上的舊 C: Ollama 服務（避免它在 C: 寫 log）；要檢查可加 `-CheckLegacyService11434`。 |
| `apply-owner-m0-decisions.ps1` | M0 後續收緊（owner 2026-12-19 item 5）：搬 `C:\Users\user\.tela\models` → `<tela-root>\models\h3`（robocopy + symlink 保留 + 全檔 SHA256 manifest，驗證通過才移除 C: 來源）；收緊 `<tela-root>\secrets` ACL（只留 user/SYSTEM/Administrators，block inheritance）；Ollama 切 P:（停止舊 C: process、停用 Startup shortcut、P: `start-tela-ollama.cmd` + 工作排程 `TelaOllama` AtStartup/SYSTEM，11434）；停用指向 C:\Users\user／舊 ComfyUI/tela 的 19 個舊工作排程（保留 XML 備份、不卸載）。可分段：`-SkipModelMove`／`-SkipAcl`／`-SkipOllama`／`-SkipServices`／`-SkipVerify`，可加 `-RunZeroCScan`。 |
| `M0-DECISIONS-REPORT.md` | 上述執行的實際盤點、動作、驗證結果、C: 掃描觀察、待 owner 決策與回溯方式（不含敏感內容）。 |
| `apply-owner-m0-final.ps1` | M0 最終補齊／清理（owner 2026-12-19 item 6）：補齊 H3 text encoder 與 checkpoint/LoRA（P: 自包含、symlink 轉實檔、SHA256 manifest、P: preset）；舊 C: Ollama/tela/ai-film-studio 等資料先備份到 `<archive-root>\c-drive-cleanup-<stamp>` 並驗證（大小＋大檔 SHA256）後才清理；收緊整個 `<tela-root>` ACL（只留 user/SYSTEM/Administrators，secrets 不放大）；停用 cua-driver-serve／NmemMcpGuard-Logon／Parsec Watch／agent-b_*／Redfinger/rf* 等非必要背景任務（備份 XML）；產生 `<tela-root>\config\c-write-allowlist.json`；最終驗證 `tela doctor`、ACL、Ollama 重啟、C: 磁碟。可分段：`-SkipModels`／`-SkipCBackup`／`-SkipCCleanup`／`-SkipAcl`／`-SkipServices`／`-SkipAllowlist`／`-SkipVerify`，可加 `-RunZeroCScan`。 |
| `c-write-allowlist.json` | 上述 allowlist 的 repo 版本（執行時另寫入 `<tela-root>\config\c-write-allowlist.json`）；列出仍會寫 C: 的 OS／桌面程式與允許的 C: 路徑、已停用的背景項目，以及最終收尾（item 17）清理/PATH/背景驗證摘要與保留的 C: 目錄原因。不含密鑰。 |
| `M0-FINAL-REPORT.md` | 上述執行的實際盤點、模型/備份/ACL/服務/allowlist 動作、驗證結果、C: 觀察、回溯與待決策（不含敏感內容）。 |
| `apply-owner-m0-cleanup.ps1` | M0 最終收尾清理（item 17，2026-12-20）：盤點剩餘 C: 舊工具／代理／快取並先 robocopy 備份到 `<archive-root>\c-drive-cleanup-final-<stamp>`（檔數/bytes/≥100MB 大檔 SHA-256 驗證後才刪除 C: 來源）；備份原 Machine/User PATH 後把專案工具 PATH 改指 `<tela-root>\tools\...`（tela/ffmpeg/git/python/node/ollama）並清理舊 C: PATH 條目；確認先前停用的 36 個舊排程仍 Disabled、掃描新殘留服務/Startup/process；更新 allowlist（含 Agent A Agent C runtime）；驗證 where.exe/版本/`tela doctor`/Ollama 3 模型/TelaOllama 重啟/磁碟。可分段：`-SkipInventory`／`-SkipCBackup`／`-SkipCCleanup`／`-SkipPath`／`-SkipBackground`／`-SkipAllowlist`／`-SkipVerify`，可加 `-RunZeroCScan`。 |
| `M0-CLEANUP-REPORT.md` | 上述收尾執行的盤點、備份路徑/manifest、清理清單、PATH 前後與新 session 解析結果、C: free 前後、allowlist/保留項目、回溯方式（不含敏感內容）。 |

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
| `OLLAMA_MODELS` | `<tela-root>\models\ollama` | Ollama 模型（Ollama server 讀這個變數） |
| `H3_MODELS` | `<tela-root>\models\h3` | 計劃書要求的 H3 模型根目錄 |
| `H3_CACHE` | `<tela-root>\cache\h3` | 計劃書要求的 H3 快取 |
| `TELA_OUTPUT_DIR` | `<tela-root>\projects\tela-output` | tela 未指定 `-o` 時的輸出目錄（預設 `~/tela-output` 在 C:） |
| `TELA_MODELS` | `<tela-root>\models\h3` | **M0 實測補上**：tela 0.5.20 實際讀的模型根目錄（預設 `~/.tela/models` 在 C:） |
| `TELA_CACHE` | `<tela-root>\cache\tela` | **M0 實測補上**：tela 0.5.20 快取（預設 `~/.cache/tela` 在 C:） |
| `TELA_SPILL_DIR` | `<tela-root>\cache\tela\spill` | **M0 實測補上**：tela spill 目錄 |
| `COMFYUI_MODELS` | `off` | **M0 實測補上**：tela 預設會唯讀 `~/ComfyUI/models`（C:），設 `off` 停用 |

`env.ps1` 只做 `Set-Item Env:...`，關掉 PowerShell 即失效；**不會**呼叫 `setx`、不寫 Machine/User 環境變數、不改登錄檔。要讓 Windows 服務／工作排程長期使用，需另外由 owner 決定（見下方注意事項）。

---

## 注意事項

### 1. 不寫 C:；C: 只當唯讀來源
* 所有新檔案、依賴、模型、快取、暫存、log、DB、腳本一律在 `<tela-root>`。
* `migrate-tools.ps1`、`migrate-ollama-models.ps1` 只 **複製**（robocopy `/E`，不用 `/MIR`、不刪來源），可重複執行。
* `zero-c-scan.ps1` 用來監督 C: 是否有非預期的 24h 新檔；**OS 例外**（不在管轄）：`pagefile.sys`、`hiberfil.sys`、`swapfile.sys`、`MEMORY.DMP`、`DumpStack.log*`、`CrashDumps\`、`Minidump\`、`LiveKernelReports\`、`WER\`、`$Recycle.Bin`、`System Volume Information`。

### 2. 環境變數只在中介層注入，不改全域
* 目前機器上已有 Machine/User 層的舊變數（例如 `TMP/TEMP`、`HF_HOME`、`PIP_CACHE_DIR`、`npm_config_cache` 指向其他磁碟／使用者目錄）。本腳本 **不覆寫** 這些全域設定，只在執行 `env.ps1` 的 PowerShell 與其子行程中覆蓋。
* 未來 Windows 服務（NSSM/WinSW）或工作排程啟動時，必須在服務／工作定義中注入同一組 P: 變數（或由工作台啟動子行程時統一注入，計劃第十節「子行程統一注入 P: 環境變數」）。
* **待 owner 決定／M0 未驗證**：`USERPROFILE`／`LOCALAPPDATA` 是否對服務全面重導。`verify-tools.ps1` 只在啟動臨時 `ollama serve` 時對該子行程重導（避免它把 log/key 寫到 C:），未改動全域。若某些工具無視上述變數仍寫 `%LOCALAPPDATA%`／`%USERPROFILE%`，需再逐項處理。

### 3. tela 0.5.20 的環境變數與計劃書不同（M0 實測）
* `tela --help` 顯示它讀的是 `TELA_MODELS`（預設 `~/.tela/models`）、`TELA_CACHE`（預設 `~/.cache/tela`）、`TELA_SPILL_DIR`、`TELA_OUTPUT_DIR`（預設 `~/tela-output`）、`COMFYUI_MODELS`（預設 `~/ComfyUI/models`），**不是** `H3_MODELS`／`H3_CACHE`。
* 因此 `env.ps1` 同時設定兩組：計劃書要求的 `H3_MODELS`／`H3_CACHE`，以及 tela 真正讀的 `TELA_MODELS`／`TELA_CACHE`／`TELA_SPILL_DIR`，並把 `COMFYUI_MODELS=off`。
* `TELA_MODELS` 目錄內容（H3 checkpoint／VAE／text encoder 佈局）不屬於本 M0 腳本範圍，需由上層（引擎適配層／M0 能力探測）決定後放入 `models\h3`。
* **M0 發現（待 owner 決定）**：`C:\Users\user\.tela\models` 仍留有 tela 舊模型（約 6.3 GB：`diffusion_models\minimax-h3-fl2va-int4.safetensors`、`diffusion_models\minimax_h3_fl2va_pruned_int8_convrot.safetensors`、`vae\minimax_h3_audio_vae_fp32.safetensors`、`vae\minimax_h3_video_vae_int8_convrot.safetensors`）。`TELA_MODELS` 改指 `<tela-root>\models\h3` 後，tela 預設不會再讀 C: 這批檔；是否把它們複製到 `<tela-root>\models\h3`（以及要用哪個 checkpoint/目錄佈局）需 owner／引擎組決定，本 M0 未搬移。

### 4. 服務帳號 ACL（未來要做，本 M0 只探測）
* `acl-probe.ps1` 驗證目前 SSH 使用者 `user` 的實際權限並列出 ACL 摘要；**不改 ACL**。
* `<tela-root>` 目前繼承 `D:\` 的寬鬆 ACL（`Everyone`、`Authenticated Users` 有 Modify，`Users` 有 ReadAndExecute）。上線前應收緊，尤其：
  * `secrets\`：只允許服務帳號（讀）與 admin；不給一般使用者。
  * `tools\`、`models\`：服務帳號唯讀執行。
  * `temp\`、`logs\`、`projects\`、`cache\`：服務帳號可讀寫。
* 因 `D:\` 上還有其他專案目錄，變更 ACL 前需 owner 確認不要影響其他使用者／專案。

### 5. Ollama 服務目前仍指向 C:（待 owner 決定切換）
* 目前執行中的 Ollama（`C:\Users\user\AppData\Local\Programs\Ollama\ollama.exe`，監聽 11434）用的是 `C:\Users\user\.ollama\models`。
* 本 M0 只把模型 **複製** 到 `<tela-root>\models\ollama`，並用「臨時隔離的 `ollama serve`（127.0.0.1:11499）」驗證 P: 模型可讀；**沒有**停止或改設定現有服務。
* 臨時 `ollama serve` 只把該子行程的 `USERPROFILE`／`LOCALAPPDATA` 暫時指向 `<tela-root>\config\ollama-home` 與 `<tela-root>\cache\ollama-appdata`（避免它在 C: 產生 log／host key），腳本結束會還原行程變數；第一次執行會在 `config\ollama-home\.ollama\` 產生該臨時 serve 的 host key（不是從 C: 複製的密鑰）。
* 只要 11434 的舊 C: 服務還在跑，任何對它的請求（包括 `ollama list` 不指定 `OLLAMA_HOST`）都可能讓它在 `C:\Users\user\AppData\Local\Ollama\server.log` 寫 log；`verify-tools.ps1` 預設不呼叫 11434。
* 切換步驟（待 owner 核准後執行）：停止舊 Ollama（GUI/服務）→ 以 `OLLAMA_MODELS=<tela-root>\models\ollama` 啟動 `<tela-root>\tools\ollama\ollama.exe`（建議用 NSSM/WinSW 或工作排程，並注入 `env.ps1` 全部變數）→ `verify-tools.ps1` 不再需要臨時 serve 即可看到同一份模型清單 → 觀察 C: 掃描不再有新檔 → 再決定舊 C: 模型去留（本 M0 不刪）。
* 注意：Ollama 只複製 `models` 目錄，`.ollama\id_ed25519`（金鑰）等不搬；若新服務以不同使用者跑，Ollama 會自行產生新的 host key（不是專案密鑰）。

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

* 首次 `zero-c-scan.ps1 -Baseline` 若在 `C:\Users\user` 找到大量近期檔案（例如 `C:\Users\user\.cache\codex-runtimes\...` 的既有工具快取），代表 C: 上「user 既有工具」本來就在活動，不是本專案寫入。
* 是否要為這些既有路徑加 allowlist（`-ExcludePattern`）需 **owner 決定**；本 M0 預設只排除 OS 項目，不預設放寬，以免掩蓋真正的 C: 寫入。
* M0 首次 baseline（`-Hours 24`，掃 1,284,119 檔／220,146 目錄／71.6 秒，0 錯誤）實測：`C:\Users\user` **0** 個新檔；`C:\Windows\Temp` 3 個（Defender `MpSigStub.log`、`local\downloadCache*`，OS 活動）；`C:\Users\user` **2,644** 個（Chrome／Copilot／Firefox／百度網盤／Quark／Claude／Codex／agent-b 快取，以及舊 C: Ollama 服務的 `server.log`）。接著立刻跑監控模式（baseline 之後約 80 秒）也只在 `C:\Users\user` 看到 24 個 user 桌面程式寫入、`C:\Users\user` 與 `C:\Windows\Temp` 都是 0。也就是說：**`user` 與本專案 M0 動作沒有寫 C:；但 `user` 桌面工作階段與舊 C: Ollama 服務本身持續在寫 C:**，要讓掃描變成乾淨訊號，需 owner 決定 (a) 停用／移轉舊 C: 服務與 user 桌面工具，或 (b) 為 user 的 AppData 快取加 allowlist（不建議遮蔽 `C:\Users\user\AppData\Local\Ollama`）。
