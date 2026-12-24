# Resolve Bridge 落地與 Webhook 交付通知

本文件記錄本分支（`tela-resolve-webhook`）把 `resolve_bridge.status=planned` 變成真實可選功能的實作、DaVinci Resolve 環境調查／真機演練，以及交付 Webhook 通知的設定、payload 與簽章格式。

> 對應程式碼：`scripts/resolve/resolve_bridge.py`、`backend/app/delivery/resolve_bridge.py`、`backend/app/delivery/resolve_bridge_service.py`、`backend/app/delivery/webhook.py`、`backend/app/delivery/routes.py`、`backend/app/delivery/resolve_export.py`、`backend/app/delivery/deliver.py`。
> 對應程式碼（本 PR 追加）：`backend/app/delivery/webhook_subscriptions.py`、`backend/app/library/reports.py`（每日報表經 `report.daily` webhook 推送）。
> 對應測試：`backend/tests/test_delivery_resolve_bridge.py`、`backend/tests/test_delivery_resolve_bridge_auto.py`、`backend/tests/test_delivery_webhook.py`、`backend/tests/test_delivery_webhook_subscriptions.py`、`backend/tests/test_ops_daily_reports.py`（全部以 fake Resolve／mock HTTP transport 執行，不依賴真 Resolve 或外網）。

## A. Resolve Bridge

### A.1 Windows 主機 環境調查（2026-12-22，只讀探測）

調查主機：`Windows 主機`（`<host>`，Windows 11 Pro for Workstations Build 26200，SSH `owner`，預設 SSH profile `%USERPROFILE%`）。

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
| 使用者設定 | Resolve 曾於 2026-12-02 以 `%USERPROFILE%` profile 啟動過（`%APPDATA%\Blackmagic Design\DaVinci Resolve` 有既有 logs/preferences）；專案庫 `Resolve Project Library\...\guest\Projects` 調查時為空 |

> 注意：Resolve 啟動時會使用目前使用者的 shell folder（`%USERPROFILE%\...`）寫 logs／專案庫，`APPDATA` 環境變數覆寫不能完全隔離專案庫；本分支演練以唯一專案名稱建立、儲存後刪除，並未建立持久專案。

### A.2 實作內容

* **`scripts/resolve/resolve_bridge.py`**（純標準庫，可由 ResolvePython 或一般 Python 3.12+ 執行）
  * 以 `DaVinciResolveScript.scriptapp("Resolve")` 連接 Resolve；自動準備 `RESOLVE_SCRIPT_API`／`RESOLVE_SCRIPT_LIB`／`PYTHONPATH`。
  * 建立／載入專案（`ProjectManager.CreateProject/LoadProject`），必要時自動加 timeline 後綴避免重名。
  * 用 `MediaPool.ImportTimelineFromFile(path, {"timelineName": ..., "importSourceClips": True})` 匯入 FCPXML／EDL。
  * 用 `Timeline.GetStartFrame/GetEndFrame/GetTrackCount/GetItemListInTrack` 驗證影格數、軌數、clip 名稱；比對 Tela export 的 expected frames（容差 ±1 frame），不符時記 warning。
  * 專案存檔（`SaveProject`）；可選 `--export-project` 匯出 `.drp`；可選 `--delete-project` **只在本次新建專案（`created=true` 且 `GetName()` 與請求名稱一致）時**刪除，既有同名專案不刪除（warning＋`delete_skipped_reason`）。
  * 驗證：`verification.checks` = `expected_frames_provided`／`frame_count_matches`／`project_saved`／`subtitle_import_ok`／`subtitles_content_imported`；`verified = all(checks)`，`ok=true` 只代表匯入流程完成，`status="pushed"`（verified）或 `"pushed_unverified"`（例如 frame 數不符、`SaveProject=false`、未提供 expected_frames、SRT rollback 失敗、或要求 SRT 但內容被 rollback 未真正匯入）；所有失敗原因都列入 `warnings`。回執頂層另有 `subtitles_imported`（SRT 內容是否真的進入 Resolve）；要求 SRT 但被 rollback 時 `subtitles_imported=false`、`subtitles_content_imported=false`、`verified=false`（不再把空字幕軌算作已驗證）。
  * 可選字幕：`--include-subtitle-track` 以 `Timeline.AddTrack("subtitle")` 加空字幕軌；`--subtitle srt` 以 `MediaPool.ImportMedia` + `AppendToTimeline` 匯入 SRT 後 **用 `Timeline.MoveItems` 把 cues 移回 SRT 時間戳**（Resolve 21.2 會把 cues 附加在時間線結尾，`recordFrame` 對字幕 item 無效）；實測與 fallback 見 §A.7。MoveItems 失敗或位置不符時仍自動 rollback 並補空字幕軌，不謊稱已正確置入。
  * 支援 `--launch-nogui`：若 Resolve 不在跑，自動啟動 `Resolve.exe -nogui` 並輪詢 `scriptapp`（`--stop-resolve` 結束時用 `taskkill /F /T` 整樹關閉）。啟動 Resolve 時會過濾 `PYTHON*`／`RESOLVE_SCRIPT_*` 環境變數（避免 Resolve 內嵌 Python 被外部設定影響）。
  * 所有成功／失敗都輸出結構化 JSON receipt（`schema=tela.resolve_bridge.receipt.v1`）：`ok`、`status`、`resolve.version/launch_nogui/connect_wait_sec`、`export.path/sha256`、`project`、`timeline`（frames/track_counts/tracks/settings）、`subtitles`、`verification`、`warnings`、`error{code,message,details}`；同時寫入 `--receipt <path>` 與 stdout 最後一行 JSON。
  * `--probe` 只連接 Resolve 回報版本／是否在跑，用來檢查環境。

