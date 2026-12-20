# Tela 學習落地整合（第一階段）— P1-7 / P1-2 / P0-3 / P1-1 / P1-3 / P1-4

本文件記錄 H3-tela-Studio 學習落地模組（PR #64 / #66 / #67 已合併 main）在
**第一階段安全整合**中實際接線的端點、設定、資料流，以及仍屬第二階段（需等
PR #62 / #68 合併、或需動保留檔）的待接清單。

第一階段原則：**不改 PR #62 / #68 會改動的保留檔**（`engine/tela.py`、
`engine/tela_serve.py`、`engine/tela_messages.py`、`engine/tela_preflight.py`、
`generation/**`、`main.py`、`docs/API_AND_MCP.md`、`docs/IMPLEMENTATION_STATUS.md`、
`docs/OPERATIONS-P-WORKBENCH.md`、`docs/TELA_SERVE_AND_ERRORS.md`、
`config/tela-presets/**`、`mcp_server/rest_specs.py`、`audio/mastering.py`、
`jobs/scheduler.py` 與其保留測試），只接線到允許修改的
`core/guards.py`、`engine/base.py`、`pipeline/**`、`delivery/**`、
`production/**` 與新模組本身。

---

## 1. 修改／新增檔案一覽

| 類型 | 檔案 | 說明 |
| --- | --- | --- |
| 新增 | `backend/app/delivery/metadata_flow.py` | 內嵌元數據開關、寫入/讀回、狀態包裝（MP4 + PNG） |
| 修改 | `backend/app/delivery/embedded_metadata.py` | `_run_tool` / `write_mp4_metadata` / `read_mp4_metadata` 增加可選 `env=`（向後相容） |
| 修改 | `backend/app/delivery/assemble.py` | 真實 assemble 完成驗證後、計算 sha256/artifact 前寫入 MP4 metadata |
| 修改 | `backend/app/delivery/deliver.py` | `full_subs` / `full_nosubs` 產出後、checksum 前寫入 delivery metadata；記錄狀態與 warning |
| 修改 | `backend/app/delivery/routes.py` | 新增 `GET /api/v1/episodes/{ep}/artifacts/{artifact_id}/embedded-metadata` |
| 新增 | `backend/app/pipeline/window_service.py` | P1-2 服務層（幾何規劃 + prompt 拆分/驗證 + 預檢錯誤） |
| 修改 | `backend/app/pipeline/models.py` | `WindowPlanRequest`；`PromptTaskCreate` 新增 opt-in 分窗欄位 |
| 修改 | `backend/app/pipeline/router.py` | 新增 `POST /api/v1/pipeline/window-plan` |
| 修改 | `backend/app/pipeline/service.py` | prompt task 可選分窗（只有多窗才寫入 `windowing` 區塊） |
| 修改 | `backend/app/production/service.py` | 若 prompt task payload 有 `windowing`，傳入 writer request 並摘要進 production stage 結果 |
| 修改 | `backend/app/core/guards.py` | 新增 `apply_ascii_path_env` 與 `build_env(..., ascii_paths=False, alias_root=None)`（opt-in，POSIX no-op） |
| 修改 | `backend/app/engine/base.py` | `RenderSpec` 新增 `validate_video_frames` / `effective_frames` / `needs_windowed` / `window_plan` / `option_payload` / `validate_options`；`CapabilityReport.merge_capability_hints` |
| 新增測試 | `backend/tests/test_integration_learn_delivery.py` | P1-7 真 ffmpeg + fake runner + 開關/失敗/degraded/讀回 API |
| 新增測試 | `backend/tests/test_integration_learn_pipeline.py` | P1-2 service + endpoint + prompt tasks + production stage result |
| 新增測試 | `backend/tests/test_integration_learn_hooks.py` | P0-3 guards + P1-1 RenderSpec + P1-3 option hooks + P1-4 capability hints |

---

## 2. P1-7 內嵌元數據接入 delivery（已接線）

### 2.1 開關與設定

- 環境變數 `TELA_EMBED_METADATA`：**預設開啟**；值為 `0` / `false` / `no` / `off` /
  `disable` / `disabled`（大小寫忽略）時停用，狀態記為
  `status="disabled", reason="env_disabled"`。
- 函式：`app.delivery.metadata_flow.metadata_embedding_enabled()`；
  `embed_mp4_metadata` / `embed_png_metadata` / `embed_artifact_metadata` 也接受
  明確 `enabled=` 參數（服務與測試用）。
- 無新增 `Settings` 欄位（避免動 `core/config.py` 與部署設定）；若之後要放進
  YAML/config，可於第二階段再加。

### 2.2 實際資料流

1. **assemble（`backend/app/delivery/assemble.py`）**
   - ffmpeg concat/mix/mux 成功、`_verify_render_outputs` 通過後；
   - 於 `media = {}`（`media_summary` 計算 sha256 / size / ffprobe）**之前**呼叫
     `embed_artifact_metadata(final_output, payload, runner=runner)`；
   - payload（安全、無路徑/密鑰）：`schema_version=1`、`artifact_kind="assembled_video"`、
     `job_id`、`cut_id`、`cut_version`、`episode_id`、`series_id`、`audio_policy`、
     `expected_frames`、`expected_duration_sec`、`fps`、`embedded_at`；
   - 因此最終 `media["assembled"]["sha256"]`、artifact 的 `sha256` / `size_bytes` 與
     寫入 metadata 後的檔案一致；manifest / response 的 `embedded_metadata`
     記錄狀態；失敗時 `warnings` 加入 `embedded_metadata_failed:<原因>`，但影音
     媒體本體仍以 ffmpeg 驗證結果為準（不假成功、明示 warning）。
2. **deliver（`backend/app/delivery/deliver.py`）**
   - 真實交付分支在 `shutil.copyfile` / 字幕燒錄產出 `full_subs`、`full_nosubs`
     之後、`full_probe` 與 `prelim` checksum 之前，對兩個檔案各寫一次；
   - payload：`artifact_kind="delivery_video"`、`deliverable="full_subs"|"full_nosubs"`、
     `delivery_id`、`delivery_version`、`cut_id`/`cut_version`、`episode_id`/`series_id`、
     `audio_policy`、`expected_frames`、`expected_duration_sec`、`burned_in`、
     `embedded_at`；
   - 之後才計算 `deliverables` / `checksums` / manifest / audit 的 sha256，且
     `verify_delivered_checksums` 驗證一致；
   - degraded/placeholder（JSON 假影片）不嘗試寫入，狀態記為
     `status="skipped", reason="placeholder_not_media"`。
3. **寫入方式**
   - MP4：`embedded_metadata.write_mp4_metadata`，list argv、`-map 0 -map_metadata 0
     -c copy -movflags +faststart -metadata comment=<JSON envelope>`；先寫目標
     同目錄暫存檔再 `os.replace`（原地覆寫安全、Windows 檔鎖失敗會回結構化錯誤）；
     透傳 `runner.environment()`，子程序仍受 `core.guards.build_env` 的
     TMP/TEMP 路徑保護。
   - PNG：`embedded_metadata.write_png_itxt`（純 Python、不動 IDAT、原子替換）；
     `embed_png_metadata` 已提供並有測試，但目前 delivery 流程沒有 PNG 成片輸出
     （封面/縮圖流程不存在），故尚未有實際呼叫點；新增圖片輸出時直接呼叫
     `embed_artifact_metadata` 即可。
