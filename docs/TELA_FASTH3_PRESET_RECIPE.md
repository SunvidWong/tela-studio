# FastH3 trim checkpoint、Tela preset 欄位與 ComfyUI 參數對照（issue #63）

本文件記錄 issue #63 的三個觀察與處理結果：

1. **FastH3 42-block trim checkpoint 無法被 tela 0.5.20 載入**（`no tensor blocks.42`、serve 卡在 loading）→ 啟動前預檢、快速失敗、中文說明＋修復建議。
2. **Tela preset／CLI 沒有 scheduler 欄位**，ComfyUI 的 `SigmaShift 12/3 + beta + euler + 8 steps` 只能部分對應；本文列出 preset 實際確認的鍵、CLI／HTTP 對應欄位與差異。
3. **`/api/v1/renders` 的 `first_frame`／`refs` 必須是 data URI**（本機路徑會被 tela HTTP 引擎以 400 拒絕）；#57／#65 已把 refs／sampling data URI 改成 digest 儲存並在日誌／紀錄脫敏，本文整理限制與文件入口。

> 事實來源：`scripts/windows/TELA-0.5.20-PROBE.md`（`tela --help` 81 個旗標、serve 旗標、doctor、binary 字串掃描）、`scripts/windows/REAL-SMOKE-REPORT.md`（真實 serve 日誌與 `/v1/videos` schema 探測）、`scripts/windows/M0-FINAL-REPORT.md`（`default.txt` 內容與模型清單）、`config/tela-presets/`、`backend/app/engine/tela.py`、`backend/app/engine/tela_preflight.py`、`backend/app/engine/tela_messages.py`。本文沒有在 macOS 開發機上執行真 `tela.exe`；真機欄位以 repo 內的 probe／real smoke 記錄為準，未驗證處明確標示。

---

## 1. FastH3 trim checkpoint（42 blocks）：不支援 → 預檢快速失敗

### 1.1 為什麼不做「支援」

- issue #63 的實測：`fastvideo_fasth3_trim_8step_int8_convrot.safetensors`（18.9 GB）是 **42-block trim** 模型；tela 0.5.20 按 **50-block H3** 載入（查找 `blocks.0..49`），因此報 `no tensor blocks.42`，而且 `tela serve` 進程留在 loading，最後只能強殺。
- 我們能查到的 tela 0.5.20 介面**沒有** trim／block-count／跳過缺塊的參數：
  - `tela --help` 的 81 個旗標（`TELA-0.5.20-PROBE.md` §2）沒有 `--trim`、`--blocks` 或 block 數量選項；`tela serve` 專屬旗標只有 `--models`、`--checkpoint|--preset`、`--port|--listen`、`--api-key*`、`--crf`、`--pix-fmt` 等。
  - `tela serve --help` 輸出與全域 `--help` 相同，不能提供子命令專屬說明或隱藏參數。
  - 可用 checkpoint 的 serve 日誌（`REAL-SMOKE-REPORT.md` §2.2）顯示 `weights minimax_h3_fl2va_pruned_int8_convrot.safetensors | 21.0 GB resident (50/50)`，即 tela 0.5.20 的 H3 路徑固定是 50/50 blocks。
- `minimax_h3_fl2va_pruned_int8_convrot.safetensors` 與 `minimax_h3_ref2va_pruned_int8_convrot.safetensors` 是 50-block、tela layout（932 tensors、有 `adaln_t_table`、無 `time_embedder`），tela 0.5.20 可正常載入；`3dsrx` LoRA 的形狀也與 fl2va pruned 底模對得上。
- 因此本 PR **不嘗試偽造 trim 支撐**；改為在 `tela serve` 啟動前只讀 safetensors JSON header 判斷 block 佈局，發現 trim checkpoint 就快速失敗並給中文修復建議，不再等 loading／卡死。

### 1.2 偵測方式（只讀 header，不讀權重）

`backend/app/engine/tela_preflight.py`：

- `collect_block_indices(tensor_names)`：用 `^(?:model\.diffusion_model\.|diffusion_model\.)?blocks\.(\d+)(?:\.|$)` 收集主擴散 blocks 編號；**不把 `token_refiner.blocks.0/1` 算進去**。
- `detect_trim_block_count(block_indices)`：若主 blocks 是從 0 開始的連續區間、至少 2 個、且最大值小於 50（`EXPECTED_H3_BLOCKS = 50`），就是 trim checkpoint，回傳實際 block 數（例如 42）。
  - 單一 block 的極簡測試 header（既有 `blocks.0` 測試夾具）不會被誤判。
  - 50-block（`blocks.0..49`）正常通過。