* **`backend/app/delivery/resolve_bridge.py`**
  * `resolve_bridge_status(settings)`：探測 Resolve 安裝（`TELA_RESOLVE_INSTALL_DIR`、標準路徑、Windows `X:\app\Blackmagic Design\DaVinci Resolve`）並回傳誠實狀態：
    * `available`：腳本存在且 Resolve 安裝／scripting 可用（或設了 `TELA_RESOLVE_BRIDGE_CMD`）。
    * `available_needs_resolve`：腳本已實作，但本機找不到／未設定 Resolve；不宣稱已驗證。
    * `unavailable`：橋接腳本檔缺失。
  * `execute_bridge(...)`：以 argv（絕不 `shell=True`）透過 `app.jobs.subprocess_runner.run_process` 執行腳本，沿用 `guards.build_env(data_root)` 的資料根路徑環境、Windows Job Object 終止與 timeout；可注入 runner 供測試。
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

### A.4 真機演練（Windows 主機，2026-12-22，隔離 data root）

在 `Windows 主機` 以本次分支程式碼複本（`<tela-root>\temp\resolve-bridge-drill\repo`）＋隔離 data root（`...\resolve-bridge-drill\data`）跑 in-process FastAPI TestClient（不佔 8000／8765／17860、不動部署 app），用演練用 Ollie 真實成片 `<tela-root>\renders\r_b61a84a5b873.mp4`（12.25s／1376×768／294 幀）：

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

### A.5 已知限制（原 `tela-resolve-webhook` 當時狀態；後續 §A.6–§A.9 已部分補全）

* 真機演練只覆蓋 **FCPXML 匯入**；另外 2026-12-22 的逐類轉場驗證已在 Resolve 21.2.0.5 headless 真機 **EDL 匯入**（`ImportTimelineFromFile` 接受 `.edl`）：兩行 CMX 3600 dissolve 匯入成 `交叉叠化`／Cross Dissolve，transition 位置／時長／總幀數吻合，但 Resolve 會置中 dissolve（clip 剪接點移動半個 dissolve）、clip 離線、timeline 預設 1920×1080、audio track 空；`DIP TO BLACK/WHITE` 註解被忽略。詳見 [`NLE_IMPORT_VERIFICATION.md`](NLE_IMPORT_VERIFICATION.md)。
* 原始演練只驗證 timeline 結構（frame 數、軌數、clip 名稱、設定）；Resolve 內渲染／輸出與字幕 cues 置入已於本分支真機補驗（見 §A.6／§A.7）。
* 原始 SRT 置入只保證空字幕軌；本分支以 `Timeline.MoveItems` 修正（見 §A.7），MoveItems 不可用時仍回退 rollback＋空字幕軌。
* 需要 Resolve Studio 的 External scripting 設定（Local）才能連接既有 GUI 實例；headless `-nogui` 已實測，GUI 連線實測與限制見 §A.9。
* `POST /produce` 一鍵流程本身仍停在 `awaiting_human_review`（deliver 仍為人工步驟）；`deliver` 已可自動觸發 bridge（見 §A.8），`production.service.NOT_IMPLEMENTED` 已移除 `resolve_bridge`。
* 同步長請求：bridge 仍為同步 API（有進程內鎖＋跨進程檔案鎖＋Idempotency-Key，未改成 202 job）；檔案鎖位於 data_root 的 `temp/resolve-bridge/bridge.lock`，適合共用同一 data_root 的多 worker／多實例；若多主機各自有獨立 data_root 則鎖不共享（Resolve 本身也是本機）。`TELA_RESOLVE_BRIDGE_CMD` 若被運維包成 shell（`cmd /c`／`powershell -Command`），placeholder 雖經名稱白名單仍應避免外層 shell（README 已警告）。

