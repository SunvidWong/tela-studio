# 長視頻分窗提示詞與成片內嵌元數據（P1-2 / P1-7）

本文件說明 Tela Studio 針對「長視頻分窗口」與「生成參數隨成片走」兩個學習落地項目的實作。
兩者都是依 `REPORT.md` 的事實與思路**獨立重寫**：沒有複製上游 `FX-FeiHou/H3-tela-Studio` 的程式碼、文案、圖片或字型（該倉無 LICENSE）。
程式位於：

- `backend/app/pipeline/windowing.py`（分窗規劃、提示詞拆分、預檢、合併裁尾/音訊提示、外部 LLM 改寫工單）
- `backend/app/delivery/embedded_metadata.py`（MP4 `comment` JSON、PNG `iTXt` 純 Python 寫入/讀回）
- 測試：`backend/tests/test_pipeline_windowing.py`、`backend/tests/test_delivery_embedded_metadata.py`

> 這兩支模組目前**只新增檔案**，沒有改動 engine / generation / main / audio / mastering / jobs / scheduler / mcp_server / rest_specs / config / tela-presets 或既有文件；因此與 OPEN 的 PR #61 / #62 沒有檔案重疊（delivery 既有流程也未改，詳見 §4）。

---

## 1. P1-2 長視頻分窗（`app.pipeline.windowing`）

### 1.1 窗口幾何規則

依據 REPORT.md 的引擎事實：

- FPS 預設 24；
- 窗口幀數與重疊幀數都必須是 `17n + 5`（本模組合法幀數下限 22；預設重疊 39）；
- 步長 = `(window_frames - overlap)` 向下取 17 的倍數（兩者都是 `17n+5` 時，差值本來就是 17 的倍數）；
- 預設窗口預設值：`141 / 243 / 362 / 481` 幀；
- **最後一個窗口貼齊成片結尾**：`last_start = total_frames - window_frames`，不從下一個固定步長重新開始；
- 若 `total_frames <= window_frames`，只規劃單一窗口 `[0, total_frames)`。

`plan_windows(total_frames, window_frames, overlap=39, fps=24) -> tuple[WindowPlan, ...]` 回傳 1-based 的 `WindowPlan`。每個 `WindowPlan` 同時給出兩種時間座標：

| 欄位 | 意義 |
|---|---|
| `start_frame` / `end_frame` | 這個窗口在**成片全域時間軸**上的生成區間 `[start, end)`（半開） |
| `frames` | 生成窗口長度（`end - start`） |
| `effective_start_frame` / `effective_end_frame` | 這個窗口對成片**新貢獻**的範圍：第 1 窗是整段，之後每窗從上一窗結尾到本窗結尾 |
| `effective_frames` | 新內容幀數；所有窗口的 effective 範圍剛好無縫鋪滿 `[0, total_frames)` |
| `effective_start_local_frame` / `continuation_head_frames` | 本窗開頭重播上一窗結尾的重疊幀數（合併時要剪掉的前段） |
| `start_sec` / `end_sec` / `duration_sec` / `effective_*_sec` | 對應秒數（÷ `fps`） |
| `to_dict()` | 可直接塞進 API/審核 JSON |

例：`total_frames=600, window=243, overlap=39`：

| 窗口 | 生成區間幀 | 新內容幀 | 延續開頭幀 |
|---:|---|---|---:|
| 1 | 0–243 | 0–243 | 0 |
| 2 | 204–447 | 243–447 | 39 |
| 3 | 357–600（貼尾） | 447–600 | 90 |

邊界驗證：`is_valid_frame_count()`；`plan_windows` 對非法幀數、非法重疊、`window <= overlap`、`total <= 0`、`fps <= 0` 都會丟 `ValueError`；`_validate_plan_sequence` 會檢查 `WindowPlan` 編號連續、effective 區間與上一窗相接、最後結束於 `total_frames`。

### 1.2 提示詞格式（可設定 section schema）

內建兩套 schema，也會自動偵測：

