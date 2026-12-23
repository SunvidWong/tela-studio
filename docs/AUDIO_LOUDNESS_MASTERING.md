# 成片音訊響度：根因、修復與驗證

> 對應事故：127.0.0.1 上以 Tela（`main@fdba2e5`）生成 10 秒測試片 `r_0f8c005a4237.mp4`，
> 成片 QA 實測 **-31.8 LUFS**（true peak -13.2 dBTP），與專案驗收口徑 **-16 LUFS ±1 LU**
> 相差 -15.8 LU，QA L1 `loudness_lufs` 硬 FAIL。本文件記錄根因證據、修復方式與主機複測步驟。

## 1. 音訊鏈路（修復前）

### 1.1 生成請求 `audio=generate`

1. `POST /api/v1/renders`（或 `POST /api/v1/shots/{id}/render`）由
   `backend/app/generation/service.py: GenerationService.submit_free_render()` /
   `submit_shot_render()` 受理。
2. `_audio_for()` 將請求 / 系列 `audio_policy` 映射為引擎 `AudioMode`：
   - `audio=generate`（`native` / `native_music_off` 預設）→ `AudioMode.GENERATE`
   - `audio=none` 或 `first_frame` → `AudioMode.NONE`
   - `audio=path` / `external_dub` → `AudioMode.PATH`
3. 排程器 `backend/app/jobs/scheduler.py: Scheduler._run_with_engine()` 呼叫
   `TelaAdapter.render(spec)`（`backend/app/engine/tela.py`）。
4. `TelaAdapter._render_video()`：
   - `POST /v1/videos`，payload 帶 `"audio": "generate"`（`build_video_payload()`）。
   - 以 SSE / `GET /v1/videos/{id}` 等待完成。
   - `GET /v1/videos/{id}/content` 下載成片，透過 `_download_artifact()` **原樣原子寫入**
     `<data_root>/renders/<render_id>.mp4`。
   - **這一步沒有 ffmpeg 轉檔、沒有音量增益、沒有 loudnorm、沒有 remux。**
5. 完成屏障 `GenerationService.prepare_sidecar()` 只寫 sidecar JSON，然後 job 轉 succeeded。
   修復前這個屏障也沒有任何音訊處理。

### 1.2 混音與人聲／環境／配樂／音效

- H3 的 `audio=generate` 是**模型原生音軌**：對白、環境聲、配樂、音效由模型直接合成在
  同一條 AAC stereo 音軌裡（本次測試的提示詞同時含 `<d>[English] Morning batch is ready.</d>`、
  `overall_soundscape`、`non_diegetic_music`）。後端生成路徑**不做分軌混音**，也不重新平衡
  人聲／環境／配樂／音效。
- 後端確實有一套混音管線，但只在後期剪輯／交付路徑：
  - `backend/app/delivery/assemble.py` 呼叫 `app/audio/mix.py: build_mix_plan()`；
  - `app/audio/timeline.py` 的 `build_concat_filter()` / `build_mix_filter()` 對每條 lane
    先 `loudnorm`（lane target -16 LUFS / -1.5 dBTP），再做 `sidechaincompress` ducking，
    總混再 `loudnorm` 到 **-16 LUFS / -1 dBTP**（`LoudnormSettings.master_default()`）。
  - 但這次 QA 審的是 `POST /api/v1/renders` 的**單段 render 匯出檔**，沒有經過
    `/episodes/{ep}/assemble`，所以 `assemble`/`mix.py` 的 loudnorm 完全沒有套用到它。
- 因此根因不是混音平衡（人聲/配樂比例）或 ducking，而是**單段渲染匯出鏈路缺少任何
  成片響度正規化階段**，直接把 H3 原生音訊的原始電平封裝成成片。

### 1.3 匯出 mp4 的 ffmpeg 參數與增益

- `TelaAdapter._download_artifact()` 只做 HTTP 下載與 `_atomic_write_bytes()`，
  沒有呼叫 ffmpeg；tela serve 端輸出的 mp4 已是 h264 + AAC LC 32 kHz stereo。
- `app/engine/` 與 `app/generation/` 中沒有任何 `loudnorm` / `volume` / `-filter:a`
  或音量增益設定（`grep` 僅命中 delivery/audio/qa 模組）。
- 結論：修復前整條生成匯出鏈路的音訊增益為 **0 dB**，響度唯一來源是模型輸出的原始電平。

## 2. 根因證據

### 2.1 QA 與獨立重測

QA 報告 `evals/tela1010-run/REPORT.md` / `qa_report.json`：

- 檔案：`r_0f8c005a4237.mp4`，512x512、24 fps、243 幀、10.125 s、h264 + AAC LC 32 kHz stereo，
  解碼正常；`silence` 檢查無靜音段（不是靜音偵測誤判）。