### A.6 Resolve 端渲染／輸出（本分支 `tela-resolve-more`，2026-12-22 真機驗證）

`scripts/resolve/resolve_bridge.py` 新增 `--render`：

| CLI 參數 | 說明 |
| --- | --- |
| `--render` | 匯入、存檔／匯出專案後，用 Resolve 的 Project Render API 渲染目前 timeline（順序：`SetCurrentRenderFormatAndCodec` → `SetCurrentRenderMode` → `SetRenderSettings` → `AddRenderJob` → `StartRendering` → 輪詢 `GetRenderJobStatus`，逾時呼叫 `StopRendering`）。 |
| `--render-output <file\|dir>` | 輸出檔或目錄；檔案時 `TargetDir=parent`、`CustomName=stem`，目錄時 `CustomName=timelineName`；省略時預設 `<export dir>/render/<timeline>.mp4`。 |
| `--render-format`／`--render-codec` | 省略時由輸出名稱副檔名對應 `GetRenderFormats()`（例如 `.mp4`→`MP4`），codec 由 `GetRenderCodecs(fmt)` 優先選 `H264`（其次含 264、`H265`、第一項）。 |
| `--render-mode single\|individual` | `single`＝單一輸出（`SetCurrentRenderMode(1)`），`individual`＝逐 clip（`0`）。 |
| `--render-subtitle-format BurnIn\|EmbeddedCaptions\|SeparateFile` | 設定 `ExportSubtitle=true` + `SubtitleFormat`（字幕燒錄／內嵌／分離檔）；未指定則不帶字幕匯出設定。 |
| `--render-timeout`（預設 600s）／`--render-poll-interval`（預設 1s） | 渲染輪詢總時限與間隔。 |

Receipt 新增 `render` 區塊（`requested`／`ok`／`status=complete|failed|timeout`／`job_id`／`job_status`／`completion_percentage`／`format`／`codec`／`render_mode`／`subtitle_format`／`target_dir`／`custom_name`／`output_filename`／`output_path`／`output_size_bytes`／`output_sha256`／`files[]`／`duration_sec`／`error{code,message}`）。`render=true` 時 `verification.checks` 增加 `render_ok`；渲染失敗不改寫 `ok`（仍代表匯入流程完成），但 `verified=false`、`status=pushed_unverified` 並在 `warnings` 記 `render failed: …`。公開回應的 `render` 區塊只留檔名／大小／sha256 等，不含宿主機路徑（`public_receipt`）。

API：`POST /episodes/{ep}/resolve-bridge` body 新增 `render`、`render_output`（限本集 output root；預設 `<episode out>/resolve/render/<export stem>.mp4`，越界回 422 `invalid_path`；拒絕控制字元）、`render_format`、`render_codec`（白名單 `^[A-Za-z0-9][A-Za-z0-9 ._\-+()/]{0,63}$`，禁前導 `-` 與控制字元，不符回 422；允許如 `MXF OP1A`／`H.264 NVIDIA`）、`render_mode`（`single|individual`）、`render_subtitle_format`（`BurnIn|EmbeddedCaptions|SeparateFile`）、`render_timeout`（1–1800s）；`execute_bridge` 在 render 模式下把子行程 timeout 自動拉長至 `max(TELA_RESOLVE_BRIDGE_TIMEOUT, render_timeout + 60)`（上限 3600s）。`TELA_RESOLVE_RENDER_TIMEOUT` 可設未指定 `render_timeout` 時的預設渲染時限（1–1800s，預設 600s）。

**真機結果（Windows 主機，Resolve Studio 21.2.0.5，`-nogui`）**：

* 以 Tela 匯出的 Ollie `r_b61a84a5b873` FCPXML（294 幀／24fps／1376×768）執行 `--render --render-format MP4 --render-codec H264 --render-timeout 300 --export-project … --launch-nogui --stop-resolve --delete-project`：
  * `GetRenderFormats()` 回 `MP4→mp4`、`QuickTime→mov` 等 24 種；`GetRenderCodecs("MP4")` 回 `H.264→H264`、`H.265→H265`、`AV1 8-bit - NVIDIA→AV1YUV420_8_NVIDIA` 等（`GetRenderCodecs("QuickTime")` 回 `{}`）。
  * `SetCurrentRenderFormatAndCodec("MP4","H264")=true`（`GetCurrentRenderFormatAndCodec()` 回 `{"format":"mp4","codec":"H264"}`）、`SetRenderSettings{TargetDir,CustomName,ExportVideo,ExportAudio,SelectAllFrames}=true`、`AddRenderJob()` 回 job id、`StartRendering([job_id])=true`，輪詢 `GetRenderJobStatus` 至 `{"JobStatus":"Complete","CompletionPercentage":100}`（渲染 4.88s，整個 bridge 44.86s 含啟動 Resolve 25.32s）。
  * 產出 `bridge_render.mp4` 16,967,182 B（sha256 `323413cb7f9e9895eec3061d670bcf6b2ed140b6d1708b60a0a1ee95116b7bc4`）；`ffprobe` 驗 `h264`、1376×768、24/1 fps、294 幀、12.25s；`job_info` 記錄 `VideoFormat=MP4`／`VideoCodec=H.264`／`AudioCodec=aac`／`FormatWidth=1376`／`FormatHeight=768`／`RenderMode=Single clip`。
  * `ExportProject` `.drp` 成功（38,092 B）；`SaveProject`／`DeleteProject` 成功，回執 `ok=true`、`verified=true`、`status=pushed`、`verification.checks` 含 `render_ok=true`、`warnings=[]`。