- **H3 六段式** `H3_SCHEMA`：`subject_definitions`、`summary`、`retention_analysis`、`detailed_description`、`overall_soundscape`、`non_diegetic_music`（鏡頭段 = `detailed_description`，摘要段 = `summary`）。
- **本地 pipeline 三欄式** `PIPELINE_SCHEMA`（現有 `production/prompt_writer.py` / Q0 使用的格式）：`integrated_multimodal_description`、`overall_soundscape`、`non_diegetic_music`（鏡頭段 = `integrated_multimodal_description`，無 summary）。
- 自訂：`SectionSpec(name, aliases, required)` 序列，或直接傳 `PromptSchema`。段名比對會正規化大小寫、空白、連字號、底線，並容忍 `label: 內容`、`label：內容`、`**label**:`、`## label`、單獨一行 `label` 等寫法；內容可寫在冒號後或下一行直到下一個段名。
- 解析失敗有結構化 `PromptFormatError(code, message, details)`：`empty_prompt`、`unrecognized_prompt_format`、`no_sections`、`duplicate_section`、`incomplete_prompt`、`no_shots` 等。

`parse_prompt_sections(prompt_text, schema=None, section_specs=None) -> ParsedPrompt` 保留原段名標籤與順序；`section_problems(parsed)` 回傳缺少/空白的必要段落問題。

### 1.3 鏡頭時間解析與分窗歸屬

`parse_shots(shot_section_body, total_frames, fps=24, ...)` 在鏡頭段中找 `[Shot n]`（`n >= 1`；`[Shot 0]` 保留給第 2 段起的延續句，來源提示詞若出現 `[Shot 0]` 會報 `reserved_shot_zero`），支援三種寫法：

1. **區間**：`3.00–4.50 秒`、`0-4s`、`4.0 to 8.5 seconds`（破折號可用 `-`、`–`、`—`、`~`、`至`）；
2. **起始時刻**：`At 00:04.200`（也可省略 `At`）；結束時間取自下一個鏡頭的開始，沒有下一個就取時間軸結尾；
3. **完全不寫時間**：依文件順序平均分配到整條時間軸 `i * total_sec / n` ～ `(i+1) * total_sec / n`。

解析後提供每鏡頭的 `index`、`order`、`start_sec`/`end_sec`、`start_frame`/`end_frame`、清理掉開頭時間字串的 `body`，以及可解析出的 `dialogues`（`<d>...</d>`、`「...」`、`“...”`、`says "..."`，可用 `dialogue_patterns` 自訂）。重複鏡頭編號、結束早於開始、超出時間軸等會報結構化錯誤。

**歸屬規則（核心）**：每個鏡頭只依其**開始時間**（換算成全域起始幀）放進唯一一個窗口——該窗口的 `[effective_start_frame, effective_end_frame)` 區間包含這個起始幀。重疊區 `[window.start, prev_window.end)` 內的鏡頭屬於前一窗，不會在下一窗重播；正好落在 `effective_start_frame` 的鏡頭屬於新的一窗。

### 1.4 `split_prompt_windows`

```python
segments = split_prompt_windows(
    prompt_text,
    total_frames,
    243,                 # 或 WindowPlan / Sequence[WindowPlan]，可加 overlap=
    fps=24,
    schema=None,         # "h3" / "pipeline" / PromptSchema；None 自動偵測
    section_specs=None,  # 自訂段名
    shot_header_re=None, dialogue_patterns=None,
)
```

輸出 `list[str]`，長度等於窗口數，每段都是**完整且段落順序一致的同一 schema**：

- **靜態段**（角色定義、retention analysis、音效、配樂等）逐字沿用；
- **summary**（若 schema 有）：在原文前加一句本段註記，例如
  `本段僅呈現鏡頭 Shot 4（窗口 2/3，成片全域 10.13–18.63 秒）。` 或
  `本段沒有新鏡頭，只延續上一段畫面（窗口 2/3）。`；
