# Tela 引擎參數規則、二進位能力探測與參數事實參考

- 適用範圍：`backend/app/engine/tela_rules.py`（P1-3 參數互斥／自動修正／自動降級規則表）、`backend/app/engine/tela_caps.py`（P1-4 引擎能力二進位特徵探測）、本文件（P1-6 引擎參數知識）。
- 依據：本機分析報告（內部檔案，不隨 repo 發布；特別是 P1-3、P1-4、P1-5、P1-6、§5、§6）與我們自己的 M0 真機探測 `docs/TELA_RULES_CAPS_PARAMS.md`、`scripts/windows/README.md`、`docs/IMPLEMENTATION_STATUS.md`。
- 授權前提（見 REPORT.md §5）：上游 `FX-FeiHou/H3-tela-Studio` **沒有 LICENSE**（預設全部權利保留），本任務沒有 clone 上游、沒有複製其程式碼或中文文案；只採用報告中的**事實與思路**（引擎參數名、數學公式、硬約束、錯誤模式、流程設計），由我們獨立設計結構、命名、測試與文件。提示詞內容仍以本專案官方 H3 skill（`h3-storyboard-prompt` 等）為權威，本文件只記錄**引擎側參數事實與介面**。
- 本任務只新增 5 個檔案（上述兩個模組、兩個測試檔、本文件），不改 `engine/tela.py`、`engine/base.py`、`engine/tela_messages.py`、`engine/tela_serve.py`、`generation/**`、`main.py`、`pyproject.toml`、既有 docs 或 `engine/__init__.py`，與 OPEN 的 PR #61／#62 無檔案重疊。

---

## 1. 事實性引擎參數參考（tela 0.5.20–0.5.25）

> 下表只列「事實」，每列標註來源章節；`待真機驗證` 表示目前依據分析報告或推測候選，尚未在我們的 Windows 主機 / tela 0.5.20、0.5.25 執行檔上逐項確認。本文**不**作為提示詞撰寫規範，提示詞一律依官方 H3 skill。

### 1.1 提示詞與 CFG／負向提示詞（引擎側實測事實）

| 事實 | 內容 | 來源 |
| --- | --- | --- |
| 替換模板與 CFG 的組合效果 | 中文通用模板、英文一句話、英文六段式在 **CFG 1** 下都會「原樣照抄參考影片」；**英文模板 + CFG 1.5 + 反向提示詞** 才成功整段替換。 | REPORT.md P1-6 |
| CFG 1 → 1.5 的成本 | CFG 1 改 1.5 時每一步要算兩遍，速度慢一倍（上游 v2.4 實測註記）。 | REPORT.md §1.2（v2.4 commit 註記） |
| 替換模板的詞級過觸發 | 模板裡不應堆無關外觀詞：提到「項鍊」「耳環」這類詞會讓成片憑空出現這些物品；上游只保留眼鏡這種必要配件。 | REPORT.md P1-6 |
| 台詞格式 | 角色台詞用 `<d>[Chinese] …</d>` 包住（例：`<d>[Chinese] 你好</d>`）。 | REPORT.md P1-6 |
| 分窗與 CFG | 分窗口（MultiDiffusion）不支援 CFG > 1；分窗時強制 `cfg=1` 並移除 `prompt_neg`。 | REPORT.md P1-3、P1-4 |
| guidance / SLG | `guidance`、`slg` 需要 CFG > 1；CFG ≤ 1 時應自動移除。 | REPORT.md P1-3 |

### 1.2 取樣步數與 sigma shift 公式

| 事實 | 內容 | 來源 |
| --- | --- | --- |
| shift 選值 | 步數 `n ≤ 12` 時 `sh = 6`；否則 `sh = 3`。 | REPORT.md P1-6 |
| sigma 序列公式 | `x = 1 - i/n`（`i = 0…n`），`s_i = sh·x / (1 + (sh - 1)·x)`；`i=0` 得 `s=1`，`i=n` 得 `s=0`。 | REPORT.md P1-6（上游 `knotsForN` 數學） |
| knots 與步數 | `knots` 的點數 = 步數 + 1；反過來步數 = 點數 − 1。 | REPORT.md P1-6（`req_steps`） |
| CLI 對應參數 | `--steps <n>`、`--knots <csv>`、`--shift <vid/aud>`、`--sampler <…>`、`--cfg <float>`。 | docs/TELA_RULES_CAPS_PARAMS.md §2 |
| 上游內建 sigma 表 | 上游另有 K8 / K25 / K6 / KREMAKE 幾張固定表（確實數值不抄）；我們需要任意步數時自行用上述公式產生 knots，再以真機比對。 | REPORT.md P1-6（僅列事實，未抄數值） |

### 1.3 進度階段區間

| 事實 | 內容 | 來源 |
| --- | --- | --- |
| progress 階段語義 | 引擎自報進度：**編碼 5–15、採樣 18–85（按步／按塊）、解碼 86–95**；可用來把 UI 進度條映射到階段名。 | REPORT.md P2-8（「循環／預覽進度語義」） |
| 尺度待確認 | 我們的 0.5.20 probe 只確認 job 有 `progress` 欄位（格式字串 `{:.2f}`，推測 0..1），現有 `engine/tela.py` 文件寫 0..100；兩者尺度不同，接線前需以真機 job 樣本確認後再映射 5–15／18–85／86–95。 | REPORT.md P2-8、docs/TELA_RULES_CAPS_PARAMS.md §5.2 |

### 1.4 幀數、尺寸與長片分窗（引擎硬約束）

| 事實 | 內容 | 來源 |
| --- | --- | --- |
| 幀率 | 引擎固定 **24 fps**（0.5.20 binary 訊息 `fps, the engine renders at 24`；沒有 `--fps` 旗標）。 | docs/TELA_RULES_CAPS_PARAMS.md §2 |
| 合法幀數 | 只能是 `17k + 5` 型（22、39、56…）。 | REPORT.md P1-1 |
| 尺寸 | 寬、高皆為 32 的倍數（例：1248×704）。 | REPORT.md P1-1 |
| 分窗幀數／重疊 | 窗口幀數與重疊幀數也必須是 `17n + 5`；上游常用重疊 39。 | REPORT.md P1-1、P1-2 |
| 分窗步長 | 步長 =（窗口幀數 − 重疊）按 17 向下取整；最後一個窗口貼齊結尾。 | REPORT.md P1-1 |
| 分窗 CLI | `--window-frames <0\|n>`、`--window-overlap <0\|n>`、`--window-rope local\|global`、`--window-blend auto\|average\|pin[:carry]\|warmup[:steps[:carry]]`。 | docs/TELA_RULES_CAPS_PARAMS.md §2 |
| windowed 限制（0.5.20 binary） | `render_windowed` 不支援 `--controlnet`、CFG > 1、`--stop-after-step`、`--dwd-adapter`。 | docs/TELA_RULES_CAPS_PARAMS.md §2 |
| 一次生成最長（估算分檔） | 依顯存總量：≥30 GB → 651 幀；≥22 → 481；≥14 → 362；≥10 → 243；其餘 141（上游依 tela 文件估算，只有開 Spark 的 651 幀/27 s 有實測註記）。列為待我們真機驗證。 | REPORT.md P1-1 |
| 續寫尾巴 | 續寫（extend）帶聲音時，尾巴幀數只認 `39 + 51k`（例如 39、90）。 | REPORT.md P2-8 |

