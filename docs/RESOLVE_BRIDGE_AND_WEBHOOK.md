# Resolve Bridge 落地與 Webhook 交付通知

本文件記錄本分支（`tela-resolve-webhook`）把 `resolve_bridge.status=planned` 變成真實可選功能的實作、DaVinci Resolve 環境調查／真機演練，以及交付 Webhook 通知的設定、payload 與簽章格式。

> 對應程式碼：`scripts/resolve/resolve_bridge.py`、`backend/app/delivery/resolve_bridge.py`、`backend/app/delivery/webhook.py`、`backend/app/delivery/routes.py`、`backend/app/delivery/resolve_export.py`、`backend/app/delivery/deliver.py`。
> 對應程式碼（本 PR 追加）：`backend/app/delivery/webhook_subscriptions.py`、`backend/app/library/reports.py`（每日報表經 `report.daily` webhook 推送）。
> 對應測試：`backend/tests/test_delivery_resolve_bridge.py`、`backend/tests/test_delivery_webhook.py`、`backend/tests/test_delivery_webhook_subscriptions.py`、`backend/tests/test_ops_daily_reports.py`（全部以 fake Resolve／mock HTTP transport 執行，不依賴真 Resolve 或外網）。

## A. Resolve Bridge

### A.1 gpu-host 環境調查（2026-12-22，只讀探測）

調查主機：`gpu-host`（`127.0.0.1`，Windows 11 Pro for Workstations Build 26200，SSH `user`，預設 SSH profile `C:\Users\user`）。

實測結論：**DaVinci Resolve Studio 21.2 已安裝，且 scripting API／headless 模式可用**（安裝位置不是預設 `C:\Program Files`）：