* 限制：只驗 1376×768／24fps／294 幀 MP4 H.264 單 clip；輸出解析度/fps 跟隨 timeline/project 設定（API 未加逐次尺寸覆寫，若要 1080p/4K 請先套交付模板或 project settings）；`QuickTime` codec 清單在 21.2 回空（未測 ProRes 系列）；`individual` 逐 clip 模式未真機跑；渲染時間受機器具體 GPU/timeline 影響，超時會 `StopRendering` 並記 `render_timeout`（不視為 verified）；渲染失敗不阻擋 FCPXML/EDL 匯入 receipt／artifact 產出。

### A.7 SRT 字幕 cues 正確置入（workaround 真機驗證）

Resolve 21.2 scripting 的 SRT 行為（實測）：

1. `MediaPool.ImportMedia([str(srt)])` 可用（回 `MediaPoolItem` 名稱如 `EP01_test`）；**`ImportMedia([{"FilePath": str(srt)}])` 在 21.2 回 `[]`**（bridge 已把字串形式排在前面，dict 形式留作舊版 fallback）。
2. 先 `Timeline.AddTrack("subtitle")`（或讓 append 自建）再 `MediaPool.AppendToTimeline([{"mediaPoolItem": item, "trackIndex": 1, "recordFrame": timeline_start}])`，cues 會被附加在 **timeline 結尾之後**（`recordFrame` 對字幕 item 無效；例如 294 幀 timeline → 294+ 的 2 段 cues：`294–342`／`390–450`，timeline end 294→450）。
3. **workaround：`Timeline.MoveItems(items, {"trackIndex": 1, "startFrame": <expected_first_cue_frame>}, moveLinkedItems=False)`** 可把最左 cue 移到 SRT 第一句的預期起點，其餘 cues 保持相對間距；Resolve 同時把 timeline end 還原成原長度（450→294）。bridge 先用簡易 SRT parser 算預期 frames（`timelineStart + round(sec * timelineFrameRate)`），MoveItems 後再讀 `GetItemListInTrack("subtitle", 1)` 驗證每句 `GetStart()/GetEnd()` 與預期差 ≤1 幀。
4. `MediaPool.ImportTimelineFromFile(srt, …)` 回 `null`（21.2 不支援把 SRT 當 timeline 匯入）。

實作（`_add_subtitle`）：

* 先確保 subtitle track 存在；append 後若 timeline 被延長或 cue 位置不符 → 呼叫 `MoveItems`。成功且 cues 全數吻合、timeline end 還原 → `srt_imported=true`、`method="append_move_items"`、`timeline_extended=true`（記錄 append 時曾延長）、`moved=true`、`cues_match=true`、`cue_count/cue_count_expected`、`reported_cues[]`（track/name/start/end/duration，最多 32 句）、`timeline_end_before/after_append/after`、`timeline_end_restored=true`；`verification.checks.subtitles_content_imported=true`，可達 `verified=true`。
* MoveItems 失敗或位置/長度驗證不通過 → 維持原本 rollback fallback（`DeleteTrack`／`DeleteClips` 還原 timeline，補空字幕軌，`srt_imported=false`、`method="rollback"`、warning 明列「extended the timeline … rolled back」），不謊稱已置入。
* SRT 無有效時間戳或 timeline fps 無法讀取時不硬移，走 rollback。

**真機結果（Windows 主機，Resolve 21.2.0.5 `-nogui`，Ollie FCPXML 294 幀 + 2 句 SRT：`00:00:00,000–00:00:02,000` "Hello Ollie"、`00:00:04,000–00:00:06,500` "Great work today!"）**：