### 1.5 啟動與引擎調優參數（serve／render）

| 參數／事實 | 內容 | 來源 |
| --- | --- | --- |
| `--allow-local-paths` | `/v1` 直接收本機素材／輸出路徑（只聽 127.0.0.1）；我們 0.5.20 `--help` 的 81 個旗標裡**沒有**此項，列候選待真機驗證（0.5.25）。 | REPORT.md P1-5、P2-8；docs/TELA_RULES_CAPS_PARAMS.md §2 |
| `--spark on\|off` | 快（on）vs 更接近 ComfyUI 畫質（off）。 | REPORT.md P1-5 |
| `--spark-reblock-reuse` | 0.5.20 分塊重用旗標（在我們 probe 的 0.5.20 CLI 清單內）。 | REPORT.md P1-5；docs/TELA_RULES_CAPS_PARAMS.md §2 |
| `--preload-codecs on\|off` | 預先載入編解碼器；0.5.20 CLI 清單與環境變數 `TELA_PRELOAD_CODECS` 均存在。 | docs/TELA_RULES_CAPS_PARAMS.md §2、§4 |
| `--vram-budget auto\|Ngb\|Nmb` | 「自動」= 顯卡總量 − 餘量。餘量規則：總量 ≤8 GB 留 1 GB；8–24 GB 留 1.5 GB；≥24 GB 留 2 GB；結果按 256 MB 向下取整，下限 3072 MB。原因：不設上限時 tela 幾乎吃滿 Windows 回報的空閒顯存，桌面／瀏覽器也需要顯存，一滿 Windows 會悄悄挪一部分到共享 GPU 記憶體，生成慢幾十倍、看起來像卡住。 | REPORT.md P1-5 |
| `--gpu-limit <10..100[%]\|off\|auto>` | 限制 GPU 使用百分比；0.5.20 CLI 清單存在。 | REPORT.md P1-5；docs/TELA_RULES_CAPS_PARAMS.md §2 |
| `--quant <part>=<type>` | 可重複；`dit=bf16\|int8\|w4a4\|w4a8\|nvfp4\|nvfp4a8`，另有 `attn*`、`vae-video-enc/dec`、`text=auto\|int8\|int4\|w4a8\|nvfp4...`；`quantize --in <ckpt> -o <out> [--format int4\|nvfp4]` 等。 | REPORT.md P1-5；docs/TELA_RULES_CAPS_PARAMS.md §2 |
| `--text-encoder <path>` | 指定文字編碼器；換 text encoder 時用獨立 cache 子目錄（防誤用預設編碼器快取）。 | REPORT.md P1-5；docs/TELA_RULES_CAPS_PARAMS.md §2 |
| `--lora <file>[:<strength>[:fold\|branch\|ref]]` | 第三段才是 fold/branch/ref；`--dial none\|<name\|path>[:strength[:hold]]` 是 steering vector，與 LoRA 分開。 | docs/TELA_RULES_CAPS_PARAMS.md §2 |
| `--audio forced\|generate\|none\|<path>[:<start>-<end>]` | `forced` 需要輸入帶聲音；image-only checkpoint 要 `--frames 1 --audio none`。 | docs/TELA_RULES_CAPS_PARAMS.md §2 |
| 多卡選卡 | `CUDA_DEVICE_ORDER=PCI_BUS_ID` + `CUDA_VISIBLE_DEVICES=<n>`，讓被選的卡在 tela 內成為 0 號。 | REPORT.md P1-5 |
| 環境變數（0.5.20 實際讀取） | `TELA_MODELS`（預設 `~/.tela/models`）、`COMFYUI_MODELS`（唯讀 fallback，設 `off` 停用）、`TELA_CACHE`、`TELA_SPILL_DIR`、`TELA_OUTPUT_DIR`、`TELA_OUTPUT_NAME`、`TELA_OVERWRITE`、`TELA_CRF`（預設 16）、`TELA_VRAM_BUDGET`、`TELA_RAM_BUDGET`、`TELA_GPU_LIMIT`、`TELA_PRELOAD_CODECS`、`TELA_PREVIEW_PROTO`、`TELA_API_KEY`。沒有讀 `H3_MODELS`／`H3_CACHE`／`NO_COLOR`。 | docs/TELA_RULES_CAPS_PARAMS.md §4 |
| serve 相關旗標 | `--models <dir>`、`--checkpoint <file>\|--preset <file>`、`--port 8765\|--listen 127.0.0.1:8765`、`--api-key`／`--api-key-file`（互斥，`TELA_API_KEY` 亦可用）、`--crf`、`--pix-fmt`；binary 另有 `--allow-legacy-render`、`--job-ttl-s`、`--max-queue`。 | docs/TELA_RULES_CAPS_PARAMS.md §2、§5.2 |
| legacy `/render` | 預設關閉（404），需 `--allow-legacy-render`；正式入口是 `/v1/videos`（非同步 job + SSE + content + DELETE）與 `/v1/images/*`、`/v1/models`、`/metrics`、`POST /free`。 | docs/TELA_RULES_CAPS_PARAMS.md §5.1、§5.2 |
| `doctor --json` | 模型缺失時 exit code 1 但 stdout 仍是完整 JSON，呼叫端不可只看 exit code 就丟棄 JSON。 | docs/TELA_RULES_CAPS_PARAMS.md §2 |
| 輸出參數 | 引擎沒有 `--fps`、沒有 `--output`；輸出用 `-o <out.mp4\|out.png\|folder/>`；serve 有 `--crf`（預設 16）、`--pix-fmt yuv420p\|yuv444p`。 | docs/TELA_RULES_CAPS_PARAMS.md §2 |
| 非 ASCII 路徑與 LoRA/ref | tela 以系統本地編碼開檔，且 0.5.18 起把帶 `/` 的 LoRA 名稱當相對路徑；LoRA/ref 一律傳**絕對路徑**（本任務 `tela_rules.py` 會對相對路徑回 warning，嚴格模式回 error）。 | REPORT.md P0-3、P1-3 |

### 1.6 參數互斥與自動降級事實（REPORT.md P1-3）