| 項目 | 調查結果 |
| --- | --- |
| 安裝位置 | `A:\app\Blackmagic Design\DaVinci Resolve`（登錄檔 `DaVinci Resolve 21.2.00005`；開始功能表捷徑目標為 `A:\app\Blackmagic Design\DaVinci Resolve\Resolve.exe`） |
| 主要檔案 | `Resolve.exe`（615 MB）、`fusionscript.dll`、`ResolvePython\ResolvePython.exe`、`ResolveMCP.exe` 皆存在 |
| Scripting API | `C:\ProgramData\Blackmagic Design\DaVinci Resolve\Support\Developer\Scripting\`：`Modules\DaVinciResolveScript.py`、`DaVinciResolveScript.pyi`、`README.md`、`Examples\` 皆存在 |
| Resolve 版本 | 啟動後 `resolve.GetVersionString()` 回 `21.2.0.5`（日誌寫 `v21.2.0.0005`，Log 顯示 Resolve Studio） |
| 環境變數 | 調查時 `RESOLVE_SCRIPT_API`／`RESOLVE_SCRIPT_LIB`／`TELA_RESOLVE_*` 皆未設置（需由啟動端設定；ResolvePython 21.1+ 內建 `import DaVinciResolveScript` 可不設） |
| 進程 | 調查時無任何 Resolve／Fusion／Blackmagic 進程在跑；`resolve` 不在 PATH，無命令列 wrapper |
| Headless | README 明載 `Resolve.exe -nogui` 可無 UI 啟動且 scripting API 照常運作；本分支實測可行（見 §A.4） |
| 使用者設定 | Resolve 曾於 2026-12-02 以 `C:\Users\user` profile 啟動過（`%APPDATA%\Blackmagic Design\DaVinci Resolve` 有既有 logs/preferences）；專案庫 `Resolve Project Library\...\guest\Projects` 調查時為空 |

> 注意：Resolve 啟動時會使用目前使用者的 shell folder（`C:\Users\user\...`）寫 logs／專案庫，`APPDATA` 環境變數覆寫不能完全隔離專案庫；本分支演練以唯一專案名稱建立、儲存後刪除，並未建立持久專案。

### A.2 實作內容

* **`scripts/resolve/resolve_bridge.py`**（純標準庫，可由 ResolvePython 或一般 Python 3.12+ 執行）
  * 以 `DaVinciResolveScript.scriptapp("Resolve")` 連接 Resolve；自動準備 `RESOLVE_SCRIPT_API`／`RESOLVE_SCRIPT_LIB`／`PYTHONPATH`。
  * 建立／載入專案（`ProjectManager.CreateProject/LoadProject`），必要時自動加 timeline 後綴避免重名。
  * 用 `MediaPool.ImportTimelineFromFile(path, {"timelineName": ..., "importSourceClips": True})` 匯入 FCPXML／EDL。
  * 用 `Timeline.GetStartFrame/GetEndFrame/GetTrackCount/GetItemListInTrack` 驗證影格數、軌數、clip 名稱；比對 Tela export 的 expected frames（容差 ±1 frame），不符時記 warning。
  * 專案存檔（`SaveProject`）；可選 `--export-project` 匯出 `.drp`；可選 `--delete-project` **只在本次新建專案（`created=true` 且 `GetName()` 與請求名稱一致）時**刪除，既有同名專案不刪除（warning＋`delete_skipped_reason`）。
  * 驗證：`verification.checks` = `expected_frames_provided`／`frame_count_matches`／`project_saved`／`subtitle_import_ok`／`subtitles_content_imported`；`verified = all(checks)`，`ok=true` 只代表匯入流程完成，`status="pushed"`（verified）或 `"pushed_unverified"`（例如 frame 數不符、`SaveProject=false`、未提供 expected_frames、SRT rollback 失敗、或要求 SRT 但內容被 rollback 未真正匯入）；所有失敗原因都列入 `warnings`。回執頂層另有 `subtitles_imported`（SRT 內容是否真的進入 Resolve）；要求 SRT 但被 rollback 時 `subtitles_imported=false`、`subtitles_content_imported=false`、`verified=false`（不再把空字幕軌算作已驗證）。
  * 可選字幕：`--include-subtitle-track` 以 `Timeline.AddTrack("subtitle")` 加空字幕軌；`--subtitle srt` 會嘗試以 `MediaPool.ImportMedia` + `AppendToTimeline` 匯入 SRT。**實測 Resolve 21.2 的 scripting API 會把 SRT cues 附加在時間線結尾（294 → 558 frames，`recordFrame` 對字幕 item 無效）**，因此 bridge 偵測到時間線被延長時會自動 rollback（`DeleteTrack` 還原原長度），只在回執記 `subtitles.timeline_extended=true`、`rolled_back=true`、`srt_imported=false` 與 warning，並補一條空字幕軌；SRT 目前在 Resolve UI 手動拖入或改用空字幕軌，不謊稱已正確置入。
  * 支援 `--launch-nogui`：若 Resolve 不在跑，自動啟動 `Resolve.exe -nogui` 並輪詢 `scriptapp`（`--stop-resolve` 結束時用 `taskkill /F /T` 整樹關閉）。啟動 Resolve 時會過濾 `PYTHON*`／`RESOLVE_SCRIPT_*` 環境變數（避免 Resolve 內嵌 Python 被外部設定影響）。
  * 所有成功／失敗都輸出結構化 JSON receipt（`schema=tela.resolve_bridge.receipt.v1`）：`ok`、`status`、`resolve.version/launch_nogui/connect_wait_sec`、`export.path/sha256`、`project`、`timeline`（frames/track_counts/tracks/settings）、`subtitles`、`verification`、`warnings`、`error{code,message,details}`；同時寫入 `--receipt <path>` 與 stdout 最後一行 JSON。
  * `--probe` 只連接 Resolve 回報版本／是否在跑，用來檢查環境。

* **`backend/app/delivery/resolve_bridge.py`**
  * `resolve_bridge_status(settings)`：探測 Resolve 安裝（`TELA_RESOLVE_INSTALL_DIR`、標準路徑、Windows `X:\app\Blackmagic Design\DaVinci Resolve`）並回傳誠實狀態：
    * `available`：腳本存在且 Resolve 安裝／scripting 可用（或設了 `TELA_RESOLVE_BRIDGE_CMD`）。
    * `available_needs_resolve`：腳本已實作，但本機找不到／未設定 Resolve；不宣稱已驗證。
    * `unavailable`：橋接腳本檔缺失。
  * `execute_bridge(...)`：以 argv（絕不 `shell=True`）透過 `app.jobs.subprocess_runner.run_process` 執行腳本，沿用 `guards.build_env(data_root)` 的 P: 路徑環境、Windows Job Object 終止與 timeout；可注入 runner 供測試。
  * `resolve_bridge_block(...)`：回傳上述公開狀態（`status`／`note`／`script`／`installed`／`verified`／`last_receipt`，不再輸出宿主機絕對路徑）＋`last_receipt`（最新 `resolve_bridge_receipt` artifact 的安全摘要：`artifact_id`／`url`／`format`／`cut_id`／`status`／`ok`／`verified`／`project_name`／`timeline_name`／`reported_frames`／`track_counts`／`export_sha256` 等）＋`verified`（**只依 receipt.verification.verified，且 `export_sha256` 必須等於目前匯出檔 sha256**；`force=true` 重新匯出不同內容後舊回執自動作廢）。`resolve-export` 依當前 export sha 比對；`deliver` 明確取 `fmt="fcpxml"` 並查該 cut/version 最新 fcpxml 匯出 artifact 的 sha 傳入（`require_export_sha=true`），沒有匯出或 sha 不符時 `verified=false`、`last_receipt=null`。
  * 失敗映射：`resolve_not_running`／`resolve_not_installed`／`resolve_script_api_missing` 等 → **503 `resolve_bridge_unavailable`**；逾時 → **504 `resolve_bridge_timeout`**；匯入／其他錯誤 → **502 `resolve_bridge_failed`**；`details` 帶 `bridge_error`、`message`、`details`、stdout/stderr tail 與 receipt。

* **API**
  * `POST /api/v1/episodes/{ep}/resolve-bridge`（scope `produce`，支援 `Idempotency-Key`）：先用既有 `resolve_export` 產生／重用 FCPXML/EDL，再推送 Resolve，成功後把 receipt JSON 存成 artifact（`kind=resolve_bridge_receipt`，可經 `/artifacts/{id}/content` 下載）、寫 `resolve_bridge.completed` 事件、回應帶**去路徑化**的 `resolve_bridge` 區塊（`status`／`ok`／`verified`／`last_receipt`／`project`／`timeline`／`subtitles`／`resolve`（只 version 等）／`verification`／`receipt_*`／`warnings`）與安全化的 `receipt`。artifact metadata 的 `ok`／`verified` 直接取自 receipt，不硬編碼。
  * 並發／冪等：同 data_root 的 bridge 執行有**進程內 `threading.Lock`＋跨進程檔案鎖**（[`<data_root>/temp/resolve-bridge/bridge.lock`]，POSIX `fcntl.flock`／Windows `msvcrt.locking` 非阻塞），拿不到鎖回 **409 `resolve_bridge_busy`**；多 worker／多實例共用同一 data_root 也不會同時操作 Resolve。`Idempotency-Key` 同 key 同 body 重播會回快取回應（`idempotent_replay=true`、不重跑 Resolve、不新增 artifact／事件、`webhook.status=skipped_replay`），同 key 不同 body 回 409 `idempotency_conflict`；空白 key 回 422 `invalid_key`。
  * Body：`format`（`fcpxml`｜`edl`，預設 `fcpxml`）、`force`、`cut_id`、`project_name`、`timeline_name`（兩者限 `^[\w .\-()]+$`、≤120 字、不得以 `-` 開頭）、`include_subtitles`（預設 true，自動找該 cut 的 SRT artifact）、`srt_path`（**限本集 output root**，不是整個 data_root）、`include_subtitle_track`、`launch_nogui`、`stop_resolve`、`delete_project`。
  * `GET /episodes/{ep}/resolve-export` 與 `POST /episodes/{ep}/deliver` 的回應新增真實 `resolve_bridge` 區塊（公開狀態／`verified`／`last_receipt` 摘要；**不再含 `install_dir`、`script_path`、`resolve_python`、`script_api` 等宿主機路徑**），不再回 `planned`。**狀態取值變更**：`planned` → `available`／`available_needs_resolve`／`unavailable`（欄位名不變、新增欄位向後相容）。
  * 失敗回應只保留 `bridge_error`、redacted `message`、`hint`、`returncode`、`timed_out` 等，不再回傳 `stdout_tail`／`stderr_tail`／完整 `receipt` 或宿主機絕對路徑。
  * 設定：`TELA_RESOLVE_INSTALL_DIR`（選填，預設自動探測）、`TELA_RESOLVE_PYTHON`（選填，預設 bundled `ResolvePython.exe`）、`RESOLVE_SCRIPT_API`／`RESOLVE_SCRIPT_LIB`（選填）、`TELA_RESOLVE_BRIDGE_CMD`（選填，JSON argv 或空白分隔 template，可用 `{export}`／`{format}`／`{project}`／`{timeline}`／`{receipt}`／`{script}` 等 placeholder）、`TELA_RESOLVE_BRIDGE_TIMEOUT`（預設 180s，1–600）。
  * 注意：Resolve Studio 若要以 GUI 既有實例連接，需在 Preferences > System > General > External scripting 設為 Local；一般建議由 `launch_nogui=true`（隔離演練／API）或事先啟動 `Resolve.exe -nogui`。

* **CLI 直接跑**
  ```powershell
  # 先由 Resolve 安裝目錄啟動 headless（或用 bridge 的 --launch-nogui/--stop-resolve）
  & 'A:\app\Blackmagic Design\DaVinci Resolve\ResolvePython\ResolvePython.exe' `
      scripts\resolve\resolve_bridge.py `
      --export '<tela-root>\...\EP01_fcpxml.fcpxml' --format fcpxml `
      --project tela_EP01 --timeline EP01_cut_v1 `
      --expected-frames 294 --launch-nogui --stop-resolve `
      --receipt '<tela-root>\temp\receipt.json'
  # 只檢查 Resolve 連線
  & '...\ResolvePython.exe' scripts\resolve\resolve_bridge.py --probe
  ```