- 觸發點：
  1. CLI：`python -m app.engine.tela_preflight --preset <preset.txt> --models <models/h3>`（或 `--serve` 先預檢再啟動）。
  2. `TelaServeManager.start()`／`ensure_running()`：在 spawn 任何 `tela serve` 子進程**之前**呼叫 `preflight_serve_profile(profile)`（支援 `--preset` 與 `--checkpoint` 兩種 profile）。preset 檔或 checkpoint 在磁碟上找不到時略過預檢（交給引擎自行報錯）；能讀到 header 就檢查模型族與 trim block。
- 失敗代碼：`trim_checkpoint_unsupported`。錯誤本文（中文）包含：checkpoint 與 preset 名稱、實際 block 數（例如 `42 个主 blocks`）、範圍 `blocks.0..41`、tela 預期 `50-block`／`blocks.0..49`、缺少 `blocks.42`、原引擎錯誤 `no tensor blocks.42`、替代 checkpoint（`minimax_h3_fl2va_pruned_int8_convrot.safetensors`／`minimax_h3_ref2va_pruned_int8_convrot.safetensors`），以及「tela 0.5.20 沒有 trim/block-count 參數」。
- 修復建議走 `backend/app/engine/tela_messages.py` 的報錯目錄：
  - 新增目錄條目 `trim_checkpoint_unsupported`（category `model`），pattern 同時認得引擎原文 `no tensor blocks.<n>`、以及預檢錯誤字串（含 `trim checkpoint`／`blocks.0..N` 等）。
  - `explain()`／`explain_tail()`／`GET /api/v1/engine/errors/explain` 與 serve 失敗的 `last_error.explanation` 都會回中文說明與 3 條 fix hints。
- `TelaServeManager` 失敗行為：
  - 不 spawn 子進程；`status()` 為 `state="failed"`、`ready=false`、`pid=null`、`last_error.code="trim_checkpoint_unsupported"`、`last_error.explanation.code="trim_checkpoint_unsupported"`、`last_error.hints` 有替代方案、`last_error.preflight` 有 `block_count`／`missing_block`／`block_indices`。
  - 日誌加一行 `[serve] preflight failed [trim_checkpoint_unsupported]: ...`。
  - `/api/v1/engines/tela/serve/start` 仍是 202 背景啟動，輪詢後看到 `last_action="failed"`，不會卡在 `starting`／loading。
- 模型族不相容（`incompatible_model_family`，例如 Singularity ref2va v2）維持原有預檢快速失敗，`preflight_serve_profile` 也會在 serve 啟動前啟用。

### 1.3 測試

- `backend/tests/test_engine_tela_preflight.py`：用最小 fake safetensors header 建 42-block（含 `adaln_t_table`、`token_refiner.blocks.0/1` 干擾項）與 50-block checkpoint，驗證 trim 偵測、CLI `--serve` 閘門不呼叫 runner、checkpoint-only profile、缺檔略過。
- `backend/tests/test_tela_serve.py`：`TelaServeManager.start()` 對 42-block trim 在 spawn 前拋 `TelaServeError(code="trim_checkpoint_unsupported", status=422, retryable=False)`，`spawn` 呼叫次數 0、狀態 `failed`、`last_error` 有中文訊息、`explanation`、hints、preflight 欄位；50-block 正常啟動。
- `backend/tests/test_generation_serve_api.py`：`POST /engines/tela/serve/start` 背景啟動後輪詢到 `failed`，`last_error` 與 logs 都有 trim 診斷，`procs==[]`。
- `backend/tests/test_tela_messages.py`：`no tensor blocks.42` 與預檢中文錯誤都命中 `trim_checkpoint_unsupported`，formatter 抽出 `blocks.42` 與 `42 个主 blocks`。

### 1.4 待主機真機複核

- 本開發環境沒有 host 的 18.9 GB checkpoint；上述以 fake header 驗證。部署到 127.0.0.1 後可先跑 header-only 預檢：
  ```powershell
  . '<tela-root>\scripts\windows\env.ps1' -Quiet
  python -m app.engine.tela_preflight --preset '<tela-root>\config\tela-presets\<trim-preset>.txt' --models '<tela-root>\models\h3'
  ```
  預期回 `trim_checkpoint_unsupported`、列出 `block_count`／`missing_block`（若 header 確為 `blocks.0..41`）。若實際檔案的 header 結構不同（例如前綴或 block 數不是 42），保留 preflight JSON 與輸出，再調整偵測規則；不要用 `tela serve` 直接試到卡 loading。