| 主題 | 規則 |
| --- | --- |
| Spectral（`on`／`speed`）取樣器白名單 | `lcm`、`euler`、`piflow`、`res_multistep`、`dpmpp_2m` |
| LiteCa 步數快取取樣器白名單 | `euler`、`dpmpp_2m`、`res_multistep`、`piflow`（**不含 `lcm`**） |
| 兩者共同不相容模式 | 分窗口、續寫（extend）、只配音（dub）、guidance／SLG、局部重繪／facefix、ControlNet、latent 二採、Remake、步數 < 10 |
| `video_codec=nvenc` | 非裁剪任務自動改成 `video_codec=auto`、`video_preset=p4`（或等效安全 fallback）；引擎自己不可用時退 libx264（只記選項與規則，不執行 GPU／編碼） |
| 分窗口 | CFG 強制 1、移除 `prompt_neg` |
| CFG ≤ 1 | 移除 `guidance`、`slg` |
| 失敗後降級重試 | 錯誤文字匹配 `spectral`／`step.cache`／`liteca`／`nvenc`／`video_codec`／`video_preset` → 移除相關 option 重試**一次**（成功則 `succeeded`）；`chain`／首幀失敗 → 建議移除 `first_frame` 重試一次，但因語意變成 T2VA/FL2VA，即使重試成功 job 仍以 `failed` 結束（`retry_downgrade.accepted=false`、`downgrade_rejected=true`，見 #9 修復） |
| latent 二採 vs 像素超分 | 不可同一趟：本次只保留 latent 二採，像素超分排成後續任務（`follow_up`） |
| ControlNet | 與局部重繪／facefix／分窗互斥 → 提交前 structured error |
| LoRA／ref 路徑 | 一律絕對路徑；相對路徑回 warning（或嚴格模式 error） |

---

## 2. `backend/app/engine/tela_rules.py` API

### 2.1 資料模型與常數

| 名稱 | 說明 |
| --- | --- |
| `OptionRule(name, option, aliases, enabled_values, requires, conflicts, samplers, min_steps, auto_drop, retry_without, log_code, reason)` | 規則表項目（資料，不是可執行程式）。`option_keys()` 回傳 `(option, *aliases)`。 |
| `SPECTRAL_RULE` / `STEP_CACHE_RULE` / `NVENC_RULE` / `OPTION_RULES` | 規則表實例；`DROP_RULES = (SPECTRAL_RULE, STEP_CACHE_RULE)`。 |
| `SPECTRAL_SAMPLERS`、`LITECA_SAMPLERS`、`SPEED_CONFLICTS`、`SPEED_MIN_STEPS = 10`、`NVENC_FALLBACK_CODEC = "auto"`、`NVENC_FALLBACK_PRESET = "p4"`、`TRIM_TASK_KINDS` | 事實常數（見 §1.6）。 |
| `LATENT_UPSCALER_KEYS = ("latent_upscaler", "latent_upscale", "second_pass")`、`PIXEL_UPSCALER_KEYS = ("upscaler", "pixel_upscaler", "pixel_upscale")` | 二採／超分選項鍵。 |
| `CorrectionLogEntry(option, action, rule, reason, severity, before, after)` | 一筆自動修正 log；`to_dict()` 可直接 JSON 序列化。`action` 常數：`ACTION_DROP="drop"`、`ACTION_REWRITE="rewrite"`、`ACTION_DEFER="defer"`；`severity`：`"info"`/`"warning"`/`"error"`。 |
| `RuleContext(mode, features, capabilities, windowed, cfg, sampler, window_cfg, params, steps, chain, task_kind)` | 工作上下文。`features` 放 job 層特徵（`extend`、`dub`、`remake`、`guidance`、`slg`、`facefix`、`local_redraw`、`controlnet`、`latent_second_pass`、`windowed`、`chain`…）；`capabilities` 放引擎能力（可直接傳 `tela_caps` 的 `evidence.features`：`True`/`False`/`"unknown"`）；`window_cfg` 放 `window_frames`/`window_overlap` 等；`params` 支援 `require_absolute_paths`、`task_kind`、`trim_only`、`windowed`、`mode`、`retry_downgrade_used`。 |
| `ValidationIssue(code, message, option, severity, rule)` / `ValidationResult(errors, warnings, corrections, notes, payload)` | 提交前驗證結果；`ValidationResult.ok` 等於 `not errors`；`to_dict()` 供 API／事件使用。 |
| `RelativePathFinding(option, value, path, message, severity)` | 相對路徑發現（warning／error）。 |
| `ErrorTextRule` / `ERROR_TEXT_RULES` | 錯誤文字→可移除選項的對照表。 |
| `RetrySuggestion(drop_options, rule, reason, matched_rules, retry_once)` | 降級重試建議；`to_dict()`。 |
| `FollowUpTask(kind, payload, depends_on, reason)` / `ChainedExtrasPlan(payload, follow_up, corrections, notes)` | 鏈式後續任務描述與規劃結果；皆可 `to_dict()`。 |

> `base_payload` 是**扁平選項 dict**（與 `build_video_payload`／`build_render_payload` 或 `RenderSpec.extra` 的頂層鍵一致，例：`{"prompt": ..., "cfg": 2, "spectral": "on", "step_cache": "liteca", "video_codec": "nvenc", "video_preset": "p1", "lora": ["...:0.8"], "refs": ["/abs/x.mp4"], "window_frames": 141}`）。`context` 只讀不寫；`RuleContext.features` 用來描述 payload 以外的 job 模式，若選項本身要送給引擎，請放在 payload 裡。

### 2.2 函式

#### `apply_option_rules(base_payload, context=None) -> (payload, corrections, notes)`

- 先 `deepcopy`，**不修改輸入**（含巢狀 list／dict）。
- 套用順序：
  1. 分窗：`cfg` 強制 1、移除 `prompt_neg`（`windowed.cfg_forced`、`windowed.prompt_neg_dropped`）。
  2. `cfg <= 1`：移除 `guidance`、`slg`（`cfg_le_one.guidance_dropped`、`cfg_le_one.slg_dropped`）。
  3. Spectral／LiteCa：能力明確 `False` → `*.capability_unavailable`；命中衝突 → `*.windowed`／`*.extend`／`*.dub`／`*.remake`／`*.guidance`／`*.slg`／`*.facefix`／`*.local_redraw`／`*.controlnet`／`*.latent_second_pass`／`*.steps_below_min`；取樣器不在白名單 → `*.sampler_not_allowed`。命中就移除選項（含 `liteca` alias），記 `drop` log。
  4. `video_codec=nvenc`：非裁剪任務 → 改 `auto` 並補 `video_preset=p4`（`nvenc_fallback.non_trim_task`）；能力 `False` → 即使裁剪任務也 fallback（`nvenc_fallback.capability_unavailable`）。裁剪任務（`task_kind` 在 `TRIM_TASK_KINDS` 或 `params.trim_only`）且能力非 `False` 時保留。
  5. 路徑：絕對路徑做詞法正規化（`paths.normalize`，`severity="info"`）；相對路徑**不改值**，只在 `notes` 記提示（`validate_option_conflicts` 轉成 warning／error）。