4. **不可寫/跳過模式（不失敗，記狀態）**
   - `metadata_flow` 收到注入的 fake runner（非 `FfmpegRunner`）→
     `status="skipped", reason="runner_not_real"`（fake runner 只產 placeholder bytes）；
   - placeholder/degraded → `placeholder_not_media`；
   - ffmpeg 缺席/執行失敗/逾時 → `status="failed"` + `reason`（如 `ffmpeg_unavailable`、
     `ffmpeg_failed`、`ffmpeg_timeout`）+ `warnings` 明示；
   - 不支援的副檔名 → `skipped` / `unsupported_media_type`。
5. **讀回 API / helper**
   - Helper：`app.delivery.metadata_flow.read_embedded_metadata(path, runner=..., key=...)`
     （MP4 用 ffprobe `format_tags=comment`；PNG 讀 iTXt；檔案不存在、缺 binary、
     非本專案 comment 都回結構化結果，不丟例外）。
   - 新端點（需 `read` scope）：
     `GET /api/v1/episodes/{ep}/artifacts/{artifact_id}/embedded-metadata`
     回傳 `artifact_id`、`kind`、`path`、`sha256`、`source`（`embedded` 或退回
     `sidecar`）、`embedded`（`present`/`recognized`/`schema`/`data`/`raw`/`reason`/
     `media_type`）、`sidecar`（原本結構化 artifact metadata）。
   - sidecar `.sidecar.json` / delivery manifest / audit 仍是結構化主檔；內嵌只是
     隨檔案的副本。
6. **相容性**
   - `-c copy` 不重編碼，packet 內容不變；`+faststart` 只重排 moov；既有真實
     assemble/deliver 測試（frame count / duration / stream / checksum）全數保持綠。
   - fake runner 測試的 `fake.commands` 數列不變（metadata 走嵌入式 helper，不混入
     plan commands；只有 `FfmpegRunner` 才執行）。

---

## 3. P1-2 分窗提示詞接入 pipeline / production（已接線）

### 3.1 服務函式

`backend/app/pipeline/window_service.py`：

- `resolve_window_geometry(total_frames, *, window_frames=None, overlap_frames=39, vram_gb=None, fps=24.0)`：
  `window_frames` 優先；否則有 `vram_gb` 用 `tela_frames.single_max_frames(vram_gb)`；
  否則預設 481；檢查 `total_frames`/`window_frames` 為合法 `17n+5`、重疊 < 窗口；
  回傳 `plans`（`pipeline.windowing.plan_windows`，1-based）。
- `plan_prompt_windows(total_frames, *, prompt=None, beats=None, segments=None,
  source_prompt=None, window_frames=None, overlap_frames=39, vram_gb=None,
  fps=24.0, schema=None, windowed=True, include_template=False)`：
  - **單窗**（`total_frames <= window_frames`）：原 prompt **原樣不變**回傳
    `segments=[prompt]`、`contract={"ok": True, "skipped": True, "reason": "single_window"}`；
  - **多窗 + `prompt`**：呼叫 `windowing.split_prompt_windows`
    （H3 六段式 / 本地三欄式自動偵測或 `schema=` 指定），再用
    `contract_checks(..., source_prompt=prompt)` 驗證；
  - **多窗 + `beats`**：`storyboard_prompt` + `split_prompt_windows`（H3 schema）
    + `contract_checks`；回傳每窗完整 prompt 與窗口 metadata；
  - **`segments`**：外部改寫後的段數/契約預檢（`validate_segments_count` +
    `contract_checks`）；
  - 錯誤（皆為 `app.core.errors.Error` 結構化回應）：
    - `422 invalid_window_plan`（非法幀數/窗口/重疊/超過 VRAM 單次上限等）
    - `422 invalid_prompt`（`PromptFormatError`，details 含 `prompt_error`）
    - `422 window_segment_count_mismatch`（details：`expected`/`actual`/`problems`）
    - `422 window_contract_failed`（details：`problems`/`contract`）
    - `422 invalid_input`（同時提供多種來源）
    - **`409 windowed_required`**（`windowed=False` 但時間軸超過單次上限；
      details 含 `window_count`/`windows`）

### 3.2 新端點

`POST /api/v1/pipeline/window-plan`（pipeline router 已由 main 掛載，無需改
`main.py`；需 `read` scope）：

Request（`WindowPlanRequest`，`extra="forbid"`）：
`total_frames`（必填，1..14404）、`fps`（24）、`window_frames`、`overlap_frames`（39）、
`vram_gb`、`windowed`（true）、`prompt`、`beats`、`segments`、`source_prompt`、
`prompt_schema`（相容別名 `schema`）、`continuation_style`（`zh`/`en`）、
`include_template`。

Response 重點：`ok`、`mode`（`single`/`windowed`/`validated`/`plan`）、`windowed`、
`single_window`、`total_frames`、`fps`、`window_frames`、`overlap_frames`、`vram_gb`、
`single_max_frames`、`window_count`、`windows[]`（每窗 start/end/effective/秒數）、
`segments[]`、`segment_count`、`contract`（`ok`/`problems`/`shot_segments`/
`dialogue_segments`）、可選 `rewrite_template`（外部 LLM 改寫工單）。

### 3.3 Prompt task 與 production 接線

- `POST /api/v1/episodes/{episode_id}/prompt-tasks` 新增可選欄位（預設全部關閉，
  **單窗時 payload 與回應完全同舊行為**）：
  `windowed: bool = false`、`window_frames`、`window_overlap_frames`（39）、`vram_gb`。
- 當 `windowed`/`window_frames`/`vram_gb` 有指定且 `type="video"`：
  - 呼叫 `plan_prompt_windows` 以該 shot 的 beats 產分窗 H3 prompt；
  - 只有 `window_count > 1` 才寫入 `payload["windowing"]` 與
    `payload["validation"]["windowing"]`（含 `windows`、`segments`、`contract`），
    並在建立回應加 `windowing.tasks[]` 摘要；
  - 驗證失敗（如非法 window_frames）回 422，不建立該 task。
- `backend/app/production/service.py`：`_auto_write_prompt_for_shot` 若 task payload
  有 `windowing`，會把區塊傳入 writer request，並在 production
  `prompt_writing.items[]`（stage 結果）加入
  `windowing={windowed, window_count, window_frames, overlap_frames, segment_count,
  contract_ok}`。目前 production 建立的新 task 仍未提供 windowed 請求參數
  （列第二階段）；已存在的 windowed prompt task 經 `produce --auto_prompt` 會帶出摘要。

---

## 4. P0-3 路徑 alias 安全 hook（已加 helper，spawn 尚未接）

- `backend/app/core/guards.py`：
  - `apply_ascii_path_env(env, *, data_root=None, alias_root=None, anchor_root=None,
    paths=None, force=False, ops=None)`：POSIX 且 `force=False` 為**純 no-op**（回傳
    副本、不改輸入）；Windows 或 `force=True` 時呼叫
    `core.paths.build_ascii_env`（與 `prepare_tela_paths` 同一套別名層，轉換
    `TMP`/`TEMP`/`TMPDIR`/`TELA_CACHE`/`TELA_MODELS`/`H3_MODELS` 等已知路徑變數，
    無關 env 原樣保留）；任何失敗 fallback 回原始 env。
  - `build_env(data_root, base=None, *, ascii_paths=False, alias_root=None)`：
    預設 `ascii_paths=False`，**完全維持既有 env 值**；`ascii_paths=True` 時最後套用
    `apply_ascii_path_env`（POSIX 等值不變）。