- 若日後 tela 版本真的支援 trim／block-count，應移除或降級此預檢，改為通過參數載入；目前 0.5.20 沒有。

---

## 2. Tela preset 欄位與 ComfyUI（SigmaShift / beta / euler / 8 steps）對應

### 2.1 目前確認的 tela preset 欄位

`tela` 的 preset 是 `key=value` 文字檔（`#` 開頭為註解）。repo 內與 host 內建 `default.txt` 對照後，**實際確認會使用的 preset 鍵**是：

| preset 鍵 | 值格式 | 說明與來源 |
| --- | --- | --- |
| `checkpoint` | `<檔名>.safetensors` | 放在 `models\h3\diffusion_models\`；tela 0.5.20 H3 需 50-block tela layout（見 §1）。 |
| `lora` | `none`，或逗號分隔的 `name[:strength[:fold\|branch\|ref]]` | 例：`lora=pika_h3_flex_ref2va_v1_bf16.safetensors:1`、`lora=3dsrx_3d_animation_style_h3.safetensors:1`。`lora=none` 表示明示無 LoRA。第三段才是 `fold`/`branch`/`ref`；`--dial` 是另一種 steering vector，不是 LoRA。 |
| `knots` | 逗號分隔的 sigma 序列（CSV） | 點數 = 步數 + 1；內建 `default.txt`／`m0-ref2va-pruned-int8.txt` 的 `1.0,0.972973,0.923077,0.8,0.571429,0.333333,0.0` 共 7 點＝6 步。 |
| `spark` | `on`／`off` | 加速（`on`）vs 更接近 ComfyUI 畫質（`off`）；serve real smoke 日誌 `attention Spark fidelity \| top-k 20 % \| 2 dense steps`。 |

其他旗標／欄位（不是已確認的 preset 鍵，但屬 tela CLI 或 `/v1/videos` 請求表面）：

- `tela --help`（`TELA-0.5.20-PROBE.md` §2）有 `--sampler`、`--steps`、`--cfg`、`--shift <vid/aud>`、`--knots <csv>`、`--denoise` 等；`--spark on|off` 見 repo serve profile／規則文件。
- `POST /v1/videos`（`REAL-SMOKE-REPORT.md` §3.5）接受頂層 scalar：`steps`、`sampler`、`cfg`、`shift`、`knots`、`denoise`、`spark`、`spark_reblock_reuse`、`lora`（字串或字串陣列）、`checkpoint` 等。**`sampling` 不是合法欄位**（會 400 `'sampling' must be a scalar value`）——tela 的 sampling 選項要攤平成頂層。
- **preset 檔是否吃 `steps=`／`shift=`／`sampler=`／`cfg=` 沒有在 probe／real smoke 中驗證**；repo 內 preset 只用了 `checkpoint`／`lora`／`knots`／`spark`。在拿到 tela 原始碼或主機實測前，不要假設 preset 會解析這四個鍵；要指定步數／shift／sampler，優先走 CLI（`tela render`）或 `/v1/videos` 頂層欄位，或把步數反映在 `knots` 點數（步數 = knots 點數 − 1）。
- **`tela serve` 的 `--help` 沒有 scheduler 欄位**，也沒有 `--scheduler`；serve 載入 preset 後使用引擎內建 schedule（real smoke 日誌：`schedule source=default steps=6 shift=12/3`）。`serve` 的 preset 固定在啟動參數，要換 preset／schedule 需重啟 serve（ready 約 40–56s）。

### 2.2 ComfyUI → Tela 對照表

daily-english／Ollie 的 ComfyUI 設定是 **SigmaShift 12/3 + beta scheduler + euler sampler + 8 steps**（FastH3 trim checkpoint + 3dsrx LoRA + spark on）。逐項對應：

| ComfyUI 參數 | Tela 對應（CLI／`/v1/videos`） | Tela preset 寫法 | 差異／限制 |
| --- | --- | --- | --- |
| `steps = 8` | `--steps 8` 或 `/v1/videos` `"steps": 8` | 可用 `knots=` 提供 9 個點（8+1）的 sigma 序列；**`steps=` 鍵未驗證** | tela 0.5.20 預設 schedule 是 `steps=6 shift=12/3`（real smoke 日誌）；8 步要明確指定，或自備 knots。 |
| `SigmaShift 12/3` | `--shift 12/3` 或 `/v1/videos` `"shift": "12/3"`（`--shift <vid/aud>`） | **`shift=` 鍵未驗證** | tela schedule 日誌預設就是 `shift=12/3`，看起來與 SigmaShift 的 12/3 對應；但 tela 另有自己的 knots 生成公式（`TELA_RULES_CAPS_PARAMS.md` §1.2：n≤12 時 sh=6，否則 sh=3）與內建 sigma 表。若同時給 `knots` 與 `shift`／`steps`，兩者優先順序未在 repo probe 中驗證；建議二選一（明確 `knots` 或 `shift`+`steps`）。 |
| `scheduler = beta` | **沒有等價欄位** | **不可寫**（preset／CLI／serve 都沒有 scheduler／beta 選項） | tela 0.5.20 只有自己的 schedule 路徑（`schedule source=default`／`knots`／`shift`）；`beta` 無法表達。這是與 ComfyUI 的實質差異：即使 steps／shift／sampler 對上，sigma 曲線也不會是 beta 的取樣節點。可接受 tela 內建 schedule，或改走 ComfyUI；不要期待 tela 收到 `scheduler=beta`。 |
| `sampler = euler` | `--sampler euler` 或 `/v1/videos` `"sampler": "euler"` | **`sampler=` 鍵未驗證** | tela 0.5.20 `--sampler` 白名單包含 `euler`（另有 `lcm`、`piflow`、`res_multistep`、`res_2s`、`er_sde`、`euler_ancestral`、`dpmpp_2m`、`dpmpp_2m_sde`、`dpmpp_3m_sde`）。 |
| `cfg`（若設定有） | `--cfg <float>` 或 `/v1/videos` `"cfg": <float>` | 未在 default.txt 確認 | `cfg <= 1` 時 tela 的 guidance/SLG 相關選項會被規則表移除（見 `TELA_RULES_CAPS_PARAMS.md`）。 |
| LoRA `3dsrx_3d_animation_style_h3.safetensors`，weight 1.0 | `/v1/videos` `"lora": ["3dsrx_3d_animation_style_h3.safetensors:1"]` 或 `tela render --lora ...:1` | `lora=3dsrx_3d_animation_style_h3.safetensors:1` | 官方設定的 trigger word `3dsrx` 要放在提示詞第一個字（`3dsrx, ...`）；weight 1.0；**LoRA 只加在 H3 影片模型，不要加到首幀圖片模型**（首幀 `first_frame`／image 生成請求要省略 `lora`）。tela HTTP `/v1/videos` 的 `lora` 必須是字串或字串陣列，不能是 `{name,weight}` 物件。 |
| `spark = on` | serve／render `--spark on`（profile）、`/v1/videos` `"spark"` | `spark=on` | `on` 較快（Spark fidelity），`off` 較接近 ComfyUI 畫質。 |
| FastH3 trim checkpoint（42-block，8-step 蒸餾） | **不支援**（見 §1） | `<trim>.safetensors` 會被預檢以 `trim_checkpoint_unsupported` 快速拒絕 | 改用 50-block 的 `minimax_h3_fl2va_pruned_int8_convrot.safetensors`（FL2VA）或 `minimax_h3_ref2va_pruned_int8_convrot.safetensors`（Ref2VA）＋對應 preset；這只是換底模，不是把 trim 模型轉成 50-block。即使 steps／sampler 對上，蒸餾權重不同，畫質／速度不保證等價。 |

### 2.3 建議的 tela 替代配方（不改既有 preset）

在 `<tela-root>\config\tela-presets\` 自建（不要改 `tools\tela\presets\default.txt`）：

```ini
# FL2VA + 3dsrx LoRA（對應 issue #63 的 3dsrx 觀察；50-block tela layout）
checkpoint=minimax_h3_fl2va_pruned_int8_convrot.safetensors
lora=3dsrx_3d_animation_style_h3.safetensors:1
spark=on
# 若要固定 8 步 schedule，可加 9 點的 knots CSV（步數 = 點數 − 1），
# 或在 render/HTTP 請求用 steps/sampler 等頂層欄位（preset 的 steps=/shift= 未驗證）。
```

Ref2VA 對照：`config/tela-presets/m0-ref2va-pruned-int8.txt`（`minimax_h3_ref2va_pruned_int8_convrot.safetensors` + `pika_h3_flex_ref2va_v1_bf16.safetensors:1` + 6-step knots + `spark=on`）。

若需要完全複製 ComfyUI 的 `beta` scheduler／FastH3 8-step 蒸餾行為，tela 0.5.20 做不到，應保留 ComfyUI FastH3 作為該片段的引擎；tela 只承接可用 50-block 底模的鏡頭。

---

## 3. `/api/v1/renders` data URI 限制與紀錄脫敏（#57／#65 確認）

已在 `docs/API_AND_MCP.md` §4.3 的 issue #57／#65 註記，以及 `backend/app/generation/README.md` 記錄；這裡補上 issue #63 的確認與操作重點：

- **`refs` 與 `sampling.first_frame`／同類影像鍵在 tela HTTP adapter 必須是 data URI**（例：`data:image/png;base64,iVBORw0KGgo...`，可加 `;name=first.png`）。
  - 把本機路徑（`D:\...\first.png`、`C:\...`）送給 `tela serve` 會由引擎以 400 拒絕：
    - refs：`local file paths are not allowed over HTTP for refs`
    - first frame：`local file paths are not allowed over HTTP for 'first_frame'`（`last_frame` 同類）
  - 這不是後端 API 在提交時回 400（API 接受 `sampling` 內字串）；是 job 執行時引擎 HTTP 回 400，最後 job `last_error` 會帶此訊息。要避免來回失敗，呼叫端應直接送 data URI。
  - `POST /api/v1/renders`、`/shots/{id}/render`、`/shots/{id}/retake` 都一樣；`mock`／CLI adapter 才收路徑。沒有專用 refs／first_frame 上傳端點；大圖請直接以 data URI 送 REST（MCP tool schema 的 refs 每項上限 512 字元、body 上限 256 KiB，放不下大 data URI）。
- **data URI 不會原樣寫進紀錄／日誌（#57／#65 已修）**：
  - 提交時 data URI 解碼成 content-addressed blob（`<data_root>/renders/refs/<sha256>.bin` + `.json`）；`gen_render.refs_json`／`sampling_json`、sidecar、job payload、`GET /renders/{id}`、`GET /jobs/{id}` 只存 digest 描述或短 `refstore://` token，引擎執行前才還原。
  - 格式錯誤的 data URI（refs 或 sampling）回 422 `invalid_input`（`details.fields=["refs"]`／`["sampling"]`）。
  - `renders/refs/` 的 blob 沒有自動清理，排隊 job／retake 仍可能用到，不可隨意刪除；舊有含原始 data URI 的紀錄不回填，之後 retake 才會轉 digest。
  - 若在日誌／錯誤訊息看到 data URI，屬 bug；既有 serve 日誌脫敏（#62）與 refs／sampling digest（#57／#65）已避免此類洩漏，本次 #63 未改這部分。
