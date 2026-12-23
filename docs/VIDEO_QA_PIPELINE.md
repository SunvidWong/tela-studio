# 影片驗收流水線（Video QA Pipeline）

> 為 Tela Studio 成片／剪輯效果提供的自動驗收工具：**CLI + Python 函式庫**，輸入「成片影片」與「期望規格（expected spec）」，輸出終端摘要、JSON 與自包含 HTML 審片報告，並以退出碼作為 CI 硬門檻。
>
> 實作位置：`backend/app/qa/`（隨 backend package 一起安裝）。入口：`python -m app.qa`（在 `backend/` 或設定 `PYTHONPATH=backend`）與 console script `tela-video-qa`。

## 1. 分層設計

| 層 | 內容 | 主要模組 |
| --- | --- | --- |
| **L1 技術驗收（決定性）** | 容器／編碼、解析度、fps、音軌有無與參數、總時長容差、實際解碼幀數、逐幀時間戳異常（gap／duplicate）、`blackdetect`、`freezedetect`、`silencedetect`、EBU R128 整合響度（LUFS）與 true peak | `app/qa/technical.py`、`app/qa/ffmpeg.py` |
| **L2 剪輯結構對帳** | 期望事件表（鏡頭入出點、轉場、字幕、音效／配樂、台詞）對實際成片：場景切點（可插拔：PySceneDetect → ffmpeg `scdet` → 自算幀差）、字幕時間／文字對帳（sidecar／內嵌字幕軌；燒錄字幕標 WARN 待人工）、音效／配樂出現與可量測入出點、配音起始粗檢（A/V sync）、可選 ASR 台詞對齊 | `app/qa/structure.py`、`app/qa/cuts.py`、`app/qa/subtitles.py`、`app/qa/asr.py` |
| **L3 審片報告** | 自包含單檔 HTML：總覽（分數／狀態／紅黃綠清單）、逐項明細＋時間碼、按時間抽幀縮圖牆（base64 內嵌）、問題清單；可選 VLM 影子複核（rubric 1–5 分，僅 shadow、永不改硬門檻） | `app/qa/report.py`、`app/qa/vlm.py` |
| **L4 回歸基線** | `--save-baseline` 產生基線；`--baseline` 比較兩次渲染的時長、幀數、切點數、LUFS、true peak 與每段 VMAF／PSNR（ffmpeg `libvmaf`／`psnr` 可用時），列出退化項 | `app/qa/baseline.py` |

所有子程序都用 `subprocess` 的 argv list（不經 shell），沒有重量級必需依賴；只用標準庫＋ repo 已有的 Pydantic／PyYAML／httpx（VLM 外送用標準庫 `urllib`）。

## 2. 快速使用

```bash
# 在 backend/ 目錄（或先 export PYTHONPATH=backend），使用模組入口
cd backend
python -m app.qa ../path/to/EP01_full_subs.mp4 \
  --expected ../path/to/expected.json \
  --out-dir ../qa-output/EP01 \
  --thumbnails 8

# 安裝後也可用 console script（pip install -e ".[test]" 即有）
tela-video-qa ../path/to/EP01_full_subs.mp4 --expected expected.yaml --json --out-dir qa-output
```

- 預設會在 `--out-dir`（未指定時為目前目錄下 `<影片檔名>_qa/`）寫出 `qa_report.json` 與 `qa_report.html`，終端印出摘要。
- `--json` 時 stdout 只輸出完整 JSON 報告（錯誤仍在 stderr），方便 CI／其他工具解析。
- 若 `--expected` 指向 **Tela delivery manifest** 且省略影片位置參數，CLI 會自動採用 manifest 內 `deliverables.full_subs.path`（找不到時退回 `full_nosubs`／`video.source_path`）。
- 沒有 `--expected` 時仍可跑（只做 L1 技術檢查與資訊性切點偵測；無期望值可比對的項目為 `SKIP`）。

### 2.1 CLI 選項

| 選項 | 說明 |
| --- | --- |
| `video`（位置參數，可省略） | 待驗收成片；若 `--expected` 為 delivery manifest 可省略 |
| `-e, --expected PATH` | 期望規格 JSON／YAML；支援通用 schema、Tela Resolve export timeline、Tela delivery manifest（見 §3） |
| `--json` | stdout 輸出 JSON 報告 |
| `--out-dir DIR` | JSON／HTML 報告輸出目錄 |
| `--thumbnails N` | HTML 縮圖牆張數（預設 8；`0` 關閉） |
| `--subtitles PATH` | **實測**字幕 sidecar（SRT／ASS，對應 spec 的 `observed_subtitles_file`）；與期望字幕檔分開，用於字幕時間／文字對帳 |
| `--subtitles-mode auto\|embedded\|sidecar\|burned_in\|none` | 覆蓋 spec 的字幕來源模式；`sidecar`／`embedded` 強制使用指定來源，不可互相替換 |
| `--cut-detector auto\|scenedetect\|scdet\|framediff` | 場景切點偵測器（預設 `auto`：PySceneDetect → ffmpeg `scdet` → 幀差） |
| `--baseline PATH` | 讀入基線 manifest 比對（L4） |
| `--save-baseline PATH` | 將本次關鍵指標（含可選的每段 VMAF／PSNR）寫成基線 |
| `--reference PATH` | 計算每段 VMAF／PSNR 的參考影片（基線比較未給時，預設用基線 manifest 記錄的參考或上一次渲染影片；參考影片的 SHA-256 會保存並在比較時驗證） |
| `--vlm-review` | 啟用可選 VLM 影子複核（需 API key，見 §6） |
| `--skip-asr` | 停用可選 ASR 台詞對齊 |
| `--fail-on-warn` | CI 嚴格模式：任何 WARN（含 VLM 影子複核低分或錯誤的 WARN）也回傳非 0；預設模式 VLM WARN 不影響退出碼 |
| `--duration-tolerance`／`--cut-tolerance-frames`／`--cut-tolerance-sec`／`--loudness-target`／`--loudness-tolerance`／`--true-peak-max` | 覆蓋 spec 內的對應閾值 |
| `--scdet-threshold`／`--scdet-low-threshold`／`--cut-confirm-ssim-drop`／`--cut-confirm-frame-diff`／`--cut-confirm-local-ratio`／`--frame-diff-threshold`／`--frame-diff-low-threshold` | 覆蓋切點偵測主門檻、近門檻候選複檢門檻、SSIM 降幅／幀差確認門檻與局部對比倍率（預設 10／5／0.03／0.05／3.0／0.2／0.02） |
| `--ffmpeg PATH`／`--ffprobe PATH` | 指定執行檔（預設讀 `TELA_FFMPEG`／`TELA_FFPROBE`，否則找 `PATH`） |
| `--timeout SEC` | 每個 ffmpeg／ffprobe 子程序的逾時秒數（預設 120，必須是有限正數且 ≤ 3600；長片請調高，逾時會依規則判硬失敗）。每段 VMAF／PSNR 比較保留原 180 秒下限，除非明確覆蓋 |