### A.3 測試（不依賴真 Resolve）

`backend/tests/test_delivery_resolve_bridge.py`：
* fake Resolve 物件（`FakeProjectManager`／`FakeProject`／`FakeMediaPool`／`FakeTimeline`）驗證：建立專案、匯入 FCPXML、frame／軌數／clip 驗證、專案存檔與匯出、重用既有專案＋timeline 重名後綴、字幕空軌、SRT append 後 rollback、`--delete-project`、receipt 欄位、missing export／無 ProjectManager／import 失敗的結構化錯誤、`--launch-nogui` 環境清理、`wait_for_resolve` timeout、`--probe`、CLI `--receipt`。
* 腳本另驗：frame mismatch／`SaveProject=false`／缺少 expected_frames／SRT rollback 失敗 → `verified=false`、`status=pushed_unverified`、`ok=true`；既有專案加 `delete_project` 不呼叫 `DeleteProject`；非法 project/timeline 名稱被拒。
* API 整合（注入假 runner 寫出真 receipt 檔）：`GET /resolve-export` 回 `available_needs_resolve` 或 `available` 且不含宿主機路徑；`POST /resolve-bridge` 寫 receipt artifact、事件、`last_receipt`、`verified=true`，verification 失敗時降級為 `pushed_unverified` 且 `verified=false`；失敗 503／504／502 只含安全 error 欄位；`Idempotency-Key` 重播不重跑／不重寫／不重送 webhook，body 不同回 409 `idempotency_conflict`；進程鎖或檔案鎖被佔用時回 409 `resolve_bridge_busy`；`srt_path` 越出本集 output root 回 422 `invalid_path`；`force` 重新匯出不同內容後舊回執不再算 verified（`resolve-export` 與 `deliver` 都驗）；`deliver` 回應帶 `resolve_bridge` 狀態與 `fcpxml` 回執摘要。

