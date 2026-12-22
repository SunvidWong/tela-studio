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
| 品質級 evaluator | `scripts/adapters/training_eval_quality.py`（stdlib-only）：paired A/B 盲化順序、**預設雙向各評一次**（P1-2）、0–5 rubric、VLM JSON schema、mean score／win rate／A/B winners／order consistency；輸出 `score_grade="quality"`＋完整 `quality_*` 指標；P0-1 重複／相同圖片拒絕、每張圖 sha256＋來源＋manifest sha256 落盤；空樣本／壞圖／逾時／壞 JSON 全部 fail closed（exit 2／3） |
| Rubric（0–5，兩張圖各自評分） | `aesthetics`（好看度／光線構圖）、`character_consistency`（Ollie 像不像）、`integrity`（變形／多角色／肢體異常）、`text_watermark`（文字／水印）、`coherence`（提示詞貼合／連貫性） |
| 盲化 | 每對樣本以 `sha256(seed:sample_id)` 決定哪張是 Image A；VLM 不知道哪邊是 LoRA candidate；輸出 winner 再映射回 base／candidate |
| 後端契約／promote 門檻 | `CommandEvaluatorAdapter` **只認 quality 契約**：顯式 `score_grade=quality` 或 `method` 以 `quality_` 開頭必須帶全部 required `quality_*` 鍵＋`paired_comparison=true`（舊四鍵 → 502 `evaluator_invalid_output`，P0-2）；核對計數／win rate／delta 一致性、範圍、最少 `TELA_QUALITY_MIN_SAMPLES`（預設 4）對、image/manifest sha 與 provenance；default 門檻要求 `quality_provenance_bound>=1.0`（caller_supplied pairs 預設不可 promote，需 `TELA_QUALITY_ALLOW_CALLER_PAIRS=1`，P0-1）、`quality_order_consistency>=0.50`、`quality_score_delta>=0.0`；`paired`/`provenance`/`min samples` 不可用 override 調鬆（P1-3）；無 grade 舊輸出記 legacy、預設不可 promote；結構級仍 409 `evaluation_structural_only`、legacy 級 409 `evaluation_legacy_only` |
| A/B 盲評工具 | `scripts/adapters/training_ab_blind_review.py`：manifest／兩個目錄 → 隨機 **secret salt** A/B `blind_review.html`（localStorage 投票、進度、只顯示 raw A/B 票數、匯出**無映射** `votes.json`）＋ organiser-only `review.json`（salt＋映射）；`--aggregate votes.json --review review.json` 才可匯總勝率，映射只信 `review.json`、衝突即拒（P1-1） |
| 真跑（gpu-host Ollama `qwen3-vl:8b`） | 4 對既有 Ollie clip01 幀（base vs LoRA，t=1/4/7/10s，同 prompt+seed）；成功：`score_grade=quality`、`quality_mean_score=0.90`、`quality_min_dimension_score=0.80`、`quality_win_rate=0.25`（candidate 1 勝／base 3 勝）、VLM 6 calls（2 次重試）、**117.612s**、usage prompt 14,912／eval 13,963；`CommandEvaluatorAdapter` 真子行程再跑一次成功（`evaluation_grade=quality`、`sample_count=4`、`mean=0.89`、`min_dim=0.70`、`win_rate=0.5`、2 勝 2 負） |
| 防刷分驗證 | 真跑 `quality_win_rate=0.25`／adapter 真跑 `0.5` 均低於預設 0.60 → 此 dry demo 不會通過 promote（正確：既有 clip 幀非新訓 LoRA，且未贏過 base）；單元測試覆蓋 paired 缺失／樣本不足／門檻未達／閾值可配 |
| 測試／lint | 新增 3 測試檔（quality evaluator 8、quality gate 3、A/B blind review 4）；`ruff check . ../scripts/adapters` 全過；完整 `pytest -q` 見 §7 |
| 文件 | 本檔、`TRAINING_REAL_RUN.md` §4 交叉連結、`IMPLEMENTATION_STATUS.md` #17、`API_AND_MCP.md` §4.8、`OPERATIONS-P-WORKBENCH.md` §3.3.4、`scripts/adapters/README.md` |

### 0.1 PR #89 复核修正（P0-1／P0-2／P1-1／P1-2／P1-3＋P2）