- L1 `loudness_lufs`：integrated **-31.8 LUFS**、LRA 10.8 LU、method `ebur128+loudnorm`；
  目標 -16.0 ±1.0 LUFS → 差 **-15.8 LU**，硬 FAIL。
- L1 `true_peak`：**-13.2 dBTP**（≤ -1 dBTP，PASS；也說明音訊有很大的電平餘裕，沒有削波）。

在同一檔案上以本機 ffmpeg 重跑（`ffmpeg 9.0.1`）：

| 量測 | 指令 | 結果 |
| --- | --- | --- |
| loudnorm 分析 | `ffmpeg -i r_0f8c005a4237.mp4 -af loudnorm=print_format=json -f null -` | `input_i=-32.70`、`input_tp=-13.21`、`input_lra=10.90`、`input_thresh=-42.70` |
| EBU R128 | `ffmpeg -i ... -af ebur128=peak=true -f null -` | `I=-31.8 LUFS`、`LRA=10.8 LU`、`Peak=-13.2 dBFS` |
| volumedetect | `ffmpeg -i ... -af volumedetect -f null -` | `mean_volume=-34.9 dB`、`max_volume=-13.2 dB` |
| astats | `ffmpeg -i ... -af astats -f null -` | RMS **-34.92 dBFS**、Peak **-13.22 dBFS**、Crest factor ~11.7 dB、無 NaN/Inf/denormal |

補充判定：

- **不是單聲道誤判或聲道矩陣問題**：左右聲道 RMS 分別 -34.93 / -34.91 dB，單聲道量測約
  -35.7 LUFS；stereo 聲場相加後 -31.8 LUFS（符合 +3 dB 能量相加），是真立體聲低電平。
- **不是取樣率／轉碼造成**：AAC LC 32 kHz stereo 解碼正常，樣本峰值與 true peak 一致
  （-13.2 dBTP），沒有削波或 DC。
- **不是 QA 量測異常**：`ebur128` 與 `loudnorm` 兩種方法都得到約 -31.8/-32.7 LUFS，
  與 `volumedetect`/`astats` 的 RMS -34.9 dBFS 一致。
- **不是靜音**：`silencedetect` 0 段，且 RMS -34.9 dBFS 是明確可聽內容，只是整體電平低。
- **為什麼是 -31.8**：H3 原生音訊本身峰值只用到約 -13 dBFS（保有 ~13 dB headroom），
  且生成匯出鏈路沒有 loudnorm/增益；若要拉到 -16 LUFS，需要 +15.8 LU 增益，但直接線性
  增益會把 true peak 推到約 +2.6 dBTP（超過 -1 dBTP），所以必須用帶 true-peak 限制的
  動態 loudnorm 才能同時命中響度與峰值上限。

### 2.2 後續真機現象（issue #58，2026-12-21）

127.0.0.1 上連續 6 個 Ref2VA render 的 linear 母帶落在 **-16.4、-16.5、-16.7、-16.5、
-16.9、-16.8 LUFS**，其中 -16.9 距 -17.0 的 FAIL 線只剩 0.1 LU；獨立 `ebur128`
複核一致。原因：loudnorm 的 `measured_I` 與 `ebur128` 在 32 kHz 動態素材上口徑差 0.4–0.9 LU，
單次 linear pass 加上 -1 dBTP／0.5 dB AAC headroom 後系統性偏低；舊版把 -16.4/-16.9 當成
±1 容差內直接接受，因此不會修正。兩次使用 dynamic 的跑次則落在 -16.5／-16.0。

## 3. 修復方式

### 3.1 可重用響度母帶模組

新增 `backend/app/audio/mastering.py`（並由 `app/audio/__init__.py` 匯出）：