- **鏡頭段**：只列本窗新鏡頭。時間軸改寫成**窗口內本地秒數**（從 `0.00` 開始、結束不超過窗口長度 `window.frames / fps`；超過窗口結尾的鏡頭在此截到窗口長度；`body` 保留原文，不重複台詞）；
- **第 2 段起**：鏡頭段第一行固定為本模組自寫的延續句（語意同「[Shot 0] 0.00–C 秒，接續上一段同一鏡頭、不加新動作、無人說話」，文字非照抄上游）：

  ```
  [Shot 0] 0.00–10.12 秒：承接上一段結尾的同一鏡頭直接延續，開頭不新增動作，也沒有人說話。
  ```

  `C` 是該窗口的生成窗口秒數；可用 `continuation_style="en"` 取得英文等義句。第 1 段不得出現 `[Shot 0]`。
- **沒有新鏡頭的窗口**：第 2 段起保留延續句，再加一句「本段沒有新鏡頭；整段維持當前鏡頭與畫面，不要切換鏡頭，也不要新增動作或台詞。」第 1 段若無鏡頭也會給「維持目前畫面」指令；
- 同一句台詞只出現在它所屬鏡頭的段落一次（鏡頭只放一段，台詞自然不重複）。

輔助函式：`continuation_line(duration_sec, style="zh"|"en")`、`no_new_shot_line(first_segment=...)`、`join_prompt_segments(segments)`（以單獨一行 `||` 連接）、`split_prompt_segments(blob)`（解析外部 LLM 的 `||` 分段）。

### 1.5 分鏡結構直接輸入

`storyboard_prompt(beats, total_frames, fps=24, ...)` 把 `pipeline.models.Beat`（或同欄位 dict / 物件：`order`、`start_frame`、`end_frame`、`action_camera_zh`、`dialogue_en`、`speaker`、`translation_zh`、`characters`）轉成完整六段式提示詞（對白以 `<d>speaker: ...</d>` 表示並保留繁中釋義）；`split_storyboard_windows(beats, windows, total_frames=None, fps=24, ...)` 再共用 `split_prompt_windows` 的分窗契約。`total_frames` 省略時取所有 beat 的最大 `end_frame`。

### 1.6 預檢：`contract_checks` 與 `validate_segments_count`

```python
report = contract_checks(
    segments,                 # list[str] 或含 `||` 的字串
    windows,                  # WindowPlan 序列 / 窗口幀數
    source_prompt=original,   # 可選：比對原提示詞鏡頭/台詞不遺漏
    fps=24,
)
assert report.ok
```

`ContractReport` 含 `ok`、`problems`（人類可讀問題列表）、`shot_segments`（鏡頭 → 所在段）、`dialogue_segments`（台詞 → 出現段）、`to_dict()`。檢查項目：

1. 段數 = 窗口數，且每段非空；
2. 每段可解析且 schema 一致、必要段落齊全且非空；
3. 每個 `[Shot n]`（n>=1）在全部段落只出現一次，段內不重複、本地時間遞增且不超過窗口長度；
4. 第 1 段不得有 `[Shot 0]`；第 2 段起鏡頭段第一行必須是 `[Shot 0] 0.00–{窗口秒數} 秒`（或英文句式）延續句，且只能有一個、起點 0.00；
5. 每句台詞在所有段落只出現一次（段內重複也會列問題）；
6. schema 有 summary 時，summary 需提到 Shot / 鏡頭；
7. 提供 `source_prompt` 時：不漏鏡頭、不多鏡頭、每鏡頭確實落在其開始時間所屬窗口、來源台詞不遺漏也不重複。

`validate_segments_count(segments_or_text, windows)` 是較輕量的段數/空段檢查，回傳問題列表。

### 1.7 外部 LLM 改寫工單

`build_window_rewrite_template(total_frames, windows, *, fps=24, overlap=39, schema=None, section_specs=None, source_prompt=None, continuation_style="zh") -> str` 產生可直接貼給外部 LLM 的工單，包含：