| 复核项 | 改法 | 主要测试 |
| --- | --- | --- |
| **P0-1** 样本未绑定 / 可自选候选图 | ① base 与 candidate 字节相同（sha256 相同）或不同 pair 间重复图片内容一律拒绝（exit 3）；min_samples 只计去重后内容，输出 `quality_unique_image_count == 2*sample_count`；② 每张图 sha256、pair 来源（`caller_supplied`／`job_artifacts`）与 manifest sha256 落盘 eval metrics（`quality_image_sha256s`／`quality_sample_provenance`／`quality_samples_manifest_sha256`）；③ 默认门禁要求 `quality_provenance_bound >= 1.0`：只有后端重新验证通过的 canonical job manifest（`training/jobs/<job_id>/quality_samples/manifest.json`，`source=server_sampled`、`job_id`、`artifact_sha256==job model_sha256`、图片位于该目录且 `base_sha256`/`candidate_sha256` 相符）才算 `job_artifacts`；`sample_pairs` 一律 `caller_supplied`，默认不能 promote，需显式 `TELA_QUALITY_ALLOW_CALLER_PAIRS=1`；后端同时复核输出 image sha list 与请求文件实际 sha 一致 | script：`test_quality_eval_provenance_server_manifest_and_caller`、重复图测试；adapter：`test_command_evaluator_quality_contract_and_anti_gaming_gate`（dup/spoof/wrong sha/server manifest）；API：`test_quality_eval_api_promotes_with_job_bound_paired_vlm_grade`、`test_quality_eval_caller_supplied_blocked_by_default_and_allowed_by_env` |
| **P0-2** quality grade 带旧键绕过 paired 契约 | 显式 `score_grade=quality` 或 `method` 以 `quality_` 开头但无 `quality_*` 指标 → `evaluator_invalid_output`（502）；无 grade 的旧四键输出记 `evaluation_grade=legacy`／`quality_judgement=false`／`verdict=legacy_only`，默认 `thresholds_met=false`、promote 409 `evaluation_legacy_only`，仅 `TELA_EVALUATOR_ALLOW_LEGACY_PROMOTE=1` 可放行；未知 grade 也拒绝 | adapter + API：`test_quality_legacy_grade_blocked_by_default_and_env_override`、`test_command_evaluator_quality_contract_and_anti_gaming_gate`；旧流程测试更新 |
| **P1-1** 盲评映射可伪造 / HTML 泄露映射 | salt 改为随机 secret（`--salt` 可选，仅存在于 `review.json`），顺序 `sha256(salt:pair_id)`；HTML/JS 不再嵌入 salt 或 `aIsCandidate`，页面汇总只显示 raw A/B 票数；`votes.json` 只含 `{id, vote}`；`--aggregate` 必须同时给 `--review review.json`，映射只从 review 读取，votes 内 `a_is_candidate` 与 review 冲突即报错，votes 必须覆盖 review 全部 id | `test_training_ab_blind_review.py` 全部 4 tests（含冲突/伪造、HTML 无映射、CLI 必须 `--review`） |
| **P1-2** 单次顺序无位置偏差对冲 | 默认 bidirectional：每 pair 正反两个 A/B 顺序各评一次（8 calls/4 pairs），每侧分数取两顺序平均；winner 不一致记 tie 并标 `order_consistent=false`，输出 `quality_order_consistency`／`quality_inconsistent_pairs`／`quality_bidirectional`；`--single-order`／`TELA_QUALITY_BIDIRECTIONAL=0` 可关闭（非对称，仅省调用）；门禁默认 `quality_order_consistency >= 0.50`（`TELA_QUALITY_MIN_ORDER_CONSISTENCY`） | script：`test_quality_eval_bidirectional_order_check_default`（位置偏差 5/2 → 双向抵消为 0.7、全 tie、consistency 0；一致响应 consistency 1）、loopback CLI 8 calls |
| **P1-3** thresholds override 可调松 | `quality_paired_comparison` 固定 1.0、`quality_provenance_bound` 由 env 决定，adapter thresholds 不能改；`quality_sample_count` 取 `max(env, override)`（env 下限 1）；其余 `quality_*` 阈值限制 `[0,1]`（delta `[-1,1]`）、`order_consistency [0,1]`，超界 500 `quality_config_invalid` | API：`test_quality_threshold_overrides_cannot_loosen_fixed_gates` |
| **P2** | 非 loopback HTTP 需 `TELA_QUALITY_VLM_ALLOW_REMOTE=1` 或 https；system prompt 忽略图片内文字指令；adapter 复核 `wins+losses+ties==sample_count`、win_rate/strict/delta/unique 一致性；serializer baseline 复核 `quality_mean_score`/`quality_win_rate` beats；check `_script_json` 转义所有 `<` 为 `\u003c`；evaluator stdout summary 补 `paired_comparison`/`quality_provenance`；文档补 timeout 预算公式；未跑独立 golden 对抗集 | script URL 测试、adapter 计数/rate 一致性测试、AB injection/escape 测试 |

### 0.2 PR #89 第二輪复核修正（P1-A／P2）

