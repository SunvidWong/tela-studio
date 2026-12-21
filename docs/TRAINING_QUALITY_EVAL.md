# 訓練品質級評估器（paired A/B VLM）＋ A/B 盲評工具

- 執行日期：2026-12-22（主機本地 UTC+08）
- 分支：`SunvidWong/tela-qeval`（base `main` @ `58af919`；PR #86／#88 之後）
- 主機：`gpu-host`（`127.0.0.1`，Ollama 0.40.21 `127.0.0.1:11434`，`qwen3-vl:8b`）
- 約束遵守：**未修改 `<tela-root>\app` 部署**；未重啟 Ollama、未改 Ollama 設定；VLM
  只透過 SSH 本地埠轉發唯讀呼叫（`127.0.0.1:19434 → gpu-host:11434`，結束即關閉）；
  未佔用 8765／17860，未開任何 uvicorn port；真實樣本以唯讀方式取自既有 gpu-host
  `<comfyui-root>\ComfyUI-Shared\output\OllieDuck*\clip01_00001.mp4`。

## 0. 摘要

| 項目 | 結果 |
| --- | --- |
| 品質級 evaluator | `scripts/adapters/training_eval_quality.py`（stdlib-only）：paired A/B 盲化順序、0–5 rubric、VLM JSON schema、mean score／win rate／A/B winners；輸出 `score_grade="quality"`＋`quality_*` 指標；空樣本／壞圖／逾時／壞 JSON 全部 fail closed（exit 2／3） |
| Rubric（0–5，兩張圖各自評分） | `aesthetics`（好看度／光線構圖）、`character_consistency`（Ollie 像不像）、`integrity`（變形／多角色／肢體異常）、`text_watermark`（文字／水印）、`coherence`（提示詞貼合／連貫性） |
| 盲化 | 每對樣本以 `sha256(seed:sample_id)` 決定哪張是 Image A；VLM 不知道哪邊是 LoRA candidate；輸出 winner 再映射回 base／candidate |
| 後端契約／promote 門檻 | `CommandEvaluatorAdapter` 接受 `score_grade=quality`＋`quality_*`，要求 `paired_comparison=true`、全部核心維度鍵、最少 `TELA_QUALITY_MIN_SAMPLES`（預設 4）對；門檻可 env／`adapters.thresholds` 設定；達標時 `promote` 放行（仍受 approval gate），未達標 409 `evaluation_below_threshold`；結構級仍 409 `evaluation_structural_only` |
| A/B 盲評工具 | `scripts/adapters/training_ab_blind_review.py`：manifest／兩個目錄 → `blind_review.html`（隨機 A/B、localStorage 投票、進度、下載 `votes.json`）＋ `review.json`（organizer 映射）＋ `--aggregate votes.json` 勝率匯總 |
| 真跑（gpu-host Ollama `qwen3-vl:8b`） | 4 對既有 Ollie clip01 幀（base vs LoRA，t=1/4/7/10s，同 prompt+seed）；成功：`score_grade=quality`、`quality_mean_score=0.90`、`quality_min_dimension_score=0.80`、`quality_win_rate=0.25`（candidate 1 勝／base 3 勝）、VLM 6 calls（2 次重試）、**117.612s**、usage prompt 14,912／eval 13,963；`CommandEvaluatorAdapter` 真子行程再跑一次成功（`evaluation_grade=quality`、`sample_count=4`、`mean=0.89`、`min_dim=0.70`、`win_rate=0.5`、2 勝 2 負） |
| 防刷分驗證 | 真跑 `quality_win_rate=0.25`／adapter 真跑 `0.5` 均低於預設 0.60 → 此 dry demo 不會通過 promote（正確：既有 clip 幀非新訓 LoRA，且未贏過 base）；單元測試覆蓋 paired 缺失／樣本不足／門檻未達／閾值可配 |
| 測試／lint | 新增 3 測試檔（quality evaluator 8、quality gate 3、A/B blind review 4）；`ruff check . ../scripts/adapters` 全過；完整 `pytest -q` 見 §7 |
| 文件 | 本檔、`TRAINING_REAL_RUN.md` §4 交叉連結、`IMPLEMENTATION_STATUS.md` #17、`API_AND_MCP.md` §4.8、`OPERATIONS-P-WORKBENCH.md` §3.3.4、`scripts/adapters/README.md` |

## 1. 背景與設計

PR #86 之後，`scripts/adapters/training_eval.py` 只做**結構**評估（sha／safetensors 標頭／
LoRA 張量配對／holdout 提示集／trigger 覆蓋），輸出 `score_grade="structural"`、
`structural_*`，API 記 `evaluation_grade="structural"`、`verdict=structural_only`、
`thresholds_met=false`，`promote` 409 `evaluation_structural_only`。它明確**不是**品質判官。