- 本次窗口時間表（生成窗口幀/秒、新內容全域幀/秒、延續開頭幀；來源提示詞可解析時附「本窗新鏡頭 Shot …」）；
- 硬規則：輸出段數必須等於窗口數並以 `||` 分隔、每段完整六段式且段名順序一致、每鏡頭只放一個窗口且依開始時間落在新內容區間、新內容不足 2 秒最多一個鏡頭、第 2 段起固定延續句、不重播舊鏡頭、台詞只出現一次、本地時間從 0.00 起且不超過窗口長度、靜態段原文沿用、summary 註記、沒有新鏡頭時的寫法、不發明新角色/台詞/鏡頭；
- 原始提示詞與輸出前自檢清單。

文字全部由本專案自行撰寫。

### 1.8 合併裁尾與音訊提示：`merge_keeps_plan`

```python
merge = merge_keeps_plan(
    windows,                         # WindowPlan 序列或窗口幀數（需 total_frames）
    total_frames=None,
    target_frames_per_window=None,   # 實際每段生成幀數，預設 window.frames
    audio_present=None,              # 每段是否有聲
    pad_missing_audio=False,
)
```

每個 `WindowKeep` 回傳：

| 欄位 | 意義 |
|---|---|
| `rendered_frames` | 該段實際渲染幀數（`target_frames_per_window`） |
| `trim_head_frames` | 開頭要剪掉的延續重疊幀數（`local_keep_start_frame`） |
| `keep_frames` | 進入成片的幀數（該窗 effective 新內容） |
| `trim_tail_frames` | 結尾要剪掉的幀數（例如引擎往上取到合法 `17n+5` 多出的尾巴） |
| `pad_frames` | 該段不足時要補的幀數（保持時間軸對齊） |
| `audio_present` / `needs_silence_pad` | 該段有無聲、是否需要補靜音 |

整體 `MergeKeepsPlan` 提供 `keeps`、`trim_heads`、`trim_tails`、`kept_frames`、`padded_frames`、`output_frames`、`all_audio`、`include_audio`、`audio_present`、`needs_silence_pad`、`to_dict()`。音訊政策預設遵循「**全部段都有聲音才帶聲音**」：只要有一段無聲，`all_audio=False`、`include_audio=False`；若呼叫端選擇 `pad_missing_audio=True` 且是部分有聲，才 `include_audio=True` 並對無聲段標記 `needs_silence_pad`。

---

## 2. P1-7 成片內嵌元數據（`app.delivery.embedded_metadata`）

設計原則：`.sidecar.json` 仍是結構化主檔；內嵌只是隨檔案搬走的副本。讀回時可先讀內嵌、失敗或不存在再退回 sidecar。

### 2.1 MP4 `comment` JSON

- 信封格式（compact JSON、UTF-8、不轉義中文）：

  ```json
  {"schema":"tela-studio.embedded/v1","data":{ ...呼叫端 metadata... }}
  ```

  常數：`EMBEDDED_SCHEMA_ID = "tela-studio.embedded/v1"`。
- 安全/大小防護：`serialize_metadata_comment(metadata, max_bytes=16384)` 會遞迴檢查 key 名稱（password / secret / token / api_key / authorization / cookie / session / private_key 等組合）與可疑值（Bearer token、私鑰區塊、`sk-`/`ghp_`/`xoxb-`/`AKIA` 等），命中丟 `MetadataError(code="secret_detected", fields=[...])`；JSON 不可序列化/NaN 丟 `invalid_metadata`；超過上限丟 `metadata_too_large`（附 `size_bytes`/`limit_bytes`）。`build_metadata_envelope()`、`find_secret_fields()`、`assert_no_secrets()` 可單獨使用。
- 寫入：

  ```python
  write_mp4_metadata(src_mp4, dst_mp4, metadata,
                     keep_existing=True, timeout=120.0,
                     ffmpeg_bin=None, max_bytes=16384) -> dict
  ```

  使用 list argv（不經 shell）：`ffmpeg -hide_banner -nostdin -y -i SRC -map 0 -map_metadata 0 -c copy -movflags +faststart -metadata comment=<JSON> DST`。`-map 0` + `-c copy` 複製所有 stream 不重編碼；`-map_metadata 0` 保留原標題/作者等其他 tag 與 stream metadata（`keep_existing=False` 時改用 `-map_metadata -1` 後只寫本專案 comment）；`+faststart` 把 moov 前移。**先寫到目標同目錄的暫存檔再 `os.replace`**，所以 `src_mp4 == dst_mp4` 原地更新也安全，失敗會清掉暫存檔。找不到 ffmpeg 丟 `MetadataError("ffmpeg_unavailable")`；逾時 `ffmpeg_timeout`；退出碼非 0 `ffmpeg_failed`（附 stderr tail）。純 argv 建構器 `build_mp4_metadata_command(...)` 可在沒有 ffmpeg 的環境單獨測試。
