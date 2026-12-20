# tela serve 進程管理與引擎報錯目錄

本文件說明本分支新增的兩個能力：**① `tela serve` 本機子進程生命週期管理**（`backend/app/engine/tela_serve.py`）與 **② tela 引擎報錯目錄＋修復建議**（`backend/app/engine/tela_messages.py`），以及它們接進現有 generation API／job 失敗紀錄的方式、測試與後續事項。

> **來源合規**：這兩項的設計靈感來自一份對第三方專案（`FX-FeiHou/H3-tela-Studio`）的只讀分析報告。該專案**沒有 LICENSE、預設全部權利保留**，因此本分支**沒有複製它的任何程式碼、中文文案、圖片或字體**；只採用了不受著作權保護的**事實性知識**（tela CLI 參數名、硬約束、英文報錯原文、HTTP 路由語義、Windows Job Object／taskkill 等系統 API 做法、進程生命週期流程），所有實作、中文說明與測試均為本倉獨立重寫。

## 1. `tela serve` 進程管理器（`app/engine/tela_serve.py`）

### 1.1 為什麼要它

先前 `docs/IMPLEMENTATION_STATUS.md` 的引擎管理列就寫著「`tela serve` 啟動／停止管理 … 未做」：`TelaAdapter` 只假設 `127.0.0.1:8765` 上已經有人手動起好的 serve。這個模組把啟停、健康等待、日誌、端口回退、profile 變更重啟、取消渲染全部收進一個 async 管理器；所有 I/O（spawn、健康探針、時鐘、sleep、端口檢查、kill tree）都可注入，沒有 GPU／真 tela／真網路也能完整測試。

### 1.2 設計要點