本分支補上「品質級評估器（VLM 版）」與人工 A/B 盲評工具：

```
Training API (EvalRequest)
  └─ CommandEvaluatorAdapter (TELA_EVALUATOR_CMD)
       ├─ scripts/adapters/training_eval.py          → structural（不變，不可 promote）
       └─ scripts/adapters/training_eval_quality.py  → quality（paired A/B VLM，可 promote）
            └─ HTTP POST /api/chat（Python stdlib urllib）
                 └─ Ollama qwen3-vl:8b（本地／經 SSH 埠轉發）
人工最終判定：
  scripts/adapters/training_ab_blind_review.py → blind_review.html / votes.json / summary
```

### 1.1 品質 evaluator 契約（`training_eval_quality.py`）

Request JSON（由 `CommandEvaluatorAdapter` 寫入；CLI 也可 `--request`）：

- `data_root`：所有相對路徑基準（與其他 training adapter 一致，路徑不可越界）。
- `sample_pairs`：`[{id?, prompt?, base_image, candidate_image}]`（別名 `base`／`candidate`／
  `lora_image` 可接受）；或 `samples_manifest`（`data_root` 內 JSON，list 或
  `{sample_pairs|samples|pairs|items: [...]}`；env `TELA_EVALUATOR_SAMPLES_MANIFEST` 亦可）。
- `eval_set`：pair 未提供 `prompt` 時用同 index 的 `eval_set` 提示。
- `seed`：決定盲化順序（`sha256(f"{seed}:{sample_id}")` 第一個 byte 奇偶；True=Image A 為
  candidate）；`eval_set_hash`／`artifact_path`／`model_sha256` 寫入 details 便於對帳。
- 每張圖必須是 `data_root` 內存在的非空 PNG/JPEG（magic 驗證，≤32 MiB）；最多 64 對。

VLM 呼叫（對齊 `reviews/vlm_runner.py` 的 Ollama 方式）：

- `POST {base_url}/api/chat`，`model` 預設 `qwen3-vl:8b`，`stream=false`，`keep_alive="5m"`，
  `format` 為 JSON schema（`a`／`b` 各含 5 個 0–5 number，`winner` enum `A|B|tie`，`reason`），
  `options: {temperature, num_predict}`（預設 0.0／4096），最後一則 user message 的
  `images` 陣列依盲化順序放兩張圖的 base64（Image A 在前、Image B 在後）。
- 系統提示要求「只判可見內容、不要糾結提示詞措辭、內部推理 ≤~200 字、立刻回 JSON」以降低
  thinking model 的長思考；仍保留 thinking 模型 token 上限與重試保護。
- 重試：`TELA_QUALITY_VLM_RETRIES`（預設 1）只在 **空 content／壞 JSON／不合 schema** 時重試；
  transport／HTTP／逾時不重試（立即 fail closed）。重試提示附加「Stop overthinking…」並把
  temperature 每次 +0.1（上限 1.0），用來跳出 `qwen3-vl:8b` 偶發的推理迴圈。