### A.4 真機演練（gpu-host，2026-12-22，隔離 data root）

在 `gpu-host` 以本次分支程式碼複本（`<tela-root>\temp\resolve-bridge-drill\repo`）＋隔離 data root（`...\resolve-bridge-drill\data`）跑 in-process FastAPI TestClient（不佔 8000／8765／17860、不動部署 app），用演練用 Ollie 真實成片 `<tela-root>\renders\r_b61a84a5b873.mp4`（12.25s／1376×768／294 幀）：

1. `POST /api/v1/episodes/EP01/cuts`（render_ids=`r_b61a84a5b873`）→ `POST /cuts/{id}/approve`。
2. `GET /resolve-export?format=fcpxml`：validation 全通過、`total_frames=294`、`resolve_bridge.status=available`、`installed=true`、`install_dir=A:\app\Blackmagic Design\DaVinci Resolve`。
3. `POST /resolve-bridge`（`launch_nogui=true`、`stop_resolve=true`、`delete_project=true`）：
   * Resolve **21.2.0.5** 由 bridge 啟動（`launch_nogui=true`，connect wait 約 15–27s；含匯入、存檔、刪除共 25.39s）。
   * 專案 `tela_ollie_api_drill_20261222_052933`：`created=true`、`saved=true`、`deleted=true`。
   * 時間線 `EP01_ollie_drill_api`：start 0、end 294、`reported_frames=294`、video 1／audio 1／subtitle 0；video/audio track 各有 1 個 item 名稱 `r_b61a84a5b873.mp4`；timeline 設定 24fps／1376×768；`verification.duration.matches=true`、`verification.checks` 全 true、`verified=true`。
   * Receipt artifact `art_a5cc6e615bde451e`（`sha256=bc89db0b82432c9c9bf4c382f3f5fefa7e40cf74d3f7677615c462b02d470dca`，`receipt_url=/api/v1/episodes/EP01/artifacts/art_a5cc6e615bde451e/content`），事件 `resolve_bridge.completed` cursor 18。