| 复核项 | 改法 | 主要测试 |
| --- | --- | --- |
| **P1-A** 非 command evaluator／FakeEvaluator 被默認判 quality | `skills.run_eval` 無顯式 grade 時：有 `quality_*` 才判 `quality`，否則**默認 `legacy`**（不再默認 quality）；顯式 `evaluation_grade=quality` 但無 quality 指標（任何 evaluator）→ 502 `evaluator_invalid_output`；`FakeEvaluator.evaluate` 顯式輸出 `evaluation_grade="fake"`／`quality_judgement=false`；`fake_promote_allowed` 僅當 trainer 是 `FakeTrainer`、evaluator 是 `FakeEvaluator` 且 job `trainer_adapter` 以 `fake` 開頭（mock 開發模式）；否則 `verdict=fake_only`、`thresholds_met=false`、skill 不升 `evaluated`、promote 409 `evaluation_fake_only`（`TELA_EVALUATOR_ALLOW_LEGACY_PROMOTE=1` 也不能放行）；`build_training_adapters` 在 `TELA_EVALUATOR_ADAPTER=command` 但缺 `TELA_EVALUATOR_CMD` 時**不再靜默退回 FakeEvaluator**，而是建 `CommandEvaluatorAdapter`（evaluate 回 `evaluator_not_configured` → API 503） | `test_training_eval_skills.py`：`test_command_trainer_with_fake_evaluator_cannot_promote`、`test_in_process_evaluator_without_grade_defaults_to_legacy`、`test_in_process_evaluator_quality_grade_without_quality_metrics_rejected`；`test_training_real_adapters.py` factory 測試更新（command evaluator 缺 cmd → `evaluator_not_configured`） |
| **P2** single-order 仍能過門禁 | 新增 `quality_bidirectional` 門檻：默認 `1.0`（固定，`adapters.thresholds` 不可 override）；僅顯式設定 `TELA_QUALITY_ALLOW_SINGLE_ORDER=1` 時降為 `0.0`；單向評估仍可執行但 API eval 默認 `verdict=fail`／promote blocked | `test_quality_eval_single_order_requires_explicit_opt_in`、threshold override bounds test |
| **P2** 重編碼重複圖片未識別 | evaluator script 與 backend validation 均加入 16×16 灰度感知哈希（`aHash` 256-bit；可用時先用 ffmpeg 解碼，無 ffmpeg 回退純 Python PNG 解碼；要求 `|mean_luma diff| <= 4` 且 Hamming distance `<= 1` 才視為 near-duplicate）；同 pair base/candidate 或跨 pair 近重複 → script exit 3／adapter `evaluator_invalid_output`；details samples 記錄 `base_phash`／`candidate_phash`；實測 4 對 Ollie 真實幀最小 Hamming 距離 6（不誤報），JPEG/PNG 重編碼距離 0 | `test_quality_eval_rejects_reencoded_and_near_duplicate_images`、`test_command_evaluator_rejects_reencoded_duplicate_samples` |
| **P2** review.json 與 HTML 同目錄／副檔名洩漏 | A/B tool 默認 `embed=True`（單檔 HTML、無圖片副檔名）；`--no-embed` 時 base/candidate 副檔名不同直接拒絕（避免 side 洩漏）；`review.json` 默認寫到 `<out-dir>.organizer/review.json`（HTML 目錄之外），`--review-out` 可指定但拒絕放在 out-dir 內；CLI 結果附 `warning`；review.json 盡力 `chmod 0600` | `test_blind_review_keeps_review_json_outside_html_and_blocks_ext_leak`、CLI 測試 |
| **P2** canonical 目錄信任／TOCTOU | 文件明確：`data_root/training/jobs/<job_id>/quality_samples/` 只允許服務端 sampler 寫入（目前無 API 可寫該目錄）；canonical manifest 可信度依賴 filesystem 權限，未來 sampler 落地時應加簽名或 DB 記錄；後端在 evaluator 跑完後重算 sha 對帳，若評估期間被替換再換回屬低風險 TOCTOU（需檔案系統寫權限） | 文檔（§6） |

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
| `quality_order_consistency` | 雙向兩順序 winner 一致比例（single-order 模式為 1.0） |
| `quality_inconsistent_pairs` | 雙向 winner 不一致（最終記 tie）的 pair 數 |
| `quality_bidirectional` | 是否雙向（1.0／0.0） |
| `quality_provenance_bound` | `job_artifacts` = 1.0；`caller_supplied` = 0.0 |
| `quality_unique_image_count` | 去重後唯一圖片數（必須 = 2 × sample_count） |
| `quality_sample_provenance`（eval metrics metadata） | `caller_supplied`／`job_artifacts` |
| `quality_samples_manifest_sha256`（metadata） | manifest 內容 sha256 或 null |
| `quality_image_sha256s`（metadata） | `[{id, base_image_sha256, candidate_image_sha256}]` |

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
- 可配門檻（env 或 `adapters.thresholds` 的 `quality_*` 覆寫；非法 env／超界 override → 500
  `quality_config_invalid`；P1-3 修正後 override 有界）：
  - `quality_mean_score >= TELA_QUALITY_MIN_SCORE`（預設 0.70，override 限 0–1）
  - `quality_win_rate >= TELA_QUALITY_MIN_WIN_RATE`（預設 0.60，override 限 0–1）
  - `quality_min_dimension_score >= TELA_QUALITY_MIN_DIMENSION_SCORE`（預設 0.60，override 限 0–1）
  - `quality_score_delta >= TELA_QUALITY_MIN_SCORE_DELTA`（預設 0.0，override 限 -1–1）
  - `quality_order_consistency >= TELA_QUALITY_MIN_ORDER_CONSISTENCY`（預設 0.50，override 限 0–1）
  - `quality_sample_count >= TELA_QUALITY_MIN_SAMPLES`（預設 4；override 取 `max(env, override)`，不能降到 env 以下）
  - `quality_paired_comparison >= 1.0`（固定，override 無效）
  - `quality_provenance_bound >= 1.0`（固定；僅 `TELA_QUALITY_ALLOW_CALLER_PAIRS=1` 顯式降為 0.0）
- P0-1/P0-2 的額外契約：明示 quality grade 必須帶完整 required `quality_*` 鍵與
  `paired_comparison=true`（否則 502 `evaluator_invalid_output`）；必須通過 sample provenance／
  image sha256 驗證；計數總和、`quality_win_rate`、`quality_strict_win_rate`、`quality_score_delta`、
  `quality_unique_image_count` 必須自洽；無 grade 的舊四鍵輸出記 `evaluation_grade=legacy`、
  `verdict=legacy_only`，非 `TELA_EVALUATOR_ALLOW_LEGACY_PROMOTE=1` 不可 promote（409
  `evaluation_legacy_only`）。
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
- 輸出（HTML 目錄 `<out-dir>/` 只放評審可看的檔）：
  - `blind_review.html`：每對顯示 `Image A` / `Image B`（隨機順序由 `sha256(salt:id)` 決定，
    頁面不顯示哪邊是 candidate），提供 `Image A 更好`／`Image B 更好`／`平手`／`兩者都差`／
    `跳過` 按鈕、localStorage 進度保存、`查看票數`、`下載 votes.json`、`重置`。預設
    `embed=True`（單檔 base64 data URI，無圖片檔名）；`--no-embed` 才複製
    `images/item_NNN_a|b.<ext>`（不帶 base/candidate 檔名，且要求兩邊副檔名一致）。
  - `review.json`（organizer-only：salt＋映射＋base/candidate 路徑）：**默認寫到
    `<out-dir>.organizer/review.json`（HTML 目錄之外）**；`--review-out` 可另指定但不能放進
    out-dir；CLI 結果附 `warning`，**不要給評審**。
- `--aggregate votes.json --review review.json [--summary-out summary.json]`：離線匯總
  `candidate_wins`／`base_wins`／`ties`／`both_bad`／`skipped`／`scored`、
  `candidate_win_rate`／`base_win_rate`／`tie_rate`、
  `preference_score=(candidate_wins+0.5*ties)/scored`、`conclusion`（映射只從 review 讀取）。