| 主題 | 做法 |
| --- | --- |
| Profile | `TelaServeProfile`（frozen dataclass）：`preset` 或 `checkpoint`（互斥）、`models_dir`、`host/port`、`vram_budget`、`spark`、`spark_reblock_reuse`、`preload_codecs`、`allow_local_paths`、`gpu_limit`、`text_encoder`、`quant`、`loras`、`crf`、`pix_fmt`、`extra_args`、`env`、`gpu_index`、`cache_dir`、`ready_timeout`。建構時驗證所有範圍；`from_mapping()` 可從 API body／dict 建構。 |
| Profile 鍵 | `profile.key()` 是「影響啟動的參數」的 sha256（**排除** `port` 與 `ready_timeout`，且不暴露 secret env 值）。只有鍵變了才重啟；同一 profile 且進程活著、已 ready → `ensure_running()` 直接回 `action="reused"`。只改偏好端口不算 profile 變更（端口回退後再呼叫不會無謂重啟）。`summary()` 只回 `env_keys`（不回 env 值），`extra_args` 經 `redact_command()` 遮罩。 |
| 啟動命令 | `build_serve_command()` 產生 argv list（**不經 shell**）：`[<exe>, "serve", "--models", …, "--preset|--checkpoint", …, "--listen", "<host>:<port>", …]`，Windows 反斜線／中文路徑保持單一 argv 元素；`--quant part=type` 逐條、`--lora name:strength[:fold|branch|ref]`；支援 `--spark on|off`、`--spark-reblock-reuse`、`--preload-codecs`、`--allow-local-paths`、`--gpu-limit`、`--text-encoder`、`--crf`、`--pix-fmt`。`redact_command()` 會遮罩 `--api-key`。 |
| 子進程環境 | `build_serve_env()`：`NO_COLOR=1`；`gpu_index` 設定時 `CUDA_DEVICE_ORDER=PCI_BUS_ID` ＋ `CUDA_VISIBLE_DEVICES=<n>`；`cache_dir` → `TELA_CACHE`；`profile.env` 覆寫；Windows 以**大小寫不敏感**合併 env（`merge_env`）。 |
| 端口回退 | `pick_serve_port()`：先用偏好端口，被佔用／被保留就依次試下一個（預設最多 20 個候選）；可傳 `reserved_ports` 與 `reserved_ranges`（`parse_windows_excluded_port_ranges()` 解析 `netsh interface ipv4 show excludedportrange protocol=tcp` 輸出）。全部不可用 → `port_unavailable`（503，附已試端口與建議）。實際綁定端口會回寫 status 的 `port`／`base_url`。 |
| 健康等待 | `wait_for_ready()` 輪詢 `GET /health`（規則與 adapter 一致：`ready is True and ok is not False` 才算可用），指數退避（初始 1s ×1.5，上限 5s），**逾時硬上限 900s**；`profile.ready_timeout` 必須在 `(0, 900]`。 |
| 進程提前退出 | 等待期間同時監看 `proc.wait()`：若進程先退出，立刻失敗（不用等滿 900s），取日誌尾 20 行餵 `explain_tail()` 產生 `code + 說明 + fix hints`。spawn 失敗（找不到 exe／權限）也回結構化錯誤（`executable_not_found`／`spawn_failed`）。 |
| 日誌 | `LogRing`：合併 stdout/stderr、`\r`/`\n` 切行、剝 ANSI、每行上限 4000 字元、環形保留最後 600 行（`MAX_LOG_LINES`），記錄 dropped 數；啟動時把（已遮罩的）命令列也寫成第一行日誌。 |
| 進程清理 | POSIX：`start_new_session=True` 並在 spawn 時記下 pgid；停止時先 terminate，之後**即使父進程已退出仍對整組 `killpg(SIGKILL)`**（孫進程不會殘留）；已崩潰（父進程在 stop 前已退出）的進程**不再按舊 PID 殺**。Windows：優先建立 Job Object（`WindowsJobObject` 設定 `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`，後端被強殺時作業系統一併收掉 tela），以 `CREATE_SUSPENDED` 啟動、`AssignProcessToJobObject` 後 `NtResumeProcess`（失敗則清理並退回一般啟動），停止時一律 `TerminateJobObject`＋`close` 殺整棵樹；沒有 Job Object 時在父進程還活著時先 `taskkill /F /T /PID <pid>`，再 terminate/kill。崩潰後重啟前會先清理舊 Job 句柄與日誌任務，不覆蓋洩漏。 |
| 取消渲染 | `manager.cancel_render(job_id, adapter, force_restart=False)` 先打引擎的 `DELETE /v1/videos/{id}`（`TelaAdapter.cancel_video`，經 `asyncio.to_thread`）；`deleted=true` 視為成功，**不重啟、不殺進程**；`404/not_found` 視為已結束；其他失敗（例如 409 `cannot delete a video job while in_progress`）回 `cancelled=false` 附目錄診斷，**只有 `force_restart=true` 才停掉並重啟 serve**（回傳 `method="process_restart"` 與 restart 結果）。`TelaAdapter._render_video` 在本地取消等待後也會補送 `DELETE`，並把結果記在 `metadata.cancel`。 |
| 啟動期間停止／取消 | `start()`／`ensure_running()` 等待 `/health` 時 `stop()` 先設 abort 信號（不需等鎖），啟動流程立刻取消等待、清理進程樹與所有 `tela-serve-*` task，狀態回到 `stopped`（API 的 start 請求回 409 `start_cancelled`）；外部取消 start task（`CancelledError`）同樣走清理並重拋，不會留下進程或卡在 `starting`。lifespan 關閉走同一個 `stop()`，不會被 in-flight start 拖 900 秒。 |
| 端口回退接線 | `TelaServeManager(on_base_url_change=engines.set_tela_base_url)`：serve ready 時把實際綁定端口（可能是回退後的 8766）發布給 `EngineManager`，既有 TelaAdapter 立即 rebind，之後 render／probe／free 與新 adapter 都指向新端口；stop／失敗／崩潰時恢復 configured `TELA_ENGINE_URL`。 |
| 日誌脫敏 | 啟動命令列與子進程輸出（`_read_logs`）、`logs()`、錯誤的 `logs_tail` 全部經 `redact_text()`：遮罩 profile 收集到的 secret 值（env key 含 key/token/secret/password/auth/credential/cookie；`--api-key`／`--api-key-file` 等旗標值）與常見憑據樣式（`Bearer …`、`sk-…`、`api_key=…`）。read 權限的狀態／日誌端點看不到明文。 |
| 狀態／錯誤 | `status()` 回 `state`（`stopped/starting/ready/stopping/failed`）、`ready`、`pid`、`port/host/base_url`、`profile`（只回 `env_keys`、args 遮罩）、`profile_key`（sha256）、`started_at/ready_at/uptime_sec`、`restarts`、`last_error`（`code/message/explanation/hints/logs_tail`）、`last_stop`、`logs` 計數。`TelaServeError` 帶 `code/status/detail/retryable`，API 層轉成統一錯誤格式。 |
| 生命週期接線 | `GenerationRuntime` 建立 `tela_serve = TelaServeManager(executable=self.engines.tela_executable)`；FastAPI lifespan 關閉時 `await generation.shutdown()` 會先停 serve 子進程。 |