- 回應解析：`message.content` 可為純 JSON、```json code fence、或前後有文字（取第一個 `{` 到最後
  一個 `}`）；score 必須 finite 且在 0–5；鍵名大小寫可接受（`A`/`a`）；缺維度／非法 winner 一律
  exit 3。

聚合（全部都寫在 `metrics`）：

| metric | 定義 |
| --- | --- |
| `quality_aesthetics`／`quality_character_consistency`／`quality_integrity`／`quality_text_watermark`／`quality_coherence` | candidate（LoRA）每維度平均 raw 0–5 `/5` → 0..1 |
| `quality_mean_score` | candidate 所有 rubric 分數平均 `/5` → 0..1 |
| `quality_base_mean_score`／`quality_score_delta` | base 平均 /5；candidate − base |
| `quality_min_dimension_score` | 五個 candidate 維度分的最小值（防止某維度崩壞） |
| `quality_win_rate` | `(candidate_wins + 0.5 × ties) / pairs`（paired preference） |
| `quality_strict_win_rate` | `candidate_wins / pairs` |
| `quality_candidate_wins`／`quality_base_wins`／`quality_ties` | A/B winner 映射回 base/candidate 的次數 |
| `quality_sample_count` | 實際 pair 數 |
| `quality_paired_comparison` | 固定 `1.0`（paired comparison 已執行） |

`details` 另含：`method="quality_vlm_paired_ab_v1"`、rubric 定義、VLM base_url／model／
model snapshot／timeout／temperature／num_predict／retries／calls／judged_samples／
elapsed_seconds／usage、blind seed／order_source／swapped_count、每對樣本的
base/candidate 路徑、`swapped`、`a_side`／`b_side`、`a_scores`／`b_scores`、
`base_scores`／`candidate_scores`、`base_mean_raw`／`candidate_mean_raw`、`winner`／
`winner_label`、`reason`、`attempts`、`elapsed_seconds`、`aggregated` 原始 0–5 均值。

Exit codes：0 成功、2 request／config 錯（缺欄位、重複 id、env 數字非法、URL 非法、manifest
格式錯）、3 評估失敗（空樣本、少於 min samples、圖片缺失／空／越界／非 PNG-JPEG、VLM HTTP／
transport／timeout／空 content／壞 JSON／分數越界）。Exit 3 → API `evaluator_failed`，
不會產生通過的 verdict。

### 1.2 後端整合與防刷分（`CommandEvaluatorAdapter` / `skills` / `serializers`）

- `EvalRequest` 新增可選 `sample_pairs`（最多 64 對、id 唯一）與 `samples_manifest`
  （≤500 字）；`skills.run_eval` 傳入 context，`CommandEvaluatorAdapter` 寫入 evaluator
  request JSON 的 `sample_pairs`／`samples_manifest`（並支援 env `TELA_EVALUATOR_SAMPLES_MANIFEST`）。
- `CommandEvaluatorAdapter.evaluate` 新 quality 分支（`metrics` 內有 `quality_*` 時）：
  - 必須有 `paired_comparison=true`（或 `quality_paired_comparison=1.0`），否則 502
    `evaluator_invalid_output`；`quality_judgement=false` 也拒絕。
  - 必須包含核心鍵：`quality_mean_score`、`quality_win_rate`、
    `quality_min_dimension_score`、五個維度分；缺任一 → `evaluator_invalid_output`。
  - `sample_count` 必須整數且 `>= TELA_QUALITY_MIN_SAMPLES`（預設 4；env 非法 →
    `evaluator_not_configured` 503）。
  - 回傳 `evaluation_grade="quality"`、`quality_judgement=true`、`structural_only=false`、
    `paired_comparison=true`、`sample_count=pairs`、`evaluator.{vlm_judge,method,
    paired_comparison,minimum_samples}`；`metrics` 保留全部 `quality_*`。
- `skills.run_eval`：偵測 quality 模式（有任何非 `quality_judgement` 的 `quality_*` key）；
  門檻改用 `quality_thresholds()`（見下），`metrics.sample_count` 用 `quality_sample_count`，
  其他 legacy 四鍵保持 0.0（不套 legacy 門檻）；`thresholds` 寫入 eval doc，quality 模式
  baseline comparison 只比 `quality_*`（`quality_mean_score`／`quality_win_rate` 必須勝過
  baseline，如提供）。
- 可配門檻（env 或 `adapters.thresholds` 的 `quality_*` 覆寫；非法 env → 500
  `quality_config_invalid`）：
  - `quality_mean_score >= TELA_QUALITY_MIN_SCORE`（預設 0.70）
  - `quality_win_rate >= TELA_QUALITY_MIN_WIN_RATE`（預設 0.60）
  - `quality_min_dimension_score >= TELA_QUALITY_MIN_DIMENSION_SCORE`（預設 0.60）
  - `quality_sample_count >= TELA_QUALITY_MIN_SAMPLES`（預設 4）
  - `quality_paired_comparison >= 1.0`
- 因為 `quality_sample_count`／`quality_paired_comparison` 都是數值門檻，
  `serialize_eval` 的 `thresholds_met` 重算與 `promote` 的檢查天然涵蓋「最少樣本」與「必須
  paired comparison」；未達標 → eval `verdict=fail`、`thresholds_met=false`、skill 不升
  `evaluated`、`promote` 409 `evaluation_below_threshold`。達標 → `verdict=pass`、
  `promote` 放行（仍需 job approval，既有 gate 不變）。結構級 evaluator 行為完全不變。
- `serializers.serialize_eval`：`sample_count` 改優先取 `metrics.sample_count`（quality 為
  pair 數；legacy/structural 仍為 eval_set 長度）；evaluator 額外回傳
  `vlm_judge`／`method`／`paired_comparison`／`minimum_samples`。
- 新增 `backend/app/training/quality.py`：集中 `QUALITY_*` 鍵、預設門檻與 env 解析，
  供 adapter／skills 共用。

### 1.3 A/B 盲評工具（`training_ab_blind_review.py`）

- 輸入：
  - `--manifest pairs.json`：`{"pairs":[{"id","prompt?","base_image","candidate_image"}]}`
    （或 list／`samples`／`items`；相對路徑以 manifest 所在目錄解析）。
  - 或 `--base-dir` + `--candidate-dir`：兩批圖以檔名 stem 配對（大小寫不敏感、排序；
    `.png/.jpg/.jpeg/.webp`）；缺配對／重複 stem → exit 2。
- 輸出 `<out-dir>/`：
  - `blind_review.html`：每對顯示 `Image A` / `Image B`（隨機順序由 `sha256(seed:id)` 決定，
    頁面不顯示哪邊是 candidate），提供 `Image A 更好`／`Image B 更好`／`平手`／`兩者都差`／
    `跳過` 按鈕、localStorage 進度保存、`查看匯總`、`下載 votes.json`、`重置`。
  - `images/item_NNN_a|b.<ext>`（不帶 base/candidate 檔名；`--embed` 則 base64 內嵌單檔 HTML）。
  - `review.json`：organizer 用映射（`base_image`／`candidate_image`／`a_is_candidate`／
    `a_ref`／`b_ref`），**不要給評審**。
- `--aggregate votes.json [--summary-out summary.json]`：離線匯總
  `candidate_wins`／`base_wins`／`ties`／`both_bad`／`skipped`／`scored`、
  `candidate_win_rate`／`base_win_rate`／`tie_rate`、
  `preference_score=(candidate_wins+0.5*ties)/scored`、`conclusion`。
- 注意：這是 **UI-blind**（頁面不顯示映射；HTML 原始碼仍含 JS 映射），不是密碼學盲化；
  正式盲評請把 `blind_review.html`＋`images/` 給評審、`review.json` 留給組織者。

## 2. Env／CLI 參考

| 變數 | 預設 | 說明 |
| --- | --- | --- |
| `TELA_QUALITY_VLM_URL` | `TELA_OLLAMA_URL` → `OLLAMA_HOST` → `http://127.0.0.1:11434` | VLM base URL（無 scheme 自動補 `http://`） |
| `TELA_QUALITY_VLM_MODEL` | `qwen3-vl:8b` | Ollama model tag |
| `TELA_QUALITY_VLM_TIMEOUT` | `300` 秒 | 每次 VLM 呼叫逾時 |
| `TELA_QUALITY_VLM_KEEP_ALIVE` | `5m` | Ollama keep_alive |
| `TELA_QUALITY_VLM_TEMPERATURE` | `0` | 第一次呼叫 temperature（重試每次 +0.1，上限 1.0） |
| `TELA_QUALITY_VLM_NUM_PREDICT` | `4096` | 每次呼叫最大生成 tokens（thinking model 思考＋JSON） |
| `TELA_QUALITY_VLM_RETRIES` | `1` | 空／壞 JSON 輸出的重試次數（0–5）；transport／逾時不重試 |
| `TELA_QUALITY_MIN_SAMPLES` | `4` | 最少 paired samples（1–64）；同時為後端門檻 |
| `TELA_QUALITY_MIN_SCORE` | `0.70` | `quality_mean_score` 門檻（0–1） |
| `TELA_QUALITY_MIN_WIN_RATE` | `0.60` | `quality_win_rate` 門檻（0–1） |
| `TELA_QUALITY_MIN_DIMENSION_SCORE` | `0.60` | `quality_min_dimension_score` 門檻（0–1） |
| `TELA_EVALUATOR_SAMPLES_MANIFEST` | 無 | adapter 子行程也可以 env 指定 quality manifest（`data_root` 內） |