- **P1-1 秘密映射**：salt 隨機產生（或 `--salt` 指定），順序 `sha256(salt:pair_id)`；salt 與 `a_is_candidate` 只寫入 organisers 的 `review.json`，**不嵌入 HTML/JS**；頁面只顯示 raw A/B 票數（不再顯示候選/基線勝率）；匯出的 `votes.json` 只有 `{"title","votes":[{"id","vote"}]}`，沒有映射或結論。`--aggregate` 必須帶 `--review review.json`，映射只從 review 讀取（votes 內若帶衝突的 `a_is_candidate` 立即報錯），且 votes 必須覆蓋 review 全部 id。
- **P2 輸出隔離**：默認 `embed=True`（`blind_review.html` 單檔 data URI，JSON/HTML 同檔以外無圖片副檔名）；`--no-embed` 複製 `images/`，要求每對 base/candidate 副檔名一致（不同即拒絕）；`review.json` 默認寫到 `<out-dir>.organizer/review.json`（HTML 目錄外），可用 `--review-out` 另指但不能放進 out-dir。
- 注意：離線投票仍由評審端持有 `votes.json`（沒有 server 上傳／簽章，評審可改自己的票）；但映射由組織者 `review.json` 決定，投票檔無法翻轉 A/B 身份。正式盲評：預設只把單檔 `blind_review.html` 給評審（`--no-embed` 則 HTML＋`images/`）；`review.json` 永遠留給組織者。

### 1.4 伺服端 A/B 盲審 session（本 PR；`backend/app/training/blind_reviews.py`）

離線 HTML 工具之外，訓練 API 新增伺服端盲評流程（`training/router.py`＋`training/blind_reviews.py`＋`training/migrations.py` 三表 `blind_review_session`／`blind_review_item`／`blind_review_vote`；`SCHEMA_VERSION="0004_training_blind_review_creator_id"`，`blind_review_session` 新增 `created_by_id` 記錄建立者 api_key id），把 secret salt 與 A/B 映射留在伺服器，評審只透過不透明 URL 取圖：

| Method | Path | Scope | 說明 |
| --- | --- | --- | --- |
| POST | `/training/blind-reviews` | train\|admin | 建立 session（201）(k)：`title`、可選 `job_id`／`skill_id`／`series_id`（job/skill 存在性與 series 權限檢查）、`pairs[]`（1–64，`{id?, prompt?, base_image, candidate_image}`）。圖片路徑須在 `data_root` 內、PNG/JPEG/WebP、≤32 MiB、magic 驗證；同 pair base/candidate 相同 bytes 或跨 pair 內容重複 → 422 `invalid_input`（`reason=identical_base_and_candidate`／`duplicate_image_content`），與 VLM evaluator P0-1 反重複規則一致。server 產生 16-byte 隨機 salt（**不出現在任何 API 回應**），`a_is_candidate = sha256(f"{salt}:{pair_id}")[0] & 1`。回應 organizer view（items 含 `a_is_candidate`、base/candidate 相對路徑、sha、`votes[]`、`reviewer_count`、`warning`）。事件 `training.blind_review.created`。 |
| GET | `/training/blind-reviews/{session_id}` | train\|admin | organizer view（含映射＋全部 votes）；純 review／read token 403；映射只給 organiser／`train\|admin`。 |
| POST | `/training/blind-reviews/{session_id}/next` | **review only** | 取得呼叫者下一個未投票 item：`{session_id,title,done,item:{id,number,prompt,a_url,b_url},progress:{total,answered,remaining}}`；不暴露 base/candidate 路徑、`a_is_candidate`、salt；未投完前重複呼叫回同一 item；全投完 `done=true,item=null`；session closed → 409 `blind_review_closed`。持 `train`／`admin` scope 回 403 `organizer_scopes_cannot_vote`；**session 建立者以 api_key id（`created_by_id`）比對**回 403 `session_creator_cannot_vote`（agent 名稱相同但不同 key 的評審可投；只有 legacy `created_by_id IS NULL` 的舊 session 才退回比 agent 名稱）。 |
| GET | `/training/blind-reviews/{session_id}/items/{item_id}/image/{side}` | **review only**（同上 organizer／creator 403） | 回傳 `a`／`b` 對應圖片 bytes（依 server 映射選 base 或 candidate；**輸出前剝 metadata**：PNG 只保留 `IHDR/PLTE/IDAT/IEND/tRNS`（丢 `tEXt`／`zTXt`／`iTXt`／`eXIf` 等）；JPEG **真 marker 白名單**只保留 `SOF0`–`SOF15`（除 `DHT`/`JPG`/`DAC`）＋`DHT`/`DAC`/`DQT`/`DNL`/`DRI`/`SOS`，其餘（所有 `APPn` EXIF/XMP/ICC/IPTC、`COM`、`JPGn`/`FF F5`、未知）全丟，並在第一個真正 `EOI` 停止（`EOI` 後附加資料與假 `EOI` trailer 全丟、保留 multi-scan 後續 scan 與 `RSTn`）；WebP **白名單**只留 `VP8 `/`VP8L`/`VP8X`（清 ICC/EXIF/XMP flags）/`ALPH`，`EXIF`／`XMP `／`ICCP`／未知 chunk 全丟，無 pixel chunk 拒絕（動畫 WebP 的 `ANIM`/`ANMF` 被丟後無頂層 pixel chunk → 422 `invalid_image`，盲審不支援動畫 WebP）；malformed 圖回 422 `invalid_image` fail-closed；`Cache-Control: no-store`、`X-Content-Type-Options: nosniff`、不附原檔名 content-disposition；路徑解析限 `data_root`）；未登入／scope 不足 401／403。 |
| POST | `/training/blind-reviews/{session_id}/votes` | **review only**（同上 organizer／creator 403） | 提交或覆寫自己對該 item 的票：`{item_id, vote: a\|b\|tie\|both_bad\|skip}`（`(k)`；每人每 item 一票，UPSERT；初次 `updated=false`、覆寫 `updated=true`；回 `recorded`／`progress`，不含 mapping）。session closed → 409；未知 item／session 404；事件 `training.blind_review.vote`／`vote_updated` 只記 session/item/reviewer，**不記原始 A/B 選擇**。 |
| POST | `/training/blind-reviews/{session_id}/close` | train\|admin | 關閉 session（冪等；`closed`／`already_closed`／`closed_at`）；關閉後 next／vote 回 409 `blind_review_closed`。 |
| GET | `/training/blind-reviews/{session_id}/aggregate` | train\|admin | 用 server mapping 匯總：`items_total`、`items_voted`、`votes_received`（計入票數）、`votes_total`、`unblinded_votes[]`／`unblinded_count`／`unblinded_excluded`／`include_unblinded`、`counts{a,b,tie,both_bad,skip}`、`candidate_wins`／`base_wins`／`ties`／`both_bad`／`skipped`／`scored`、`candidate_win_rate`／`base_win_rate`／`tie_rate`、`preference_score=(candidate_wins+0.5*ties)/scored`、`conclusion`（`candidate`／`base`／`tie`／`undecided`）、`completed`（每個 item 至少一票）、`reviewers[]`／`reviewer_count`／`by_reviewer[]`、`per_item[]`（含 mapping）；**預設排除 unblinded 票**（持有 `train`／`admin` scope 的 legacy reviewer 或 session 建立者 agent 的票，`reason=organizer_scope|session_creator`），`?include_unblinded=true` 才計入；多評審的票各自計一票；無票時 rates／preference 為 `null`、conclusion `undecided`。 |