* 回執 `subtitles.method="append_move_items"`、`srt_imported=true`、`moved=true`、`cues_match=true`、`cue_count=2`、`cue_count_expected=2`、`timeline_end_before=294`、`timeline_end_after_append=450`、`timeline_end_after=294`、`timeline_end_restored=true`；`reported_cues` 為 `Hello Ollie 0–48`（48 幀＝2s@24fps）與 `Great work today! 96–156`（60 幀＝2.5s），`timeline.tracks` subtitle track 1 有 2 items、video 1／audio 1 不變；`verified=true`、`warnings=[]`。
* burn-in 驗證：同一 timeline 以 `--subtitle` + `--render-subtitle-format BurnIn` 真渲染 `bridge_render_burnin.mp4`（`render.ok=true`、`verified=true`、`deleted=true`）；與未燒錄字幕的 `bridge_render.mp4` 以 ffmpeg `ssim` 比對 **All:0.9969**（Y 0.9967／U 0.9974／V 0.9977），確認字幕像素有進入輸出畫面（相同來源、相同編碼參數下無字幕兩次渲染應幾乎一致）。未做逐句 OCR 驗證。
* 仍保留操作手冊 fallback：若遇到 MoveItems 不可用的 Resolve 版本，bridge 會 rollback 並留空字幕軌；可在 Resolve UI 以「Import SRT」手動匯入／拖入 subtitle track（或用 deliver 已產生的 `full_subs` 燒錄成片作兜底）。

### A.8 Deliver 自動觸發 Resolve Bridge（非阻塞、可重試、可記錄）

* 設定開關：`Settings.resolve_bridge_auto_on_deliver`（YAML key）／`TELA_RESOLVE_BRIDGE_AUTO_ON_DELIVER=1`（預設 false）；單次請求可用 `DeliverRequest.auto_resolve_bridge`（`true`/`false` 覆寫設定，`null` 跟隨設定）。
* 流程：`POST /episodes/{ep}/deliver` 成功（非 idempotent replay）後，在 webhook dispatch 後（交易外）建立 `resolve_bridge_auto_run` 列（`status=queued`）並排入背景執行（預設 `threading.Thread(daemon)`；`app.state.resolve_bridge_auto_executor` 可注入同步 executor 供測試）。背景 worker 依 `delivery_id`/`cut_id`/`cut_version` 重讀 episode/cut（cut 必須仍 frozen；版本變更記 `cut_version_mismatch`），取得與手動 endpoint 相同的進程＋檔案鎖後呼叫共享的 `push_to_resolve`（匯出 FCPXML/EDL → 執行 bridge → receipt artifact／`resolve_bridge.completed` 事件／webhook），最後把結果寫回 run 列。
* **失敗不阻塞 deliver**：任何 bridge 錯誤（Resolve 未安裝/未啟動、`resolve_bridge_busy`、匯入/渲染失敗、腳本逾時）只記在 run 列（`status=failed`、`error={"code","message","details"}`，路徑脫敏）並回傳在 deliver 回應的 `resolve_bridge_auto`；deliver 本身仍 200、deliverables 不變。排程階段若異常也只回 `resolve_bridge_auto.triggered=false` + error，不影響 deliver。
* 回應 `resolve_bridge_auto`：`enabled`／`source`（`settings`｜`request`）／`triggered`／`run_id`／`status`／`ok`／`verified`／`error`／`retry_endpoint`／`list_endpoint`／`run`（`run_id`、`episode_id`、`series_id`、`delivery_id`、`cut_id`、`cut_version`、`status`、`trigger`、`attempts`、`format`、`ok`、`verified`、`receipt_artifact_id`、`result{format,version,sha256,bridge_status,receipt_status,project_name,timeline_name,receipt_artifact_id,receipt_url,subtitles,render,resolve,timeline,warnings}`、`error`、`timestamps`、`retryable`、`retry_endpoint`、`list_endpoint`）；`idempotent_replay` 時 `triggered=false`、`reason=idempotent_replay` 且不新增 run／receipt／事件。
* 端點：
  * `GET /api/v1/episodes/{ep}/resolve-bridge/auto?limit=20`（scope `read`，series 範圍檢查）：回 `episode_id`、`auto_enabled`、`auto_enabled_source`、`options`（自動 push 的預設 `format`／`launch_nogui`／`launch_gui`／`stop_resolve`／`delete_project`／`include_subtitles`／`render` 等）、`reaped_interrupted`（本次 stale 回收數）與 `runs[]`（最新在前，最多 100）；列出時會順手回收 stale 的 queued/running 列（見下）。
  * `POST /api/v1/episodes/{ep}/resolve-bridge/auto/{run_id}/retry`（scope `produce`，202）：只允許重試 `failed` 的 run（其他狀態回 409 `resolve_bridge_auto_not_failed`）；先驗證 run 屬於該集（未知／他集回 404），再對 stale 的 `queued`/`running` 做回收，重設為 queued（保留 `attempts` 累計，worker 執行時 `attempts+1`）並重新排入背景；新鮮（未超過 stale 門檻）的 `queued`/`running` 仍回 409 `resolve_bridge_auto_running`；重試沿用當下 `app.state.resolve_bridge_runner`／webhook transport。手動重試等價路徑仍是 `POST /episodes/{ep}/resolve-bridge`。