- 相關測試：`backend/tests/test_generation_jobs.py::test_sampling_first_frame_data_uri_is_stored_as_digest`、`test_sampling_first_frame_digest_survives_retake`、`test_invalid_sampling_data_uri_returns_422`；refs digest 測試在同檔與 `test_tela_messages.py`。

---

## 4. 本次改動與測試指令

- 新增／修改：
  - `backend/app/engine/tela_messages.py`：`trim_checkpoint_unsupported` 目錄條目＋formatter。
  - `backend/app/engine/tela_preflight.py`：safetensors 主 blocks 收集、42-block trim 偵測、中文錯誤＋hints、`preflight_serve_profile`（preset 或 checkpoint profile），CLI 印 hints。
  - `backend/app/engine/tela_serve.py`：`TelaServeManager` 啟動前 preflight（可注入），失敗不 spawn、狀態 `failed`、`last_error` 帶 `explanation`／`hints`／`preflight`。
  - `backend/tests/test_engine_tela_preflight.py`、`test_tela_serve.py`、`test_generation_serve_api.py`、`test_tela_messages.py`：fake safetensors header 與 serve／API 測試。
  - 文件：本文件、`docs/TELA_SERVE_AND_ERRORS.md`、`docs/API_AND_MCP.md`、`docs/OPERATIONS-P-WORKBENCH.md`、`config/tela-presets/README.md`。
- 重現：
  ```bash
  cd backend
  python -m ruff check .
  python -m compileall -q app tests
  python -m pytest -q tests/test_tela_messages.py tests/test_engine_tela_preflight.py tests/test_tela_serve.py tests/test_generation_serve_api.py
  python -m pytest -q
  ```