- **權限（P1-4 修正）**：建立／關閉／organizer view／aggregate 需 `train|admin`；領題／取圖／投票**只接受 `review` scope**，且模組再拒持有 `train`／`admin` 或 session 建立者 api_key id（`created_by_id`；legacy `NULL` 才退回 agent 名稱）的 token（403 `organizer_scopes_cannot_vote`／`session_creator_cannot_vote`）。取捨：同一 agent 名稱的第二把 key 可投自己建的 session（key 由 admin 發放；若需更嚴格可日後改 `id OR agent` 皆拒）。盲評角色必須使用不含 train/admin 的純 review token；organizer 想看映射用 train/admin token，投票用另一個 review token。`admin` 仍限 loopback；read token 403。session 有 `series_id` 時沿用 `check_series`（series-scoped token 只能存取自己 series；無 series 的 session 允許）。`job_id`／`skill_id` 不存在 404、series 不符 403。
- **儲存**：`blind_review_item.id` 為不透明 `bri_...`（回應不給 pair 原始方向）；`blind_review_vote` `UNIQUE(session_id,item_id,reviewer_id)`；salt 只存在 `blind_review_session.salt`；建立者 api_key id 只存在 `blind_review_session.created_by_id`（response 不新增公開欄位）。schema 由 `training.migrations.ensure_schema` 冪等建立（版本升為 `0004_training_blind_review_creator_id`；舊 DB 重跑 `apply` 會建新表並補 `created_by_id` 欄，legacy 列為 NULL）。
- **測試**：`backend/tests/test_training_blind_reviews.py`（6 tests）：create→next→取圖 bytes 對照 organizer 映射→投票／覆寫→第二位純 review 評審→aggregate 數值對照→close 後 409、organizer view 含 mapping／votes、reviewer／reader／outsider／trainer+review 組合／session 建立者（agent 同名不同 key 可投、同 id 改 review scope 仍 403、legacy NULL 退回 agent 名稱）／admin 權限矩陣、缺少 job/skill 404、重複／相同／缺檔／非 PNG／data_root 外圖片 422、PNG `tEXt` metadata 剝除（served bytes 不含 secret、等於 `sanitize_png`）＋JPEG EXIF／EOI 後 trailer／假 EOI／multi-scan＋WebP EXIF／未知 `C2PA` chunk／無 pixel chunk 單元測試、legacy organizer 票在 aggregate 預設排除／`include_unblinded=true` 計入、事件 payload 不含原始 vote、空 session aggregate。**限制**：無 rate/anticheat 於同一評審（可覆寫自己的票，與離線工具相同）；多評審共用一個公開 session id，未做評審邀請 token；**尚未按 reviewer 打亂題目順序或每 reviewer 獨立 A/B 側（目前同 session 固定 salt/position 順序，位置／A 側偏差未在 reviewer 間抵銷）**；沒有伺服器端 HTML UI（前端 Training Skill 頁尚未接）；圖片 URL 已依 series 權限保護但仍依賴 token。離線 `training_ab_blind_review.py` 維持不變，兩者 mapping 演算法相同（`sha256(salt:pair_id)`）。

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
| `TELA_QUALITY_BIDIRECTIONAL` | `1`（on） | 每 pair 正反兩個 A/B 順序各評一次；`0` 或 CLI `--single-order` 關閉（非對稱、不建議） |
| `TELA_QUALITY_VLM_ALLOW_REMOTE` | `0`（off） | 非 loopback HTTP VLM URL 需 `=1`；https 非 loopback 允許 |
| `TELA_QUALITY_MIN_SAMPLES` | `4` | 最少 paired samples（1–64）；同時為後端門檻；override 只能提高 |
| `TELA_QUALITY_MIN_SCORE` | `0.70` | `quality_mean_score` 門檻（0–1） |
| `TELA_QUALITY_MIN_WIN_RATE` | `0.60` | `quality_win_rate` 門檻（0–1） |
| `TELA_QUALITY_MIN_DIMENSION_SCORE` | `0.60` | `quality_min_dimension_score` 門檻（0–1） |
| `TELA_QUALITY_MIN_SCORE_DELTA` | `0.0` | `quality_score_delta` 門檻（-1–1） |
| `TELA_QUALITY_MIN_ORDER_CONSISTENCY` | `0.50` | `quality_order_consistency` 門檻（0–1） |
| `TELA_QUALITY_ALLOW_CALLER_PAIRS` | `0`（off） | `=1` 才允許 `caller_supplied` pairs 過 provenance 門檻（仍記錄來源/sha；正式流程應使用 job-bound manifest） |
| `TELA_EVALUATOR_ALLOW_LEGACY_PROMOTE` | `0`（off） | `=1` 才允許舊四鍵 legacy 輸出 pass/promote（smoke 用） |
| `TELA_QUALITY_ALLOW_SINGLE_ORDER` | `0`（off） | `=1` 才把 `quality_bidirectional` 門檻降為 0.0，允許單向評估 promote（預設要求雙向、`quality_bidirectional>=1.0`） |
| `TELA_EVALUATOR_ADAPTER=command` 缺 `TELA_EVALUATOR_CMD` | — | 不再 fallback FakeEvaluator；建 `CommandEvaluatorAdapter`，eval 回 503 `evaluator_not_configured` |
| `TELA_EVALUATOR_SAMPLES_MANIFEST` | 無 | adapter 子行程也可以 env 指定 quality manifest（`data_root` 內） |