- 尚未接線：真正的 tela spawn 在保留檔 `engine/tela.py` / `engine/tela_serve.py`，
  本階段不動；列第二階段（在那裡對 `RenderSpec`/serve env 呼叫
  `build_env(..., ascii_paths=True)` 或 `prepare_tela_paths`）。

## 5. P1-1 / P1-3 / P1-4 engine/base 不破壞 hooks

- `RenderSpec` 新增方法（`__post_init__` 只保留原有 `frames<=0`/`fps<=0` 檢查，
  **不強制**所有 spec 改 `17k+5`，避免破壞靜態圖 `frames=1` 與既有 mock/tests）：
  - `is_static_image`：`frames == 1`。
  - `validate_video_frames()`：回傳 `frames/fps/static_image/valid_video_frames/
    snapped_frames/problems/ok`；294、192 合法；`frames=1` 標 static（ok 但不列
    非法）；288 等非法影片幀數列 `frames_not_17k_plus_5` 並建議 `snapped_frames=294`；
    >14404 列 `frames_exceed_max` 且不建議 snap。
  - `effective_frames()`：靜態回 1；非法影片回 snap 後值。
  - `needs_windowed(vram_gb)`：以有效幀數對 `tela_frames.needs_windowed` 判斷。
  - `window_plan(vram_gb=..., window_frames=..., overlap_frames=39)`：回傳
    `tela_frames.plan_windows` 的 dict 列表（靜態圖回單窗 `[0,1)`）。
  - `option_payload()` / `validate_options(context=None)`：把 `sampling`+`extra`
    攤平成 `tela_rules` payload，套用 `validate_option_conflicts`（P1-3），
    自動 drop/rewrite 與 error 以純 dict 回傳、不修改 spec。
- `CapabilityReport.merge_capability_hints(hints)`（P1-4）：合併
  `tela_caps.to_capability_hints` 的 Tri 字串；既有已知值優先、`unknown` 不覆蓋
  已知值、`unknown` 可被新證據升級；notes 合併、probe 摘要放
  `doctor["binary_probe"]`；回傳新 frozen report。
- 尚未接線（第二階段）：`generation/service.py` / `scheduler` 在送件前自動
  snap/拒絕 frames、呼叫 `validate_options` / `suggest_retry_without` /
  `plan_chained_extras`；`TelaAdapter.probe()` 合併 binary hints（等 PR #62/#68）。

---

## 6. 第二階段待接清單（需等 #62/#68 或需動保留檔）

1. **`engine/tela.py` / `engine/tela_serve.py` / `engine/tela_preflight.py`**
   - spawn env 套用 `build_env(..., ascii_paths=True)` 或 `prepare_tela_paths`，
     LoRA/ref 傳 `paths.ascii_lora_arg` 絕對 ASCII 路徑；
   - `probe()` 呼叫 `tela_caps.probe_tela_capabilities` 並以
     `CapabilityReport.merge_capability_hints` 合併；
   - serve 啟動參數（`--vram-budget` 自動公式、`TMP`/`TELA_CACHE` alias、
     1113 診斷、`tela_rules` retry 建議事件）。
2. **`generation/**` / `jobs/scheduler.py`**
   - 送件前對 `RenderSpec` 呼叫 `validate_video_frames`/`effective_frames`：
     影片自動 snap 到 `17k+5`（或視設定拒絕）、超過單次上限提示分窗；
   - 呼叫 `validate_options` / `plan_chained_extras` / `suggest_retry_without`，
     將 corrections 寫入 job events、follow_up 排程。
3. **`production/**`**
   - `ProduceRequest` 增加 `windowed`/`window_frames`/`vram_gb` 並在
     `_ensure_prompt_tasks` 寫入 windowing payload；真正每窗多段提示詞送生成/
     合併（使用 `windowing.merge_keeps_plan`）；
   - 目前只有已存在的 windowed prompt task 會在 stage 結果帶摘要。
4. **`delivery/**` 後續**
   - 分窗生成多段影片的合併（trim head/tail、audio policy、silence pad）與
     `assemble` 的真實多段流程整合；
   - 若新增封面/縮圖 PNG 輸出，呼叫 `embed_artifact_metadata`（`embed_png_metadata`
     已就緒）；可在 `probe`/download 回應加內嵌 comment 快取（目前用新
     `embedded-metadata` 端點）。
5. **Windows 真機待驗（macOS 開發機無法覆蓋）**
   - `TELA_EMBED_METADATA` 寫入在中文/空白路徑（`<tela-root>\...`）下的
     ffmpeg stream copy、`os.replace` 與檔案鎖（防毒/播放器佔用）行為；
   - `apply_ascii_path_env` 在真實 Windows junction 錨點/`short`/硬連結與
     `prepare_tela_paths` 一致性；
   - 真實 `tela.exe` demo：分窗提示詞多段生成、FFmpeg 合併音軌/裁尾、
     `comment`/iTXt 在 Windows 播放器與剪輯軟體中的可讀性。

---

## 7. 驗證紀錄（本機 macOS，backend 既有 venv；缺 `mcp` SDK 的官方 SDK 測試 skip）

- `python -m ruff check .` → All checks passed
- `python -m compileall -q app tests` → OK
- `python -m pytest -q`（完整 backend）連跑 2 次 → **1281 passed, 12 skipped**
  （兩次皆相同；第一階段新增 3 個整合測試檔、共 20 個測試；既有 delivery 36+ /
  pipeline / production tests 全部保持綠）。
- 真實 ffmpeg 9.0.1 小檔測試：assemble/deliver 內嵌 MP4 comment 後 ffprobe 讀回、
  artifact sha256 與檔案一致、frame count/duration 不變；fake runner 與 degraded
  placeholder 皆正確跳過並記狀態；`TELA_EMBED_METADATA=0` 可停用。
- 本機未安裝 `mcp` SDK（12 個相關測試 skip）；CI 會安裝 `.[mcp,test]` 驗證。

---

## 8. 第二階段整合（本 PR）：真正引擎／generation 路徑接線

第一階段只加 helper；第二階段（本節）把 P0-3／P1-1／P1-2／P1-3／P1-4 接進
`engine/tela.py`、`engine/tela_serve.py`、`engine/tela_preflight.py`、
`generation/**`、`jobs/scheduler.py`、`production/**`。所有接線都保持
**mock 引擎與既有 API 契約不變**（合併 main（PR #70/#71/#73）後 1468+ 測試全綠）。

### 8.1 新增／修改檔案