- **兩遍 EBU R128 `loudnorm`**：
  0. **先用 `ebur128=peak=true` 量測原檔**：`already_compliant`、`near_silence`、
     `gain_limit_exceeded` 與 sidecar 的 `before` 全部採用與 QA L1 相同的 ebur128 口徑
     （loudnorm 與 ebur128 在 32 kHz 動態素材上可能相差 0.5–0.9 LU；避免 QA 判 FAIL 的檔案
     被誤判已達標而跳過）。
  1. Pass 1：只有需要處理時才跑 `loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json` 分析輸入，取
    `input_i / input_tp / input_lra / input_thresh / target_offset`（只供 pass 2 的
    `measured_*` 使用；記錄在 sidecar 的 `loudnorm_input` 供診斷）。
  2. Pass 2：帶 `measured_I/measured_TP/measured_LRA/measured_thresh/offset`、`linear=true`
    與 `print_format=summary` 套用，影片流 `-c:v copy`，音訊重編碼為 AAC（預設 192k），
    保留原取樣率／聲道數，`-movflags +faststart+use_metadata_tags`（並清除重複的
    `major_brand`/`minor_version`/`compatible_brands` freeform tag）以保留自訂 container
    metadata，僅寫入同目錄暫存檔；`normalization_type` 記 pass 2 實際輸出的
    `Normalization Type`（Dynamic/Linear，而非 pass 1 預測值）。
  **Closed-loop target lock（issue #58）**：若這一 pass 已符合 ±tolerance 但實測
    `abs(after_lufs - target_lufs) > target_lock_lu`（預設 **0.5 LU**；包含偏低或偏高），
    不直接接受，而是把 `target_lufs` 依實測 delta 修正（`target + (target - after)`）再做
    一次修正 pass；一般第二次就落在 -16.0 附近。預設 `max_attempts=3`：前兩次用 linear
    （第二次帶修正目標），最後一次在需要時回落 dynamic（`linear=false`、不帶 `measured_*`；
    **從 linear 切到 dynamic 時**目標從專案目標重新起算，不沿用 linear 累積的修正量，避免
    dynamic 偏高；但若上一次**實際已經是 dynamic**（含 ffmpeg 自行把 linear 判成 dynamic），
    後續 dynamic pass 仍按實測 delta 修正目標，保持閉環收斂）。若 ffmpeg 在 requested linear
    時自行判成 dynamic，後續 pass 直接維持 dynamic。若最後一次
    已達 ±tolerance（即使未落在 ±0.5 內）仍接受，維持原本 ±1 LU 驗收契約。
    每次**已合格**（±tolerance 且 true peak 合格、時長／幀數驗證通過）的暫存輸出都會保留為
    候選，取代較遠的舊候選；若後續修正 pass 未鎖定、超時、ffmpeg 失敗或量測失敗，採用
    最接近目標的候選（`accepted_attempt` 記採用哪一次、`candidate_fallback=true`），
    不會把已合格的結果丟掉變 error；取消仍回 `cancelled` 並清掉所有暫存。
  3. 驗證暫存輸出：`ffprobe` 比對時長（預設容差 0.1 s）、視訊幀數、視訊編碼不變；
     `ebur128=peak=true` 量測輸出 integrated LUFS 與 true peak。
  4. 只有當輸出同時滿足目標與 true peak、且時長／幀數不變，才 `os.replace` 原子替換；
     否則刪除暫存、原檔保持 byte-for-byte 不變。
- **預設目標即專案口徑**：integrated **-16.0 LUFS**、容差 **±1.0 LU**、
  true peak **≤ -1.0 dBTP**。true peak 內部多留 **0.5 dB encoder headroom**
  （loudnorm TP target = -1.5 dBTP），避免 AAC 重編碼後 true peak 微幅超標。
- **可配置**（環境變數；建構子參數同名）：

  | 環境變數 | 預設 | 說明 |
  | --- | --- | --- |
  | `TELA_AUDIO_MASTERING` | on | 是否啟用渲染匯出響度母帶（`off` 可停用） |
  | `TELA_AUDIO_TARGET_LUFS` | `-16` | 目標 integrated loudness（LUFS，-70..-5） |
  | `TELA_AUDIO_TRUE_PEAK_DB` | `-1` | true peak 上限（dBTP，-20..0） |
  | `TELA_AUDIO_LRA` | `11` | loudnorm LRA 參數（0..50 LU） |
  | `TELA_AUDIO_TOLERANCE_LU` | `1` | 響度容差（LU） |
  | `TELA_AUDIO_TARGET_LOCK_LU` | `0.5` | 距目標在此 LU 內才視為鎖定；超過就做 closed-loop 修正 pass |
  | `TELA_AUDIO_DYNAMIC_FALLBACK` | on | 最後一次嘗試是否回落 dynamic（`off` 則全部 linear） |
  | `TELA_AUDIO_TRUE_PEAK_MARGIN_DB` | `0.5` | AAC encoder headroom 邊際（dB） |
  | `TELA_AUDIO_SILENCE_SKIP_LUFS` | `-60` | 低於此電平視為近靜音，不拉噪底 |
  | `TELA_AUDIO_MAX_GAIN_DB` | `30` | 允許的最大增益（`target - input LUFS`）；超過即跳過並記 `gain_limit_exceeded` |
  | `TELA_AUDIO_MIN_DURATION_SEC` | `0.5` | 短於此長度不做 EBU R128 正規化 |
  | `TELA_AUDIO_MASTER_TIMEOUT_SEC` | `120` | 每個 ffmpeg/ffprobe 子程序逾時（秒） |
  | `TELA_AUDIO_MASTER_TOTAL_TIMEOUT_SEC` | `300` | 整次母帶（含重試）總時限（秒） |
  | `TELA_AUDIO_UPWARD_COMPRESSION` | **off** | 在 loudnorm 之前加一級 upward compression（防靜音兜底，見 §3.4）；預設關閉，開啟前請先讀該節 |
  | `TELA_AUDIO_UPWARD_COMPRESSION_POINTS` | `-90/-74\|-55/-40\|-40/-32\|-20/-18\|0/0` | compand 轉移曲線（`<in>/<out>` dB 對，以 `\|` 分隔）；格式／範圍不合法會退回預設值，不會注入濾鏡圖 |
  | `TELA_AUDIO_UPWARD_COMPRESSION_ATTACK_SEC` | `0.01` | compand `attacks`（0..5 s） |
  | `TELA_AUDIO_UPWARD_COMPRESSION_DECAY_SEC` | `0.2` | compand `decays`（0..5 s） |
  | `TELA_AUDIO_UPWARD_COMPRESSION_SOFT_KNEE_DB` | `6` | compand `soft-knee`（0..30 dB） |

  每次 pass 的 `requested_normalization_type`、實際 `normalization_type`、套用目標、
  true-peak margin、實測 LUFS／TP、`delta_lu`、`within_tolerance`、`target_locked`、
  `accepted` 都記在 `attempt_history[]`；結果與 sidecar 另記 `normalization_requested`、
  `final_lufs`、`final_true_peak_db`、`target_delta_lu`、`target_locked`、`accepted_attempt`；
  若採用先前候選則加 `candidate_fallback=true`，並在 `attempt_history` 對應項標
  `accepted=true`／`adopted_after_retries=true`。