CLI：`training_eval_quality.py --request R --out-path M [--vlm-url U] [--model M]
[--timeout S] [--min-samples N] [--num-predict N] [--retries N] [--single-order]`；
`training_ab_blind_review.py --manifest P | --base-dir B --candidate-dir C --out-dir D
[--salt S] [--title T] [--no-embed] [--review-out PATH]`；
`--aggregate votes.json --review review.json [--summary-out S]`。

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

> 註：本節數字是 PR #89 初版（`--single-order` 等價、caller_supplied pairs）在 gpu-host 的 dry-run 證據；PR #89 复核修正後預設改為**雙向 2× 呼叫**、新增 provenance/order/unique 指標與 `quality_score_delta`／`quality_order_consistency` 門檻。該 dry-run 若在新版 API 門檻下會因 `caller_supplied`（provenance_bound=0）與 `win_rate=0.25` 被擋（即使設 `TELA_QUALITY_ALLOW_CALLER_PAIRS=1` 仍輸 win_rate 門檻）；新版行為由 §4 的單元／API 測試覆蓋。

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

以同一 4 對幀＋ PR #89 复核後版本（隨機 secret salt；不傳 `--salt` 時自動產生）重新產生：

```bash
python3 scripts/adapters/training_ab_blind_review.py \
  --manifest /tmp/tela-qeval-real/data/ab_manifest.json \
  --out-dir /tmp/tela-qeval-real/out/blind_review \
  --title "Ollie clip01 base vs LoRA blind review (dry demo)"
```

- 產出：`blind_review.html`（預設 **embed** 單檔 13 MB，含 data URI；4 對、localStorage 投票、
  頁面只顯示 raw A/B 票數、下載無映射 `votes.json`；HTML/JS 不含 salt 或 `aIsCandidate`；
  無 `images/` 副檔名可洩漏 side）；`review.json` 寫到 **HTML 目錄之外**的
  `blind_review.organizer/review.json`（organizer-only：32 字元 hex random salt＋映射；
  本次映射 `clip01_t01 True`、`clip01_t02 False`、`clip01_t03 True`、`clip01_t04 False`；
  file mode 0600）。CLI stdout 附 warning 提醒不要把 review.json 給評審。
- 人工投票後以 `--aggregate votes.json --review blind_review.organizer/review.json` 匯總勝率
  （映射只信 review.json）。
- 注意：PR #89 初版（`--seed`、HTML 內嵌映射）與第一輪修正版（review.json 與 HTML 同目錄）的
  舊產物已被此次重產覆蓋；`--no-embed` 模式現在要求 base/candidate 副檔名相同，否則拒絕。

### 3.5 證據位置

- 本機：`/tmp/tela-qeval-real/`（`videos/`、`data/samples/*.png`、
  `data/quality_request.json`、`data/ab_manifest.json`、
  `out/quality_metrics.json`、`out/quality_stdout.log`、`out/quality_stderr.log`、
  `out/adapter_result.json`、`out/blind_review/`）。