### 2.2 退出碼

| 退出碼 | 意義 |
| --- | --- |
| `0` | 無硬失敗（可能仍有 `WARN`／`SKIP`）；若加 `--fail-on-warn` 則需無 WARN |
| `1` | QA 硬失敗：任一 `FAIL` 檢查（L1／L2／L4 依各自設定，預設皆為硬失敗） |
| `2` | 用法／輸入錯誤：找不到影片、ffprobe 不可用、spec/baseline 格式錯誤、無法寫報告等 |

報告整體狀態：任何硬失敗 → `fail`；無硬失敗但有 `warn` → `warn`；否則 `pass`。分數算法：`100 - 20 × FAIL 數 - 5 × WARN 數`（下限 0；`SKIP` 不扣分，僅供資訊；`config.py` 可調）。**CI 閘門看硬失敗，不看分數。**

## 3. 期望規格（expected spec）

### 3.1 通用最小 schema（JSON 或 YAML）

```json
{
  "schema_version": 1,
  "name": "EP01-full",
  "duration_sec": 6.0,
  "video": {
    "container": "mp4",
    "codec": "h264",
    "width": 320,
    "height": 180,
    "fps": 24,
    "frame_count": 144,
    "has_audio": true,
    "audio_codec": "aac",
    "audio_sample_rate": 48000,
    "audio_channels": 1
  },
  "shots": [
    {"id": "s1", "start_sec": 0.0, "end_sec": 2.0, "transition": "cut"},
    {"id": "s2", "start_sec": 2.0, "end_sec": 4.0, "transition": "cut"},
    {"id": "s3", "start_sec": 4.0, "end_sec": 6.0, "transition": "cut"}
  ],
  "cuts": null,
  "subtitles": [
    {"id": "sub1", "start_sec": 0.5, "end_sec": 1.5, "text": "Hello world"}
  ],
  "subtitles_file": null,
  "observed_subtitles_file": null,
  "subtitles_mode": "auto",
  "audio_events": [
    {"id": "vo1", "kind": "dialogue", "start_sec": 1.0, "end_sec": 2.0, "text": "Hello world"},
    {"id": "bgm", "kind": "music", "start_sec": 0.0, "end_sec": 6.0}
  ],
  "dialogue": [
    {"id": "line1", "start_sec": 1.0, "end_sec": 2.0, "text": "Hello world"}
  ],
  "allowed_black_ranges": [{"start_sec": 0.0, "end_sec": 0.2}],
  "allowed_silence_ranges": [{"start_sec": 0.0, "end_sec": 0.2}],
  "thresholds": {"loudness_target_lufs": -16.0, "loudness_tolerance_lu": 1.0}
}
```

欄位語意（Pydantic 嚴格驗證，`extra="forbid"`，未知欄位會被拒絕）：

| 欄位 | 說明 |
| --- | --- |
| `duration_sec` | 期望總時長（秒）。省略時會由最後一個 shot 的 `end_sec`，或 `video.frame_count / video.fps` 推導 |
| `video` | 期望容器（`mp4`／`mov`／`mkv`…）、編碼、寬高、fps、總幀數、是否有音軌與音訊參數；`has_audio` 預設 `true` |
| `shots[]` | 鏡頭表：`id`、`start_sec`、`end_sec`、`transition`（**這顆鏡頭結束、進入下一顆鏡頭的轉場**）、可選 `transition_sec` |
| `shots[].transition` | `cut`/`hard_cut`/`hard`/`none`（視為硬切，需被場景偵測找到）；`fade`/`dissolve`/`wipe`/`slide`/`zoom`/`custom`（柔轉場，只做 WARN 人工複核，不要求硬切） |
| `cuts[]` | 明確覆蓋切點表（`time_sec`、`transition`、可選 `tolerance_sec`、`id`）；若為 `null`／省略，則由相鄰 `shots` 邊界推導 |
| `subtitles[]` | 期望字幕入出點與文字（`id`、`start_sec`、`end_sec`、`text`） |
| `subtitles_file` | **期望**字幕檔（SRT／ASS，腳本／時間表；相對 spec 檔解析）。只在 `subtitles` 內聯 cues 為空時讀取為期望 cues；不會被當成實測來源。檔案不存在、無法解析或解析出 0 條 cues 時視為錯誤（硬 `FAIL`）。 |
| `observed_subtitles_file` | **實測** sidecar 字幕檔（交付包內的 SRT／ASS，相對 spec 檔解析）；等價於 CLI `--subtitles`（CLI 優先）。與 `subtitles_file` 分離，避免同源自比。 |
| `subtitles_mode` | 先按 mode 決定實測來源：`auto`（預設；有 `observed_subtitles_file` 用它、否則有內嵌字幕軌抽軌、否則 WARN 待人工）；`embedded`（**強制**內嵌字幕軌；無內嵌軌或缺檔即 FAIL，忽略 sidecar）；`sidecar`（**強制** `observed_subtitles_file`；未提供或缺失即 FAIL，不回退內嵌軌）；`burned_in`（燒錄字幕，無法自動 OCR → WARN 人工）；`none`（跳過）。沒有獨立期望 cues 時，只回報指定來源的存在性／解析 cue 數，不做時間對帳；同一檔案同時當期望與實測時不做自比，改為 WARN／僅報告存在性。 |
| `audio_events[]` | 音效／配樂／配音入出點：`id`、`kind`（`dialogue`/`voice`/`music`/`sfx`/`ambient`/`other`）、`start_sec`、`end_sec`、可選 `text`、可選 `onset_sec`（配音起始校準點，預設 `start_sec`） |
| `dialogue[]` | 台詞表（ASR 對齊用；省略時會退回有 `text` 的 `dialogue`/`voice` 音訊事件，再退回 `subtitles` 文字） |
| `allowed_black_ranges[]`／`allowed_silence_ranges[]` | 允許的黑場／靜音區段（例如片頭片尾），落在範圍內者不列警示。完全落在白名單內的區段直接剔除（`actual.allowed_skipped`）；只有部分重疊的區段會被**裁掉重疊部分**，剩下的片段再用 `silence_min_duration_sec`／`black_min_duration_sec` 重新判一次，不足門檻就一併剔除（`actual.allowed_trimmed`）。多個互相重疊或首尾相接的區間會先合併，所以跨兩個白名單窗的一段靜音也能被完整豁免。未宣告任何區間時行為完全不變。詳見 §5 L1 的 `silence` 說明 |
| `thresholds` | 覆蓋 §4 任一閾值（只列要改的欄位即可） |

### 3.2 直接支援既有 Tela Studio 匯出結構

`load_spec()`（`app/qa/spec.py`）會自動辨識並轉成通用 schema：