| 類型 | 檔案 | 說明 |
| --- | --- | --- |
| 修改 | `backend/app/engine/tela_serve.py` | `ServePathPlan`、`prepare_serve_paths`、`build_serve_command`/`build_serve_env` 新增可注入 `platform`/`path_ops`/`alias_root`/`data_root`；Windows 啟動前 ASCII alias；manager status `path_aliasing`、launch log 路徑摘要；1113 診斷附掛在 error `detail.codepage_diagnostics` |
| 修改 | `backend/app/engine/tela.py` | `PreparedVideoSubmission`、`build_video_frame_plan`、`prepare_video_submission`、`spec_from_video_payload`、`probe_binary_capability_hints`、`codepage_advice_for`；HTTP/CLI adapter 接 P1-1/P1-3/P1-4/路徑 alias/1113 診斷 |
| 修改 | `backend/app/engine/tela_preflight.py` | `probe_binary_capabilities`（`tela_caps` 掃 binary、缺檔 structured）；`PreflightResult.capabilities`、`run_preflight_serve` 附掛探測摘要 |
| 修改 | `backend/app/engine/base.py` | `CapabilityReport.merge_capability_hints` 的 `doctor.binary_probe` 加入 `evidence` 摘要（每特徵最多 8 筆、每筆截 200 字） |
| 修改 | `backend/app/core/paths.py` | 新增公開 `is_codepage_error(text)`（包裝既有 `_detect_1113`） |
| 修改 | `backend/app/jobs/scheduler.py` | `RunOutcome.retry_downgrade`；`_retry_suggestion`/`_downgrade_spec`/`_attempt_render`；依 `tela_rules.suggest_retry_without` 最多降級重試一次（spectral/liteca/nvenc/video_codec/video_preset/first_frame） |
| 修改 | `backend/app/generation/schemas.py` | `_RenderBase` 新增可選 `windowed`/`window_frames`/`window_overlap_frames`/`vram_gb`（預設關閉，向後相容） |
| 修改 | `backend/app/generation/service.py` | tela video 送件前 snap/驗證/規則/分窗；`_window_plan_for_other_engines`；job payload 與 sidecar 記 `frame_plan`/`windowing`/`option_validation`/`follow_up`/`path_aliasing`/`retry_downgrade`/`codepage_diagnostics`；成功後落地 `engine.option_correction`／`engine.option_retry_downgrade` 事件（僅有 diagnostics 時，否則事件序列不變） |
| 修改 | `backend/app/production/models.py`、`service.py` | `ProduceRequest` 新增 `windowed`/`window_frames`/`window_overlap_frames`/`vram_gb`；`_ensure_prompt_tasks` 用 `window_service.plan_prompt_windows` 產生 `payload.windowing`＋validation＋stage item 摘要 |
| 修改 | `backend/app/generation/engines.py`、`runtime.py` | `EngineManager(data_root=...)` 傳給 `TelaAdapter`（Windows alias root 落在 `<data_root>/cache/path-aliases`）；`TelaServeManager(data_root=settings.data_root)` 同理由 `Settings.data_root` 決定 alias root（不寫 C:/ProgramData） |
| 新增測試 | `backend/tests/test_integration_learn2_engine.py` | serve/CLI 路徑 alias 與 fallback、1113 診斷、幀數/尺寸/分窗、選項規則、follow-up descriptor、adapter payload snap、scheduler 降級重試、caps probe/evidence |
| 新增測試 | `backend/tests/test_integration_learn2_flow.py` | mock frames=24 不變、tela 288→294 snap＋規則事件、windowed payload/422、conflict 422、retry 降級事件＋sidecar、probe API hints/evidence、produce windowed prompt task |

### 8.2 新環境變數（皆讀 `os.environ`，無新增 `Settings` 欄位）

| 變數 | 預設 | 說明 |
| --- | --- | --- |
| `TELA_FRAME_SNAP` | on | tela 影片幀數自動向上 snap 到 `17k+5`；`0/false/no/off` 關閉（關閉時只記 warning，不阻擋；>14404 仍結構化錯誤） |
| `TELA_AUTO_WINDOW` | off | 超過 `single_max_frames(vram_gb)` 且未指定 `window_frames` 時，自動加 `window_frames=上限`、`window_overlap=39`；預設只記 `needs_windowed` 警告與建議計畫 |
| `TELA_VRAM_GB` | 未設 | 未在 spec/請求提供 `vram_gb` 時推導單次上限（≥30→651、≥22→481、≥14→362、≥10→243、其餘 141；未設時以 481 估） |
| `TELA_CAPS_PROBE` | on | `TelaAdapter.probe()`／`TelaCliAdapter.probe()` 是否掃 binary 特徵；`0/false/no/off` 關閉 |
| `TELA_CAPS_CACHE` | 未設 | binary 特徵快取檔路徑；未設且有 `TELA_DATA_ROOT` 時用 `<data_root>/cache/tela_caps_cache.json`；都沒有則不快取（不寫 C:） |
| 既有 `TELA_SERVE_STRICT_*` 等 | — | 無新增；serve 別名 root 沿用 `TELA_PATH_ALIAS_ROOT`／`TELA_DATA_ROOT`／`<data_root>/cache/path-aliases` |

### 8.3 P0-3 非 ASCII 路徑接線

- `engine/tela_serve.py`
  - `prepare_serve_paths(profile, executable, *, base_env, platform, path_ops, alias_root, data_root, anchor_root) -> ServePathPlan`：
    將 `models_dir`（dir）、`preset`/`checkpoint`/`text_encoder`（file）、`cache_dir`（dir, `create_missing=True`）、path-like `loras`、`extra_args` 已知路徑旗標（`--models/--preset/--checkpoint/--text-encoder/--lora/--api-key-file/--output-dir/--converted-dir/--cache/--spill-dir/--tokenizer`，支援 `--flag=value`、`--lora path:weight:mode` 後綴；`--spill-dir`/`--tokenizer` 是目錄）與 env path 變數（`TEMP/TMP/TMPDIR/TELA_CACHE/TELA_MODELS/...`）全部走 `core.paths`；POSIX 為純 no-op。**`executable` 在 Windows 明確不 alias、保留原 Unicode 路徑**：tela 0.5.20 以真實 exe 位置尋找隨安裝目錄的 `assets\qwen2-tokenizer` 與內建 presets，孤立硬連結 alias 會導致 `tela: tokenizer not found`（serve 與 CLI render 都失敗）；原路徑 exe 已真機實測可正常 serve/render。
  - 別名失敗（`source_missing`、`junction_failed:*`、`alias_root_forbidden` 等）**不丟例外也不靜默**：保留原路徑，記 `plan.warnings`（`path_alias_fallback:<field>:<reason>`／`path_alias_not_ascii:<field>`），manager 啟動時寫入日誌 `[serve] path warning:`／`logger.warning`，`GET /engines/tela/serve` 的 `path_aliasing` 欄位含 `aliased`／`warnings`／`results[]`（不含 secrets；env 值不外洩）。
  - `build_serve_command`／`build_serve_env` 新增可選 `platform`/`path_ops`/`alias_root`/`data_root`/`anchor_root`；macOS/Linux 預設 no-op，既有 Windows 路徑保留測試不變。`TelaServeManager` 新增 `path_ops`/`alias_root`/`data_root`/`anchor_root` 注入參數（預設用 `self._platform`）。
  - 啟動命令日誌沿用 `redact_command`（`--api-key` 等值遮罩）；`plan.to_dict()` 不包含 env 值與 secrets。
  - serve 啟動失敗（`_fail_start`、`start_failed`）文字或 logs_tail 命中 `1113`／`No mapping for the Unicode` 時，error `detail.codepage_diagnostics` 附 `core.paths.codepage_diagnostics(..., args=已脫敏的啟動 argv)`，中文訊息加入 `hints`（Windows 真機才會回 ACP/OEMCP/build；POSIX 回 noop 但 `error_1113_detected=true`）。