4. 再次 `GET /resolve-export`：`resolve_bridge.verified=true`，`last_receipt.artifact_id=art_a5cc6e615bde451e`；下載 artifact content 解析 JSON 為 `ok=true` 的 receipt。`webhook` 因未設 URL 回 `not_configured`。
5. 另做字幕軌測試（同一 Ollie FCPXML + 2 句 SRT）：確認 Resolve scripting 把 SRT append 到時間線結尾（294→558 frames），bridge rollback 後時間線恢復 294 frames、`subtitles.rolled_back=true`、`srt_imported=false`、`track_added=true`（空字幕軌），warning 明列限制。
6. 清理：臨時目錄 `<tela-root>\temp\resolve-bridge-drill` 已刪除；Resolve 專案庫無殘留專案；Resolve／Fusion 進程 0；除錯期間 Resolve 因環境變數缺失崩潰產生的 `Resolve.exe.*.dmp` 與 WER AppCrash 報告已刪除（修正：bridge runner 必須以完整 `build_env(data_root)`（含 `SYSTEMROOT`／`PATH`／`APPDATA` 等）啟動，且啟動 Resolve 時過濾 `PYTHON*`／`RESOLVE_SCRIPT_*`）。
7. 複核修正後複測（2026-12-22）：更新後的 bridge 以 `-nogui` 再次匯入同一 Ollie FCPXML（`EP01_recheck`，25.28s），回執 `ok=true`、`verified=true`、`status=pushed`、`verification.checks` 四項全 true、`project.created/saved/deleted=true`、`delete_skipped_reason=null`；臨時目錄與 log 清除，Resolve 進程 0、專案庫 0 專案。

### A.5 已知限制

* 真機演練只覆蓋 **FCPXML 匯入**；另外 2026-12-22 的逐類轉場驗證已在 Resolve 21.2.0.5 headless 真機 **EDL 匯入**（`ImportTimelineFromFile` 接受 `.edl`）：兩行 CMX 3600 dissolve 匯入成 `交叉叠化`／Cross Dissolve，transition 位置／時長／總幀數吻合，但 Resolve 會置中 dissolve（clip 剪接點移動半個 dissolve）、clip 離線、timeline 預設 1920×1080、audio track 空；`DIP TO BLACK/WHITE` 註解被忽略。詳見 [`NLE_IMPORT_VERIFICATION.md`](NLE_IMPORT_VERIFICATION.md)。
* 只驗證 timeline 結構（frame 數、軌數、clip 名稱、設定），沒有在 Resolve 內渲染輸出或做影像比對。
* Resolve scripting 的 SRT 字幕置入限制如 §A.2；目前只保證空字幕軌，SRT 仍需 UI 手動匯入。
* 需要 Resolve Studio 的 External scripting 設定（Local）才能連接既有 GUI 實例；headless `-nogui` 已實測。
* 未在 `POST /produce` 一鍵流程中自動呼叫 bridge（`production.service.NOT_IMPLEMENTED` 仍列 `resolve_bridge`）。
* 同步長請求：bridge 仍為同步 API（有進程內鎖＋跨進程檔案鎖＋Idempotency-Key，未改成 202 job）；檔案鎖位於 data_root 的 `temp/resolve-bridge/bridge.lock`，適合共用同一 data_root 的多 worker／多實例；若多主機各自有獨立 data_root 則鎖不共享（Resolve 本身也是本機）。`TELA_RESOLVE_BRIDGE_CMD` 若被運維包成 shell（`cmd /c`／`powershell -Command`），placeholder 雖經名稱白名單仍應避免外層 shell（README 已警告）。

## B. Webhook 交付通知

### B.1 配置（env 優先，YAML `adapters:` 可覆寫）

| 變數／YAML key | 預設 | 說明 |
| --- | --- | --- |
| `TELA_WEBHOOK_URL` | 未設置（停用） | JSON POST 目標 URL；僅 `http`／`https`，不允許 URL 內帳密 |
| `TELA_WEBHOOK_EVENTS` | `episode.delivered` | 逗號／空白分隔事件清單；支援 `episode.delivered`、`resolve_bridge.completed`，`*` 全部 |
| `TELA_WEBHOOK_SECRET` | 未設置 | 選填 HMAC-SHA256 密鑰；只存在於 env，**絕不寫入日誌／receipt／payload** |
| `TELA_WEBHOOK_TIMEOUT` | `5`（0.1–30 秒） | 單次 POST timeout |
| `TELA_WEBHOOK_RETRIES` | `2`（0–5） | 第一次失敗後重試次數 |
| `TELA_WEBHOOK_BACKOFF_SEC` | `0.5` | 指數退避 base（0.5 → 1 → 2…） |
| `TELA_WEBHOOK_MAX_TOTAL_SEC` | `10`（0.5–300 秒） | 單次通知總時間預算（含 timeout／退避；到預算即停止重試並標 `budget_exhausted=true`） |
| `TELA_WEBHOOK_ALLOWED_HOSTS` | 空 | 主機 allowlist（逗號分隔，支援 `*.example.com` 與 `host:port`） |
| `TELA_WEBHOOK_ALLOW_ONLINE` | `0` | `1` 才允許未列入 allowlist 的公開主機 |

