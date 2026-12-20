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

## 3. 修復方式

### 3.1 可重用響度母帶模組

新增 `backend/app/audio/mastering.py`（並由 `app/audio/__init__.py` 匯出）：

- **兩遍 EBU R128 `loudnorm`**：
  1. Pass 1：`loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json` 分析輸入，取
     `input_i / input_tp / input_lra / input_thresh / target_offset`。
  2. Pass 2：帶 `measured_I/measured_TP/measured_LRA/measured_thresh/offset`、`linear=true`
     與 `print_format=summary` 套用，影片流 `-c:v copy`，音訊重編碼為 AAC（預設 192k），
     保留原取樣率／聲道數，`-movflags +faststart`，僅寫入同目錄暫存檔。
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
  | `TELA_AUDIO_TRUE_PEAK_MARGIN_DB` | `0.5` | AAC encoder headroom 邊際（dB） |
  | `TELA_AUDIO_SILENCE_SKIP_LUFS` | `-60` | 低於此電平視為近靜音，不拉噪底 |
  | `TELA_AUDIO_MIN_DURATION_SEC` | `0.5` | 短於此長度不做 EBU R128 正規化 |
  | `TELA_AUDIO_MASTER_TIMEOUT_SEC` | `120` | 每個 ffmpeg/ffprobe 子程序逾時（秒） |

- **邊界處理**：
  - `audio=none`（或 first_frame）：生成完成屏障直接跳過，sidecar 記
    `audio_mastering={"status":"skipped","reason":"audio_disabled"}`。
  - 近靜音（loudnorm `input_i=-inf` 或 ≤ -60 LUFS）：跳過，原檔不動，不硬拉噪底。
  - 極短片段（< 0.5 s，EBU R128 無法可靠積分）／無音軌／invalid media／already compliant：
    跳過，原檔不動。
  - 非 media bytes（測試 mock 引擎輸出）快速跳過，不呼叫 ffmpeg。
  - ffmpeg 分析／套用／驗證失敗，或一次 attempt 後未命中目標（重試一次仍失敗）：
    保留原檔，記錄 `status=error` 與原因，不把已成功的渲染 job 改成失敗。
  - `allowed_roots` 限制只處理 data_root 內檔案；子程序用 argv list、逾時、以及
    `core.guards.build_env` 的 C: 零寫入環境。
  - `-c:v copy` 保留原視訊位元流；輸出音訊保留原 sample rate / channels；驗證時長與幀數。

### 3.2 生成匯出接線

`backend/app/generation/service.py`：

- `GenerationService.prepare_sidecar()`（scheduler 的 completion barrier，在 job 轉
  succeeded 與 `job.done` 事件之前）呼叫 `_master_render_audio()`。
- 僅處理 video render、`audio_mode != none`、輸出為 `.mp4`/`.mov` 且檔案存在。
- sidecar JSON 與 job result 新增 `audio_mastering`（status、reason、before/after LUFS/TP、
  duration/frames、attempts、commands 等），可從 job API / sidecar 追溯。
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

## 4. 測試

新增 `backend/tests/test_audio_mastering.py`（lavfi 合成素材、無外部檔案；缺 ffmpeg 自動 skip）：

- 設定預設／環境變數覆蓋／非法值 fallback／建構子驗證。
- `loudnorm` JSON 與 `ebur128` summary 解析（含 `-inf` 不洩漏到 `measured_*`）。
- 指令 builder 檢查：兩遍分析＋套用、`-c:v copy`、measured 參數、`linear=true`、
  保留 sample rate、`-t` 時長、faststart。
- 真實 ffmpeg 測試（3 s 低電平立體聲、48 kHz 高峰值素材、mono 32 kHz、自訂目標 -20 LUFS）：
  響度命中目標 ±1 LU、true peak ≤ -1 dBTP、視訊串流 MD5 不變、時長與幀數不變、
  無暫存殘留。
- 邊界：近靜音（anullsrc）不拉噪底、0.3 s 短片跳過、無音軌跳過、invalid bytes 跳過、
  disabled／path outside root／already compliant 不改檔。
- 生成 API 整合：注入會產生低電平 mp4 的測試引擎，經 `/api/v1/renders` 跑到 succeeded，
  驗證 sidecar `audio_mastering.status=normalized`、job result 記錄、輸出檔經 QA 量測達標、
  原引擎素材未被改動；`audio=none` 驗證跳過。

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
   - 若模型輸出近靜音（`silencedetect` 或 loudnorm `input_i=-inf`）：sidecar 應記
     `status=skipped, reason=near_silence`，成片不得被硬拉噪底。
   - 若要暫時停用母帶：`TELA_AUDIO_MASTERING=off` 重啟後 sidecar 記 `reason=disabled`。

## 6. 已知限制

- 單段 render 的原生音軌仍是一條混合軌，沒有 stems 或人聲/配樂平衡調整；響度母帶只保證
  成片整合響度與 true peak 口徑。
- 輸出音訊重編碼為 AAC 192k（保留原取樣率/聲道），影片流 copy；若來源是 mp4 以外的容器，
  目前生成匯出只對 `.mp4`/`.mov` 套用。
- 極低電平但高於 -60 LUFS 的素材會被正常拉高；若該素材實際是「應該保持安靜」的藝術選擇，
  可用 `TELA_AUDIO_MASTERING=off` 或調整 `TELA_AUDIO_SILENCE_SKIP_LUFS`。
- 127.0.0.1 真機複測仍需在部署後執行（本次未直接修改主機）。