- `engine/tela.py`
  - HTTP adapter：doctor 執行檔保留原路徑（與 serve/CLI 同理，避免 exe alias 找不到 bundled assets），runner env 在 Windows 走 alias（可注入 `path_ops/alias_root/data_root`）；video payload 的絕對非 ASCII `refs`/`first_frame`/`last_frame`/`controlnet`/`mask`/`audio` 等走 `to_ascii_path_info`（保留 `:weight:mode` 後綴與絕對路徑規則；POSIX no-op），結果記 `path_aliasing` metadata。**HTTP `/v1/videos` payload 永不包含 `lora`**：真 0.5.20 哪怕加了 `--allow-local-paths` 也會回 `400 invalid_value: option 'lora' is not allowed over HTTP`，LoRA 只能由 serve 啟動參數／預設載入；`prepare_video_submission(..., transport="http")`（預設）遇到 `spec.lora`／payload `lora` 直接記結構化錯誤 `lora_not_allowed_over_http`（422 於 `/shots/{id}/render`、`/renders`、`/shots/{id}/retake`；adapter error_code 同）並提示改用 serve profile `loras`／預設，且不送 HTTP。CLI adapter 走 `transport="cli"`，`--lora` 照常可用。
  - CLI adapter：新增 `platform/path_ops/alias_root/data_root`；`build_command` 在 Windows **不 alias 執行檔**，alias `--ref/--lora/--preset/--first-frame/--last-frame/--mask/--controlnet/--upscaler/--text-encoder/--image-vae/--audio/--tokenizer/--spill-dir/-o`（`--tokenizer`/`--spill-dir` 以目錄處理）；`_CLI_SAMPLING_FLAGS` 現含 `size/width/height`（`--size/--width/--height`），`sampling={"size":"512x512"}` 會出現在 `tela render` argv，重複的 extra/sampling 旗標只發一次；無對應旗標的 sampling/extra 鍵會記 `cli_option_ignored:<key>` note 到 `cli_option_notes`／`option_validation.notes`（不再靜默丟棄）。`render` 使用 alias 後 env（`prepare_tela_paths`）並在 `-o` 目錄為非 ASCII 時建立 alias 目錄（回傳仍指向同一實體檔）；`default_cli_runner` 在 Windows 對合併後 env 套 alias。
  - 1113 診斷：HTTP `_render_video`／`_render_image` 與 CLI `render` 失敗文字（含 job error／engine metadata）命中時附 `codepage_diagnostics` 並把第一條中文處置append到 error（不會假裝成功）。`--allow-local-paths` 與 refs/LoRA 絕對路徑規則未放寬；相對路徑只記 warning（`tela_rules`），嚴格模式仍 error。
  - **驗證邊界**：Windows 模擬以注入 `PathOps(platform="win32")`（symlink 代替 junction）完成；真正 Win32 junction／硬連結／ACP 行為見 §8.8 真機待辦。

### 8.4 P1-1 幀數／尺寸／顯存分窗接線

- `build_video_frame_plan(...)`（純函式）：影片幀數非 `17k+5` 時向上 snap（`288→294`、`24→39`、`651` 合法不變），`trim_extra_frames=effective-requested`（288→6）；>14404 或非法給結構化 `errors`；靜態 `frames=1` 永不受影響；`fps != 24` 記 `fps_not_24` 警告不自動改；寬高／`size` snap 到 32 倍數（1280×720→1280×704、1248×704 不變）；超過 `single_max_frames(vram_gb)` 記 `needs_windowed`＋建議計畫（`TELA_AUTO_WINDOW=1` 才自動加 `window_frames`）。
- `prepare_video_submission(spec, ...)`：先 snap 幀數（tela 預設開）再建 payload、snap 尺寸、跑 `tela_rules.validate_option_conflicts`（分窗 cfg=1/去 `prompt_neg`、cfg≤1 去 guidance/slg、Spectral/LiteCa 條件、nvenc fallback、ControlNet 衝突→errors）、`plan_chained_extras`（latent 二採保留、像素超分 deferred 成 `follow_up` descriptor）、計算窗計畫、Windows payload 路徑 alias。
- `TelaAdapter.submit_video`／`_render_video`：改送 `prepared.payload`；`prepared.errors` 不送 HTTP，回 structured engine error（`error_code` 為規則代碼，如 `controlnet_windowed_conflict`／`invalid_window_plan`／`frames_exceed_max`）；成功時 `frames`/`duration` 用 effective frames；metadata 帶 `frame_plan`／`window_plan`／`option_validation`／`follow_up`／`path_aliasing`。
- `generation/service.py`：tela `type=video` 在建立 job 前跑同一套 `prepare_video_submission`（走 `_prepare_tela_video_spec`），snap 後寫回 `gen_render.frames` 與 job spec；有錯誤回 422 結構化（`code`＝規則代碼，details 含 `errors`/`warnings`/`message`）；`frame_plan`/`windowing`/`option_validation`/`follow_up`/`path_aliasing` 存在 job payload，再寫進 sidecar 與 job result（`PreparedSidecar.extra_updates`）。mock／其他引擎完全不 snap（既有 frames=24/96 測試不變）；其他引擎若帶 window 參數只驗證並記錄 plan、不改 frames。
- 新 sidecar／job result 欄位（有值才出現）：`frame_plan`（requested/effective/trim_extra_frames/window_plan…）、`dimension_plan`（有 snap 才寫）、`windowing`（多窗或請求分窗）、`option_validation`（errors/warnings/corrections/notes）、`option_corrections`（sidecar 便利別名）、`follow_up`、`path_aliasing`、`retry_downgrade`、`codepage_diagnostics`（+`diagnosis`）。

### 8.5 P1-3 參數規則與自動降級重試

- tela video 送件（HTTP adapter、CLI `render`、generation tela 路徑）都先跑 `validate_option_conflicts`；corrections 寫入 job result metadata／sidecar／`engine.option_correction` 事件（僅有 corrections 時追加，正常 job 事件序列維持 `job.queued→job.started→job.done`）。
- `jobs/scheduler.py`：`_run_with_engine` 抽出單次嘗試 `_attempt_render`（保留 heartbeat／timeout／cancel／completion barrier 原有行為）；首次失敗（`RenderResult.error` 或 `EngineError`，非同一次內取消）以 `suggest_retry_without(error_text, spec.option_payload(), context=RuleContext(chain=...))` 取得降級建議，最多**重試一次**：
  - 移除 payload 中實際存在的 `spectral`／`step_cache`（含 `liteca` alias）／`video_codec`＋`video_preset`／`first_frame`；重試 spec 寫回原 job 流程剩餘部分；成功時 `result.metadata.retry_downgrade`（含 `drop_options`/`rule`/`reason`/`matched_rules`/`first_error`/`retried`/`retry_succeeded`）並在 generation 記 `engine.option_retry_downgrade` 事件；失敗則以第二次結果走正常 retry/park 流程（不無限重試、其他錯誤文字不觸發）。
  - chain／首幀錯誤（錯誤文字或 `context.chain`）建議移除 `first_frame` 重試一次，但**丟掉 `first_frame` 屬語意變更（I2VA/FL2VA → T2VA）**：即使第二次渲染成功，scheduler 也不會把 job 標成 `succeeded`，而是以 `failed` 結束（見 §8.11）；spectral／liteca／nvenc 等不改變語意的降級成功仍照常 `succeeded`。未命中規則或無可移除選項時行為與原本完全相同（既有 retry/park/state machine/barrier/race 測試全綠）。
- `plan_chained_extras`：主趟保留 latent 二採、像素超分放 `follow_up` descriptor（job result／sidecar）；**scheduler 自動 enqueue follow_up 尚未實作**（列入 §8.8 待辦）。

### 8.6 P1-4 能力探測接線