### 1.3 API 端點（`app/generation/router.py`）

| Method | Path | Scope | 說明 |
| --- | --- | --- | --- |
| GET | `/api/v1/engines/tela/serve` | read | serve 狀態（停止時 `state=stopped`、`pid/port/profile=null`） |
| GET | `/api/v1/engines/tela/serve/logs?tail=100` | read | 環形日誌（`tail` 0..600） |
| POST | `/api/v1/engines/tela/serve/start` | admin | body 可省略（用 `TELA_SERVE_*` 預設 profile）；提供 body 時用 `ServeStartRequest` 建 profile；呼叫 `ensure_running()`：同 profile 重用、profile 變更或進程死掉才重啟；失敗回 503 `ready_timeout`／`process_exited`／`executable_not_found`／`spawn_failed`／`port_unavailable`，422 `invalid_profile` |
| POST | `/api/v1/engines/tela/serve/stop` | admin | body 可省略；可帶 `{"reason": "..."}`，回 `action="stopped"` 或 `"noop"` |
| POST | `/api/v1/engines/tela/serve/cancel` | produce\|admin | `{"job_id": "...", "force_restart": false}`；`job_id` 可以是 Studio job id（檢查 `series_scope` 並解析其已記錄的引擎 job id；沒有對應 id 回 409 `engine_job_unknown`）或裸引擎 job id（**只允許 admin**）；先 `DELETE /v1/videos/{id}`；`deleted=true` 視為取消成功且**不重啟**；`force_restart=true` **只允許 admin**，且只在 API 取消未確認時才重啟 serve（`method=process_restart`） |
| GET | `/api/v1/engine/errors` | read | 報錯目錄全文（`count`、`categories`、`errors`） |
| POST | `/api/v1/engine/errors/explain` | read | `{"text": "...", "tail": false, "lines": 8}` → `code/category/category_label/title/detail/hints/original/known/retryable` |

> 取捨：現有 API 沒有「引擎進程」入口，因此以 `/engines/tela/serve*` 少量端點接入，主要邏輯維持在可獨立測試的 library（`TelaServeManager`），不綁 FastAPI；start/stop 與 `force_restart` 屬進程控制用 `admin` scope；一般取消用 `produce|admin`，producer 只能取消自己系列可對應的 Studio job，裸引擎 id 只給 admin。

### 1.4 環境變數（`TELA_SERVE_*`）