- gpu-host 複本：`<tela-root>\temp\qeval-quality-20261222\`（上述 request／metrics／logs／
  adapter_result／blind_review HTML＋images＋review.json；不影響部署 app）。

## 4. 測試

新增 3 檔 **25 tests**（另在既有 `test_training_eval_skills.py` 加 3 tests；合計本 PR 新增 28 tests）：

- `backend/tests/test_training_quality_eval.py`（12 tests）：
  - fake VLM transport：檢查 `POST /api/chat` payload（model／stream／keep_alive／format schema／images base64 與盲化 swap 對應、temperature/num_predict、system 忽略圖片文字）、A/B winner 映射、rubric 聚合（mean／min dimension／win rate／counts）、markdown fence／前後文字／大寫鍵解析、deterministic blind order；
  - **P1-2 雙向順序**：位置偏差回應（永遠 A=5/B=2→A 勝）下每 pair 兩次呼叫 images 對調、分數平均抵消、全記 tie、`quality_order_consistency=0`、`quality_inconsistent_pairs=4`；一致回應時 consistency=1、無 tie；`details.samples[].orders` 記錄兩順序；
  - **P0-1**：base/candidate 相同 bytes、跨 pair 重複圖片內容 → exit 3；canonical server manifest（`training/jobs/<job_id>/quality_samples/manifest.json`，source/job/artifact sha/圖片 sha 相符）→ `quality_provenance_bound=1.0`、`sample_provenance=job_artifacts`、manifest sha 與 image sha 落盤；非 canonical 目錄的 server_sampled claim 被忽略成 caller_supplied（`manifest_claim_ignored`）；錯誤 artifact sha／圖片 sha／路徑越界 → exit 3；caller pairs 記 `caller_supplied`/bound 0.0；
  - 空樣本、樣本不足（`TELA_QUALITY_MIN_SAMPLES` 可調）、manifest 讀取與越界、缺欄位、重複 id、壞 env／URL、非 loopback HTTP 被拒（`TELA_QUALITY_VLM_ALLOW_REMOTE=1` 或 https 才允許）、圖片缺失／空／非 PNG-JPEG／路徑越界；
  - VLM timeout／HTTP 500／transport error／error payload／空 content／壞 JSON／缺維度／分數 6／非數值 winner 等 fail closed（exit 3）；
  - retry：第一次空 content、第二次成功（「Stop overthinking」提示＋temperature 0.1），retries=0 立即失敗；
  - loopback `http.server` 真子行程 CLI（預設雙向 8 calls → exit 0、metrics.json、stdout summary 含 `paired_comparison`/`quality_provenance`；空 request exit 3、壞 JSON exit 2）；
  - `CommandEvaluatorAdapter` quality 契約：接受 quality_*／paired／sample_count／provenance/sha 並回傳 `evaluation_grade=quality`、`vlm_judge`、`method`、`paired_comparison`、`sample_provenance`；`paired_comparison=false`／缺任何 required 鍵／`quality_judgement=false`／樣本不足／重複或相同圖片／provenance spoof／image sha 不符／win-loss-tie 或不一致 win_rate／quality grade 帶舊四鍵（`score_grade=quality` 或 `method` `quality_*`）→ `evaluator_invalid_output`；無 grade 舊輸出 → `evaluation_grade=legacy`、`legacy_promote_override` 預設 false／env true；canonical server manifest 與匹配輸出被接受、caller-bound 冒充被拒；env 可調 min samples、非法 env → `evaluator_not_configured`。
- `backend/tests/test_training_quality_gate.py`（8 tests，TestClient 全 API 流程）：
  - 合格 quality evaluator（job-bound manifest）經 `POST /training/jobs/{id}/eval` → `evaluation_grade=quality`、`thresholds` 含全部 quality 門檻（mean／win_rate／min_dimension／score_delta／order_consistency／sample_count／paired_comparison=1.0／provenance_bound=1.0）、`thresholds_met=true`、`verdict=pass`、`sample_count=4`（即使 eval_set 12 條）、metrics 落盤 provenance/sha；skill 升 `evaluated`；`promote` 200 `promoted`；確認 `samples_manifest` 傳進 evaluator request；
  - **P0-1 caller pairs 預設被擋**：`sample_pairs`（實際檔案）→ 200 `verdict=fail`、`thresholds_met=false`、thresholds provenance_bound=1.0、metrics provenance_bound=0.0、skill 留 `draft`、promote 409 `evaluation_below_threshold`；設 `TELA_QUALITY_ALLOW_CALLER_PAIRS=1` → thresholds provenance_bound=0.0、verdict pass、promote 200；
  - baseline `baseline_metrics` 帶 `quality_mean_score`/`quality_win_rate`（高於輸出）→ `baseline_comparison.beats=false`、verdict fail、skill draft、promote 409（P2 baseline 复核）；
  - 低分（mean/min/win_rate 0.5、delta 0、order 0.75）→ `verdict=fail`、skill draft、promote 409 `evaluation_below_threshold`；調低 env 門檻後 pass／promote 200；
  - **P1-3 override 有界**：`adapters.thresholds` 把 paired/provenance/sample_count/mean/win/min/order/delta 全調鬆 → paired 仍 1.0、provenance 仍 1.0、sample_count 仍 4、其餘可設定值生效；超界 `quality_mean_score=1.5` → 500 `quality_config_invalid`；
  - API 拒絕 `paired_comparison=false`／樣本 2（預設最低 4）／缺 `quality_coherence`／provenance spoof（均 502 `evaluator_invalid_output`）；`TELA_QUALITY_MIN_SAMPLES=2` 後接受並把門檻記成 2；
  - **P0-2 API**：quality grade + 舊四鍵 → 502 `evaluator_invalid_output`；無 grade 舊四鍵 → `evaluation_grade=legacy`、`verdict=legacy_only`、skill draft、promote 409 `evaluation_legacy_only`；`TELA_EVALUATOR_ALLOW_LEGACY_PROMOTE=1` 後 pass／promote 200。
- `backend/tests/test_training_ab_blind_review.py`（5 tests）：
  - manifest（相對路徑）／兩個目錄配對（跨副檔名 stem）、缺配對／重複 stem 錯誤；
  - **P1-1**：secret salt deterministic、`review.json` 才存 salt＋映射、HTML 不含 salt／`aIsCandidate`／`candidate`／`base_wins`／`preference_score`、只顯示 raw A/B 票數；prompt injection 的 `<` 全轉成 `\u003c`；`--embed` data URI；無 `--salt` 時隨機 salt 只寫 review.json；
  - `aggregate_votes` 只信 `review_document` 映射；votes 內 `a_is_candidate` 與 review 衝突 → 錯誤；一致則忽略；缺 vote／extra id／重複 id／非法 vote／缺 review items mapping 錯誤；tie 半分、both_bad／skip、勝率／偏好分／結論；
  - CLI build 與 `--aggregate votes.json --review review.json --summary-out`、缺 `--review`／缺參數／mismatched dirs exit 2。

第二輪复核新增（7 tests）：`test_quality_eval_rejects_reencoded_and_near_duplicate_images`（重編碼 PNG／跨 pair 近重複 exit 3、distinct PNG 通過並記錄 phash）、`test_command_evaluator_rejects_reencoded_duplicate_samples`（adapter 亦拒絕 near-duplicate）、`test_quality_eval_single_order_requires_explicit_opt_in`（單向評估預設 fail／promote 409，`TELA_QUALITY_ALLOW_SINGLE_ORDER=1` 才放行）、`test_blind_review_keeps_review_json_outside_html_and_blocks_ext_leak`（默認 embed、review.json 隔離、副檔名不同拒絕、review_out 不可放進 out-dir）、`test_command_trainer_with_fake_evaluator_cannot_promote`（trainer=command＋FakeEvaluator → `fake_only`、promote 409 `evaluation_fake_only`）、`test_in_process_evaluator_without_grade_defaults_to_legacy`（無 grade in-process → legacy／409 `evaluation_legacy_only`）、`test_in_process_evaluator_quality_grade_without_quality_metrics_rejected`（顯式 quality 無 quality_* → 502）、factory test 更新（evaluator command 缺 cmd → `evaluator_not_configured`，不再 fallback fake）。

既有測試保留（structural 不可 promote、legacy fake evaluator、command adapter；舊 `command evaluator` 測試更新為 legacy 預設不可 pass／顯式 env 可 pass）。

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
$env:TELA_QUALITY_BIDIRECTIONAL = '1'
$env:TELA_QUALITY_MIN_SAMPLES = '4'
$env:TELA_QUALITY_MIN_SCORE = '0.70'
$env:TELA_QUALITY_MIN_WIN_RATE = '0.60'
$env:TELA_QUALITY_MIN_DIMENSION_SCORE = '0.60'
$env:TELA_QUALITY_MIN_SCORE_DELTA = '0.0'
$env:TELA_QUALITY_MIN_ORDER_CONSISTENCY = '0.50'
# 正式流程用 job-bound manifest（training/jobs/<job_id>/quality_samples/manifest.json）；
# 若暫時用 caller 自選 pairs，需顯式設定（預設不允許過 provenance 門檻）：
# $env:TELA_QUALITY_ALLOW_CALLER_PAIRS = '1'
# 舊四鍵 legacy evaluator（smoke）才需：
# $env:TELA_EVALUATOR_ALLOW_LEGACY_PROMOTE = '1'
# 雙向讓每次 pair 2 次 VLM 呼叫，evaluator timeout 建議 >= pairs*2*(單次秒數*(1+retries))+overhead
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

（`sample_pairs` 記為 `caller_supplied`，預設無法通過 provenance 門檻；正式流程應由服務端 sampler 產生
`data_root/training/jobs/<job_id>/quality_samples/manifest.json`（`source=server_sampled`、`job_id`、`artifact_sha256==job model_sha256`、
每項 `base_image`／`candidate_image` 在該目錄且含 `base_sha256`／`candidate_sha256`），API 以 `samples_manifest` 指向它；
詳細格式見 §1.1／§8。）

### 5.2 人工盲評

```bash
python3 scripts/adapters/training_ab_blind_review.py \
  --manifest pairs.json --out-dir out/blind --embed \
  --title "LoRA v1 vs base blind review"