* **重啟／被殺執行緒回收（stale / interrupted）**：背景執行是 in-process daemon thread，若程序重啟、崩潰或關閉，留在 `queued`/`running` 的列不可能再由舊執行緒完成。`app` lifespan 啟動時（`main.create_app`）會呼叫 `recover_interrupted_auto_runs(force=True)`（delivery schema 尚未建立時安全回 0，不會提前建表），把所有 `queued`/`running` 列標成 `status=failed`、`error.code="interrupted"`（`details.reason="interrupted"`、`recovered_by="startup"`）、`finished_at/updated_at` 更新、清 `ok/verified/receipt_artifact_id/result_json`，之後即可正常 retry。非啟動路徑（retry 端點與 list 端點）以 `force=False` 回收 stale 列：年齡超過 `TELA_RESOLVE_BRIDGE_AUTO_STALE_SEC`（預設 `TELA_RESOLVE_BRIDGE_TIMEOUT + TELA_RESOLVE_RENDER_TIMEOUT + 120s`，即 180+600+120=900s；範圍 30–7200s），以 `updated_at`（fallback `started_at`／`created_at`）判斷，`details.recovered_by="stale_timeout"`。若時間戳缺失或無法解析亦視為 stale 回收。回收只影響 bookkeeping 列，不會觸碰 Resolve 進程或已寫入的 receipt。
* 自動 push 選項（env／YAML adapter config，預設值）：`TELA_RESOLVE_BRIDGE_AUTO_FORMAT`=`fcpxml`、`..._SUBTITLES`=true、`..._SUBTITLE_TRACK`=false、`..._LAUNCH_NOGUI`=true（若 `..._LAUNCH_GUI=true` 則預設不 launch nogui）、`..._STOP_RESOLVE`=true（只停本次 bridge 自己啟動的 Resolve）、`..._DELETE_PROJECT`=false（預設保留 timeline 供剪輯）、`..._RENDER`=false、`..._FORCE`=false。
* `POST /produce` 一鍵流程仍停在 `awaiting_human_review`（不自動 deliver），但 handoff 已加 `links.resolve_bridge`／`links.resolve_bridge_auto` 與 `resolve_bridge_auto` 開關說明，`production.service.NOT_IMPLEMENTED` 移除 `resolve_bridge`（僅保留 `deliver` 等人工步驟）；`_dry_run` plan 同步列 `resolve_bridge_auto`。
* 測試（`test_delivery_resolve_bridge_auto.py`）：停用時不排程；settings／env／body 覆寫；成功寫 receipt artifact＋事件＋run 列；失敗仍 200 且 error 脫敏（含 `external_scripting`／hint）；retry 202 成功 attempts=2；idempotent replay 不重送；busy lock 記 `resolve_bridge_busy` 後 retry 成功；retry 404／新鮮 running 409／succeeded 409 `resolve_bridge_auto_not_failed`／stale running 回收後可 retry 成功；list 端 stale 回收（`reaped_interrupted`）；啟動 recovery 把 queued/running 標成 `interrupted` 且可 retry；列表／options；produce handoff。另加 render_format/render_codec 白名單 422 測試（前導 `-`、`--delete-project`、換行、分號、NUL）與含空格合法值（`MXF OP1A`／`H.264 NVIDIA`）。
* **真機 API 演練（Windows 主機，2026-12-22，隔離 data root `<tela-root>\tela-resolve-more-20261222\data_api`）**：以本分支程式碼複本＋部署 venv（Python 3.14.7）in-process FastAPI TestClient（不佔 8000／8765／17860、不動部署 app），`app.state.resolve_bridge_auto_executor = lambda fn: fn()`（同步等待結果）、`TELA_RESOLVE_BRIDGE_AUTO_DELETE_PROJECT=1`；Ollie `r_b61a84a5b873` 建 cut→approve→Q3 pass→`POST /episodes/EP01/deliver` body `{"mode":"auto","burn_in":false,"include_stems":false,"auto_resolve_bridge":true}`：deliver **200**（合成測試素材故 `degraded=true`，deliverables 含 SRT），`resolve_bridge_auto`：`enabled=true`、`source=request`、`triggered=true`、`run_id=rba_fd6f961ec70c4014`、`status=succeeded`、`ok=true`、`verified=true`、`error=null`；run `attempts=1`、`result.receipt_status=pushed`、`receipt_artifact_id=art_bdc7e66f80784fd7`、`project_name=tela_EP01_cut_967b2007e9b247d8_v2_fcpxml`、`resolve.connection_mode=launched_nogui`／`version=21.2.0.5`／`connect_wait_sec=16.18`；deliver 產生的 2 句 SRT（`0–147`／`147–294`）由 bridge 以 `append_move_items` 置入（`timeline_end_after_append=588`→`timeline_end_after=294`、`cues_match=true`、`reported_cues` 兩句）；`resolve_bridge.completed` 事件 1、`resolve_bridge_receipt` artifact 1、`GET /episodes/EP01/resolve-bridge/auto` 回 1 run（`auto_enabled=false` 因僅 per-request 覆寫）；Resolve 專案已由 auto 選項刪除（`DELETE_PROJECT` 後 project library 0 殘留）。