- **邊界處理**：
  - `audio=none`（或 first_frame）：生成完成屏障直接跳過，sidecar 記
    `audio_mastering={"status":"skipped","reason":"audio_disabled"}`。
  - 近靜音（ebur128 ≤ -60 LUFS 或低於 R128 absolute gate）：跳過，原檔不動，不硬拉噪底。
  - 增益上限：所需增益 `target_lufs - input_lufs` > `max_gain_db`（預設 30 dB，例如
    -55 LUFS 純底噪需要 +39 dB）時跳過，記 `gain_limit_exceeded` 並輸出 warning；
    -31.8 LUFS 事故樣本僅需約 +16 dB，不受影響。
  - 極短片段（< 0.5 s，EBU R128 無法可靠積分）／無音軌／invalid media／already compliant：
    跳過，原檔不動。
  - 非 media bytes（測試 mock 引擎輸出）快速跳過，不呼叫 ffmpeg。
  - 找不到 ffmpeg/ffprobe、分析失敗、無法量測、逾時、套用/驗證失敗，或重試後未命中目標：
    保留原檔，記錄 `status=error` 與原因（service 會記 warning log），不把已成功的渲染 job
    改成失敗。
  - 母帶期間 scheduler 的 completion barrier 會續心跳（job 與 GPU lease），支援取消
    （mastering 在步驟間與 ffmpeg 子程序輪詢期間檢查 `cancel_requested`，取消時立即
    terminate／kill 目前的 ffmpeg 子程序並清理暫存、不替換原檔）與 `total_timeout_sec` 總時限；
    若 barrier 期間收到取消，sidecar rollback 並把 job 標 cancelled；若 barrier 期間 job 逾時
    或失去 GPU lease，同樣 rollback／不寫入 succeeded sidecar，且不留下標記為已套用的母帶結果。
  - 若 cancel 恰好落在完成結算的 compare-and-set 期間，`complete()`／`fail()`／`mark_cancelled()`
    都會重讀最新文件重試，並在 `cancel_requested` 為真時結算為 cancelled（scheduler 同時
    rollback 已準備的 sidecar），不會讓 job 卡在 running。
  - completion barrier 直接持有本次執行的 `CancelToken`（不再只按 job id 查 token map），
    即使 barrier 超過 `cancel_grace` 才結束也看得到取消而不會遲到寫出 succeeded sidecar；
    rollback 失敗會記錄含 job id 與 sidecar path 的 warning，不再靜默吞掉。
  - `allowed_roots` 限制只處理 data_root 內檔案；子程序用 argv list、逾時、以及
    `core.guards.build_env` 的 C: 零寫入環境。
  - `-c:v copy` 保留原視訊位元流；輸出音訊保留原 sample rate / channels；驗證時長與幀數。

### 3.2 生成匯出接線

`backend/app/generation/service.py`：

- `GenerationService.prepare_sidecar()`（scheduler 的 completion barrier，在 job 轉
  succeeded 與 `job.done` 事件之前）呼叫 `_master_render_audio()`。
- 僅處理 video render、`audio_mode != none`、輸出為 `.mp4`/`.mov` 且檔案存在。
- sidecar JSON 與 job result 新增 `audio_mastering`（status、reason、before/after LUFS/TP、
  `loudnorm_input`、`normalization_type`、`normalization_requested`、`final_lufs`、
  `final_true_peak_db`、`target_delta_lu`、`target_locked`、`attempt_history`、
  `required_gain_db`、duration/frames、attempts、commands 等），可從 job API / sidecar 追溯；
  `before`/`after` 皆為 ebur128 口徑，`after.normalization_type` 為 pass 2 實際類型。