- 能力未知（`capabilities` 沒帶或值為 `unknown`）時**不**丟選項，只在 `notes` 記「capability is unknown」。取樣器未知時同理記 note。
- `corrections`、`notes` 為 tuple。

#### `validate_option_conflicts(payload, context=None) -> ValidationResult`

- 內部先跑 `apply_option_rules`，回傳修正後的 `payload` 預覽與 `corrections`。
- **errors（阻擋送件）**：
  - `controlnet_windowed_conflict`（ControlNet + 分窗）
  - `controlnet_local_redraw_conflict`（ControlNet + 局部重繪／facefix）
  - `relative_path`（僅當 `context.params["require_absolute_paths"]` 為真）
- **warnings**：所有 `severity="warning"` 的修正（自動 drop／rewrite 都會鏡射成 warning，不會靜默丟東西）、非嚴格模式的相對路徑、`chained_extras_split_required`（latent 二採與像素超分同時存在，提醒改用 `plan_chained_extras`）。
- `notes` 含掃描摘要與 `validation: errors=… warnings=… corrections=…`。

#### `error_text_rules(text) -> list[str]`

回傳建議移除的**正規化 option 鍵**（有序去重）：
- `spectral` → `["spectral"]`
- `step.cache`／`step cache`／`step-cache`／`LiteCa` → `["step_cache"]`（大小寫忽略）
- `nvenc`／`h264_nvenc`／`hevc_nvenc` → `["video_codec", "video_preset"]`
- `video_codec`（泛指）→ `["video_codec"]`
- `video_preset` → `["video_preset"]`
- 無匹配 → `[]`

#### `suggest_retry_without(error_text, payload, *, context=None, already_retried=False) -> RetrySuggestion | None`

- 依 `error_text_rules` 找匹配規則，只回傳**payload 實際存在**的鍵（`step_cache` 會展開 alias `liteca`）。
- 錯誤文字匹配 `first[\s_-]?frame|chain`，或 `context.chain=True`（chain job）且 payload 有 `first_frame` → 建議移除 `first_frame`（規則 `chain_first_frame`）。**優先序**：只要錯誤文字已明確命中非首幀規則（`spectral`/`liteca`/`nvenc`/`video_codec`/`video_preset`），就只移除那些選項、保留 `first_frame`（即使 `context.chain=True` 或文字同時提到 first frame）；只有沒有任何明確規則命中、或文字本身明確命中 `first[\s_-]?frame|chain` 且無其他規則時，才回 `chain_first_frame`。scheduler 收到含 `first_frame` 的 `drop_options` 時會標 `semantics_changing=true`；重試成功也只記 `retry_succeeded=true, accepted=false, downgrade_rejected=true` 並讓 job `failed`，不寫 succeeded sidecar。
- 多條規則同時命中時合併 `drop_options`、`matched_rules`，`rule` 以 `+` 連接。
- 沒有任何可移除選項、無匹配、`already_retried=True`、或 `context.params["retry_downgrade_used"]` 為真 → 回 `None`。
- **不執行重試**；scheduler 需要自行用回傳的 `drop_options` 建立重試 payload（並標記已用過降級）。

#### `plan_chained_extras(payload) -> ChainedExtrasPlan`

- 政策：兩者同時存在時，**主趟保留 latent 二採**（`latent_upscaler`／`latent_upscale`／`second_pass`），把像素超分鍵（`upscaler`／`pixel_upscaler`／`pixel_upscale`）從本趟 payload 移除，回傳 `follow_up`：
  ```python
  FollowUpTask(
      kind="pixel_upscale",
      payload={"upscaler": "<原值>"},
      depends_on="primary_output",
      reason="run pixel upscale after the latent second pass completes; ...",
  )
  ```
- 每個被延後的鍵記一筆 `CorrectionLogEntry(action="defer", rule="chained_extras.follow_up", severity="warning")`。
- 只有其中一個或值為 `"off"` 等停用值時不拆分；輸入不改。

#### 路徑輔助

- `is_absolute_path(value)`：辨識 POSIX `/…`、Windows 磁碟機 `<tela-root>\…`/`<tela-root>/…`、UNC `\\server\share\…`（跨平台，不依賴當前 OS）。
- `normalize_absolute_path(value)`：純詞法正規化（`ntpath.normpath`／`posixpath.normpath`），不碰檔案系統。
- `normalize_option_paths(payload) -> (payload, corrections, findings)`、`find_relative_paths(payload) -> tuple[RelativePathFinding, ...]`。
- 會檢查的路徑選項：`lora`（字串 `path[:strength[:mode]]`、dict `path/file/name`、`[path, weight]`）、`refs`/`ref`、`first_frame`、`last_frame`、`controlnet`、`mask`、`dub`、`audio`（排除 `forced`/`generate`/`none`/`off`）、`refmod`（含副檔名或分隔符才視為路徑，避免把 preset 名誤判）、`upscaler`（同上）。值以 `data:` 或 `refstore://` 開頭時視為 inline 媒體引用，不當路徑檢查／不正規化（#9）。

### 2.3 修正 log 接 job events／失敗建議的接線方式（後續整合 worker）

1. **提交前**（`generation/service.py` 或 scheduler 呼叫引擎前）：
   ```python
   payload = build_video_payload(spec)          # 既有（PR #61/#62 可能調整）
   ctx = RuleContext(
       mode=job_mode, features=job_features, windowed=windowed,
       cfg=payload.get("cfg", spec.sampling.get("cfg")),
       sampler=payload.get("sampler", spec.sampling.get("sampler")),
       steps=payload.get("steps", spec.sampling.get("steps")),
       window_cfg={"window_frames": ..., "window_overlap": ...},
       capabilities=dict(evidence.features),   # 來自 tela_caps（可選）
       task_kind=task_kind,
   )
   result = validate_option_conflicts(payload, ctx)
   if not result.ok:
       raise structured 422（errors → details）
   plan = plan_chained_extras(result.payload)
   payload = plan.payload                       # 若 plan.follow_up 非 None，排入後續佇列
   ```