CLI：`training_eval_quality.py --request R --out-path M [--vlm-url U] [--model M]
[--timeout S] [--min-samples N] [--num-predict N] [--retries N]`；
`training_ab_blind_review.py --manifest P | --base-dir B --candidate-dir C --out-dir D
[--seed S] [--title T] [--embed]`；`--aggregate votes.json [--summary-out S]`。

## 3. 真跑（gpu-host，Ollama `qwen3-vl:8b`，唯讀）

### 3.1 樣本來源（既有 Ollie 影片抽幀，非新訓 LoRA）

- Base：`<comfyui-root>\ComfyUI-Shared\output\OllieDuck\clip01_00001.mp4`
  （8,289,834 B，sha256 `581fd2f5c19cf58600703237f14530fb1d82f64f360523915c86607fcb7e8c06`）。
- LoRA：`<comfyui-root>\ComfyUI-Shared\output\OllieDuck_LoRA\clip01_00001.mp4`
  （8,682,828 B，sha256 `2414170e429ac0933dada4ce205a253adaa21663d3b5b3ce79fc8dc86ef4c635`）。
- 兩段皆 12.25s／1376×768／24fps；在本機用 ffmpeg 9.0.1 於 t=1.0／4.0／7.0／10.0s 各抽 1 幀
  （PNG，1.0–1.4 MiB）作為 4 對 paired samples；`seed=20261222`；盲化結果 2/4 對 Image A 為
  candidate（`clip01_t02`、`clip01_t04`）。