- 原始引擎輸出檔路径不變，僅原子替換內容；sidecar 仍在替換後才寫入並計算 sha256。
- 這代表任何引擎（tela HTTP / tela CLI / 其他未來引擎）經 `/api/v1/renders` 或
  `/shots/{id}/render` 匯出成片都會套用同一套響度口徑。

### 3.3 QA 驗收口徑

- Tela 專案驗收 expected spec 以專案計劃書口徑為準：`thresholds.loudness_target_lufs=-16.0`、
  `loudness_tolerance_lu=1.0`、`true_peak_max_db=-1.0`（127.0.0.1 的
  `gen10s_expected.json` 已是此設定）。
- `backend/app/qa/config.py` 的通用預設 `DEFAULT_THRESHOLDS["loudness_target_lufs"]`
  維持 `-14.0` 以向後兼容既有通用 QA 用例；`docs/VIDEO_QA_PIPELINE.md` 已註明 Tela
  專案口徑為 -16 LUFS ±1（spec thresholds 或 CLI `--loudness-target -16` 覆蓋）。

### 3.4 防靜音兜底：loudnorm 前的 upward compression（預設關閉）

> 依據：`evals/daily-english-pipe/EP003-S03-SILENCE.md` §2、§5.2（EP003 第 3 段，
> run `EP003-s03-20261223-065940`，七個 seed 全部 `qa_exit=0 / warn / score 95 /
> 14 PASS / 1 WARN`，唯一非 pass 項都是 `L1/silence`）。

**問題不是「沒有聲音」，是「差幾 dB」。** 該段的實測：句間（3.5–7.5 s，6/7 seed）與
片尾（11.1–12.25 s，6/7 seed）的底聲落在 **-41 ~ -45 dBFS**，QA 判據是
`silencedetect=noise=-40dB:d=0.5`，只差 2–5 dB。把判據放到 -42 dB 只剩 1 段、
-45 dB 就 0 段。而且**現有的線性響度歸一不改變動態關係**，所以這條 WARN 在母帶後依然在
（§2.3 已獨立複核：增益檔位無系統差異；現成的 `dynamic` loudnorm 模式也不是解
——實測靜音段只從 2/3 段變成 3/2 段，而且單遍會把響度帶到 -14.1 LUFS，超出 -16±1 容差）。

**做法**：在既有「量測 → 線性增益到 -16 LUFS」之前，插一級 `compand`，抬低電平、不動響部：

```
compand=attacks=0.01:decays=0.2:points=-90/-74|-55/-40|-40/-32|-20/-18|0/0:soft-knee=6
```

這一級由 `AudioMasteringSettings.audio_filter_chain()` 組進 **pass 1 分析與 pass 2 套用兩條鏈**
（`compand,loudnorm=...`）。順序是重點：pass 1 必須分析**已經過 compand 的訊號**，
`measured_I/TP/LRA/thresh/offset` 才描述 loudnorm 真正收到的東西，
既有的 true-peak 上限（`TP=-1.5`）與 closed-loop 目標鎖定也才會替每一片各自算增益
（這就是 §5.2 註記的「不要寫死固定微調，讓既有的 true_peak 限制那一步去算」）。
`ebur128` 驗證那一遍量的是成品檔，不帶 compand。

**EP003 s3 七個 seed 的實測（母帶層，隨後照現有流程歸一到 -16 LUFS）**：

| seed | 靜音段 改前 | 改後 | 歸一後 LUFS | 真峰 |
| --- | --- | --- | --- | --- |
| 42 | 2 | **0** | -16.1 | -3.5 |
| 43 | 4 | **0** | -15.9 | -4.4 |
| 44 | 1 | **0** | -16.1 | -5.1 |
| 45 | 4 | **0** | -15.9 | -4.5 |
| 46 | 1 | **0** | -15.9 | -4.9 |
| 47 | 2 | **0** | -15.8 | -3.5 |
| 48 | 3 | **0** | -16.0 | -3.4 |

7/7 清零，響度全部落在 -16±1 LUFS，真峰全部 ≤ -1.0 dBTP。回歸檢查（EP003 s1/s2、
EP002 s2/s6 等已綠片）套同一條鏈後**靜音仍為 0 段**、響度 -15.8 ~ -16.2 LUFS。

**開關與預設行為**：

- 預設 **off**。關閉時 `audio_filter_chain()` 回傳的字串與改動前的 `loudnorm_filter()`
  **完全相同**，兩條指令、sidecar 與既有綠片行為一個位元都不變
  （`test_upward_compression_is_off_by_default_and_configurable`）。
- 開啟方式：`TELA_AUDIO_UPWARD_COMPRESSION=1`（或直接傳
  `AudioMasteringSettings(upward_compression=True)`）。建議用法是**由 QA 報告驅動**：
  只在某一集／某一段實際吃到 `L1/silence` WARN 時才開，不要設成全域預設。
