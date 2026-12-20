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