- `probe_binary_capability_hints(executable, cache=, reader=)`（`tela.py`）：路徑由 `doctor_executable`／`TELA_SERVE_EXECUTABLE`／`TELA_DOCTOR_EXECUTABLE` 取得；檔案不存在回 `None`（不 crash、不呼叫 Win32、不污染既有 doctor 結果）；存在時呼叫 `tela_caps.probe_tela_capabilities`（可注入 reader／cache，預設快取 `TELA_CAPS_CACHE` 或 `<TELA_DATA_ROOT>/cache/tela_caps_cache.json`），例外轉結構化 hints。
- `TelaAdapter.probe()`／`TelaCliAdapter.probe()` 以 `CapabilityReport.merge_capability_hints` 合併（doctor／HTTP 既有已知值優先、`unknown` 可被 binary 證據升級、`no` 不覆蓋已知 `yes`）；`doctor["binary_probe"]` 保留 source/binary_path/cuda_version/cached/error 並新增 `evidence`（特徵→命中字串摘要）。
- `tela_preflight.probe_binary_capabilities(tela, ...)` 供 preflight 使用；`PreflightResult.capabilities` 在 `run_preflight_serve` 附掛（缺檔回 `available=false, reason=missing_binary`）。
- `POST /api/v1/engines/tela/probe` 回傳的 `capability.features` 已含合併後 Tri 值與 `capability.doctor.binary_probe.evidence`；API key 由既有 scrub 處理（測試確認不外洩）。

### 8.7 P1-2 分窗接線到 generation／production（可行範圍）

- `POST /shots/{id}/render`、`POST /renders`、`POST /shots/{id}/retake` 新增可選 body 欄位（`extra="forbid"` 仍成立）：`windowed`（bool, 預設 false）、`window_frames`（1..14404）、`window_overlap_frames`（39）、`vram_gb`。指定時驗證 `17n+5` 與重疊/顯存上限（非法回 422 `invalid_window_plan`），`window_frames`/`window_overlap` 進 tela payload（`vram_gb` 不會送給引擎），計畫摘要存 job payload `windowing` 與 sidecar；tela 引擎的 `windowed=true` 未指定 `window_frames` 時以 `single_max_frames(vram_gb)` 或預設 481 計算。
- `POST /episodes/{ep}/produce` 新增同一組可選欄位（`ProduceRequest`）；`_ensure_prompt_tasks` 以 `pipeline.window_service.plan_prompt_windows(..., schema="h3")` 產生多窗 prompt（`payload.windowing`＋`validation.windowing`），stage `prompt_tasks.items[].windowing` 帶摘要；單窗或未指定時 payload 與舊行為完全相同。

### 8.8 尚未接線／待辦與 Windows 真機驗證清單

1. **Windows 真機（2026-12-21 已完成，結果與本 PR 修復見 §8.10；macOS 無法覆蓋）**：
   - [x] `prepare_serve_paths` 在 `<tela-root>` 中文／空白路徑下建立真正 `_winapi.CreateJunction`／`mklink /J` 錨點、NTFS 硬連結與複製 fallback；`D:\.tela-path-aliases` 權限；`cleanup_aliases` 對 junction 的移除（以上為原真機驗證）。**`cleanup_anchor` 為本 PR 新增，macOS 以 FakeWinOps／symlink 模擬驗證，尚未在 Windows 真機跑過，Windows 真機複測另排（合併後部署時一併驗）**。
   - [x] 真 `tela.exe` 0.5.20 在 `<tela-root>\temp` 隔離工作目錄以 alias env 啟動 `tela serve`、`doctor --json`、`--controlnet`/`--window-frames`/Spectral/LiteCa 等選項真引擎行為、ACP=936 下 1113 診斷輸出格式。
   - [x] 真實 0.5.20 binary 的 `probe_tela_capabilities` 特徵表校正（與 `TELA-0.5.20-PROBE.md` 對照）與快取寫入 `<tela-root>\cache\tela_caps_cache.json`。
   - [x] CLI `-o` 輸出目錄 alias、payload 非 ASCII ref/LoRA 路徑在真 tela serve 的實際讀取。
   - [x] **executable 不可 alias（本 PR 修 #1）**：Windows 真機證實 alias `tela.exe` 後找不到 bundled `assets\qwen2-tokenizer`（serve/CLI 皆 `tokenizer not found`）；serve／CLI／doctor 一律保留原 exe 路徑，其餘路徑（models/preset/LoRA/ref/TEMP/cache/spill/tokenizer）維持 alias；真機回歸已納入 §8.10（重新部署後再跑一次 Windows 真機 serve/CLI 冒煙）。
   - [x] **HTTP `lora` 真引擎語義（本 PR 修 #2）**：`/v1/videos` body 帶 `lora` 在真 0.5.20 永遠 400（即使 `--allow-local-paths`）；改為 HTTP 提交前結構化拒絕 `lora_not_allowed_over_http` 並提示用 serve profile／預設，payload 不再含 `lora`；CLI `--lora` 不變。
   - [ ] 部署驗證（本 PR 不在此 worker 動 `<tela-root>\app`／模型／ACL）：交由 coordinator 重新 deploy 後複測一次真機生成（建議直接跑 Tela 後端 `/api/v1/renders` 端到端，LoRA 走 serve profile／預設）。
2. **follow_up 自動排程**：`plan_chained_extras.follow_up` 目前只寫入 job result/sidecar；scheduler 自動建立後續 pixel-upscale job（`depends_on="primary_output"`）未做（避免在無真引擎超分參數前自動送件）。
3. **P1-7 PNG**：delivery 目前仍無 PNG 成片輸出點，故未新增呼叫點（`embed_png_metadata` 已備妥）；封面／縮圖流程出現時直接接 `embed_artifact_metadata`。
4. **segments 多段影片合併**：windowed 生成目前把單一 tela job 的 `window_frames`/`window_overlap` 傳給引擎（tela 內部 MultiDiffusion 成片）；若未來改為多 job 分段提示詞，再以 `pipeline.windowing.merge_keeps_plan` 合併（第一階段外已備）。
5. **`--vram-budget` 自動公式**：serve 仍接受 `auto` 旗標由 tela 決定；以顯卡總量計算 `auto_vram_budget_mb` 並改寫 argv 未接線（等真機顯存查詢來源）。

### 8.9 第二階段驗證紀錄（本機 macOS，backend `.venv` 安裝 `.[test,mcp]`）

- `.venv/bin/python -m ruff check .` → All checks passed
- `.venv/bin/python -m compileall -q app tests` → OK
- `.venv/bin/python -m pytest -q` 完整 backend 連跑 2 次 → **1469 passed, 3 skipped**（兩次相同；merge `origin/main` @ `9a0b2a3` 後，含 #70/#71/#73 新測試；本階段新增 23 個整合測試；`mcp` SDK 已安裝，3 skip 為平台/環境條件 skip）。

### 8.10 Windows 真機驗證（2026-12-21，a11509e）與本 PR 修復（#1–#8）

真機報告：`evals/tela-learn-win-validate.md`（gpu-host 127.0.0.1，Windows build 26200，ACP/OEMCP=936，`<tela-root>`）。本 PR 對應修復：