安全約定：預設只允許 loopback／RFC1918 私網 IP literal、`localhost` 或 allowlist 主機；link-local（含 `169.254.169.254` 與 IPv4-mapped `::ffff:169.254.169.254`）／multicast／unspecified／reserved 位址與帶帳密的 URL 一律拒絕；不跟隨 redirect；被擋下時回 `status="blocked"` 並寫 warning log（只記 host 與原因，不記 secret／URL query）。開啟 `TELA_WEBHOOK_ALLOW_ONLINE=1` 時會先 DNS 解析所有 A/AAAA，任何解析結果非 global（private／loopback／link-local／reserved 等）或解析失敗都會拒絕（`host_resolves_to_blocked_address`／`dns_resolution_failed`）；allowlist 主機視為運維明確信任、不做 DNS 檢查。注意 DNS 檢查與實際連線之間仍有 TOCTOU（httpx 連線時會再解析一次）；`ALLOW_ONLINE` 只用於運維明確 opt-in，若需更嚴格請用 `TELA_WEBHOOK_ALLOWED_HOSTS` 白名單。

### B.2 觸發與 payload

* `episode.delivered`：`POST /episodes/{ep}/deliver` 成功後送出（交易完成後、HTTP 呼叫在 DB transaction 外；idempotent replay 不重送，回 `webhook.status=skipped_replay`；未設定時回 `not_configured`）。
* `resolve_bridge.completed`：`POST /episodes/{ep}/resolve-bridge` 成功後送出（需把事件加入 `TELA_WEBHOOK_EVENTS`，預設只訂閱 `episode.delivered`）。
* Deliver／bridge 回應新增 `webhook` receipt：`configured`／`event`／`signed`／`status`（`delivered`｜`failed`｜`blocked`｜`event_not_subscribed`｜`not_configured`｜`skipped_replay`）／`status_code`／`attempts[]`（attempt、status_code、error、retryable、duration_ms）／`attempt_count`／`duration_ms`／`budget_exhausted`／`max_total_sec`／`sent_at`／`error`／`host`／`target_policy`／`outbox_id`（失敗或 blocked 時）；**不含 secret 或簽章**。
* 失敗／blocked 會寫入 `webhook_outbox` 表：`GET /api/v1/webhooks/outbox?status=failed&episode_id=` 與 `POST /api/v1/webhooks/outbox/{id}/resend` 都做 **series 範圍權限檢查**（列表 JOIN episode 依 `user.series` 過濾；指定 `episode_id` 與 resend 都會呼叫 `episode_row(..., user)`；`episode_id` 為空的列只有不受 series 限制的 token 可見／可重送）。resend 以原子 claim 把列狀態從 failed/blocked 改為 `sending`（兩個並發 resend 只有一個成功，另一個回 409 `webhook_resend_in_progress`；已 delivered 回 409 `webhook_already_delivered`），完成後更新為 delivered/failed；`outbox.payload` 保留原 `id` 與事件 `timestamp` 供接收端去重，但**每次發送（含 resend）都用當下時間重新產生簽章時間戳 `t`／`X-Tela-Timestamp`**。
* 同步發送有總時間預算（預設 10s，`TELA_WEBHOOK_MAX_TOTAL_SEC`），到預算即停止，避免拖慢 deliver；重播（idempotent replay）不重送。`resolve_bridge.completed` payload 的 `id` 使用 `receipt_artifact_id`（穩定去重鍵），`episode.delivered` 用 `delivery_id`。

Payload JSON（`episode.delivered`）範例：

```json
{
  "schema": "tela.webhook.delivery.v1",
  "event": "episode.delivered",
  "id": "dlv_...",
  "webhook_event_id": "wevt_...",
  "timestamp": "2026-12-22T00:00:00Z",
  "episode": {"id": "EP01", "series_id": "s1"},
  "delivery": {
    "delivery_id": "dlv_...",
    "version": 1,
    "cut_id": "cut_...",
    "cut_version": 2,
    "mode": "strict",
    "degraded": false,
    "include_stems": true,
    "note": "ship it",
    "request_params": {"mode": "strict", "burn_in": true, "include_stems": true, "force_reassemble": false, "note": "ship it"},
    "video": {"path": "...", "sha256": "...", "real": true, "burned_in": true},
    "deliverables": {
      "manifest": {"relative": "EP01_manifest.json", "path": "...", "sha256": "...", "size_bytes": 1},
      "audit_report": {"relative": "EP01_audit_report.json", "path": "...", "sha256": "...", "size_bytes": 1},
      "stems": [{"relative": "stems/dialogue.wav", "stem_path": "...", "sha256": "...", "placeholder": false}]
    },
    "checksums": {"algorithm": "sha256", "path": "...", "verification": {"checked": 2, "drifted": 0, "ok": true}, "file_count": 2},
    "gates": [{"gate": "q3_review", "passed": true, "detail": {}}],
    "warnings": []
  },
  "audit": {"artifact": {"relative": "EP01_audit_report.json", "sha256": "...", "path": "..."}, "schema": "tela.delivery.delivery_audit.v1"}
}
```