# 組織者保留 review.json（salt＋A/B 映射）；把 blind_review.html 給評審，投票後下載 votes.json
python3 scripts/adapters/training_ab_blind_review.py --aggregate votes.json \
  --review out/blind/review.json --summary-out summary.json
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
4. **盲評映射改為 secret salt＋organiser-only**（P1-1 修正後）：`blind_review.html`/JS 不再含
   salt 或 `aIsCandidate`，`votes.json` 只有 `{id, vote}`，`--aggregate` 只信 `review.json`；
   但 votes 仍是離線檔案（沒有 server 端投票 API／簽章），評審可改自己的票（不能改映射）。
   沒有 A/B 投票上傳端點／DB 記錄，`ab_blind_review_completed` 仍固定 false。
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
11. **canonical 目錄信任**：`data_root/training/jobs/<job_id>/quality_samples/` 只允許服務端
    sampler 寫入（目前無 API 會寫該目錄）；canonical manifest 的 `server_sampled` 可信度依賴
    filesystem 權限，未來 sampler 落地時應加簽名或 DB 記錄。後端在 evaluator 跑完後重算
    sha 對帳；若評估期間換檔再換回屬低風險 TOCTOU（需檔案系統寫權限）。
12. **感知哈希**：重編碼／微小改動重複圖以 16×16 aHash 近似去重（Hamming ≤ 1、亮度均值差 ≤ 4）；
    "加一像素" 可能不改變 hash 屬可接受容忍度；若兩張不同但視覺極近的合法樣本（例如同一靜態
    鏡頭相鄰幀）可能被誤判 near-duplicate，需改用其他素材或待 sampler 端生成。無 ffmpeg 時
    PNG 用純 Python 解碼，JPEG 僅能逐位元 sha 去重（會回報無 phash）。
13. **舊 FakeEvaluator／非 command 路徑**：mock 開發模式（trainer=FakeTrainer＋FakeEvaluator）
    仍可 promote（`evaluation_grade=fake`、`fake_promote_allowed=true`）；任何非 mock job 或
    非 FakeEvaluator 的 fake grade 都 409 `evaluation_fake_only`；無 grade 的 in-process
    evaluator 一律 `legacy_only`。`TELA_EVALUATOR_ADAPTER=command` 缺 `TELA_EVALUATOR_CMD` 時
    eval 回 503 `evaluator_not_configured`（不再靜默 fake）。

## 7. 驗證與 PR

- `cd backend && python -m ruff check . ../scripts/adapters` → `All checks passed!`
- `cd backend && python -m compileall -q app tests ../scripts/adapters` → OK
- `cd backend && python -m pytest -q` → **1751 passed, 5 skipped**（本機 macOS Python 3.15.2
  venv；rebase 到 `main` @ `58af919` 後基準 1723 passed / 5 skipped＋本 PR 新增 28 tests（PR #89 兩輪复核後）；
  CI 以 GitHub Actions 結果為準）。
- PR：`SunvidWong/tela-studio` `SunvidWong/tela-qeval` → `main`（見 PR 描述；本檔 §0 摘要與
  真跑證據如上）。