1. **Tela Resolve export／timeline JSON**（`/api/v1/episodes/{ep}/resolve-export` 回應，或只截取 `timeline` 物件）：
   - 讀 `timeline.fps`、`timeline.total_frames`、`timeline.total_duration_sec`、`timeline.clips[].offset_frames / effective_frames`；
   - 轉成 `shots`（`start = offset_frames / fps`、`end = (offset_frames + effective_frames) / fps`，`transition: cut`）與期望 fps／幀數／總長；`timeline.tracks` 僅記錄備註（tracks 無時間偏移）。
2. **Tela delivery manifest**（`delivery_id`／`video`／`deliverables`）：
   - 讀 `video.expected_duration_sec`（或 `duration_sec`）、`expected_frames`（或 `frame_count`）、`has_audio`、`burned_in`；
   - 交付物路徑優先解析 manifest 同目錄下的 `relative`（驗證解析後仍在交付包內，拒絕絕對路徑與逃出包外的 `..`／symlink），其次才退回舊 `path`；搬移交付包後不會誤讀舊機原路徑。
   - 讀 `deliverables.full_subs.path`（作為建議影片路徑）、`deliverables.srt.path`（設成**期望** `subtitles_file`，不寫內聯 cues，保持 `expected_source=file`；要對帳交付 sidecar 請另給不同路徑的 `--subtitles`／`observed_subtitles_file`，若把 manifest 同一份 SRT 再傳給 `--subtitles` 會觸發同源檢查而只給 `WARN`，不會自比 PASS）；manifest 列出的 SRT 缺失、損壞或空檔時不再 `SKIP`（非燒錄模式為硬 `FAIL`；`burned_in` 模式至少 `WARN` 待人工並註明）；若 manifest 的 `deliverables` 含 `srt` 但解析不出可用路徑（相對路徑非法／無 `path`），也記為字幕來源錯誤（非燒錄模式 `FAIL`、燒錄模式 `WARN`）。manifest 的數值欄位（`expected_frames`／`expected_duration_sec` 等）非有限數（`Infinity`／`NaN`）、型別錯誤、或 `expected_frames`／`frame_count` 超出合理上界（`MAX_SANE_FRAME_COUNT = 10,000,000` 幀，包含超大整數如 400 位數，避免 `OverflowError`）時視為輸入錯誤（CLI 退出碼 `2`），不會 traceback；Resolve export timeline 的 `total_frames`／`offset_frames`／`effective_frames` 也使用同一有界解析；YAML 中超過 Python 整數位數上限的超大整數同樣轉成 `QAError` 而非裸 `ValueError`。
   - `burned_in=true` 時 `subtitles_mode=burned_in`；manifest 沒有每顆鏡頭 offset，因此會加註「無法對帳切點位置，請提供 Resolve export timeline」。
3. **通用 schema**：其餘 JSON／YAML。

## 4. 閾值與 rubric（集中於 `backend/app/qa/config.py`）

`Thresholds`（`app/qa/models.py`）的所有預設值來自 `config.DEFAULT_THRESHOLDS`；可在 spec 的 `thresholds` 區塊或 CLI 覆蓋。

| 閾值（thresholds key） | 預設 | 用途 |
| --- | --- | --- |
| `duration_tolerance_sec` | `0.1` | 總時長容差（秒） |
| `frame_count_tolerance` | `1` | 期望 vs 實際解碼幀數容差 |
| `fps_tolerance` | `0.01` | 幀率容差 |
| `frame_timing_gap_ratio` | `1.5` | 幀間隔 > 1/ fps × 此倍率視為 gap |
| `max_frame_timing_anomalies` | `0` | 允許的時序異常數（預設 0） |
| `cut_tolerance_frames` | `1.0` | 切點預設容差（±1 幀） |
| `cut_tolerance_sec` | `null` | 若設定則覆蓋幀數容差（秒） |
| `scdet_threshold` | `10.0` | ffmpeg `scdet` 主門檻（高於此分數直接視為切點） |
| `scdet_low_threshold` | `5.0` | `scdet` 低門檻：介於低門檻與主門檻之間的候選切點做二次確認（見 §5 L2） |
| `cut_confirm_ssim_drop` | `0.03` | 二次確認時候選本身那一對相鄰幀的最小 SSIM 降幅（`1 - SSIM`） |
| `cut_confirm_frame_diff` | `0.05` | 二次確認時候選本身那一對相鄰幀的最小正規化幀差（0–1）；可排除平移／快速運動 |
| `cut_confirm_local_ratio` | `3.0` | 候選自身變化（SSIM 降幅與幀差）必須高於前後各 5 幀背景下文中位數的倍率；用於排除持續運動 |
| `scenedetect_threshold` | `27.0` | PySceneDetect `ContentDetector` 門檻 |
| `frame_diff_threshold` | `0.2` | 自算幀差主切點門檻（0–1）；低於它但 ≥ 低門檻且 SSIM 降幅足夠的候選亦確認為切點 |
| `frame_diff_low_threshold` | `0.02` | 自算幀差近門檻候選（0–1），需通過 SSIM 降幅二次確認才算切點 |
| `loudness_target_lufs` | `-14.0` | 整合響度目標（LUFS；Tela 專案驗收 expected spec 使用 `-16.0` ±1 LU） |
| `loudness_tolerance_lu` | `1.0` | 響度容差（LU） |
| `true_peak_max_db` | `-1.0` | 最大 true peak（dBTP） |
| `black_min_duration_sec` / `black_pixel_threshold` | `0.5` / `0.1` | `blackdetect` 門檻 |
| `freeze_min_duration_sec` / `freeze_noise` | `0.5` / `0.003` | `freezedetect` 門檻 |
| `silence_min_duration_sec` / `silence_noise_db` | `0.5` / `-40.0` | `silencedetect` 門檻 |
| `hard_fail_black` / `hard_fail_freeze` / `hard_fail_silence` | `true` / `false` / `false` | 黑場硬失敗；凍結與靜音預設 WARN（可改 true 變硬失敗） |
| `subtitle_tolerance_sec` / `subtitle_similarity_threshold` | `0.1` / `0.6` | 字幕入出點容差與文字相似度門檻 |
| `audio_event_tolerance_sec` | `0.15` | 音訊事件可量測邊界容差 |
| `hard_fail_audio_events` | `true` | 音訊事件缺失／越界是否硬失敗 |
| `audio_sync_tolerance_sec` / `audio_sync_window_sec` | `0.1` / `0.5` | 配音起始偏移容差／尋找 onset 的窗口 |
| `dialogue_similarity_threshold` / `dialogue_offset_tolerance_sec` | `0.6` / `0.75` | ASR 句相似度與起始偏移容差；對齊先最大化容差內匹配數、再最大化總匹配數，以時間單調（非交叉）且總距離最小／相似度最高的全域配對為準；整段字幕提前超過句距一半且相鄰句相似、或 ASR 多一段開頭又漏一句時仍選對行；幾乎重疊的對白順序顛倒時，未匹配行若仍有容差內的可信未使用片段會接受；文本只正規化一次並以字元多重集上界／`quick_ratio()` 預篩 |
| `hard_fail_asr` | `false` | ASR 對齊預設只 WARN（可改 true） |
| `vmaf_regression_tolerance` / `psnr_regression_tolerance_db` | `2.0` / `1.0` | 有基線每段數值時的退化容差 |
| `baseline_min_vmaf` / `baseline_min_psnr_db` | `90.0` / `30.0` | 以基線影片為參考計算時的相似度下限 |
| `loudness_regression_tolerance_lu` / `true_peak_regression_tolerance_db` | `1.0` / `1.0` | 基線響度／true peak 退化容差 |
| `duration_regression_tolerance_sec` / `frame_count_regression_tolerance` / `cut_count_regression_tolerance` | `0.1` / `1` / `0` | 基線時長／幀數／切點數退化容差 |
| `baseline_fail_on_regression` | `true` | 基線退化是否硬失敗（false 時降為 WARN） |
| `max_metric_segments` | `8` | 每段 VMAF／PSNR 最多計算段數 |
| `vlm_min_score` | `3.0` | VLM 影子平均分數低於此值時 WARN |