- 開啟時 **`already_compliant` 不再提前返回**：那是「響度達標」的判斷，而這一 pass 要處理的是
  噪底，不是整合響度（`test_upward_compression_still_processes_an_already_compliant_clip`）。
- **`near_silence`（≤ -60 LUFS）、`gain_limit_exceeded`、`too_short`、`audio=none` 的跳過規則完全不變**：
  真正近靜音的素材不會被硬拉噪底（`test_upward_compression_never_boosts_a_near_silent_clip`）。
- 曲線字串會被 `parse_compand_points()` 嚴格驗證後才進濾鏡圖：只接受
  `<in>/<out>|<in>/<out>|...`，輸入電平必須嚴格遞增、全部落在 `[-120, 0]` dB，
  不允許 `,`／`:`／`;` 等濾鏡或殼層分隔字元；環境變數給了不合法值就退回預設曲線。
- 啟用時結果與 sidecar 的 `audio_mastering` 多一個 `upward_compression`
  （`enabled`／`filter`／`points`／`attack_sec`／`decay_sec`／`soft_knee_db`），
  方便事後追查某支成片到底有沒有走這一級。

**代價（請在上線前確認）**：抬低電平會把底噪／嘶聲一起抬起來。EP003 s3 實測抬完後空檔電平約
-40 dBFS RMS，仍然很輕，但**第一次對新素材開啟時應該人耳過一遍**（或讓 VLM／回聽 QA 聽一段）。
另外真峰會變薄一些（§5.2 回歸中 EP003 s2 變成 -1.2 dBTP，仍 PASS）；若遇到更尖的素材，
現有 closed-loop 會自動加大 `true_peak_margin_db` 重跑，必要時再評估串一級
`alimiter=limit=-1.5dB`（本次未實作）。

**這不是唯一的修法，也不該是第一個修法**：§5.1 的提示詞層修法（聲音床明寫「全程不斷」、
片尾給可聞落點、句間空檔用實體聲源填滿）才是根治；母帶兜底是「提示詞已經寫對、H3 仍偶發掉下去」
時的保險。兩者可以同時上。

## 4. 測試

新增 `backend/tests/test_audio_mastering.py`（lavfi 合成素材、無外部檔案；缺 ffmpeg 自動 skip）：

- 設定預設／環境變數覆蓋／非法值 fallback／建構子驗證。
- `loudnorm` JSON 與 `ebur128` summary 解析（含 `-inf` 不洩漏到 `measured_*`）。
- 指令 builder 檢查：兩遍分析＋套用、`-c:v copy`、measured 參數、`linear=true`、
  保留 sample rate、`-t` 時長、faststart、`use_metadata_tags`。
- 真實 ffmpeg 測試（3 s 低電平立體聲、48 kHz 高峰值素材、mono 32 kHz、自訂目標 -20 LUFS）：
  響度命中目標 ±1 LU、true peak ≤ -1 dBTP、視訊串流 MD5 不變、時長與幀數不變、
  無暫存殘留。
- **upward compression（§3.4）**：預設關閉且濾鏡字串與改前完全相同；env 覆蓋與非法曲線退回預設；
  `parse_compand_points()` 拒絕濾鏡圖／殼層注入與非遞增曲線；compand 同時出現在 pass 1 與 pass 2
  且排在 loudnorm 之前、`ebur128` 驗證不帶 compand。真實 ffmpeg 素材（句間底聲壓在 -40 dB 判據下方
  的 6 s 合成片，重現 EP003 s3 型態）：關閉時線性歸一後**靜音 WARN 依然在**、開啟後 `silencedetect`
  **0 段**，響度仍 -16±1 LUFS／真峰 ≤ -1 dBTP、視訊串流 MD5 與幀數不變；已綠片不回歸；
  `already_compliant` 在開啟時仍會處理；`near_silence` 仍然跳過不動檔
  （`test_upward_compression_*`、`test_compand_points_reject_filter_graph_injection`）。
- issue #58 closed-loop：linear 首 pass 落 -16.7（±1 內但低 0.7）→ 第二次以修正目標
  -15.3 重跑並鎖定 -16.0；連續兩次 linear 仍 -16.8 → 第 3 次自動回落 dynamic
  （過濾字串 `linear=false`、無 `measured_*`）；`attempt_history`／`final_lufs` 等欄位
  隨 sidecar 與 job result 寫出（`test_linear_undershoot_triggers_closed_loop_correction_pass`、
  `test_exhausted_linear_correction_falls_back_to_dynamic`、`test_build_commands_are_two_pass_stream_copy`）。
- issue #58 M1 回歸：首 pass -17.0 合格但未鎖定、後兩次 -14.9／-14.5 不合格 → 仍 normalized
  並採用首 pass（`accepted_attempt=1`、`candidate_fallback=true`）；首 pass -16.8 後第二次
  apply 超時 → 同樣採用首 pass（`test_candidate_first_compliant_pass_is_adopted_when_retries_fail`、
  `test_candidate_first_pass_adopted_when_second_attempt_times_out`）。