### A.9 GUI（非 headless）連線與 External scripting 診斷

* `resolve_bridge.py` 新增 `--launch-gui`（`launch_resolve_gui`，與 `--launch-nogui` 互斥，兩者同傳回 `invalid_args`）；未指定 launch 旗標時直接匯入 `DaVinciResolveScript` 並 `scriptapp("Resolve")` 連接既有實例（GUI 或 headless 皆可），回執 `resolve.connection_mode`=`existing|launched_nogui|launched_gui`、`launch_gui` 旗標。指定 launch 旗標時會先嘗試連接既有實例，連不到才啟動（`--launch-nogui` 會重用已存在的 Resolve，不再盲目開第二個；`--stop-resolve` 只停自己啟動的 process tree）。
* `resolve_bridge_status()` 與 probe／錯誤診斷新增 `external_scripting`：`{"required":"local","preference":"Preferences > System > General > External scripting using","detected":"local|network|none|unknown","source":"env|config_file|not_detected","ok","note"}`。`detect_external_scripting` 以唯讀方式掃 Resolve 偏好檔（Windows `%APPDATA%\Blackmagic Design\DaVinci Resolve\Preferences\{config.dat,config.dat.bak,config.user.xml,UI.preset}`、`%PROGRAMDATA%\...\config.dat`；macOS `~/Library/Application Support/Blackmagic Design/DaVinci Resolve/...`；Linux `~/.config/...`），也接受 `TELA_RESOLVE_EXTERNAL_SCRIPTING=none|local|network` 明確覆寫。Resolve 21.2 在 Windows 主機 新安裝的偏好檔中找不到可讀的 external scripting key，因此 `detected` 會誠實回 `unknown`（`source=not_detected`）；`note`／錯誤 `hint` 一律明寫需把 `Preferences → System → General → External scripting using` 設 `Local`（Resolve Studio）。`resolve_not_running`／`resolve_script_api_missing` 失敗細節帶 `hint`＋`external_scripting`；API 錯誤映射保留此欄位。
* **真機 GUI 實測（Windows 主機，SSH session 啟動 `Resolve.exe` 無 `-nogui`）**：
  * Resolve GUI 可啟動並在約 21–32s 後監聽 127.0.0.1:1144；同機 `scriptapp("Resolve")` 可連接、`GetVersionString()` 回 21.2.0.5、`resolve_bridge.py --probe` 回 `probe_ok`（`current_project=Untitled Project`）——代表此安裝（Resolve Studio）的 external scripting 至少允許 Local 連線。
  * 但在此**非互動 SSH session 的 GUI process** 中，`ProjectManager.CreateProject()` 回 `None`、`LoadProject()` 回 `None`、`DeleteProject()` 回 `false`（重試多次、等待 12s 亦同；headless 完全相同程式碼則正常）。因此 GUI 模式在此環境只驗到「連線／probe」，未能完成專案建立→匯入→存檔流程；推測與非互動 desktop session 的 Project Manager 未就緒有關（未在互動桌面驗證）。`project_create_failed` 錯誤細節已加 hint 導向 headless 或確認 Local 設定。
  * 操作建議：自動化／伺服器請用 `launch_nogui=true`（headless 已完整驗證渲染／字幕／匯入）；若要用編輯者已開的 GUI 實例，請在互動桌面確認 Preferences → System → General → External scripting using = Local，再呼叫 `POST /episodes/{ep}/resolve-bridge`（不帶 launch 旗標）或 `launch_gui=true`（會先重用既有實例）。GUI 專案庫變更流程（建立／匯入／匯出／刪除）在非互動 SSH session 仍未成功；**互動桌面 GUI 已於 2026-12-25 在 macOS 開發機實測通過**，見 §A.10。

### A.10 互動桌面 GUI 端到端實測（macOS 開發機，2026-12-25，Resolve 21.2.0.5 GUI）