VLM rubric（`config.VLM_RUBRIC`，1–5 分，每個項目）：

1. `visual_quality`：無模糊、色帶、瑕疵、撕裂、壓縮塊。
2. `composition`：構圖與取景合理、主體未被不當裁切。
3. `continuity`：與相鄰段落視覺連貫，無突兀跳接／風格斷裂。
4. `subtitle_legibility`：可見字幕／文字清晰且位於安全區（無字幕時標 N/A 給 4 分）。
5. `unwanted_text_or_artifacts`：無雜散浮水印、重複 UI、拼接縫或不必要疊字。

### 4.1 Tela 專案響度口徑與匯出端正規化

- **專案驗收目標**（`docs/tela-h3-development-plan.md`）：成片整合響度 **-16 LUFS ±1 LU**、
  true peak **≤ -1 dBTP**。Tela 專案的 expected spec 固定寫
  `thresholds.loudness_target_lufs=-16.0`（例如 127.0.0.1 測試用的 `gen10s_expected.json`），
  或用 CLI `--loudness-target -16`；QA 通用預設 `-14.0` 為向後兼容保留，不影響專案口徑。
- **匯出端處理**：`POST /api/v1/renders`／`/shots/{id}/render` 的影片在 job 轉 succeeded
  前，於 `GenerationService.prepare_sidecar()` 完成屏障中由
  `backend/app/audio/mastering.py` 做兩遍 EBU R128 `loudnorm`（影片流 copy、保留時長與幀數、
  同步保留原 sample rate/channels 與自訂 metadata，true peak 留 0.5 dB encoder headroom），
  「已達標／近靜音」判斷使用與 QA L1 相同的 `ebur128=peak=true`，並把
  `status/reason/before/after/loudnorm_input/normalization_type/required_gain_db/attempts`
  寫入 render sidecar 的 `audio_mastering`。`audio=none`、近靜音（≤ -60 LUFS）、所需增益超過
  `max_gain_db`（預設 30 dB）、極短（<0.5 s）與無音軌素材不處理，避免硬拉噪底。
  細節與環境變數（`TELA_AUDIO_TARGET_LUFS` 等）見 [`AUDIO_LOUDNESS_MASTERING.md`](AUDIO_LOUDNESS_MASTERING.md)。
- **驗收方式**：QA L1 `loudness_lufs` 與 `true_peak` 兩項均須 PASS；若失敗先看
  sidecar 的 `audio_mastering` 判斷是「未套用（`disabled`/`skipped`）」或「母帶後仍未達標
  （`error`）」。

## 5. 各層檢查與事件表說明

### L1 技術檢查（check ids）

`container`、`video_stream`（含 codec 比對）、`resolution`、`fps`、`frame_count`、`frame_timing`（gap／duplicate 異常計數與首個時間碼）、`black_frames`、`freeze_frames`、`audio_stream`（存在性＋codec／sample rate／channels）、`duration`、`silence`、`loudness_lufs`、`true_peak`。每列檢查包含 `status`（pass/fail/warn/skip）、`expected`、`actual`、`tolerance`、`timecode`、`message`、`hard_fail`。

- 容器比對會用 ISO-BMFF `major_brand`（如 `qt` 判為 MOV、`isom` 判為 MP4）與 EBML `DocType`（`webm`／`matroska`）細分具體格式；MOV 不會被當成 MP4、WebM 不會被當成 MKV。無法取得品牌／DocType 時只驗證家族並標 `WARN`（`match_level=family_only`）。
- 所有 ffmpeg／ffprobe 媒體子程序都固定使用探針選中的 stream index（`-map 0:{index}`／ffprobe `-select_streams {index}`）：黑場、凍結、切點偵測、縮圖、逐幀查詢都取首個 video 軌；靜音、響度、音訊事件與 A/V sync 都取首個 audio 軌，不會被預設軌選擇（例如第二軌標記 default 或更多聲道）換掉。例外：可選的 PySceneDetect 與 faster-whisper 套件沒有 stream index 參數，會用其自身解碼的預設軌。長片可用 `--timeout` 調高逾時。