- 讀回：

  ```python
  result = read_mp4_metadata(path, ffprobe_bin=None)
  # Mp4MetadataResult: present, recognized, raw, data, schema, reason, to_dict()
  ```

  ffprobe argv：`ffprobe -v error -show_entries format_tags=comment -of json PATH`（`build_ffprobe_comment_command`）。回傳：
  - 沒有 comment：`present=False, recognized=False, raw=None, reason="absent"`；
  - comment 不是 JSON：`present=True, recognized=False, raw=<原文>, reason="not_json"`；
  - JSON 但不是本專案 schema：`raw` 保留、`reason="not_project_json"`；
  - schema 版本不同：`reason="unsupported_schema"`；`data` 不是物件：`reason="invalid_payload"`；
  - 本專案信封：`recognized=True, data={...}, schema=EMBEDDED_SCHEMA_ID`。
  - 檔案不存在 `source_missing`；找不到 ffprobe `ffprobe_unavailable`；ffprobe 失敗 `ffprobe_failed`；輸出非 JSON `ffprobe_parse_failed`。
- `parse_metadata_comment(comment)` 是純函式，方便在沒有 ffprobe 時解析已拿到的字串。

### 2.2 PNG `iTXt`（純 Python、無 Pillow）

- 寫入：

  ```python
  write_png_itxt(src_png, dst_png, key, text,
                 replace=True, max_text_bytes=65536) -> dict
  ```

  流程：驗證 PNG 8-byte signature → 逐個 chunk 解析並驗證 CRC32、長度、IEND 必須存在且不能有尾隨資料 → 原樣保留其他 chunk 的原始位元組（**不重新壓縮、不改 IDAT**）→ 在 `IEND` 前插入一個未壓縮的 `iTXt` chunk（keyword、compression flag=0、compression method=0、language tag 空字串、translated keyword 空字串、UTF-8 text，CRC 用 `zlib.crc32(type+data)`）→ 寫同目錄暫存檔後 `os.replace`（同路徑安全）。
  - 同 key 已存在時：預設 `replace=True` 會移除舊的同 key `iTXt`、插入新 chunk（回傳 `replaced=True`）；`replace=False` 丟 `duplicate_key`。其他 key 的 `iTXt` 與所有非 iTXt chunk 原樣保留。
  - 限制：keyword 必須是 1–79 個可列印 ASCII（`0x20–0x7E`），不可有前後空白或連續空白、不可含非 ASCII/NUL → `invalid_keyword`；text 必須是 `str` 且 UTF-8 編碼後 ≤ `max_text_bytes`（預設 64 KiB）→ `invalid_text` / `png_text_too_large`。
- 讀回：

  ```python
  read_png_itxt(path, key) -> str | None       # 不存在回 None
  read_png_all_itxt(path) -> list[PngTextEntry] # keyword, text, compressed, language_tag, translated_keyword
  read_png_itxt_map(path) -> dict[str, str]
  ```

  支援未壓縮（flag=0）與 zlib 壓縮（flag=1、method=0）的 `iTXt`；其他 flag/method 丟 `unsupported_itxt_compression`。錯誤碼：非 PNG `not_png`、截斷 `png_truncated`、CRC 不符 `png_crc_mismatch`、IEND 非空 `png_invalid_iend`、IEND 後有資料 `png_trailing_data`、iTXt 結構壞 `png_invalid_itxt`、非 UTF-8 `png_invalid_utf8`、壓縮內容壞 `png_invalid_compressed_text`、檔案不存在 `source_missing`。