* **範圍**：本專案剪輯／交付只用 DaVinci Resolve（Windows 主機 headless 與 macOS 開發機 GUI）；**Final Cut Pro 不適用、不列入支援**（FCPXML 只是交換格式名稱）。
* **環境**：macOS 開發機已登入的互動桌面，DaVinci Resolve 21.2.0.5 以 GUI 常駐（External scripting = Local）。腳本以 `DaVinciResolveScript.scriptapp("Resolve")` 直接連上既有 GUI 實例，**未啟動／未重啟／未關閉 Resolve、未改偏好、未動使用者既有專案**。FCPXML 由 repo 的 `resolve-export` 產生器（`backend/app/delivery/resolve_export.py`，in-process TestClient＋隔離 data root＋ffmpeg 產生的真實 1376×768／24fps／48 幀樣本片段）輸出。
* **流程與結果（全部 PASS）**：
  1. **CreateProject**：`ProjectManager.CreateProject("tela-gui-test-…")` 回傳非 `None` 的 `Project`；`GetCurrentProject().GetName()` 等於該名稱；`GetCurrentDatabase()` = `{"DbType":"Disk","DbName":"Local Database"}`；GUI 視窗標題即時變成該專案名。
  2. **ImportTimelineFromFile（FCPXML ×2）**：A（3 clips×48 幀＋fade 12＋dissolve 6）→ timeline 0–126 幀、video 1 軌 5 items（`r1.mp4` 0–36／`交叉叠化` Cross Dissolve 36–48 dur 12／`r2.mp4` 36–78／`交叉叠化` 78–84 dur 6／`r3.mp4` 78–126）、audio 1 軌 3 items，全部有 media pool item，設定 1376×768／24fps——與 Windows headless 逐類驗證結果一致；B（2 clips×48 幀）→ timeline 0–96 幀、video/audio 各 2 items。`importOptions` 的 `timelineName`、`importSourceClips: True`、`sourceClipsPath` 都生效；`GetTimelineByIndex` 見兩條 timeline。
  3. **匯出專案**：`ExportProject(projectName, filePath, withStillsAndLUTs=True)` 回 `true`（**pyi 第三個參數是 `withStillsAndLUTs`，不是 `isArchive`**）→ `.drp` 為 ZIP 容器（`PK` 開頭）。`ArchiveProject(projectName, filePath, isArchiveSrcMedia=True, isArchiveRenderCache=True, isArchiveProxyMedia=False)` 回 `true` → 產生 `.dra` **目錄**（`project.drp` ＋ `MediaFiles/` 內含來源媒體複本）；同一 project 以 `(False, False, False)` 呼叫 `ArchiveProject` 回 `false`（本版只支援帶來源媒體的封存）。
  4. **CloseProject／DeleteProject**：`CloseProject(project)` 回 `true`，目前專案變成新的 `Untitled Project`；`DeleteProject(projectName)` 回 `true`，`GetProjectListInCurrentFolder()` 由 `[projectName]` 變 `[]`，專案庫磁碟目錄亦無殘留（delete_verification 以 API 回傳＋資料夾列表確認）。
* **GUI/API 觀察（給 bridge 使用者）**：
  * `GetProjectListInCurrentFolder()` 在**專案仍開著且尚未 `SaveProject()`** 時看不到剛 `CreateProject()` 的專案，回傳空清單（專案庫磁碟亦尚無資料夾）；`SaveProject()` 之後列表與磁碟都出現該專案。因此「CreateProject 成功」以回傳非 `None` ＋ `GetCurrentProject().GetName()` 為準，列表檢查放在 `SaveProject()` 之後（bridge 現行流程本就會存檔）。
  * 未存檔的 untitled 專案（GUI 啟動時的預設空白專案）只存在記憶體：`CreateProject()` 會直接切換離它，不留磁碟紀錄。
  * `SaveProject()` 在 `ProjectManager`（不是 `Project`）。GUI 視窗在非前景的 Stage Manager 階段時一般視窗截圖取不到像素；本輪以 `orca computer get-app-state --restore-window`（screenCaptureKit）逐階段截圖＋無障礙樹文字作為 GUI 證據。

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
* **測試**：`backend/tests/test_delivery_webhook_subscriptions.py`（3 函式：admin-only／URL 政策／events 驗證／secret 一次與輪換／update/delete／list filters；test send 簽章＋回執＋log 不洩漏／failure retry／blocked＋deliveries；deliver 與 legacy 並存＋replay 不重送＋delivery history）；`backend/tests/test_ops_daily_reports.py`（4 函式：GET lazy 不落庫／POST admin＋persist revision／legacy+managed fake transport 簽章＋payload／CLI 落盤與 `--push`）。全部 `httpx.MockTransport`／tmp_path，不發真網路、不動 Windows 主機。