- 黑場／凍結／靜音各自列出偵測到的區段（起止秒數與長度），`timecode` 取第一個區段。
- **`silence` 的官方逃生口**：spec 的 `allowed_silence_ranges[]` 讓每段自己宣告可接受的靜音窗（例如片尾最後 1.5 s、換氣的句間空檔），命中的區段在判定前就被剔除，**其餘靜音照樣 WARN**，不是把整項關掉。裁切語意見 §3.1；PASS 與 WARN 兩種結果的 `actual` 都會帶 `allowed_skipped`／`allowed_trimmed` 計數，`message` 也會註明，方便審計到底豁免了幾段。
- 逐 seed 重試的 runner 另見 §7.1 的 `outcome_signature`：靜音這類非硬失敗 WARN 若在每個 seed 上都一模一樣，換 seed 不會變綠，應該改提示詞或開母帶兜底（`TELA_AUDIO_UPWARD_COMPRESSION`，見 `docs/AUDIO_LOUDNESS_MASTERING.md` §3.4）。
- 無音軌時相關檢查為 `FAIL`（若 spec 期望有音軌）或 `SKIP`；spec 可設 `video.has_audio: false` 反過來驗證「不應有音軌」。
- 若 ffmpeg 缺少某些 filter（舊版），該項以 `WARN` 標示工具不可用，不中斷其他檢查；若濾鏡程序已啟動但逾時／非零退出（含只印出部分結果），則丟棄部分輸出並判 `FAIL` 硬失敗。
- 逐幀時間戳查詢（ffprobe `frame=best_effort_timestamp_time`／`pts_time`）逾時或非零退出時，同樣丟棄部分輸出並判 `frame_count`、`frame_timing` 硬 `FAIL`；此時不會拿容器聲明的 `nb_frames` 當成實測幀數（只在 `actual.declared_nb_frames` 作診斷）。無音軌影片在基線比較時，響度／true peak 因無值而為 `SKIP`（不會崩潰）。
- 若流完全沒有時間戳（例如裸 `.h264`），會改用 ffprobe `-count_frames` 單獨統計已解碼幀數：`frame_count` 以該實測值比對（`source=decoded_no_timestamps`），`frame_timing` 以 `WARN` 說明「有 N 幀但沒有 PTS，無法驗證時序」，不再誤報「無可解碼幀」；`duration` 若仍無法取得正容器／流時長則判 `FAIL`（訊息說明缺少可用時長／時間戳）。
- 媒體時長優先取有效的正容器／流時長；容器時長為 0 或缺失時，以「末幀時間 + 幀週期 − 首幀時間」由逐幀時間戳推算（支援單幀與非零起始 PTS，不會把末幀起點當片長）。若仍無有效時長或完全無可解碼幀（含 `-count_frames` 也是 0），`duration`、`frame_count`、`frame_timing` 會顯式硬 `FAIL`。

### L2 結構對帳（events 表）

- `events.cuts`：`detector`、`attempts`、`expected`、`detected`、`near_threshold`、逐條 `rows`（expected/detected 時間碼與幀、offset 秒與幀、tolerance_mode／frames／sec、transition、status、message、detected_confidence／detected_confirmation、matched_via）。**二次確認（issue #59）**：`scdet` 以較低門檻 `scdet_low_threshold` 收集候選，分數達 `scdet_threshold` 者為正式主切點；介於兩者之間的「柔切點」候選（以及 `framediff` 介於 `frame_diff_low_threshold`～`frame_diff_threshold` 的候選）抽取候選本身那一對相鄰幀（frame `N-1 → N`，報告 `confirmation.frame_pair`）與前後各 5 幀（64×36 灰階）計算 SSIM 降幅、幀差與背景中位數；候選自身變化須同時達 `cut_confirm_ssim_drop`、`cut_confirm_frame_diff` 且 ≥ `cut_confirm_local_ratio` × 前後背景中位數，才確認為切點（`confidence=confirmed`、`near_threshold=true`）。這排除持續平移／快速運動（前後都高），也避免借用相鄰幀數值（主切點旁 5–10 分次峰只在需要補救期望切點時使用，**不計入 extra、不計入 `detected`／`cut_count`**；已確認候選若與某個正式主切點在容差內重疊會被視為同一峰而忽略）。確認成功的近門檻候選可補救主門檻漏掉的期望切點並記為 `PASS`（`matched_via=near_threshold_confirmed`），`scene_cuts` 訊息會註明幾個來自近門檻候選；未通過確認的近門檻候選若落在仍缺的期望切點容差內，該列與 `scene_cuts` 記為 `WARN`（訊息標明 near-threshold、待人工複核），不計為 missing 硬失敗；完全沒有候選（真正缺切點）仍為 `FAIL`。確認抽幀子程序本身非零退出／逾時屬 `failed`，依既有規則丟棄部分結果並判硬失敗（不會降成 WARN）。幀容差模式（預設 ±1 幀）以 CFR 幀座標 `round(time×fps)` 比對，避免 `scdet` 六位小數輸出（如 `1.041667`）造成恰差一幀誤報；明確設定 `cut_tolerance_sec` 或 `cuts[].tolerance_sec` 時改按秒比對。缺切點或非期望切點為 `FAIL`；柔轉場列為 `WARN` 並加一個 `transitions` 檢查提醒人工複核。spec 未提供 `shots`／`cuts` 時只回報偵測結果（`scene_cuts` 為 `SKIP`）。有期望切點時偵測程序失敗（回退耗盡）為 `FAIL` 硬失敗；沒有可用的可選偵測器才是 `WARN`。偵測失敗時管線的 `cut_count` 指標記為 `null`（不是 0），基線比較該項為 `SKIP`、存基線不會寫入錯誤的 0。
- `events.subtitles`：`source`（實測來源 sidecar／embedded／none）、`expected_source`（inline／file／none）、`observed_file`、`comparison_performed`、`presence_only`、`rows`（期望／實際時間碼、文字、起訖偏移、文字相似度、status）。`sidecar`／`embedded` 為強制來源，缺失、解析失敗或空檔（0 cues）是硬 `FAIL`（不會被另一種來源替換）；`burned_in` 是 `WARN` 待人工；`none` 是 `SKIP`；`auto` 找不到來源時 `WARN` 待人工（燒錄字幕無法在無 OCR 下自動讀取）。期望 cues 可來自內聯 `subtitles` 或獨立的 `subtitles_file`（manifest 的 SRT 走 `file` 來源）；期望檔為空（0 cues）是硬 `FAIL`，不再被當成沒有期望；若期望與實測指向同一檔案（含 manifest SRT 同時傳給 `--subtitles`）則不做自比，改為 `WARN` 並只報告存在性。
- `events.audio_events`：每條期望音效／配樂／配音事件的實際音訊活動重疊、可量測的起訖邊界與偏移、`start_boundary_verified`／`end_boundary_verified`。若事件區間完全靜音 → `FAIL`（可用 `hard_fail_audio_events=false` 降 WARN）；若為連續混音導致邊界無法隔離，只備註「boundary not isolatable」不判失敗。
- `events.audio_sync`：對每條配音／旁白事件，在期望起始 ±`audio_sync_window_sec` 內用局部 `silencedetect` 找音訊活動起始（onset），輸出 `onset_sec`、`offset_sec`、是否在 ±`audio_sync_tolerance_sec` 內；無活動 → `FAIL`，連續音訊無法隔離 onset → `WARN`。
- `events.asr`：`status`（ok／skipped／error）、`reason`、`model`、`segments`、`rows`（期望／實際台詞、offset、similarity、WER）、`summary`（average_wer、max_abs_offset_sec）。對齊時每條轉寫 segment 只會分配一次；在所有相似度達門檻的候選中優先取時間最接近者（相近時再取相似度高者），所以重複台詞即使其中一句轉寫略有差異也不會互相搶片段或誤報 ±4 秒偏移。`faster-whisper` 未安裝時 `SKIP`；執行失敗為 `WARN`（可選依賴不應讓 QA 崩潰）；`hard_fail_asr=true` 時不符為 `FAIL`，預設只 `WARN`。

### L3 審片報告