- 邊界：近靜音（anullsrc）不拉噪底、0.3 s 短片跳過、無音軌跳過、invalid bytes 跳過、
  disabled／path outside root／already compliant 不改檔；約 -55 LUFS 粉紅噪音因
  `gain_limit_exceeded` 不改檔（並驗證 service warning），-32 LUFS 正常素材仍處理。
- P1-1 回歸：32 kHz 素材上 loudnorm 判 -15.2（範圍內）但 ebur128 判 -14.7（超出）時不得
  跳過 already_compliant，必須用 ebur128 決策並處理。
- 失敗路徑：ffmpeg 找不到、分析逾時、總逾時、套用失敗、驗證失敗、重試後仍未達標都保留
  原檔並清理暫存；重試分支、`cancel_requested` 跳過也有測試。
- 容器/聲道：自訂 metadata（`prompt`/`comment`）保留且 `major_brand` 不重複；5.1 聲道、
  音訊/影片不等長（2 s vs 3 s 兩種）在母帶後維持原聲道/取樣率/各自時長。
- 生成 API 整合：注入會產生低電平 mp4 的測試引擎，經 `/api/v1/renders` 跑到 succeeded，
  驗證 sidecar `audio_mastering.status=normalized`、job result 記錄、輸出檔經 QA 量測達標、
  原引擎素材未被改動；`audio=none` 驗證跳過；底噪素材驗證 warning log 與 sidecar reason；
  另含 N1 逾時／失去 GPU lease 時 sidecar rollback 且不寫 succeeded sidecar、N2 cancel 與
  `complete()` 競態的確定性測試、N3 取消時立即終止真實 ffmpeg 子程序的測試；PR #56 複核
  P2-3 超過寬限期才結束的 barrier、P2-4 `fail()`／`mark_cancelled()` 同類競態、P2-7 rollback
  失敗 warning log 也有測試。

指令：

```bash
cd backend
python -m pytest -q tests/test_audio_mastering.py
python -m ruff check .
python -m pytest -q
```

## 5. 127.0.0.1 複測步驟（修復後）

> 不要直接改 127.0.0.1；等分支/PR 合入後依既有部署 runbook 部署，再執行以下步驟。

1. 部署新 commit 到 `<tela-root>\app`，啟動 `tela serve`（8765）與 uvicorn（17860），
   環境變數與 `docs`/runbook 相同（`TELA_TELA_ENABLED=1`、`TELA_ENGINE_URL=...`、
   `TELA_GENERATION_WORKER=1`、`TELA_FFMPEG`/`TELA_FFPROBE` 指 P: ffmpeg）。
2. 用與上次相同的提示詞與參數重新提交（換新的 `Idempotency-Key`，例如
   `tela-1010-testgen-10s-v2`）：
   `POST /api/v1/renders`（engine=tela, type=video, frames=240, fps=24, seed=42,
   audio=generate, sampling.size=512x512）。
3. 等 job succeeded，取 `render_id` 與 `<tela-root>\renders\<render_id>.mp4`、
   `.sidecar.json`。
4. 檢查 sidecar：
   - `audio_mastering.status` 應為 `normalized`；
   - `audio_mastering.before.integrated_lufs` 約 ~-31.8（或模型類似低電平）；
  - `audio_mastering.after.integrated_lufs` 應在 -16 ±1 LUFS；
  - `audio_mastering.after.true_peak_db` 應 ≤ -1.0 dBTP；
  - `audio_mastering.normalization_type` 記 pass 2 實際類型（此樣本預期 dynamic）；
  - `duration_before_sec == duration_after_sec`（約 10.125）、`frames_before == frames_after`（243）。
5. 用 ffmpeg 獨立量測（與 QA 同一方法）：

   ```powershell
   ffmpeg -hide_banner -nostdin -i <tela-root>\renders\<render_id>.mp4 `
     -af ebur128=peak=true -f null -
   # 期望 Summary: I 約 -16.x LUFS（在 -17.0..-15.0 內）、Peak <= -1.0 dBFS

   ffmpeg -hide_banner -nostdin -i <tela-root>\renders\<render_id>.mp4 `
     -af loudnorm=print_format=json -f null -
   # 期望 input_i 約 -16.x、input_tp <= -1.0

   ffprobe -v error -show_entries `
     format=duration:stream=codec_name,codec_type,nb_frames,sample_rate,channels `
     -of json <tela-root>\renders\<render_id>.mp4
   # 期望 duration 10.125、243 幀、h264 + aac、32000 Hz stereo
   ```

6. 用 `tela-video-qa` 重跑同一份 expected spec（`thresholds.loudness_target_lufs=-16.0`、
   `loudness_tolerance_lu=1.0`、`true_peak_max_db=-1.0`）：
   期望 `loudness_lufs` PASS、`true_peak` PASS、L1 全部 PASS、CLI 退出碼 0。