- 共用 prompt（節錄）：`3dsrx, Ollie the yellow duck character in a sunny outdoor beach scene,
  3D animated family film style, only one Ollie, keep face, eyes, proportions and teal scarf consistent.`
- 影片唯讀下載到本機 `/tmp/tela-qeval-real/videos/`，抽幀到 `/tmp/tela-qeval-real/data/samples/`；
  **沒有**在 gpu-host 產生 GPU 推論、沒有改部署 app、沒有重啟 Ollama。

### 3.2 直接 CLI 真跑結果

指令（SSH 埠轉發 `127.0.0.1:19434 → gpu-host:11434`，腳本用本機 Python 3.15）：

```bash
TELA_QUALITY_VLM_URL=http://127.0.0.1:19434 \
TELA_QUALITY_MIN_SAMPLES=4 TELA_QUALITY_VLM_TIMEOUT=150 TELA_QUALITY_VLM_RETRIES=1 \
python3 scripts/adapters/training_eval_quality.py \
  --request /tmp/tela-qeval-real/data/quality_request.json \
  --out-path /tmp/tela-qeval-real/out/quality_metrics.json
```

- 結果：exit 0、`score_grade="quality"`、`quality_judgement=true`、`sample_count=4`、
  `paired_comparison=true`。
- `metrics`：`quality_mean_score=0.90`、`quality_base_mean_score=0.94`、
  `quality_score_delta=-0.04`、`quality_min_dimension_score=0.80`、
  `quality_win_rate=0.25`、`quality_strict_win_rate=0.25`、
  `quality_candidate_wins=1`、`quality_base_wins=3`、`quality_ties=0`、
  `quality_aesthetics=0.80`、`quality_character_consistency=0.90`、
  `quality_integrity=0.95`、`quality_text_watermark=1.00`、`quality_coherence=0.85`、
  `quality_sample_count=4`、`quality_paired_comparison=1.0`。
- VLM：`model=qwen3-vl:8b`、snapshot `qwen3-vl:8b`、`calls=6`、`judged_samples=4`、
  `retries=1`、`temperature=0`、`num_predict=4096`、`timeout_seconds=150`、
  `elapsed_seconds=117.612`s、usage `prompt_eval_count=14912`／`eval_count=13963`；
  4 對中 2 對（`clip01_t01`、`clip01_t02`）第一次輸出空 content（thinking 超過 4096 tokens），
  經「Stop overthinking」提示＋temperature 0.1 重試後成功；另 2 對一次成功
  （7.6s／11.2s）。
- 逐對結果：`clip01_t01` base 勝（base 5.0／cand 4.8，candidate aesthetics 4 vs 5）；
  `clip01_t02` candidate 勝（base 4.4／cand 5.0，base 被評水下珊瑚場景 coherence 3）；
  `clip01_t03` base 勝（4.4 vs 3.8，cand 圍巾被評成蝴蝶結）；`clip01_t04` base 勝
  （5.0 vs 4.4，cand 有水體瑕疵 integrity 4）；細節與 reason 見 `quality_metrics.json`
  `details.samples`。
- **門檻判定（後端）**：mean 0.90 ≥ 0.70、min_dim 0.80 ≥ 0.60，但 `win_rate=0.25 < 0.60`
  → 若走 API eval 會 `verdict=fail`／`thresholds_met=false`、promote 409
  `evaluation_below_threshold`。這是正確的防刷分表現：此 dry demo 用的是既有 clip 影片幀
  （不是本次新訓 LoRA 的輸出發片），candidate 在 4 幀中有 3 幀輸給 base，不應放行。