`resolve_bridge.completed` 另有 `resolve_bridge`（`status`／`ok`／`verified`／`project`／`timeline`／`receipt_artifact_id`／`receipt_url`）與 `export`（`format`／`version`／`sha256`；不再帶宿主機 `path`／`receipt_path`）。

### B.3 簽章與重試／日誌

* 有 `TELA_WEBHOOK_SECRET` 時使用 Stripe 風格簽章：`X-Tela-Signature: t=<send_time>,v1=<hex>`，其中 `<hex> = HMAC-SHA256(secret, "<send_time>." + raw_request_body)`；`<send_time>` 等於 `X-Tela-Timestamp`，每次實際發送（包括 outbox resend）都用當下 `now_iso()` 重新簽章；payload 的 `timestamp` 保留事件原始發生時間（resend 不改寫），去重請用 `X-Tela-Delivery`／payload `id`；另有 `X-Tela-Event`。接收端驗證範例（建議容忍 5 分鐘時間窗，比對 header 的 `t` 而非 payload timestamp）：
  ```python
  import hashlib, hmac, time
  def verify(secret, signature_header, body, tolerance=300):
      parts = dict(item.split("=", 1) for item in signature_header.split(","))
      sent_at = parts.get("t")
      if not sent_at or abs(time.time() - parse_iso(sent_at)) > tolerance:
          return False
      expected = hmac.new(secret.encode(), f"{sent_at}.".encode() + body, hashlib.sha256).hexdigest()
      return hmac.compare_digest(expected, parts.get("v1", ""))
  ```
* 重試：timeout／網路錯誤／HTTP 408／429／5xx 會重試（`TELA_WEBHOOK_RETRIES` 次，指數退避），但整體受 `TELA_WEBHOOK_MAX_TOTAL_SEC` 限制；其他 4xx 不重試。
* 日誌：`tela.webhook` logger 只記 event／id／host／status／attempts／duration／sanitized error；不記 secret、Authorization、簽章或完整 URL query。
* 交付成功與否不受 webhook 失敗影響（webhook receipt 會標 `failed`／`blocked` 並寫入 outbox，deliver 仍 200；可用 resend 端點補送）。

### B.4 測試

`backend/tests/test_delivery_webhook.py`（全部 `httpx.MockTransport`，不發真網路）：
未設定 no-op、公開 host 阻擋／allowlist／`ALLOW_ONLINE` opt-in、`ALLOW_ONLINE` DNS 解析到 private／loopback／link-local（含 IPv4-mapped）拒絕與解析失敗拒絕、URL 帳密／scheme 拒絕、payload 欄位＋`t=...,v1=...` HMAC 簽章驗證與 secret 不進 log/receipt、5xx 指數退避重試至成功、timeout 重試後失敗且不洩漏 secret、4xx 不重試、總時間預算 (`TELA_WEBHOOK_MAX_TOTAL_SEC`) 截斷重試、事件過濾、deliver endpoint 整合（送一次、Idempotency-Key 與 receipt replay 都不重送）、失敗寫入 outbox＋`GET /webhooks/outbox`＋resend 成功／重送 409、resend 用新 `t` 重簽並保留原 id／payload timestamp、outbox 跨 series 越權列表／重送回 403、`sending` 競態回 409 `webhook_resend_in_progress`、bridge payload builder（穩定 id）。

### B.5 受管理 Webhook 訂閱與每日報表推送（本 PR）