`TELA_SERVE_EXECUTABLE`（未設時退回 `TELA_DOCTOR_EXECUTABLE`；Windows 預設 `<tela-root>\tools\tela\bin\tela.exe`，其他 OS `tela`）、`TELA_SERVE_PRESET` 或 `TELA_SERVE_CHECKPOINT`（同時設定時以 preset 為準）、`TELA_SERVE_MODELS_DIR`、`TELA_SERVE_HOST`、`TELA_SERVE_PORT`、`TELA_SERVE_VRAM_BUDGET`、`TELA_SERVE_SPARK`、`TELA_SERVE_SPARK_REBLOCK_REUSE`、`TELA_SERVE_PRELOAD_CODECS`、`TELA_SERVE_ALLOW_LOCAL_PATHS`、`TELA_SERVE_GPU_LIMIT`、`TELA_SERVE_TEXT_ENCODER`、`TELA_SERVE_CRF`、`TELA_SERVE_PIX_FMT`、`TELA_SERVE_GPU_INDEX`、`TELA_SERVE_CACHE_DIR`、`TELA_SERVE_READY_TIMEOUT`。超出範圍的數字會被忽略並回到預設，不會讓 app 啟動失敗。

## 2. 引擎報錯目錄＋修復建議（`app/engine/tela_messages.py`）

### 2.1 結構

- `CATALOG: tuple[TelaIssue, ...]`：每條 `TelaIssue` 有 `code`（穩定機讀代碼）、`category`、`pattern`（正則，**具體排在前面**）、`title`、`detail`（中文說明）、`hints`（修復步驟 tuple）、`retryable`（建議是否可重試）、可選 `formatter`（例如 VRAM OOM 會從 `x / y GiB free` 抓數字填進說明）。
- `explain(text, exclude_codes=()) -> TelaExplanation`：順序比對目錄；認不出時回 `known=false`、`code="unknown"`，**保留英文原文**（最多 4000 字元），不臆測原因。空字串回 `code="empty"`。
- `explain_tail(text, lines=8, exclude_codes=())`：把退出日誌切成行，過濾 `[serve]` 啟動行、`[tela:perf]`、`event=`、`progress/step/tokens/eta=`、空行等噪聲，從尾端倒序找第一條認得的錯；單行都不認得時再把尾段合併比對（支援跨行 pattern），否則原文保留尾段。serve 啟動失敗（進程已退出／逾時）用 `exclude_codes=("engine_loading",)`，且 `loading weights` 這類正常啟動日誌不匹配任何錯誤條目，避免把正常載入誤診成「仍在載入」。
- `error_detail(text, tail=False, lines=8, exclude_codes=())`：JSON-friendly dict。
- 誤診防線：HTTP 狀態碼只在有 `HTTP`／`status`／`code`／`error` 等上下文時匹配（`seed 503 invalid`、`Failed to allocate 403 MiB` 不會被當成狀態碼）；Windows 錯誤同時支援 `WinError N`、`[error N]` 與 `(win32 error N)`。
- `catalog()`／`lookup(code)`／`CATEGORIES`：給查表 API 與測試。

### 2.2 覆蓋類別（目前 52 條）

| 類別 | 例子（代碼） |
| --- | --- |
| 顯存／系統記憶體 | `vram_oom`（抓 free/total GiB）、`memory_allocation_failed`、`scratch_overflow`、`winerror_1455`、`winerror_8`、`system_ram_oom` |
| 模型權重／LoRA／量化 | `shape_mismatch_text_encoder`、`shape_mismatch_vae`、`shape_mismatch_checkpoint`（含 `has shape […], expected […]`）、`missing_tensor`、`lora_not_found`、`lora_incompatible`、`quant_requires_blackwell`、`tokenizer_missing`、`text_encoder_missing`、`checkpoint_not_found`、`preset_not_found`、`doctor_missing_components` |
| 尺寸／幀數／時長 | `frames_not_17k_plus_5`、`extend_frames_invalid`（39+51k）、`size_not_multiple_of_32`、`size_out_of_range`、`fps_invalid`、`duration_too_long` |
| 參數互斥 | `windowed_cfg_conflict`、`guidance_requires_cfg`、`upscaler_conflict`、`speed_option_conflict`、`controlnet_conflict`、`dub_requires_video`、`payload_schema_mismatch` |
| 路徑／Windows 系統錯誤 | `windows_non_ascii_path_1113`、`port_conflict_or_reserved`（10013/10048）、`winerror_32`、`winerror_5`、`winerror_112`、`winerror_2`、`winerror_3`、`path_not_found` |
| 引擎進程／HTTP／取消逾時 | `cancel_conflict_409`、`render_cancelled`、`no_weights_loaded`、`engine_loading`（503 且需上下文）、`engine_unreachable`、`engine_auth`（401/403 且需上下文）、`engine_route_not_found`、`engine_bad_response`、`engine_process_exit`、`cuda_driver_too_old`、`cuda_no_device`、`timeout` |
| 媒體輸出 | `ffmpeg_failed`（含 nvenc/libx264/libass 提示） |