| 編號 | 真機現象 | 本 PR 處理 |
| --- | --- | --- |
| #1 P0 | alias `tela.exe` 成孤立硬連結後，0.5.20 找不到 `<安裝根>\tools\tela\assets\qwen2-tokenizer` → `tela: tokenizer not found`，serve 與 CLI render 必敗 | Windows 不再 alias executable（serve `_alias_profile_paths`、CLI `_alias_command`、HTTP/CLI `_run_doctor`）；models/preset/LoRA/ref/TEMP/cache 等仍 alias。真機另一路徑（alias exe + `--tokenizer <alias>`）也可用但屬治標，未採用 |
| #2 P1 | `/v1/videos` body 帶 `lora` 被真 0.5.20 永遠 `400 invalid_value: option 'lora' is not allowed over HTTP`（即使 `--allow-local-paths`） | `build_video_payload` 不再輸出 `lora`（含 extra `lora`）；HTTP `prepare_video_submission` 對 `spec.lora`/payload `lora` 回結構化錯誤 `lora_not_allowed_over_http`（工作室提交 → 422，adapter → error_code）並提示用 serve profile `loras`／預設；CLI `transport="cli"` 保留 `--lora` |
| #3 P2 | `_SERVE_PATH_FLAGS` 缺 `--spill-dir`（`extra_args` 未 alias，`argv_all_ascii=false`）；`--tokenizer` 兩邊都沒列 | serve path flags 補 `--spill-dir`（dir）、`--tokenizer`（dir）；CLI `path_flags` 同步補兩者並按 is_dir 處理 |
| #4 P2 | CLI adapter 丟棄 `sampling={"size":"512x512"}`（輸出 1312×736 而非 512×512，無警告） | `_CLI_SAMPLING_FLAGS` 補 `size/width/height`（`--size/--width/--height`），sampling 與 extra 重複時只發一次；無對應旗標的 sampling/extra 鍵記 `cli_option_ignored:<key>` note（`cli_option_notes`／`option_validation.notes`） |
| #5 P2 | Windows 真機 `test_serve_path_alias_failure_is_structured_warning_not_silent` 失敗（未傳 `base_env` 複製真實 `os.environ` → env alias 成功）；pytest 在 `D:\.tela-path-aliases` 留 6 個錨點 | 該測試與 broken-junction 測試顯式傳 `base_env={"PATH": ""}`；`tests/conftest.py` 的 Windows autouse fixture 只刪本測試新建、名稱 `root-*` 且目標仍指向本測試 `tmp_path` 的錨點（枚舉失敗跳過；不動其他 pytest／serve 錨點）；路徑 alias 測試改用 `ascii_tmp` 獨立 ASCII 暫存根 |
| #6 P3 | `codepage_diagnostics.non_ascii_args[].flag` 對 `--flag value` 分離寫法為 `null` | `_collect_non_ascii_args` 記住前一個 `--*` 旗標填入 `flag`，敏感旗標值仍 `[redacted]` |
| #7 規則校準 | 真引擎 `spectral/liteca/guidance/extend/dub` CLI 是 `unknown option` exit 1、HTTP `400 unknown_parameter`、serve 啟動未知 `--x y` 被吞；`controlnet` 還需 `--control <image\|video>`；HTTP 不驗 `window_frames=50`／`cfg>1+window_frames`／`frames=288`（都 202） | 規則不變但校準如下：工作台 snap／規則仍必要，不可假設 HTTP 會拒絕；`spectral/liteca=false` 時規則直接不下發，不依賴錯誤字串降級；`controlnet` 規則未來需帶 `--control`（見 §8.5／`TELA_RULES_CAPS_PARAMS.md`）。**`guidance/extend/dub` 尚未按 `caps=false` 過濾，列後續 follow-up** |
| #8 P3 | `cleanup_aliases` 不清 `D:\.tela-path-aliases` 錨點；alias_root 變動留下 dangling 錨點；anchor 目錄繼承 `Everyone/M` 等 ACL | 新增 `core.paths.cleanup_anchor(alias_root, *, anchor_root=None, ops=None)` 只刪對應 `root-<digest>` 且 `same_target` 核對相符的 reparse point（不穿越、不刪真目錄、同名替換連結不刪）；文件記明 anchor 目錄 ACL 繼承現狀（必要時 `icacls` 收緊） |

**真機選項行為參考（0.5.20，供規則校準）**：

- CLI `tela render`：`--spectral`/`--liteca`/`--guidance`/`--extend`/`--dub`/`--make-it` → `tela: unknown option '<name>'` + usage，exit 1；`--step-cache on`、`--controlnet`、`--window-frames 51 --window-overlap 13`、`--upscaler 2x`、`--lora <name\|path>:1`、`-o <非 ASCII>` 皆可解析（`--allow-local-paths` 只接受於 serve，render 是 unknown option）。`--controlnet` 於真引擎需同時 `--control <image|video>`。
- HTTP `POST /v1/videos`：`spectral`/`liteca`/`guidance` → `400 unknown_parameter`；`controlnet` 缺 `--control` → `400 invalid_value`；`lora` → `400 invalid_value`（不允許）；但 `window_frames=50`（非 17n+5）、`cfg=3.0 + window_frames=51`、`frames=288`（非 17k+5）都 **202 接受**（工作台 snap／規則仍是必要的）。
- serve 啟動參數：未知 `--x y` 被 `[--key value …]` 吞掉不報錯；所以 serve profile 驗證與規則不能依賴引擎拒絕。
- `doctor --json` 與 `tela render` 在 ACP=936 下接受原始中文／emoji 路徑；`doctor` 以 alias exe 也能過，但 serve／render 不行（#1）。

**本 PR 驗證紀錄（macOS 本機 backend `.venv`）**：`python -m ruff check .` → All checks passed；`python -m compileall -q app tests` → OK；`python -m pytest -q` 全量 → **1478 passed, 3 skipped**（166 s；含本次新增回歸測試）；相關專項 `tests/test_core_paths.py tests/test_engine_tela.py tests/test_integration_learn2_engine.py tests/test_engine_tela_rules.py` → **229 passed, 2 skipped**；另以 `--basetemp=/tmp/.../中文TEMP` 重跑 `test_core_paths.py`（27 passed, 2 skipped）與 `test_integration_learn2_engine.py`（22 passed）確認不依賴 ASCII 的 pytest 暫存路徑。

### 8.11 回歸修復 #9：data-URI `sampling.first_frame` 在 `spec_from_video_payload` 遺失

真機報告 `evals/tela-deploy-b2b4a73.md` §3 #9（b2b4a73）：runner 以 data URI 提交
`sampling.first_frame` → 服務把 data URI 物化成 `refstore://<sha>?ct=image%2Fpng`
存進 `spec.sampling` → `spec_from_video_payload` 只把 `sampler/steps/cfg/shift/knots/denoise`
放回 `sampling`，其餘（含 `first_frame` token）塞進 `extra` → worker `_spec_for` 只解析
`spec.sampling`，`build_video_payload` 把 `extra.first_frame` 的 token 原樣送 HTTP →
tela 400 `local file paths are not allowed over HTTP for 'first_frame'` →
`chain_first_frame` 重試丟掉首帧 → 以 T2VA/FL2VA 重新渲染成功、job `succeeded`、
QA 100，但成片不是 I2VA 結果（首帧 SSIM 0.314 vs 應 ~0.83）。

本次修法（同一 PR）：