- HTML 完全自包含：inline CSS、base64 JPEG 縮圖（`--thumbnails N` 按時間中點抽幀）、無外部連結／腳本。
- JSON 報告不含 base64（僅縮圖時間碼 metadata），方便 CI／機器讀取。
- 問題清單 `issues[]` 由所有非 PASS 的檢查＋事件列（切點、字幕、音訊事件、A/V sync、ASR、基線退化）彙整，含層級、check id、severity、時間碼與訊息。
- 未要求 `--vlm-review` 時 `vlm.status="not_requested"`；要求但無 API key 時 `status="skipped"` 並註明原因。

### L4 回歸基線

```bash
# 1) 產生基線（可加 --reference 一併存每段 VMAF/PSNR）
python -m app.qa render_v1.mp4 --expected expected.json --save-baseline baseline.json --out-dir qa/v1

# 2) 之後比較新渲染（未給 --reference 時，預設用基線記錄的渲染影片作參考）
python -m app.qa render_v2.mp4 --expected expected.json --baseline baseline.json --out-dir qa/v2

# 3) 或用相同參考母帶做每段 VMAF/PSNR 並比較基線數值
python -m app.qa render_v2.mp4 --expected expected.json --baseline baseline.json --reference master.mp4
```

比較項目：`baseline_reference`（參考完整性）、`baseline_duration`、`baseline_frame_count`、`baseline_cut_count`、`baseline_loudness`、`baseline_true_peak`、`baseline_segments`；退化項集中在 `baseline.regressions[]` 與報告問題清單。基線 JSON 包含：`schema_version`、`created_at`、`video`（路徑／sha256／大小）、`reference`（可選，含路徑／sha256／大小）、`metrics`（duration、frame_count、fps、cut_count、integrated_lufs、true_peak_db、score、status 等）、`segments`（每段起訖）與 `segment_metrics`（每段 VMAF／PSNR）。**參考影片完整性與自比防護**：儲存基線時記錄影片與參考影片的 SHA-256；比較時（預設引用基線記錄的舊片或 `--reference` 指定的檔）先驗證檔案摘要，若 CI 原地重渲染覆蓋舊路徑或參考母帶內容改變，`baseline_reference` 會判 `FAIL`（`baseline.regressions` 記 `reference_integrity`），`baseline_segments` 改為 `SKIP`，不會把同一支新片當舊片自比而給 PASS；若 `--reference` 指向與被測影片相同路徑或相同內容，且無法用基線保存的摘要證明它是原片，會以 `reference_integrity.status=self_reference` 拒絕比較（`baseline_reference` `FAIL`、`baseline_segments` `SKIP`），不給自比 PASS；無法驗證摘要（缺 sha256）也標 `WARN`/`SKIP`。基線檔若為空（`metrics` 沒有任何可比數值）或欄位型別錯誤，`load_baseline` 直接視為輸入錯誤（CLI 退出碼 `2`），不會靜默通過。`libvmaf` 不可用時略過 VMAF 並在 `baseline.notes` 註明，只用 PSNR；兩者皆不可用或找不到參考影片時該檢查為 `SKIP`／`WARN`（不是 PASS）。**請保留不可變的參考片**（基線影片／`--reference` 母帶不要原地覆寫；新渲染請另存路徑，也不要把被測影片本身傳給 `--reference`）。

## 6. 可選依賴與 VLM 鉤子

| 功能 | 安裝／環境變數 | 缺失時行為 |
| --- | --- | --- |
| PySceneDetect 切點 | `pip install -e ".[qa]"`（`scenedetect`）；或 `--cut-detector scenedetect` | 自動回退 ffmpeg `scdet`，再回退自算幀差；嘗試紀錄在 `events.cuts.attempts` |
| ASR 對齊 | `pip install -e ".[qa]"`（`faster-whisper`）；`TELA_QA_WHISPER_MODEL`（預設 `base`） | `asr_alignment` 標 `SKIP` 並註明未安裝；不影響其他檢查 |
| VMAF／PSNR | ffmpeg 需帶 `libvmaf`／`psnr` filter | 缺失的指標略過並註明；不崩潰 |
| VLM 影子複核 | `--vlm-review` ＋ `TELA_QA_VLM_API_KEY`（或 `OPENAI_API_KEY`）；可選 `TELA_QA_VLM_BASE_URL`（預設 `https://api.openai.com/v1`）、`TELA_QA_VLM_MODEL`（預設 `gpt-4o-mini`） | 無 key 自動 `SKIP` 並在報告註明；永不硬失敗（shadow only，低分、解析失敗或逾時為 `WARN`）：預設模式不影響退出碼，但加 `--fail-on-warn` 時 WARN 會回傳 `1`；只有明確加 `--vlm-review` 且有 key 才會外送影格 |
| ffmpeg／ffprobe | `TELA_FFMPEG`／`TELA_FFPROBE` 或 `PATH`；或 CLI `--ffmpeg`／`--ffprobe` | 缺少任一時 CLI 回退出碼 2 並給明確錯誤（L1 必須；其餘可選依賴才降級） |

VLM 外送政策：預設不連網；只有使用者明確加 `--vlm-review` 且環境有 key 才會把每段抽樣 JPEG（預設每段 2 張、最多 3 段）送到設定的 OpenAI-compatible `/chat/completions`。回應解析失敗或逾時記為 `WARN`：**預設模式不影響退出碼**（退出碼 0，整體狀態 `warn`），但 `--fail-on-warn` 嚴格模式會把任何 WARN（含 VLM 影子複核）視為 CI 失敗（退出碼 1）；VLM 始終不會是硬 `FAIL`。rubric 與提示詞集中在 `config.VLM_RUBRIC`／`config.VLM_SYSTEM_PROMPT`。

## 7. CI 接入範例

```yaml
# 範例：在既有 backend job 之後或獨立 job 中加入成片驗收
- name: Video QA acceptance
  working-directory: backend
  run: |
    python -m app.qa ../artifacts/EP01_full_subs.mp4 \
      --expected ../artifacts/expected_spec.json \
      --baseline ../artifacts/baseline.json \
      --out-dir ../qa-output/EP01 \
      --json > ../qa-output/EP01/stdout.json

- name: Upload QA report
  if: always()
  uses: actions/upload-artifact@v4
  with:
    name: video-qa-report
    path: qa-output/EP01/
```

- L1／L2（以及 L4 基線退化）任一硬失敗 → 退出碼 `1`，job 失敗；工具／輸入錯誤 → `2`。若只想讓 WARN 也失敗，加 `--fail-on-warn`。
- 建議在 CI 設 `--skip-asr`（避免下載模型）；若 runner 未安裝 ffmpeg，該 job 需先安裝（既有 CI 的 backend job 已安裝 ffmpeg，內含 libvmaf）。
- 若要對 Tela 交付 manifest 驗收，可直接把 manifest 路徑給 `--expected`，省略影片位置。

### 7.1 多 seed runner：相同 WARN 就提前停止（`outcome_signature`）