要新增一條：在 `CATALOG` 對應位置（越具體越靠前）加一個 `TelaIssue`，中文說明與 hints 自己寫，然後在 `backend/tests/test_tela_messages.py` 的 parametrize 表加一行。所有文案以本倉 QA／維運實測與引擎參數事實為準，術語沿用工作台既有文件。

### 2.3 接線

- `TelaAdapter` HTTP 錯誤：`_map_http_error()` 把 `explain()` 附在 `TelaError.explanation`（`code/title/detail/hints/original/known/retryable`）。
- `TelaAdapter._render_video()` 失敗、取消、未知狀態與例外：`RenderResult.metadata["diagnosis"]` 帶 `error_detail(...)`。
- Job API：`GenerationService._enrich_job()` 對 `job.last_error`（先用 `redact()` 去敏，limit 2000）產生 `last_error_detail`，`GET /jobs/{id}` 與 `GET /jobs` 直接可看到 `code + 中文說明 + fix hints + 原文`。
- 查表 API：`GET /api/v1/engine/errors`（目錄）與 `POST /api/v1/engine/errors/explain`（單次查詢，`tail=true` 可分析日誌尾）。
- 尚未做：把診斷寫進 job `event` payload 或 sidecar 失敗紀錄（目前從 `last_error` 即時 enrich，不改 schema）；接進 MCP 工具目錄（目前 REST 已有，MCP 待補）。

## 3. 測試與重現

```bash
cd backend
python -m ruff check .
python -m compileall -q app tests
python -m pytest -q tests/test_tela_messages.py tests/test_tela_serve.py tests/test_generation_serve_api.py
python -m pytest -q   # 全量
```