1. **根因**：`spec_from_video_payload` 保留採樣／參考類鍵在 `RenderSpec.sampling`：
   固定集合 `_SAMPLING_PAYLOAD_KEYS`（`sampler/steps/cfg/shift/knots/denoise/size/width/height/first_frame/last_frame/mask/image/input/input_reference/refs/ref/controlnet/upscaler/text_encoder/image_vae`）
   與原 `spec.sampling` 已存在的鍵都留在 `sampling`；只有 `extra` 來源的一般選項
   （如 `spectral`）留在 `extra`。**例外**：請求頂層的 `refs` 仍以結構欄位
   `spec.refs` 為準（不會因為在 payload 出現就重複塞進 `sampling`）；只有原
   `spec.sampling` 本身含 `refs`/`ref` 時才保留在 `sampling`。CLI `build_command`
   同步支援從 `sampling` 取 `--first-frame` 等媒體旗標、布林旗標
   （`facefix`/`capture_hessians`/`spark_reblock_reuse`，保留顯式 `false`）與
   `quant`（`extra` 優先、未提供時取 `sampling`，重複宣告只發一次，且不再列
   `cli_option_ignored:quant`）。
2. **提交階段驗證用 data URI**：`generation/service._prepare_tela_video_spec` 在呼叫
   `prepare_video_submission` 前先用 `resolve_sampling`/`resolve_refs` 還原
   data URI（`tela_rules` 路徑檢查也跳過 `data:` 與 `refstore://`，不再產生
   `first_frame path 'refstore' is relative` 假警告），`spec_from_video_payload`
   之後再把 `sampling`/`refs` 用 `materialize_sampling`/`materialize_refs` 物化回短
   token 存進 job payload；worker `_spec_for` 也對 `extra` 做 `resolve_sampling`，
   **舊的既有 job payload（`extra.first_frame` 為 token）排隊後仍可正確還原**。
3. **防禦**：`build_video_payload` 遞迴掃描 payload，若仍有 `refstore://` token
   （`first_frame`/`last_frame`/`refs` 等）直接丟結構化 `TelaError`
   `code="unresolved_ref_token"`（`retryable=False`、`param` 指向欄位），
   `prepare_video_submission` 轉成 `option_validation.errors`，HTTP adapter
   不送 HTTP、回 `error_code="unresolved_ref_token"`，工作室提交回 422。
4. **`chain_first_frame` 降級不再靜默成功**：scheduler 仍允許該降級重試一次
   （保留證據），但若 `suggestion.drop_options` 含 `first_frame`（規則
   `chain_first_frame`，語意已從 I2VA/FL2VA 變成 T2VA），即使第二次引擎渲染成功，
   job 也以 `failed` 結束（`retryable=False`，`last_error` 以 `first_frame_dropped:`
   開頭）；`retry_downgrade` 額外標 `semantics_changing=true`、`accepted=false`、
   `retry_succeeded=true`（僅代表引擎產出）、`downgrade_rejected=true`、
   `rejected_reason="first_frame_dropped"`，並照常記 `engine.option_retry_downgrade`
   事件；不寫 succeeded sidecar、不觸發 review automation、`gen_render`/`render`
   狀態為 `failed`。spectral／liteca／nvenc 等非語意變更降級成功仍 `succeeded`
   （`retry_downgrade.accepted=true`）。此方案取代報告建議 ③ 的「parked/failed 或
   明確標非成功」選項，採 **failed + structured retry_downgrade**（不讓 I2VA 請求以
   T2VA 結果被當成成功交付；不自動 requeue 避免無限重試）。
5. **回歸測試**：
   - `tests/test_integration_learn2_flow.py::test_generation_tela_data_uri_first_frame_reaches_http_as_data_uri`
     （data URI → `/shots/s/render` 202 → job payload `spec.sampling.first_frame`
     為 `refstore://` 且不在 `extra` → worker `_spec_for` 還原原 data URI →
     `POST /v1/videos` 的 `first_frame` 逐位元等於原 data URI、無 `refstore://`、
     無 `retry_downgrade`）
   - `tests/test_integration_learn2_flow.py::test_generation_tela_chain_first_frame_downgrade_is_not_succeeded`
     （首次 first-frame 失敗 → 重試無 first_frame → job/render `failed`、無 sidecar、
     無 `job.done`、event 標 `accepted=false`/`downgrade_rejected=true`）
   - `tests/test_integration_learn2_engine.py::test_spec_from_video_payload_keeps_sampling_and_reference_keys`
     、`test_build_video_payload_rejects_unresolved_refstore_token`、
     `test_cli_command_emits_first_frame_preserved_in_sampling`、
     `test_scheduler_retry_drops_first_frame_on_chain_failure`（改為預期 `failed`）。
6. **驗證紀錄（macOS，backend 相關 + 全量）**：`python -m ruff check .` → All checks
   passed；相關專項 `tests/test_engine_tela.py tests/test_engine_tela_rules.py
   tests/test_integration_learn2_engine.py tests/test_integration_learn2_flow.py
   tests/test_generation_jobs.py` → **241 passed**；全量 `python -m pytest -q` →
   **1551 passed, 3 skipped**（160 s；3 skip 為環境條件 skip）。
7. **遺留**：
   - 需重新部署到 gpu-host 後重跑 Ollie I2VA seed 42 端到端，確認 sidecar 無
     `retry_downgrade`、首帧對 `ref_ollie.png` SSIM ≈0.83、mp4 與 9d9220b 的可重現性
     恢復（本次 worker 不改部署環境）。
   - #10（runner wrapper 首次啟動 2.2s 退出、無 exit code 留證、日誌被覆蓋）屬
     runner 側，另案修復，本 PR 未動。
   - #11（sidecar 的 LoRA/preset 歸因 unknown：runner 起後端未設 `TELA_SERVE_PRESET`／
     引擎未回報 preset）**屬後續歸因項**，本 PR 僅記錄，未改動歸因邏輯。
8. **PR #79 複核修復（P1 + 建議）**：
   - CLI 漏傳：`sampling` 重建保留所有原鍵後，`build_command` 的布林項與 `quant`
     原本只讀 `extra`，導致 `sampling={facefix:True}` 等 3 個旗標與
     `quant={"dit":"int8"}` 靜默漏傳（量化還會誤報 `cli_option_ignored:quant`）。
     現在三者與普通旗標一致「`extra` 優先、未提供時取 `sampling`」，保留顯式
     `False`（`extra: false` 不被 `sampling: true` 蓋過），`quant` 只發一次；
     參數化回歸測試走完整
     `RenderSpec(sampling={單項}) → prepare_video_submission(transport="cli") →
     spec_from_video_payload → TelaCliAdapter.build_command` 鏈。
   - 混合規則：`suggest_retry_without` 在 `context.chain=true` 且有首帧時，原本即使
     錯誤文字只命中 `spectral`/`liteca`/`nvenc`/`video_codec`/`video_preset` 也會
     同時建議刪 `first_frame`（現在會被 scheduler 拒收，白跑一次渲染）。改為
     「明確命中的非首帧規則優先」：只要有非首帧規則命中，就只移除那些選項、
     保留 `first_frame`；只有沒有任何明確規則、或錯誤文字本身明確命中
     `first[\s_-]?frame|chain` 時才建議 `chain_first_frame`。補了 chain+spectral、
     chain+nvenc、混合錯誤文字組合測試。
   - 複核後驗證：`ruff check .` All checks passed；相關專項（
     `test_engine_tela.py`、`test_engine_tela_rules.py`、
     `test_integration_learn2_engine.py`、`test_integration_learn2_flow.py`、
     `test_generation_jobs.py`）→ **250 passed**；全量 `python -m pytest -q` →
     **1560 passed, 3 skipped**（157 s）。