逐 seed 重跑同一段、取第一個 QA 全綠的 runner，沒辦法分辨「這次是隨機沒中」與
「這條提示詞／系統根本過不了」。實測代價見
`evals/daily-english-pipe/EP003-S03-SILENCE.md` §5.3：七個 seed、**41.5 分鐘 GPU**，
每一個都卡在**同一條** `L1/silence` WARN。

QA 報告因此固定帶一個 `outcome_signature`，是所有非 PASS 檢查的穩定指紋
（只看 `status`＋`layer/check_id`，**不含時間碼、分數與量測值**，所以靜音段落在不同
時間點的兩個 seed 仍算「同一種失敗」）：

```json
"outcome_signature": {
  "digest": "sha256:aa0170d8c890f7c0",
  "tokens": ["warn:L1/silence"],
  "fail_count": 0,
  "warn_count": 1,
  "green": false
}
```

- 全綠的報告 `digest` 是字串 `"green"`、`tokens` 為空。
- 報告讀不到／完全沒有檢查列時 token 是 `error:qa_error`，**不會**被誤判成綠。
- 非綠時 `render_text_summary()`／CLI 文字摘要會多印一行 `Outcome: <digest> [tokens]`。

runner 端用 `app.qa.retry.should_stop_seed_retry()` 決策，不必自己實作比對：

```python
from app.qa.retry import outcome_signature, should_stop_seed_retry

history = []  # 依序存放每個 seed 的 QA 報告（或只存 outcome_signature / digest）
for seed in seeds:
    report = render_and_qa(seed)
    history.append(outcome_signature(report))
    decision = should_stop_seed_retry(history)   # 預設 repeat_threshold=2
    if decision.stop:
        print(decision.message())
        break                                     # 綠了，或換 seed 已無意義
```

| 回傳欄位 | 意義 |
| --- | --- |
| `stop` | 是否停止重試（綠了，或連續重複） |
| `reason` | `green`／`identical_outcome_repeated`／`outcome_changed`／`no_results` |
| `repeats` | 最新這個指紋連續出現幾次 |
| `systematic` | `stop and reason == "identical_outcome_repeated"`，代表是提示詞／系統問題 |
| `digest`／`tokens` | 最新指紋；`message()` 給人看的一句話，`to_dict()` 可直接寫進 attempts 摘要 |

- `repeat_threshold` 預設 `2`（第二個一模一樣的 seed 就是證據），可調高；小於 2 會 `ValueError`。
- 綠的 seed 永遠回 `reason="green"`、`systematic=False`，所以 runner 可以無條件把每次結果餵進去。
- **這不是「接受 WARN」**：判定本身沒放寬。要豁免特定靜音窗請用 spec 的
  `allowed_silence_ranges`（§3.1）；要抬整體噪底請開母帶兜底
  （`TELA_AUDIO_UPWARD_COMPRESSION`，見 `docs/AUDIO_LOUDNESS_MASTERING.md` §3.4）。

### 7.2 連續 2 次失敗 → 配置級診斷（`config_diagnosis`）

主人規則（2026-12-24）：同一鏡/段重試兩次（換 seed 等）仍不過時，不要繼續盲試，要指向上游配置。`app.qa.config_diagnosis.diagnose_config()` 接收 QA 報告＋render sidecar／preset／request／prompt／首幀／嘗試歷史，輸出固定形狀的 `config_suspicion: [{code, severity, area, message, evidence, suggested_fix}]`，並在連續 2 次失敗後標記 `stop_retrying: true` 與 `next_step`（檢查 LoRA／改採樣或換 preset／修幀數解析度／查首幀／查音訊提示詞）。檢查涵蓋 LoRA（檔案/載入/觸發詞/權重/家族）、加速與採樣（steps/sampler/scheduler/shift/cfg/spark/spectral/step_cache/DMAD LoRA+renoise）、幀數 17k+5／寬高 32 倍數／24fps、首幀 data URI/舊圖/人設/refs、音訊靜音/靜音段/提示詞音訊欄位、提示詞 lint（欄位/觸發詞/穩定句/禁詞/`<d>`/多鏡/時間軸）。失敗只算非 ratio 的 QA FAIL：WARN-only 不觸發停止（`stop_reason: warn_only_soft_metric`），ratio 類非硬指標只記在 `soft_nonpass`，unknown/殘缺 attempt 不計失敗；`GET /jobs/{id}/diagnosis` 只累計同 series、同配置指紋的連續失敗（配置改了重新計數）。

- QA 報告固定內嵌 `config_diagnosis`／`config_suspicion`／`stop_retrying`；CLI 可用 `--sidecar`、`--preset-config`、`--prompt-file` 帶入生成端上下文。
- API：`POST /api/v1/qa/diagnose`、`GET /api/v1/jobs/{job_id}/diagnosis`（read scope）。
- 完整檢查表、輸入輸出、限制與測試見 [`CONFIG_DIAGNOSIS.md`](CONFIG_DIAGNOSIS.md)。

## 8. 測試

```bash
cd backend
python -m pytest -q tests/test_qa_*.py
# 或全套
python -m pytest -q
```

- 測試檔案：`test_qa_support.py`（lavfi 合成影片輔助）、`test_qa_technical.py`、`test_qa_structure.py`、`test_qa_spec.py`、`test_qa_report_baseline.py`、`test_qa_cli.py`、`test_qa_robustness.py`（PR #51 複核 P1 迴歸：切點幀容差、強制字幕來源、基線參考摘要、部分輸出失敗）、`test_qa_round2.py`（第二輪 N1 無音軌基線／空基線、N2 顯式參考自比拒絕、N3 逐幀查詢失敗硬 FAIL）、`test_qa_p2.py`（N4 逾時可配置、N5 manifest SRT 缺失／損壞、N6 空字幕、N7 cut_count None、N8 重複台詞、N9 非 UTF-8 spec、多音軌固定 stream、0 時長／單幀／非零 PTS、交付包相對路徑、MOV/MP4 與 WebM/MKV 細分、VLM WARN 與 `--fail-on-warn`）、`test_qa_round3.py`（第三輪 R1 manifest SRT 同源、R2 宣告 SRT 無可用路徑、R3 近似重複台詞、R4 雙視頻軌＋雙音軌全項流映射、R5 timeout 非法值與 VMAF/PSNR 180 秒下限、R6 無時間戳裸流、R7 manifest 非有限數值）、`test_qa_round4.py`（第四輪 S1 整段提前且相鄰句相似的單調對齊、S2 manifest 報告 `expected.subtitles` 計數、S3 manifest 超大 `expected_frames` 上界與 CLI 退出碼 2，以及 PR #56 複核 P2-1 多一段＋漏一句、P2-2 重疊對白反序、P2-5 export timeline 超大整數與 YAML 超大整數、P2-6 正規化次數／預篩）、`test_qa_issue59.py`（issue #59：柔切點近門檻 SSIM 二次確認不再誤報 missing、真缺切點仍 FAIL、近門檻未確認降 WARN、偵測門檻 CLI 可配置、expected spec／baseline UTF-8 BOM 可讀且壞 JSON 仍退 2）、`test_qa_retry.py`（EP003 s3：`outcome_signature` 指紋穩定性、壞報告不誤判為綠、相同 WARN 第二個 seed 即停、不同結果重置計數、綠不算系統性失敗、`repeat_threshold` 驗證、報告內嵌指紋）。
- 全部媒體素材由 `ffmpeg -f lavfi`（`testsrc2`／`testsrc`／`mandelbrot`／`sine`／`anullsrc` 等）現場合成，**不依賴外部素材**；每段 2–6 秒、`ultrafast` 編碼，整套約 15–20 秒。
- 沒有 ffmpeg／ffprobe 的環境，所有需要真實媒體的測試以 `@real_ffmpeg`（`pytest.mark.skipif`）跳過；純邏輯測試（schema 驗證、文字相似度／WER、SRT／ASS 解析、spec adapter、CLI 錯誤路徑）仍會執行。
- 測試不需要 `scenedetect`、`faster-whisper`、VLM API key 或網路；VLM 以注入 fake reviewer 測試，ASR 以注入 fake transcriber 測試。