- 新增測試共 **119** 個（另有 `test_jobs_subprocess.py` 1 個 Job Object `KILL_ON_JOB_CLOSE` 測試）：`test_tela_messages.py`（71：目錄結構、52 條錯誤對照表、OOM 數字抽取、未知原文保留、`explain_tail` 噪聲跳過／行數窗口／跨行、`exclude_codes`、誤診反例（`loading weights`／`seed 503`／`403 MiB`／`[serve]` 啟動行）、adapter `TelaError.explanation` 與 `metadata.diagnosis`、本地取消會送 `DELETE`）、`test_tela_serve.py`（36：profile 驗證／鍵／summary 遮罩與 secret 收集、argv/env 純函式、Windows 路徑與 taskkill／Job Object helper、`_default_spawn` Windows Job 成功與 attach 失敗退回、netsh 解析、端口回退＋base_url callback、`LogRing`（含未換行 partial 上限）、健康輪詢退避與 900s 上限、`check_health_http` 規則、manager 啟動／重用／profile 變更重啟／崩潰後重啟清理舊 Job／崩潰後 stop 不殺舊 PID／Windows 無 Job 時 taskkill 樹殺／POSIX 真孫進程被殺／逾時殺 stubborn 進程／啟動期間 stop 與 task 取消清理／並發 ensure_running 序列化／日誌與 logs_tail 脫敏／啟動失敗不誤診／真實本機 Python 子進程日誌與停止）、`test_generation_serve_api.py`（12：scope/401/403、目錄與 explain API、start 重用與 profile 變更重啟、預設 profile、失敗 503 結構、端口回退後 render／health／free 真的打到新端口並在 stop 後恢復、EngineManager URL override 對新舊 adapter、lifespan 關閉停 serve、cancel 權限與 series 歸屬、status/logs 不洩漏 secret、失敗 job 的 `last_error_detail`）。
- 全部測試不碰真 GPU、真 tela、外部網路；Windows 分支以純函式與注入的假 Job Object／假 `asyncio.create_subprocess_exec` 測試。
- 本機結果（macOS，Python 3.12，rebase 到 `origin/main` @ `2484f0f` 後）：`ruff check .` 0 issues；全量 **1128 passed**（含 main #60／#61 新合入測試）。
- **Windows 主機（127.0.0.1，Python 3.14.7，2026-12-21）**：把同一份 backend 複製到 `<tela-root>\temp\pr62-smoke` 後跑 `test_tela_messages.py`／`test_tela_serve.py`／`test_generation_serve_api.py`／`test_jobs_subprocess.py` → **135 passed, 3 skipped**（3 個為 POSIX-only guards；其他 Windows 分支含 `_default_spawn` Job Object 成功／退回、process group 相關以假物件覆蓋）。另以真 `tela.exe`（P: preset `m0-fl2va-pruned-int8.txt`、`--listen 127.0.0.1:18769`，**不碰當時佔用 8765 的既有 tela serve**）做真機冒煙：`start()` ready **51.72–54.15s**（3 次），`/health` ok、**Job Object attach=true**；送 25 幀短片 job → `queued`→`in_progress`，`manager.cancel_render` 走 `DELETE /v1/videos/{id}` 回 `deleted=true`、`method=delete`、未重啟；取消後 `/health` 仍 ok；`stop()` 後 port 18769 free、tela PID 消失、既有 8765 pid 仍在；觀察到 Windows `TerminateJobObject` 對 CUDA tela 的退出約需 8s，因此 Job 路徑等待 `max(terminate_grace, 15s)` 再回報 stopped，避免「已回 stopped 但進程還在退出」。

## 4. 後續（本分支刻意未做）

1. **真機複核**：已在 gpu-host 以真 `tela.exe` 完成 start→ready→提交短片→`DELETE` 取消→stop 的冒煙（見 §3）；仍待做的是完整短片跑完（非取消）與 409 衝突路徑的真機觀測、斷電／強殺後端後由 `KILL_ON_JOB_CLOSE` 收掉 tela 的實測，以及 CI 的 Windows job 加跑 `test_tela_serve.py`（目前 CI Windows job 只驗 PowerShell 語法）。
2. **③ 帧數／尺寸／顯存檔位規整＋分窗口規劃與合併**：`snap_frames(17k+5)`、`snap_size(32 倍數)`、`single_max_frames(vram)`、`plan_windows`、依 `[Shot n]` 分窗改寫與段數預檢、合併時 `keeps` 裁尾與「全段有聲才帶聲」。
3. **④ Windows 非 ASCII 路徑別名＋代碼頁自檢**：目錄 junction／檔案硬連結／快取別名表，啟動前把 models、cache、TEMP/TMP 轉成英文別名；啟動日誌記錄 ACP；`windows_non_ascii_path_1113` 目錄條目已先把診斷文字準備好。
4. **⑤ 引擎能力探測＋參數互斥／自動降級規則表**：把二進位特徵串探測結果併入 `CapabilityReport`；`tela_rules.py` 在提交前校驗／自動修正並記 correction log，失敗後依錯誤文本去掉提速選項重試一次。
5. **小型遺留**：**render → serve 自動切 profile**（`Scheduler` 目前是同步執行緒、沒有 async 生命週期 hook；本分支先以 library `ensure_running(profile)` ＋ `/engines/tela/serve/start` 明確給 profile，尚未在每次 render 前依 `RenderSpec.checkpoint/lora` 自動 ensure）、serve 停止後的 spill 目錄清掃 hook（依 `run_<pid>` 判活）、多卡各一實例、將 diagnose 寫入 sidecar／event、MCP 曝露報錯目錄查詢工具、`--preview` 等需修改引擎的能力維持觀望。