2. **寫事件**：把 `result.corrections` 與 `plan.corrections` 逐筆以 `entry.to_dict()` 寫進 job events（建議事件 kind：`engine.option_correction`），欄位維持 `option/action/rule/reason/severity/before/after`；`rule` 命名慣例 `<群組>.<原因>`（例：`spectral.windowed`、`nvenc_fallback.non_trim_task`、`windowed.cfg_forced`、`cfg_le_one.guidance_dropped`、`chained_extras.follow_up`、`paths.normalize`），QA／復盤可直接過濾。
3. **失敗重試**：引擎回傳失敗（`RenderResult.error` 或 `TelaError` 文字）時：
   ```python
   suggestion = suggest_retry_without(error_text, payload, context=ctx)
   if suggestion is not None and not job.retry_downgrade_used:
       retry_payload = {k: v for k, v in payload.items() if k not in suggestion.drop_options}
       # 記 event：engine.option_retry_downgrade（含 suggestion.to_dict()），標記 retry_downgrade_used
   ```
   只降級一次；第二次失敗照正常失敗流程處理（或升級為需要人看）。
4. **follow_up 排程**：`ChainedExtrasPlan.follow_up` 是純資料（`to_dict()`），由 scheduler 在主趟成功後建立新 job（`depends_on="primary_output"`，payload 指向主趟輸出做像素超分）；不要把兩個 extras 同時塞回同一趟。

---

## 3. `backend/app/engine/tela_caps.py` API

### 3.1 資料模型

| 名稱 | 說明 |
| --- | --- |
| `FeatureSpec(name, needles, summary, source, case_insensitive=False)` | 單一能力特徵的候選 ASCII bytes 與來源註記。 |
| `DEFAULT_FEATURES` | 預設候選表（見 §3.4），可由 `specs=` 參數覆寫。 |
| `CapabilityEvidence` | 探測結果（frozen dataclass）。 |
| `CudaRuntimeInfo` | `inspect_tela_binary()` 的推斷結果。 |

`CapabilityEvidence` 欄位：

| 欄位 | 說明 |
| --- | --- |
| `features: Mapping[str, bool \| str]` | 每個特徵 `True` / `False` / `"unknown"`（`UNKNOWN`）。**只有所有掃描目標完整讀完且找不到候選字串才給 `False`**；出錯、截斷、companion／extra 檔不可讀時未命中項一律 `"unknown"`；已命中項仍為 `True`（正向證據）。 |
| `evidence: Mapping[str, tuple[str, ...]]` | 命中證據，例：`{"controlnet": ("tela.exe:--controlnet",)}`；未命中為 `()`。 |
| `cuda_version: str` | 由同目錄 CUDA runtime 檔名推斷的主版本（`"12"`／`"13"`）或 `"unknown"`。 |
| `cuda_runtime_files: tuple[str, ...]` | 找到的 cudart／cublas／cudnn 檔名（排序）。 |
| `binary_path`、`real_path`、`mtime_ns`、`size` | 輸入路徑、`os.path.realpath`、`stat().st_mtime_ns`、大小。 |
| `probed_at`、`scheme_version`、`cached` | epoch 秒、候選表版本（`SCHEME_VERSION=1`，改候選表要遞增）、是否來自快取。 |
| `files_scanned: tuple[str, ...]` | 實際掃描過的檔案（主執行檔＋同目錄 `tela*.dll`/`tela*.so*`/`libtela*.so*`＋`extra_files`）。 |
| `notes: tuple[str, ...]` | 人可讀註記（掃描位元組數、截斷、缺檔、CUDA 推斷依據、錯誤等）。 |
| `error: str \| None`、`error_code: str \| None` | 結構化錯誤；`ok` property 為 `error is None`。 |

`error_code` 一覽：`missing_binary`、`not_a_file`、`empty_binary`、`stat_error`、`permission_denied`、`read_error`。錯誤時 `features` 全為 `"unknown"`（若掃到一半才出錯，已命中者保留 `True`，其餘 `"unknown"`），不丟例外。

### 3.2 函式

#### `probe_tela_capabilities(tela_binary, *, extra_files=None, cache=None, reader=None, specs=None, chunk_size=1 MiB, max_bytes=512 MiB) -> CapabilityEvidence`

- 不執行執行檔、不呼叫 `--help`/`doctor`、不碰 GPU／網路；只讀 bytes。
- 掃描順序：主執行檔 → 同目錄 companion（`tela*.dll`、`tela*.so`、`tela*.so.*`、`libtela*.so*`；**不含** `cudart*/cublas*/cudnn*`，避免特徵誤判）→ `extra_files`（相對路徑以執行檔目錄解析）。
- 串流分塊：每次 `reader(path, offset, size)` 讀 `chunk_size`，保留長度為「最長候選字串 − 1」的 overlap，確保跨 chunk 邊界的字串仍命中；全部特徵命中即提前停止。`max_bytes` 為**跨所有檔案**的總讀取預算，超出即截斷並把未命中項標 `"unknown"`。
- `reader` 可注入（預設 `default_reader`，以 `seek + read(size)` 讀取）；測試用於模擬短讀、權限錯誤、磁碟錯誤、自訂虛擬檔。
- `cache`：可傳 `MutableMapping`（key 為 `cache_key(real_path, mtime_ns, size, SCHEME_VERSION)` tuple，value 為 evidence dict）或 JSON 檔路徑（字串 key 為 JSON 編碼的 tuple）。命中回 `CapabilityEvidence(cached=True)`，不重讀檔案。**只快取完整且無錯誤的探測**；錯誤／截斷不寫快取。cache 檔採用同目錄 tmp + `os.replace`，寫入失敗安靜忽略（best-effort），不會因快取而讓探測失敗。
- 快取位置建議：`default_cache_file(data_root)` → `<data_root>/cache/tela_caps_cache.json`（`data_root` 由 `Settings` 給，Windows 為 `<tela-root>\…`；**不要在 C: 盤自選預設路徑**）。
- `specs` 可傳自訂 `FeatureSpec` 序列；`chunk_size`／`max_bytes` 可調（測試與大檔調優）。

#### `inspect_tela_binary(tela_binary) -> CudaRuntimeInfo`

- 列出執行檔所在目錄的檔名，尋找：
  - Windows 風：`cudart64_<major>.dll`、`cublas(lt)64_<major>.dll`、`cudnn*.dll`
  - Linux 風：`libcudart.so.<major>[.<minor>]`、`libcublas(lt).so.<major>…`、`libcudnn*.so*`
- 推斷規則：
  - 優先 cudart，其次 cublas；多個主版本取最大並在 `notes` 記「multiple CUDA runtime majors」。
  - **cuDNN 檔名（如 `cudnn64_9.dll`）只記錄為 runtime 檔，不用來推 CUDA major**（避免把 cuDNN 9 誤判成 CUDA 9）。
  - 找不到目錄、無法列目錄、沒有任何 runtime 檔 → `cuda_version="unknown"`、不丟例外；只有 cudnn 時亦為 `unknown` 並註記原因。
  - 主機作業系統不影響判斷（只看檔名；Mac 上對假的 Windows 目錄也能推斷，便於測試）。