- 證據（本機）：`/tmp/tela-qeval-real/out/quality_metrics.json`、
  `/tmp/tela-qeval-real/out/quality_stdout.log`、`quality_stderr.log`（空）、
  `/tmp/tela-qeval-real/data/quality_request.json`；已同步複本到
  `<tela-root>\temp\qeval-quality-20261222\`（見 §3.5）。

### 3.3 經 `CommandEvaluatorAdapter` 真子行程再跑

以真實 `CommandEvaluatorAdapter`（command argv：Python → `training_eval_quality.py` →
`{request_json}`／`{out_path}`）對同一 4 對樣本呼叫真 VLM：

- 結果：`evaluation_grade="quality"`、`quality_judgement=true`、`paired_comparison=true`、
  `structural_only=false`、`sample_count=4`；
  `metrics.quality_mean_score=0.89`、`quality_min_dimension_score=0.70`、
  `quality_win_rate=0.5`（candidate 2 勝／base 2 勝）、
  `quality_aesthetics=0.80`、`quality_character_consistency=0.95`、
  `quality_integrity=1.0`、`quality_text_watermark=1.0`、`quality_coherence=0.70`；
  `evaluator={name:"command-evaluator", command:true, independent:true,
  evaluation_grade:"quality", quality_judgement:true, structural_only:false,
  vlm_judge:true, method:"quality_vlm_paired_ab_v1", paired_comparison:true,
  minimum_samples:4}`。
- 同樣因 `win_rate=0.5 < 0.60` 不會通過預設 promote 門檻；`mean 0.89`／`min_dim 0.70`
  皆高於預設分數門檻，示範「分數高但 paired 對決沒贏 base 仍被擋」。
- 證據：`/tmp/tela-qeval-real/out/adapter_result.json`；adapter 實際 run dir
  `/tmp/tela-qeval-real/data/training/evals/runs/eval_2503f2018f2d4f719e59f6e10c9ec80a/`
  （`request.json`、`metrics.json`、`stdout.log`、`stderr.log`）。

### 3.4 A/B 盲評頁（真實樣本）

以同一 4 對幀＋`--seed 20261222` 產生：

```bash
python3 scripts/adapters/training_ab_blind_review.py \
  --manifest /tmp/tela-qeval-real/data/ab_manifest.json \
  --out-dir /tmp/tela-qeval-real/out/blind_review \
  --seed 20261222 --title "Ollie clip01 base vs LoRA blind review (dry demo)"