## 9. 已知限制

- **燒錄字幕**：無 OCR，無法讀取畫面內燒錄字幕；`burned_in` 模式或沒有內嵌字幕軌／sidecar 時標 `WARN` 待人工（若交付 manifest 顯示 `burned_in` 亦同）。強制模式（`sidecar`／`embedded`）缺失來源為 `FAIL`，不會回退或替換成另一種來源。
- **音訊事件入出點**：只有在事件邊界旁存在靜音時才能量測；連續混音（例如整段背景音樂）只驗證事件區間內有音訊能量，邊界標「not isolatable」不判失敗。
- **A/V sync**：以期望配音起始附近首個音訊活動點作粗檢（預設 ±0.1 s），不是脣形同步分析器；連續音訊或環境音會讓 onset 無法隔離而標 `WARN`。
- **ASR**：需 `faster-whisper`；未安裝即 `SKIP`。預設只 `WARN`（`hard_fail_asr=true` 才硬失敗）；WER 為詞／字級編輯距離近似值。
- **VLM 複核**：僅影子建議，永不作為硬門檻（WARN，不是 FAIL）；預設模式不影響退出碼，`--fail-on-warn` 嚴格模式會讓任何 WARN（含 VLM）回傳非 0；外送需明確 `--vlm-review` 與 API key；沒有實作 provider 白名單／預算控制（與 backend `app/providers` 的正式路由分開，屬 CLI 審片輔助）。
- **轉場**：自動偵測只驗證硬切；fade／dissolve／wipe 等柔轉場列 `WARN` 待人工。
- **基線 VMAF／PSNR 與參考片**：需要參考影片與 ffmpeg `libvmaf`／`psnr` filter；VMAF 計算對長片較慢，每段最多 `max_metric_segments`（預設 8）段，超出時改等分取樣；解析度不同時參考影片會縮放到當前影片尺寸再比對。基線/參考影片請保存為不可變檔案（每次渲染用新路徑），否則內容一變就會被 SHA-256 檢查判為基線失效；`libvmaf`／`psnr` 已啟動但程序失敗（逾時／非零退出）時不接受部分分數，該段記為指標失敗而非 PASS。
- **`allowed_silence_ranges` 要人工宣告**：白名單是 spec 作者的責任，QA 不會自己推斷哪段靜音「本來就該有」；宣告過寬就等於把該窗的靜音檢查關掉（報告會記 `allowed_skipped`／`allowed_trimmed` 供審計）。
- **`outcome_signature` 只看檢查集合**：同一條 WARN 在不同時間點視為同一種失敗（這正是用來判系統性問題的前提），所以它不能用來偵測「同一項檢查但嚴重程度逐漸惡化」；需要量化趨勢請用 L4 基線。
- **程序失敗與部分輸出**：ffmpeg 濾鏡或 ffprobe 逐幀查詢程序一旦啟動但逾時／非零退出，即使已印出部分切點、黑場、靜音、分數或時間戳，也會丟棄部分結果並回報錯誤；可選濾鏡本身不存在才算 `unavailable`（可降級 WARN），已啟動的必檢任務（含逐幀查詢的 `frame_count`／`frame_timing`）在回退耗盡後為硬失敗（非 0 退出碼）。
- **逾時與長片**：所有子程序逾時預設 120 秒，可用 CLI `--timeout SEC` 調高（需為有限正數且 ≤ 3600，逾時屬硬失敗）；VMAF／PSNR 比較預設不少於 180 秒；4K 長片的 `freezedetect`／逐幀查詢可能較慢，正式長片驗收請提高逾時或分段驗收。
- **串流選擇例外**：PySceneDetect 與 faster-whisper 沒有 stream index 參數，會用其自身解碼的預設軌；其餘 ffmpeg／ffprobe 路徑（黑場、凍結、scdet、幀差、縮圖、逐幀查詢、靜音、響度、音訊事件、A/V sync、字幕抽軌）都固定用探針首軌。
- **輸入編碼**：expected spec／baseline 必須是 UTF-8（**接受 UTF-8 BOM**，以 `utf-8-sig` 讀取，兼容 PowerShell 5.1 預設寫出的 BOM）；非 UTF-8 檔案、帶 BOM 的非法 JSON、空基線或錯誤型別基線都會以輸入錯誤（退出碼 2）結束，不會 traceback 或靜默通過。
- **亮度突變**：同一鏡頭內的亮度／曝光突變（例如開燈、閃光、自動曝光跳變）在畫面變化上與柔切點相似，可能被 `scdet` 主門檻或近門檻二次確認當成切點；主門檻原本就會接受高分閃光，近門檻確認以局部對比與幀差降低誤判，但無法完全區分。遇到此類素材請人工複核或調高 `scdet_threshold`／`cut_confirm_*` 門檻。
- **時間碼**：報告統一使用 `HH:MM:SS.mmm`；切點幀數僅由偵測 fps 換算，不處理 drop-frame timecode 或 VFR 變動幀率剪輯（VFR 會被 `frame_timing` 判異常，需在 spec 調整或視為已知限制）。
- **Windows 路徑**：與 repo 其他工具一致，Windows 執行時暫存與輸出請放 `<tela-root>`（例如 `--out-dir <tela-root>\qa\EP01`），不要輸出到 `C:`。
- 本工具是**成片驗收**，不取代 Q0–Q3 人工審核關卡，也不改動 delivery gates / reviews 流程；報告與基線可作為交付前／CI 的自動化品質閘門與回歸證據。