#### `cache_key(real_path, mtime_ns, size, scheme_version=SCHEME_VERSION)` / `default_cache_file(data_root)`

見上。快取 key **不含** companion 檔的 mtime／大小（依任務指定的 key 格式）；若同目錄 `tela.dll` 更新而主執行檔不變，需由呼叫端改傳不同 `cache` 或清快取；候選表變更時遞增 `SCHEME_VERSION` 讓舊快取自然失效。

#### `to_capability_hints(evidence) -> dict`

回傳給 `CapabilityReport` 合併用的純 dict（不 import 任何未 merge 的 PR #62 版本；可接受 `CapabilityEvidence` 或其 `to_dict()`）：

```python
{
  "engine": "tela",
  "source": "binary_probe",
  "scheme_version": 1,
  "binary_path": r"<tela-root>\tools\tela\bin\tela.exe",
  "binary_mtime_ns": 0,
  "binary_size": 155094528,
  "cuda_version": "12",              # 或 "unknown"
  "features": {"controlnet": "yes", "spectral": "no", "step_cache": "unknown", ...},
  "evidence": {"controlnet": ["tela.exe:--controlnet"], ...},
  "notes": [...],
  "probed_at": 0.0,
  "cached": False,
  "error": None,
  "error_code": None,
}
```

- `features` 值為 Tri 相容字串 `"yes"`／`"no"`／`"unknown"`（與現有 `base.Tri` 的 value 一致），後續合併可寫 `features={k: Tri(v) for k, v in hints["features"].items()}`。
- `"unknown"` 不可當成 `"no"`：未驗證的能力不要拿去關閉功能，只作提示。
- 也可直接把 `evidence.features` 傳給 `tela_rules.RuleContext(capabilities=...)`（`"unknown"` 會被視為未知，不阻擋選項）。

#### 其他

- `CapabilityEvidence.to_dict()` / `CapabilityEvidence.from_dict(data)`（快取與事件序列化，`from_dict` 容忍缺鍵、`"yes"/"no"` 字串）。
- `evidence.feature_state(name)` → `True` / `False` / `None`（unknown 或不存在）。
- `default_reader(path, offset, size)`。

### 3.3 安全性與效能

- 分塊讀取、不整檔載入；單次 `read` 上限 `chunk_size`（預設 1 MiB），總預算預設 512 MiB（遠大於 0.5.20 `tela.exe` 155 MB + `tela.dll` 154 MB）。
- 不跟隨目錄外檔案（companion 只掃執行檔同目錄、`extra_files` 由呼叫端指定）；不執行、不解碼、不寫入執行檔。
- 探測結果不快取錯誤／截斷，避免暫時性權限問題被永久記住。
- 檔案系統錯誤（缺檔、目錄、空檔、權限、讀取中斷、非 bytes reader）全部轉成結構化 `error_code`，不讓 UI／API 崩潰。

### 3.4 預設候選特徵表與來源

| 特徵名 | 候選字串（ASCII bytes） | 來源／依據 | 我們 0.5.20 狀態 |
| --- | --- | --- | --- |
| `allow_local_paths` | `allow-local-paths` | REPORT.md P1-5、P2-8（上游候選） | **待真機驗證**：0.5.20 `--help` 81 旗標中沒有 |
| `spark_reblock_reuse` | `spark-reblock-reuse` | docs/TELA_RULES_CAPS_PARAMS.md §2（`--spark-reblock-reuse`） | 0.5.20 CLI 清單已確認 |
| `upscaler` | `--upscaler` | docs/TELA_RULES_CAPS_PARAMS.md §2 | 0.5.20 CLI 清單已確認 |
| `latent_upscaler` | `latent-upscaler`、`latent_upscaler` | REPORT.md P1-3／P1-4（上游候選） | **待真機驗證**：0.5.20 flags 未見 |
| `controlnet` | `--controlnet` | docs/TELA_RULES_CAPS_PARAMS.md §2 | 0.5.20 CLI 清單已確認 |
| `dial` | `--dial` | docs/TELA_RULES_CAPS_PARAMS.md §2 | 0.5.20 CLI 清單已確認 |
| `extend` | `--extend` | REPORT.md P2-8（續寫尾巴 39+51k） | **待真機驗證**：0.5.20 flags 未見（可能是 v1 API option 字串形式不同） |
| `dub` | `--dub` | REPORT.md P2-8（只配音） | **待真機驗證**：同上 |
| `guidance` | `--guidance`、`guidance stages` | REPORT.md P1-3／P1-4（guidance/SLG） | **待真機驗證**：0.5.20 flags 未見 |
| `spectral` | `--spectral`、`spectral is incompatible`、`spectral: is incompatible` | REPORT.md P1-3／P1-4（Spectral on/speed） | **待真機驗證**：0.5.20 flags 未見；刻意不用裸字 `spectral` 以免在大型 DLL 誤判 |
| `step_cache`（大小寫忽略） | `liteca`、`step_cache`、`step-cache` | REPORT.md P1-3（LiteCa 步數快取）＋ probe 字串掃描習慣 | **待真機驗證** |
| `nvenc` | `h264_nvenc`、`hevc_nvenc` | REPORT.md P1-3（`video_codec=nvenc`） | ffmpeg 編碼器名事實；0.5.20 binary 待掃描確認 |
| `allow_legacy_render` | `allow-legacy-render` | docs/TELA_RULES_CAPS_PARAMS.md §2、§5.1、§5.2（`legacy POST /render is disabled`） | 0.5.20 binary 字串已確認 |
| `windowed` | `--window-frames`、`--window-overlap` | docs/TELA_RULES_CAPS_PARAMS.md §2 | 0.5.20 CLI 清單已確認 |
| `preview` | `--preview`、`preview-scale` | docs/TELA_RULES_CAPS_PARAMS.md §2 | 0.5.20 CLI 清單已確認 |
| `preload_codecs` | `--preload-codecs` | docs/TELA_RULES_CAPS_PARAMS.md §2 | 0.5.20 CLI 清單已確認 |
| `v1_videos` | `/v1/videos` | docs/TELA_RULES_CAPS_PARAMS.md §5.1／§5.2（HTTP 路由＋binary 字串） | 0.5.20 路由已確認 |

> 候選表刻意保持小且可覆寫（`specs=`）；不照抄上游整份清單。新增特徵時請同步：(1) 在 `DEFAULT_FEATURES` 加 `source`；(2) 更新本節表格；(3) 遞增 `SCHEME_VERSION`；(4) 補測試。

---

## 4. 與 PR #61／#62 及後續整合的接線點