* **共存模型**：既有 env／YAML webhook（`TELA_WEBHOOK_*`）保留為 legacy 單一訂閱；DB 新增 `webhook_subscription`（`id`／`name`／`url`／`secret`／`events_json`／`enabled`／`last_*`）與 `webhook_delivery`（每次送出 receipt）。`deliver`／`resolve-bridge` 回應保留 `webhook`（legacy receipt）；有受管理訂閱實際嘗試時再加 `webhooks`（`{event,attempted,delivered,failed,blocked,subscriptions[]}`）；idempotent replay 不重送且對符合訂閱回 `status=skipped_replay`。
* **端點（皆 admin、限本機）**：`GET/POST /api/v1/webhooks`、`GET/PATCH/DELETE /api/v1/webhooks/{id}`、`POST /api/v1/webhooks/{id}/test`、`GET /api/v1/webhooks/{id}/deliveries`。`events` 可選 `episode.delivered`／`resolve_bridge.completed`／`report.daily`／`*`。`GET /webhooks` 同時回 `legacy` 摘要（configured／events／signed／host／allow_online／allowed_hosts，不含 URL/secret）。URL 建立／更新／送出前皆呼叫 `check_webhook_target`（沿用 legacy allowlist／private-only／ALLOW_ONLINE／DNS 檢查），不合法回 422 `webhook_target_not_allowed`（含 reason／hint）。
* **Secret**：伺服器產生 `whsec_...`；只在 `POST /webhooks`（201）與 `PATCH {rotate_secret:true}` 回應出現一次（`secret`＋`secret_returned_once=true`）；list／detail／delivery history／log／receipt 只回 `secret_present`／`secret_masked`（如 `whsec_…abcd`）。create／rotate 不寫 Idempotency-Key 快取，避免明文 secret 落 SQLite response cache。簽章沿用 `X-Tela-Signature: t=<X-Tela-Timestamp>,v1=<HMAC-SHA256(secret, t+"."+raw body)>`，另加 `X-Tela-Subscription: <id>`；timeout／retries／backoff／max_total／allowed_hosts 沿用 `TELA_WEBHOOK_*` 設定（每訂閱不獨立覆寫）。
* **回執／日誌**：每次送出（事件或 test）寫一列 `webhook_delivery`（status／delivered／status_code／attempts／duration_ms／error／trigger／receipt_json）並更新訂閱 `last_delivery_at`／`last_status`／`last_status_code`／`last_error`；`tela.webhook` logger 只記 subscription id／event／host／status／attempts／duration；error 會以 secret／URL redact。建立／更新／刪除寫 `webhook.subscription.*` 事件（payload 不含 secret／完整 URL）。
* **Test send**：`POST /webhooks/{id}/test` 以 `event=webhook.test`、`schema=tela.webhook.test.v1` 立即送出（不受訂閱事件 filter／enabled 限制），回 `webhook` receipt 與 `delivery_id`；delivered／failed／blocked 都記回執且 HTTP 200（看 receipt status），404 只給未知訂閱。
* **每日報表推送**：`POST /api/v1/system/reports:daily`（admin；`{day?, push?=true}`）與 CLI `python -m app.library.reports --data-root <root> --day YYYY-MM-DD --push` 以 `event=report.daily`（payload `schema=tela.webhook.daily_report.v1`，`report` 為當日 UTC renders／jobs／qa／deliveries／failures／disk／gpu／gpu_leases／backups 摘要）送 legacy env webhook（`TELA_WEBHOOK_EVENTS` 需含 `report.daily` 或 `*`）與所有啟用且訂閱 `report.daily`／`*` 的受管理訂閱；`GET /api/v1/system/reports/daily`（read\|admin）取存檔或 lazy 計算（不寫 DB）。**推送版 payload 已脫敏**（`redaction.applied=true`：failures 的 error/target/reviewer/subject_id 做 token/URL/路徑 redact＋240 字截斷；`backups.latest.path`／`disk.path` 只留 basename、移除 `disk.drive`；本地 `ops_daily_report` 仍保留完整診斷）；**快照語意**：live 快照段（disk/gpu/gpu_leases/backups/jobs.backlog/qa.pending_current）標 `snapshot_at`／`snapshot_is_current_day`＋頂層 `snapshot`，補算過去日期時保留既有 snapshot 欄位（`snapshot.preserved=true`）。receipt（`{event,schema,payload_id,delivered,legacy,managed,checked_at}`）存回 `ops_daily_report.webhook_receipt_json`。
* **測試**：`backend/tests/test_delivery_webhook_subscriptions.py`（3 函式：admin-only／URL 政策／events 驗證／secret 一次與輪換／update/delete／list filters；test send 簽章＋回執＋log 不洩漏／failure retry／blocked＋deliveries；deliver 與 legacy 並存＋replay 不重送＋delivery history）；`backend/tests/test_ops_daily_reports.py`（4 函式：GET lazy 不落庫／POST admin＋persist revision／legacy+managed fake transport 簽章＋payload／CLI 落盤與 `--push`）。全部 `httpx.MockTransport`／tmp_path，不發真網路、不動 gpu-host。