```

- 產出：`blind_review.html`（4 對、2 對 Image A 為 candidate、localStorage 投票、下載
  `votes.json`；內嵌 JS 已用 `node --check` 驗證語法）、`images/item_001..004_a|b.png`、
  `review.json`（organizer 映射：`clip01_t01 False`、`clip01_t02 True`、`clip01_t03 False`、
  `clip01_t04 True`）。人工投票可離線用 `--aggregate votes.json` 匯總勝率。

### 3.5 證據位置

- 本機：`/tmp/tela-qeval-real/`（`videos/`、`data/samples/*.png`、
  `data/quality_request.json`、`data/ab_manifest.json`、
  `out/quality_metrics.json`、`out/quality_stdout.log`、`out/quality_stderr.log`、
  `out/adapter_result.json`、`out/blind_review/`）。
- gpu-host 複本：`<tela-root>\temp\qeval-quality-20261222\`（上述 request／metrics／logs／
  adapter_result／blind_review HTML＋images＋review.json；不影響部署 app）。

## 4. 測試

新增：

- `backend/tests/test_training_quality_eval.py`（8 tests）：
  - fake VLM transport：檢查 `POST /api/chat` payload（model／stream／keep_alive／format
    schema／images base64 與盲化 swap 對應、temperature/num_predict）、A/B winner 映射、
    rubric 聚合（mean／min dimension／win rate／counts）、markdown fence／前後文字／大寫鍵
    解析、deterministic blind order；
  - 空樣本、樣本不足（`TELA_QUALITY_MIN_SAMPLES` 可調）、manifest 讀取與越界、缺欄位、
    重複 id、壞 env／URL、圖片缺失／空／非 PNG-JPEG／路徑越界；
  - VLM timeout／HTTP 500／transport error／error payload／空 content／壞 JSON／缺維度／
    分數 6／非數值 winner 等 fail closed（exit 3）；
  - retry：第一次空 content、第二次成功（驗證「Stop overthinking」提示＋temperature 0.1），
    retries=0 立即失敗；
  - loopback `http.server` 真子行程 CLI（4 pairs → exit 0、metrics.json、`/api/chat` 4 次、
    payload images 2 張；空 request exit 3、壞 JSON exit 2）；
  - `CommandEvaluatorAdapter` quality 契約：接受 quality_*／paired／sample_count 並回傳
    `evaluation_grade=quality`、`vlm_judge`、`method`、`paired_comparison`、門檻旗標；
    `paired_comparison=false`／缺維度／`quality_judgement=false`／樣本不足 → 502
    `evaluator_invalid_output`（env 可調最低 2、非法 env 503 `evaluator_not_configured`）。
- `backend/tests/test_training_quality_gate.py`（3 tests，TestClient 全 API 流程）：
  - 合格 quality evaluator 經 `POST /training/jobs/{id}/eval` → `evaluation_grade=quality`、
    `thresholds` 含 `quality_mean_score`/`quality_win_rate`/`quality_min_dimension_score`/
    `quality_sample_count`/`quality_paired_comparison`、`thresholds_met=true`、`verdict=pass`、
    `sample_count=4`（即使 eval_set 12 條）；skill 升 `evaluated`；`promote` 200 `promoted`；
    確認 `sample_pairs`／`samples_manifest` 有傳進 evaluator request；
  - 低分（mean/min/win_rate 0.5）→ `verdict=fail`、`thresholds_met=false`、skill 留在
    `draft`、`promote` 409 `evaluation_below_threshold`；調低 env 門檻後 pass／promote 200；
    `adapters.thresholds` 的 `quality_*` 覆寫也生效；
  - `paired_comparison=false` → 502 `evaluator_invalid_output`；樣本數 2（預設最低 4）→ 502；
    `TELA_QUALITY_MIN_SAMPLES=2` 後接受並把門檻記成 `quality_sample_count=2`；
    缺 `quality_coherence` → 502。
- `backend/tests/test_training_ab_blind_review.py`（4 tests）：
  - manifest（相對路徑）／兩個目錄配對（跨副檔名 stem）、缺配對／重複 stem 錯誤；
  - blind order deterministic、HTML 內容（Image A/B、投票按鈕、localStorage、JS 函式）、
    prompt injection 不會衝出 script、HTML/圖片不洩漏 base/candidate 檔名、`--embed` data URI、
    `review.json` 映射；
  - `aggregate_votes` 映射（swap 兩方向）、tie 半分、both_bad／skip、勝率／偏好分／結論、
    重複 id／非法 vote／缺 mapping 錯誤；
  - CLI build（`--base-dir`/`--candidate-dir`）與 `--aggregate --summary-out`、缺參數／
    mismatched dirs exit 2。

既有測試全部保留（structural 不可 promote、legacy fake evaluator、command adapter 等）。

## 5. 使用範例（接線）

### 5.1 以品質 evaluator 取代 structural（API eval）

```powershell
# 後端 process env（部署 app 不动，只在啟動時注入）
$env:TELA_EVALUATOR_ADAPTER = 'command'
$env:TELA_EVALUATOR_CMD = '["<tela-root>\app\.venv\Scripts\python.exe","<branch>\scripts\adapters\training_eval_quality.py","--request","{request_json}","--out-path","{out_path}"]'
$env:TELA_EVALUATOR_NAME = 'command-quality-vlm-evaluator'
$env:TELA_EVALUATOR_VERSION = '1.0.0'
$env:TELA_EVALUATOR_TIMEOUT = '900'
$env:TELA_QUALITY_VLM_URL = 'http://127.0.0.1:11434'   # 或 SSH 埠轉發的本地 port
$env:TELA_QUALITY_VLM_MODEL = 'qwen3-vl:8b'
$env:TELA_QUALITY_VLM_TIMEOUT = '300'
$env:TELA_QUALITY_VLM_NUM_PREDICT = '4096'
$env:TELA_QUALITY_VLM_RETRIES = '1'
$env:TELA_QUALITY_MIN_SAMPLES = '4'
$env:TELA_QUALITY_MIN_SCORE = '0.70'
$env:TELA_QUALITY_MIN_WIN_RATE = '0.60'
$env:TELA_QUALITY_MIN_DIMENSION_SCORE = '0.60'
```

`POST /api/v1/training/jobs/{job_id}/eval` body：

```json
{
  "skill_id": "skl_...",
  "seed": 20261222,
  "sample_pairs": [
    {"id": "clip01_t01", "prompt": "3dsrx, Ollie ...", "base_image": "samples/base_01.png", "candidate_image": "samples/candidate_01.png"},
    {"id": "clip01_t02", "prompt": "3dsrx, Ollie ...", "base_image": "samples/base_02.png", "candidate_image": "samples/candidate_02.png"},
    {"id": "clip01_t03", "prompt": "3dsrx, Ollie ...", "base_image": "samples/base_03.png", "candidate_image": "samples/candidate_03.png"},
    {"id": "clip01_t04", "prompt": "3dsrx, Ollie ...", "base_image": "samples/base_04.png", "candidate_image": "samples/candidate_04.png"}
  ]
}
```

（`samples_manifest` 可指向 `data_root` 內 JSON；`sample_pairs` 也可由 evaluator 自行產生/收件，
API 只負責傳遞。）

### 5.2 人工盲評

```bash
python3 scripts/adapters/training_ab_blind_review.py \
  --manifest pairs.json --out-dir out/blind --seed 20261222 --embed \
  --title "LoRA v1 vs base blind review"
# 把 blind_review.html 給評審；投票後下載 votes.json
python3 scripts/adapters/training_ab_blind_review.py --aggregate votes.json \
  --summary-out summary.json
```

## 6. 限制與遺留

1. **真跑是 dry demo，不是新訓品質 LoRA 的正式品質評估**：4 對樣本來自既有 base／LoRA clip01
   影片幀（同 prompt+seed 的推論結果），不是本次新訓 LoRA 的生成結果；真跑只驗證 evaluator →
   Ollama VLM → 聚合 → adapter 契約整條路，結果 `win_rate=0.25`／`0.5` 未過預設門檻（正確
   阻擋）。正式品質訓練（Qwen-Image 2.1／H3 多步 LoRA）＋用同一 prompt+seed 生成 base vs
   candidate 配對樣本（需 GPU／ai-toolkit sampling 或 tela render）仍未做；後續可把生成產物
   餵入 `sample_pairs`／manifest。
2. **沒有自動生成配對樣本**：quality evaluator 只評「已存在的配對圖」；它不驅動 GPU 生成
   base/LoRA 對照圖。若要在 API 一鍵完成，需要另一個 sampler adapter（未在本 PR 範圍）。
3. **VLM 非決定性與延遲**：`qwen3-vl:8b` 是 thinking model，單次 2 圖＋schema 通常 ~8–25s，
   但偶發推理迴圈／thinking 超過 token budget（本次 4 對用了 6 次呼叫、117.6s；2 對需要
   重試）。已用 `num_predict=4096`、`retries=1`、重試追加停止提示＋temperature+0.1、規則
   「只判可見內容、不糾結提示詞」緩解；仍可能對模糊 prompt 反覆推理而失敗（fail closed，
   不會偽造 verdict），極端情況需調高 `TELA_QUALITY_VLM_NUM_PREDICT`／`_RETRIES` 或換模型。
4. **UI-blind 非密碼學盲化**：`blind_review.html` 的 JS 內含每對 `aIsCandidate` 映射（供
   前端計算勝率）；頁面不顯示，但可看原始碼。若要完全盲化，需由 server 端持映射（目前沒有
   A/B 投票提交 API／DB 端點，votes 只存 browser localStorage＋下載 JSON）。
5. **A/B 盲評頁未接前端／API**：工具是 standalone script（`scripts/adapters/`），沒有
   Training UI 頁面、沒有 votes 上傳端點；`ab_blind_review_completed` 仍固定 false（API
   介面不變）。
6. **門檻語義**：`quality_win_rate` 用 paired preference（ties 半分）；`TELA_QUALITY_MIN_SAMPLES`
   預設 4 對是合理下限但統計力仍弱（4 對下 1 勝 3 負 ＝ 0.25；要顯著優於 base 建議 ≥8–10 對）；
   正式流程建議由 `adapters.thresholds` 調高或用更多 samples。`quality_score_delta` 只記錄、
   未列入門檻。
7. **`vlm_judge` 與 prompt 依賴**：VLM 對提示詞措辭／場景描述很敏感（本次 dry demo 的
   `coherence` 差異主要來自裁判對場景的解讀）；正式用時 prompt 需與生成時一致，且建議加
   人工盲評交叉檢查。沒有金標校準。
8. **VLM 呼叫唯讀 Ollama**：本機 SSH 埠轉發只做了 `/api/chat` POST 與 `/api/tags` GET；
   未改 Ollama 設定／未重啟；未使用外部 VLM provider（OpenAI-compatible 等）。
9. **`training_ab_blind_review.py` 未處理影片**（只 PNG/JPEG/WebP 圖片）；若要比影片，先用
   ffmpeg 抽幀或另擴充。無 EXIF 方向處理（由 ffmpeg 抽幀/正常圖片）。
10. **env 門檻一次性讀取**：`quality_thresholds()` 每次 eval 即時讀 env，但已寫入 eval doc；
    事後改 env 不影響已記錄的 eval thresholds（serialize 以 doc 內 thresholds 重算）。

## 7. 驗證與 PR

- `cd backend && python -m ruff check . ../scripts/adapters` → `All checks passed!`
- `cd backend && python -m compileall -q app tests ../scripts/adapters` → OK
- `cd backend && python -m pytest -q` → **1738 passed, 5 skipped**（本機 macOS Python 3.15.2
  venv；rebase 到 `main` @ `58af919` 後基準 1723 passed / 5 skipped＋本 PR 新增 15 tests；
  CI 以 GitHub Actions 結果為準）。
- PR：`SunvidWong/tela-studio` `SunvidWong/tela-qeval` → `main`（見 PR 描述；本檔 §0 摘要與
  真跑證據如上）。