- **無檔案重疊**：本分支只新增 `backend/app/engine/tela_rules.py`、`backend/app/engine/tela_caps.py`、`backend/tests/test_engine_tela_rules.py`、`backend/tests/test_engine_tela_caps.py`、`docs/TELA_RULES_CAPS_PARAMS.md`；PR #61／#62 動到的 `engine/tela.py`、`engine/base.py`、`engine/tela_messages.py`、`engine/tela_serve.py`、`generation/**`、`main.py`、既有 docs 都沒碰。
- **能力探測接進 `probe()`（之後 merge 時）**：
  - 在 `TelaAdapter.probe()`／`TelaCliAdapter.probe()` 內呼叫 `probe_tela_capabilities(executable_path, cache=<data_root>/cache/tela_caps_cache.json)`，用 `to_capability_hints(evidence)` 得到 Tri 字串；
  - 合併 `CapabilityReport.features`（例如 `spectral`、`step_cache`、`controlnet`、`allow_local_paths`、`spark_reblock_reuse`…）與 `notes`；`cuda_version` 可另放 `doctor` metadata 或新欄位；
  - 保留既有 doctor／HTTP 路由探測作為主來源，binary 特徵只作補充；`"unknown"` 一律保持保守。
- **選項規則接進 payload builder／scheduler**：見 §2.3。與 `RenderSpec` 的對應：`RenderSpec.sampling`／`RenderSpec.extra` 的鍵就是 `base_payload` 鍵；`window_frames`/`window_overlap` 同時出現在 `spec.extra` 與 `build_video_payload` 輸出；`RuleContext.cfg/sampler/steps` 可由 `spec.sampling` 取值或直接讀 payload。
- **與 `tela_messages.py`（PR #61/#62）分工**：錯誤訊息模組負責友善中文說明與處置文字；`tela_rules.suggest_retry_without` 只負責「這次失敗可以移除哪些選項重試一次」的結構化建議；兩者可串接（messages 給原因，rules 給重試動作），但不互相 import。
- **與 `tela_serve.py`（PR #61/#62）分工**：serve 啟動參數（`--spark`、`--spark-reblock-reuse`、`--preload-codecs`、`--allow-local-paths`、`--vram-budget` 自動餘量公式）由 serve 管理器落地；本模組只提供能力旗標與文件事實。

---

## 5. Windows 真機待驗清單（未驗項目，不假裝成功）

1. **真實 0.5.20 執行檔特徵表校正**：在 `Windows 主機` 對 `<tela-root>\tools\tela\bin\tela.exe`（及同目錄 `tela.dll`）跑 `probe_tela_capabilities`，與 `<tela-root>\logs\tela-probe\20261220-015946\binary-strings.txt`、`help.txt`、`schema` 逐項對照每個 `DEFAULT_FEATURES` 的 True/False；把實際結果寫回候選表或文件（特別是 `allow_local_paths`、`latent_upscaler`、`extend`、`dub`、`guidance`、`spectral` 等候選）。本機（macOS）只用合成位元組測過，**沒有真 binary**。
2. **0.5.25／CUDA 13.4 版本**：未來換 0.5.25 執行檔（或官方新版）時重跑同一 probe，確認 `cudart64_13.dll`／`libcudart.so.13*` 推斷與新旗標（如真有的 `--allow-local-paths`、preview）。
3. **`inspect_tela_binary` 真目錄驗證**：確認 0.5.20 安裝目錄實際 `cudart64_12.dll`／`cublas*`／`cudnn*` 檔名，與 `doctor --json` 的 `build.cuda_toolkit=12.8`、`gpu.runtime_version=12080` 對照；注意 cudnn 檔名不代表 CUDA major。
4. **效能量測**：155 MB `tela.exe` + 154 MB `tela.dll` 的 chunked 掃描時間、記憶體峰值、快取命中時間；Windows 檔案被佔用／權限不足時的 `permission_denied`/`read_error` 行為；快取檔寫入 `<tela-root>\…\cache\tela_caps_cache.json` 的原子替換。
5. **錯誤文字規則校準**：目前 `ERROR_TEXT_RULES` 的 pattern 來自 REPORT.md 事實（`spectral`、`step.cache`/`liteca`、`nvenc`、`video_codec`、`video_preset`、`chain`/`first_frame`）；需用我們真機 tela 0.5.20/0.5.25 的實際 stderr／HTTP 500 文字收集樣本，確認命中與不誤命中（例如一般 video 錯誤不應誤觸發 nvenc 重試）。
6. **選項語義真機複驗**：分窗 CFG=1 與無 `prompt_neg`、guidance/SLG 需 CFG>1、Spectral/LiteCa 白名單與不相容清單、`video_codec=nvenc` 非裁剪 fallback 與裁剪任務保留、latent 二採＋像素超分的兩趟鏈、ControlNet 與局部重繪／分窗互斥、LoRA/ref 絕對路徑（含非 ASCII 路徑）。這些規則來自報告事實與上游實作描述，本任務未在 tela 真引擎上跑過（不佔 GPU）。
7. **進度尺度**：確認 `/v1/videos` job 的 `progress` 實際是 0..1 還是 0..100，再決定如何映射 5–15／18–85／86–95 階段。
8. **與 PR #61／#62 合併後的整合測試**：`probe()` 合併 hints、`build_video_payload` 前呼叫 `validate_option_conflicts`／`apply_option_rules`、job events 落 `corrections`、retry 建議接 scheduler、follow_up 接佇列；跑一次真機（或 dry-run）確認事件與 UI 提示。

### 5.1 2026-12-21 Windows 真機校準結果（Windows 主機，tela 0.5.20）

完整證據見 [`TELA_LEARN_INTEGRATION.md`](TELA_LEARN_INTEGRATION.md) §8.10。對規則設計最相關的事實：

- `spectral`／`liteca`／`guidance`／`extend`／`dub`：CLI `tela render` 立即 `tela: unknown option '<name>'`（exit 1）；HTTP `POST /v1/videos` 回 `400 unknown_parameter`；**serve 啟動參數**的未知 `--x y` 會被 `[--key value …]` 吞掉（不報錯）。`tela_caps` 的 `spectral=false`／`guidance=false`／`extend=false`／`dub=false`／`step_cache=true`（`liteca` 品牌名不存在，真旗標 `--step-cache`）與此吻合；規則在 `spectral=false` 時直接不下發，不要依賴錯誤文字降級。
- `controlnet`：CLI/HTTP 解析接受 `--controlnet`，但真引擎要求同時有 `--control <image|video>`（HTTP 缺它回 `400 invalid_value: controlnet: --controlnet needs --control <image|video>`）；目前 adapter/規則尚未生成 `--control`，`controlnet_windowed_conflict` 的預期首錯也與真引擎不同（真引擎先抱怨缺 `--control`）。
- HTTP `/v1/videos` **不校驗** `window_frames=50`（非 17n+5）、`cfg=3.0 + window_frames=51`、`frames=288`（非 17k+5）：全部 **202 接受**（工作台 snap／規則仍是必要的保護，但不可假設壞值會被 HTTP 拒絕）。
- HTTP `/v1/videos` **不接受 `lora`**：即使 serve 加 `--allow-local-paths` 也回 `400 invalid_value: option 'lora' is not allowed over HTTP`；LoRA 只能由 serve 啟動參數／preset 載入。本 PR 在 HTTP 提交前直接回結構化 `lora_not_allowed_over_http`（見 `tela.py`／`API_AND_MCP.md`）。
- `windowed` 相關選項（`--window-frames 51 --window-overlap 13`）與 `--upscaler 2x`、`--lora <name>:1`、`--step-cache on` 可被 CLI 解析；`--allow-local-paths` 只在 serve 接受，CLI `render` 是 unknown option。