- `encode_png_itxt_chunk(key, text, max_text_bytes=...)` 可單獨產生完整 iTXt chunk bytes。

### 2.3 相容性與限制

- MP4：`comment` 是容器層通用 tag；任何播放器/剪輯軟體不受影響。某些工具（例如會重寫容器的轉檔/剪輯流程）可能清掉 comment，因此 sidecar 仍是主檔。`-map 0` 會保留所有現有 stream；若來源有資料流/字幕也能複製（stream copy 不支援某些奇異 codec 組合時 ffmpeg 會報錯，屬結構化 `ffmpeg_failed`）。寫入後檔案大小可能因 `+faststart` 重排而改變，但影音封包不變（測試以每條 stream 的 packet md5 驗證）。
- PNG：只插入不壓縮 iTXt，純標準庫；不支援 APNG 動畫控制 chunk 的特殊處理（但其他 chunk 原樣保留）。zlib 壓縮讀取支援，寫入一律未壓縮以便外部工具直接掃到文字。
- 兩者都不寫 `C:`（路徑由呼叫端給定；暫存檔放在目標檔同目錄），測試全部在 `tmp_path` 內、tiny ffmpeg 檔以 lavfi 產生、不發網路/不碰 GPU。

---

## 3. 測試與驗證

- `backend/tests/test_pipeline_windowing.py`：窗口規劃（presets、步長為 17 倍數、末窗貼尾、effective 區間連續、單窗、非法輸入）、三種時間格式、平均分配、重疊區/邊界鏡頭歸屬、段數=窗口數、每段完整六段式、第 2 段延續句、無鏡頭窗口延續句、summary 標註、靜態段沿用、台詞只出現一次、三個 schema（H3 六段、本地三欄、自訂）、`split_storyboard_windows`（`Beat` 模型 + dict）、`contract_checks` 正向與各種反向（段數錯、鏡頭重複/遺漏、台詞重複、缺延續句、第 1 段出現 Shot 0、summary 未提鏡頭、缺段、本地超時、缺時間）、`validate_segments_count`、改寫工單內容、`merge_keeps_plan` keeps/裁頭/裁尾/補幀/audio 政策。
- `backend/tests/test_delivery_embedded_metadata.py`：PNG 寫入/讀回（ASCII、中文、emoji、多 key、覆蓋/拒絕重複、IDAT 與其他 chunk 位元組不變、CRC/簽名/截斷/尾隨資料/非 PNG/關鍵字/text 限制/壓縮 iTXt/不支援 flag/壞 UTF-8、同路徑原子替換）；MP4 純邏輯（序列化、信封、解析外來 comment、大小與 secrets 防護、argv 建構、缺 binary 的結構化錯誤、暫存清理）；有 ffmpeg 時真跑 1 秒小 mp4（寫 comment、ffprobe 讀回、保留 title/artist、`comment` 被替換、串流複製不重編碼、每條 stream packet md5 不變、原地覆寫、`keep_existing=False` 清除舊 tag、無 comment 容忍）。沒有 ffmpeg/ffprobe 的機器只會 skip 兩個真跑測試，其餘仍必過。

實際驗證指令與結果見 PR 描述與 `worker_done` 回報（`ruff check .`、`compileall`、backend 完整 pytest 連跑兩次）。

---

## 4. 與現有流程接線狀態與待整合點

**目前狀態：模組與測試已完成，delivery 既有流程未改。**

原因：`delivery.assemble` 在 ffmpeg 執行後立刻以輸出檔計算 sha256 / size、寫入 artifact / manifest / checksum，之後 `deliver` 還會再複製檔案、燒字幕、算 checksum 與 audit；若在既有流程直接插寫入 metadata，會改變輸出檔位元組，需要同步調整雜湊時機與所有既有 delivery 測試（含使用 fake runner 與 placeholder 的測試）。本任務要求不破壞既有 delivery tests、且不改核心大檔，因此先提供 helper，不強行預設開啟。