7. 邊界回歸（可選但建議）：
   - `audio=none` 生成：sidecar `audio_mastering={"status":"skipped","reason":"audio_disabled"}`，
     不應多出音軌或改檔。
   - 若模型輸出近靜音（`silencedetect` 或 ebur128 ≤ -60 LUFS）：sidecar 應記
     `status=skipped, reason=near_silence`，成片不得被硬拉噪底。
   - 若要暫時停用母帶：`TELA_AUDIO_MASTERING=off` 重啟後 sidecar 記 `reason=disabled`。
8. **upward compression 防靜音兜底複測（§3.4，預設關閉，須在主機另外驗）**：
   1. 先確認「不開也沒事」：不設 `TELA_AUDIO_UPWARD_COMPRESSION` 重啟後台，渲一段既有綠片，
      sidecar 的 `audio_mastering` **不應該**出現 `upward_compression` 欄位，
      `python -m app.qa` 的 `silence`／`loudness_lufs`／`true_peak` 全部維持 PASS。
   2. 再開：`TELA_AUDIO_UPWARD_COMPRESSION=1` 重啟後台（`setx` / 服務環境變數都可，
      記得重啟才生效），重渲**同一段已綠片**做回歸：
      sidecar 應出現 `audio_mastering.upward_compression.enabled=true` 與曲線字串；
      QA 仍須 `silence` PASS、響度 -16±1 LUFS、真峰 ≤ -1 dBTP（§5.2 回歸中 EP003 s2
      曾變成 -1.2 dBTP，仍 PASS 但很薄，請記錄實測值）。
   3. 真正的目標案例：用 EP003 seg03 的提示詞重渲（或拿已存的 7 個 seed 成片重跑母帶），
      期望 `silencedetect=noise=-40.0dB:d=0.5` **0 段**、響度 -15.8 ~ -16.1 LUFS、真峰 ≤ -3.4 dBTP。
   4. 人耳（或 VLM／回聽 QA）過一段：確認抬完底噪後沒有明顯嘶聲／呼吸噪音被頂出來。
   5. 驗完若不打算常開，把 `TELA_AUDIO_UPWARD_COMPRESSION` 移除並重啟，恢復預設關閉。

## 6. 已知限制

- 單段 render 的原生音軌仍是一條混合軌，沒有 stems 或人聲/配樂平衡調整；響度母帶只保證
  成片整合響度與 true peak 口徑。
- 輸出音訊重編碼為 AAC 192k（保留原取樣率/聲道），影片流 copy；若來源是 mp4 以外的容器，
  目前生成匯出只對 `.mp4`/`.mov` 套用。
- 極低電平素材若所需增益超過 `max_gain_db`（預設 30 dB，即低於約 -46 LUFS）會被跳過
  （`gain_limit_exceeded`）；若該素材實際是「應該保持安靜」的藝術選擇，可用
  `TELA_AUDIO_MASTERING=off` 或調整 `TELA_AUDIO_SILENCE_SKIP_LUFS`。
- 目前只 map 首條影片與首條音訊（Tela 渲染輸出為單視訊＋單 AAC 音軌）；來源若有多條音軌、
  字幕或附件軌，母帶後不會保留。保留任意額外軌需要 per-stream filter/codec 對應，列後續需求。
- 尖峰型素材兩次嘗試仍無法同時滿足響度與 true peak 時保留原檔，sidecar/job result 記
  `audio_mastering.status=error, reason=loudness_target_not_met` 並輸出 warning；job 本身仍
  為 succeeded，呼叫端／審片流程必須檢視 `audio_mastering.status`（QA L1 也會擋）。
- 若 render 母帶後再進入 delivery `assemble`，其原生音軌會再經一次 lane loudnorm 與總混
  loudnorm（目標同為 -16 LUFS/-1 dBTP，不會增益疊加超標），但動態處理與 AAC 重編碼會多做
  一次；屬可接受的重複處理，未來可在 assemble 偵測已母帶素材時跳過。
- **upward compression 是兜底不是根治**：它抬的是整體低電平區，連底噪／嘶聲一起抬；真正的修法在提示詞層
  （聲音床明寫「全程不斷」、片尾給可聞落點、句間空檔填實體聲源）。預設關閉，建議由 QA 報告驅動按段啟用，
  不要設成全域預設——否則會把「模板本來就貼著 -40 dB 線在過」這個信號一起屏蔽掉。
- **upward compression 的真峰餘量會變薄**：實測已綠片回歸中出現過 -1.2 dBTP（仍 PASS）；更尖的素材靠現有
  closed-loop 自動加大 `true_peak_margin_db` 重跑，尚未串 `alimiter`。
- 127.0.0.1 真機複測仍需在部署後執行（本次未直接修改主機；upward compression 的真機複測步驟見 §5 第 8 項）。