---

## 6. 本分支驗證紀錄

- 新增檔案：
  - `backend/app/engine/tela_rules.py`
  - `backend/app/engine/tela_caps.py`
  - `backend/tests/test_engine_tela_rules.py`
  - `backend/tests/test_engine_tela_caps.py`
  - `docs/TELA_RULES_CAPS_PARAMS.md`（本文件）
- 驗證（macOS 本機，Python 3.15，backend 既有 venv；未安裝 `mcp` SDK，`test_mcp_*.py` 的官方 SDK 測試自動 skip）：
  - `python -m ruff check .` → `All checks passed!`
  - `python -m compileall -q app tests` → OK
  - 新增測試單獨跑：`tests/test_engine_tela_rules.py tests/test_engine_tela_caps.py` → **176 passed**（rules 132、caps 44）
  - 完整 backend `python -m pytest -q` 連跑 2 次 → **1145 passed, 10 skipped**（兩次皆 exit 0；10 skip 全為缺 `mcp` SDK 的官方 SDK 測試，無退化；main 原本 969 tests + 新增 176 = 1145）
- 限制：本任務不 clone 上游、不複製程式碼／文案、不發真網路、不真佔 GPU、不寫 C:、不修改既有核心檔與 pyproject。

### 6.0 第一階段整合狀態（H3-tela-Studio 學習落地）

- `engine/base.py` 已新增 `RenderSpec.option_payload()` / `validate_options(context=None)`（套用 `tela_rules.validate_option_conflicts`，回傳純 dict、不修改 frozen spec）與 `CapabilityReport.merge_capability_hints(hints)`（合併 `tela_caps.to_capability_hints` 的 Tri 字串，既有已知值優先、`unknown` 不降級、probe 摘要放 `doctor["binary_probe"]`）。
- 尚未接線：`generation/**`、`jobs/scheduler.py`、`engine/tela.py`/`tela_serve.py`/`tela_preflight.py`（保留檔，等 PR #62/#68 合併）：送件前 `validate_options`/`plan_chained_extras`/`suggest_retry_without`、job events 寫 corrections、`TelaAdapter.probe()` 合併 binary hints、serve 啟動參數與真實 `tela.exe` 特徵表校正（Windows 真機待驗）。清單見 [`TELA_LEARN_INTEGRATION.md`](TELA_LEARN_INTEGRATION.md) §6。

### 6.2 第二階段接線狀態（本 PR）

- **P1-3 選項規則**：`engine/tela.py` 的 `prepare_video_submission()`（HTTP/CLI tela video 送件前）與 `generation/service.py` 的 `_prepare_tela_video_spec()` 都會呼叫 `validate_option_conflicts`（分窗 cfg=1 去 `prompt_neg`／cfg≤1 去 `guidance`/`slg`／Spectral/LiteCa／nvenc fallback／ControlNet 衝突）與 `plan_chained_extras`；corrections 寫入 job result metadata、sidecar `option_validation`＋`option_corrections` 與 `engine.option_correction` 事件；衝突 errors 回結構化 422／engine error（不靜默丟失）。
- **P1-3 失敗降級重試**：`jobs/scheduler.py` 以 `suggest_retry_without` 對首次失敗最多降級重試一次（`spectral`／`step_cache|liteca`／`video_codec`＋`video_preset`／`first_frame`），`retry_downgrade` 記於 `RunOutcome`／result metadata／sidecar 與 `engine.option_retry_downgrade` 事件；未命中規則或無可移除選項時行為不變（既有 retry/park/race/barrier 測試全綠）。**`first_frame`（`chain_first_frame`）降級不再靜默成功**：重試成功仍以 `failed` 結束並記 `semantics_changing=true`／`accepted=false`／`downgrade_rejected=true`（#9 修復）。`plan_chained_extras.follow_up` 目前只落 job result/sidecar descriptor，scheduler 自動 enqueue 仍列待辦。
- **P1-4 能力探測**：`TelaAdapter.probe()`／`TelaCliAdapter.probe()` 以 `probe_binary_capability_hints`（`doctor_executable` 或 CLI executable，可注入 reader／cache）呼叫 `tela_caps.probe_tela_capabilities`，再 `merge_capability_hints` 合併（doctor 權威優先、`unknown` 可升級），`doctor.binary_probe` 新增 `evidence` 摘要；`tela_preflight.probe_binary_capabilities` 與 `PreflightResult.capabilities` 同理。`POST /engines/tela/probe` 回傳 `capability.features`＋`capability.doctor.binary_probe.evidence`（API key 不外洩）。環境變數：`TELA_CAPS_PROBE`（預設 on）、`TELA_CAPS_CACHE`（或 `<TELA_DATA_ROOT>/cache/tela_caps_cache.json`）。
- **仍待 Windows 真機**：真實 0.5.20 binary 特徵表校正、真 `tela.exe` 選項語義（Spectral/LiteCa/nvenc/ControlNet/分窗）、實際 stderr 錯誤文字對 `ERROR_TEXT_RULES` 的命中校準。清單見 [`TELA_LEARN_INTEGRATION.md`](TELA_LEARN_INTEGRATION.md) §8.8。

### 6.1 已知限制與非目標

- `tela_caps` 只讀檔名與位元組特徵，不解析 PE/ELF、不執行 `tela --version`／`doctor`；版本號與特徵表可能脫節（新版移除舊字串時需更新候選表與 `SCHEME_VERSION`）。
- 快取 key 不含 companion 檔案狀態（依任務指定 key 格式），companion 更新而主檔不變時可能回舊值。
- `tela_rules` 不實際重試、不呼叫引擎、不修改 `RenderSpec`；它輸出的是修正 payload、可解釋 log 與結構化建議，真正送件／重試／follow_up 由 scheduler 決定。
- 候選特徵中尚未在我們 0.5.20 真機確認的項目（§3.4 標「待真機驗證」）在真機掃描前不可當成「已支援」的承諾：`True` 代表執行檔含該字串，`False` 代表完整掃描後不含，`"unknown"` 代表無法判定。