建議後續接線步驟：

1. **pipeline / prompt**：在分鏡轉長片提示詞（`production/prompt_writer.py` 或 Prompt Workshop 匯出）之後呼叫 `plan_windows(total_frames, window_frames)`；若窗口數 > 1，呼叫 `split_prompt_windows`（本地三欄用 `schema="pipeline"`，H3 六段用預設）並用 `contract_checks(..., source_prompt=原提示詞)` 做提交前預檢；需要外部 LLM 改寫時呼叫 `build_window_rewrite_template`。若 worker A 的 `engine/tela_frames.py` 同批合併，可用其 `plan_windows` 產生的幀數規則對照，本模組的 `WindowPlan`/`is_valid_frame_count` 契約與之相同（皆為 `17n+5`、重疊 39、末窗貼尾、步長 17 倍數），不依賴該分支即可運作。
2. **generation / merge**：送出每個窗口前用 `merge_keeps_plan` 計算每段要保留的 `keep_frames`、裁頭 `trim_head_frames`、裁尾 `trim_tail_frames` 與 `audio_present`；合併時依 `all_audio` 決定是否帶音軌（或 `pad_missing_audio=True` 對無聲段補靜音）。合併可沿用 `delivery/assemble.py` 的 concat 骨架。
3. **delivery 寫入內嵌 metadata**：在 `assemble` 成功產出 `final_output` 後、計算 `sha256`/`media_summary` 之前，若環境變數/設定（例如 `TELA_EMBED_METADATA=1`）開啟，呼叫 `write_mp4_metadata(final_output, final_output, payload)`，payload 放 job_id、cut_id、cut_version、series/episode、prompt 摘要、audio_policy、expected_frames、expected_duration_sec、時間戳（避免任何密鑰類欄位）；再重算 sha256/size。`deliver` 產出的 `full_subs` / `full_nosubs` 若也要帶 metadata，應在燒字幕/複製後以暫存檔方式寫入再計算 checksum。PNG 輸出（若有封面/縮圖）可用 `write_png_itxt(path, path, DEFAULT_PNG_KEY, json.dumps(payload, ensure_ascii=False))`。
4. **讀回**：QA / reviews / API 讀成片參數時先試 `read_mp4_metadata` / `read_png_itxt`，`recognized=False` 或錯誤時退回 `.sidecar.json`；永不因缺少 metadata 讓原流程失敗。
5. **Windows 真機注意**：Windows 路徑可能是中文（`<tela-root>`），ffmpeg/ffprobe 以 list argv 傳 Unicode 路徑通常可用，但仍需在 Windows 真機用含中文/空白路徑實測；`ffmpeg_bin`/`ffprobe_bin` 可由 `TELA_FFMPEG` / `TELA_FFPROBE` 指定。檔案鎖定時 `os.replace` 可能失敗，需在上層轉成可讀錯誤。本次只在 macOS 驗證（ffmpeg 9.0.1 真跑），Windows 真機尚未驗證。

---

## 5. 與 PR #61 / #62 的關係

本工作只新增：

- `backend/app/pipeline/windowing.py`
- `backend/app/delivery/embedded_metadata.py`
- `backend/tests/test_pipeline_windowing.py`
- `backend/tests/test_delivery_embedded_metadata.py`
- `docs/TELA_WINDOWING_AND_METADATA.md`

未修改 `engine/**`、`generation/**`、`main.py`、`audio/**`、`mastering/**`、`jobs/**`、`scheduler/**`、`mcp_server/**`、`rest_specs`、`config`、`tela-presets`、`docs/API_AND_MCP.md`、`docs/IMPLEMENTATION_STATUS.md`、`docs/OPERATIONS-P-WORKBENCH.md`，也未改 `pipeline/__init__.py` / `delivery/__init__.py`。因此與 OPEN 的 PR #61 / #62 沒有檔案重疊；若之後需要把函式 re-export 到 `pipeline/__init__.py` 或 `delivery/__init__.py`，可在合併後再做最小修改。
