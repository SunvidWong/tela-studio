# 剪輯效果與交付模板（Editing Effects & Delivery Templates）

本文件說明本分支新增的**進階剪輯效果**（`app/audio/timeline.py`、`app/delivery/timeline_build.py`、`app/delivery/assemble.py`）與**交付／匯出制式模板**（`app/delivery/templates.py`、`app/delivery/deliver.py`）。所有效果皆在既有 `POST /episodes/{ep}/cuts` / `PATCH /cuts/{id}` 的 `timeline` 設定內介面化，assemble 產生 deterministic ffmpeg plan 並在 `execute=true` 時真實執行；所有命令皆為 argv list（無 shell）、路徑受 `data_root` sandbox 限制。後續補上：**vid.stab 兩遍穩定**、**3D LUT `.cube`**、**FCPXML 原生轉場匯出（全部 12 種 xfade 型別映射 FCP 內建名＋mapping 標記）**、**EDL CMX 3600 DISSOLVE（`D NNN`）匯出**、**時間線 cut 片段播放器（前端）**、**長片 4K 碼率／時長／大小估算與驗證**（見 §2.5–§2.7、§3.1）。**本分支追加**：12 類 FCPXML 轉場＋混合時間線＋EDL dissolve 已在 DaVinci Resolve Studio 21.2.0.5 headless 逐類真機匯入（`交叉叠化`／`浸入颜色叠化`／`边缘划像`；Slide 被 Resolve 取代維持未驗；EDL fade／dissolve 已驗帶 caveat；詳見 [`NLE_IMPORT_VERIFICATION.md`](NLE_IMPORT_VERIFICATION.md)），以及真實 Ollie loop 素材的 **4K 120s／180s 真渲驗收**（strict deliver 200＋QA 硬門檻通過，見 §3.1）。

## 1. 交付模板（1080p／4K／9:16）

### 1.1 模板一覽（`GET /api/v1/delivery-templates`）

| id | 別名（不分大小寫） | 輸出尺寸 | 比例 | 預設 fit | 視訊 | 音訊 | tela 生成映射（32 倍數，ceil） |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `default` | `1376x768`、`16:9`、`16x9` | 1376×768 | 16:9 | `auto` | libx264、CRF 18 | copy（保持響度） | 1376×768（已符合 32 倍數；auto→crop，實際無縮放變形） |
| `1080p` | `fhd`、`full_hd`、`1920x1080` | 1920×1080 | 16:9 | `auto` | libx264、8 Mbps（maxrate 8M／bufsize 16M） | copy | 1920×1088（高 +8；auto→crop，無黑邊） |
| `4k` | `2160p`、`uhd`、`4k_uhd`、`3840x2160` | 3840×2160 | 16:9 | `auto` | libx264、35 Mbps（maxrate 35M／bufsize 70M） | copy | 3840×2176（高 +16；auto→crop） |
| `vertical_1080` | `9:16`、`9x16`、`1080x1920`、`portrait`、`vertical`、`shorts`、`reels` | 1080×1920 | 9:16 | `auto` | libx264、8 Mbps（maxrate 8M／bufsize 16M） | copy | 1088×1920（寬 +8；auto→crop） |

- **現有預設**：系列預設 1376×768（16:9，生成側原本就是 32 倍數）／9:16 系列預設 768×1376；交付不指定模板時維持原解析度（`template=null`），不重新編碼。
- **`default` 模板**：固定 1376×768（16:9），別名只保留 `1376x768`／`16:9`／`16x9`；不再叫 `source`/`original`（系列若不是 1376×768，例如直式，請用 `template=null` 保留原尺寸或選 `vertical_1080`）。
- **縮放／letterbox（`fit=auto` 預設）**：`auto` 會比較來源比例與目標比例：差 ≤ 2% 時自動用 `crop`（例如 1088×1920→1080×1920、1920×1088→1920×1080、1376×768→1080p，皆不再產生 7–15px 細黑邊），差 > 2% 時用 `pad`（16:9→9:16 會是 1080×603 置中黑邊；**直式交付建議明示 `fit="crop"`**）。`fit=pad` 用 `scale=W:H:force_original_aspect_ratio=decrease,pad=...:color=black`；`fit=crop` 用 `force_original_aspect_ratio=increase,crop=W:H`；`fit=stretch` 直接 `scale=W:H`；皆加 `setsar=1,format=yuv420p`。目錄的 `effective_fit_preview` 以生成尺寸預覽實際 fit。
- **fps**：模板可帶 `fps`（目前四個模板預設不變更來源 fps）；請求可用 `fps` 覆寫（1–240），filter 會加 `fps=<值>`。
- **字幕燒錄（單次編碼）**：指定模板且 `burn_in=true` 時，先在同一 ffmpeg 命令內套用模板 `scale/crop`，再用 `ass` 燒錄（`-vf "<template>,ass=..."`），不再「先燒錄再縮放」二次編碼；ASS 會依 `template_adapted_ass` 改寫 `PlayResX/PlayResY` 到目標尺寸，字級／邊界／描邊按畫面縮放比例調整（字級有短邊 8% 上限），因此 `fit=crop` 不會把先燒好的字幕裁掉。無 libass 時 `mode=auto` 退回未燒錄的模板影片（`burn_in.reason=subtitle_burn_in_unsupported`），`strict` 仍回 409。
- **碼率**：有 `video_bitrate` 的模板輸出 `-b:v/-maxrate/-bufsize`（libx264）；`default` 只輸出 `-crf 18`。`preset` 預設 `medium`。
- **響度保持**：模板轉換只重編視訊，音訊固定 `-c:a copy`（`audio.codec="copy"`, `preserve_loudness=true`）；assemble 母帶的 `-16 LUFS / ≤ -1 dBTP` 音軌逐位元保留。
- **tela 生成側映射**：tela 影像尺寸必須為 32 的倍數（`app/engine/tela_frames.py`，256..4096）。模板目錄的 `generation` 欄位提供 `snap_size(..., mode="ceil")` 的映射、`delta_px`、`auto_fit="crop"`、`strategy=crop_or_scale` 與說明文字；`POST /series` 建系列時請用該生成尺寸（例：9:16 生成用 `width=1088,height=1920,aspect="9:16"`；1080p 生成用 `width=1920,height=1088`；4K 用 `3840×2176`；比例誤差約 0.7%，在 `resolve_geometry` 3% 容差內），交付時預設 `auto` 會 crop 掉 8–16px overscan 而不加黑邊，也可明示 `fit=pad`／`scale`。

### 1.2 如何選模板

1. **查目錄**：`GET /api/v1/delivery-templates`（scope `read`）回 `{count, templates[], configured_default}`；每個模板含 `id`／`aliases`／`width`／`height`／`fit`（`auto`）／`effective_fit_preview`／`fps`／`video`／`audio`／`filter`／`generation`。
2. **單次交付 API**：`POST /api/v1/episodes/{ep}/deliver` body 加 `template`（id 或別名，正規化為 canonical id），可選 `fps`、`fit`（`auto|pad|crop|stretch`，需同時有模板）。未知模板／未指定模板卻給 `fps`／`fit` 回 422 `invalid_input`（`details.fields=["template"]`）。
3. **設定預設**：`Settings.delivery_template`（`config` YAML 或環境變數 `TELA_DELIVERY_TEMPLATE`）作為 request 未帶 `template` 時的預設；request 的 `template` 優先。`None` 或空字串維持來源解析度。**設定在啟動時驗證**（`Settings` field validator 呼叫 `normalize_template_name`；非法值如 `TELA_DELIVERY_TEMPLATE=bogus` 會在載入設定時直接失敗，不會拖到 deliver 才回 422；別名會正規化為 canonical id）。
4. **生成側**：系列寬高由 `POST /series`（`width`／`height`／`aspect`）決定；依 §1.1 的 `generation` 尺寸建立系列即可避免 tela 自動 snap 造成不可預期裁切。

```bash
# 查模板目錄
curl -s -H "Authorization: Bearer $TOKEN" \
  http://127.0.0.1:8000/api/v1/delivery-templates

# 交付 1080p（字幕照常燒錄，音訊 copy 保持 -16 LUFS）
curl -s -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  http://127.0.0.1:8000/api/v1/episodes/EP01/deliver \
  -d '{"cut_id":"cut_xxx","mode":"strict","template":"1080p"}'

# 9:16 直式，裁切填滿（不 letterbox），輸出 30fps
curl -s -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  http://127.0.0.1:8000/api/v1/episodes/EP01/deliver \
  -d '{"cut_id":"cut_xxx","template":"9:16","fit":"crop","fps":30,"burn_in":false}'
```

```yaml
# config.yaml / Settings
delivery_template: "1080p"   # 或 4k / 9:16 / default；env: TELA_DELIVERY_TEMPLATE
```

### 1.3 交付回執中的模板欄位

- `response.delivery_template`／`manifest.delivery_template`／`audit_report.delivery_template`：`requested`（canonical id）、`applied`、`width`／`height`／`fps`／`fit`、`audio="copy"`、`variants`（`full_subs`／`full_nosubs` 成功與否）、`commands`（實際 argv）、`actual`（ffprobe 寬高／fps）、`verified`（實際尺寸等於模板尺寸；ffprobe 無寬高時為 `null`）。`manifest.video.template` 與 `audit_report.video.template` 同步。
- `response.delivery_template` 另含 `effective_fit`（`auto` 解析後實際使用）與 `outputs`（`full_subs`／`full_nosubs` 各自的 ffprobe 寬高與 `verified`）；`burn_in.template_adapted_ass` 記 ASS 改寫的 `source_play_res`／`target_play_res`／`fit`／`sha256`／`single_pass_with_template=true`。
- `checks`：有指定模板時多一項 `template`（`applied`／`verified`／`effective_fit`／尺寸等）；轉換失敗（ffmpeg 失敗或無 libx264）回 409 `delivery_gate_failed`，`reasons[].code="template_transform_failed"`、`phase="template"`（即使 `mode=auto` 也不靜默忽略明確指定的模板）。
- 尺寸驗證：`full_subs` 與 `full_nosubs` 都會 ffprobe；`strict` 模式下任一實際尺寸與模板不符回 409 `delivery_gate_failed`（`reasons[].code="template_output_dimensions_mismatch"`、`phase="template"`、`outputs` 明細）；`mode=auto` 只加 `warnings`（`template_output_dimensions_mismatch:full_subs:160x120,full_nosubs:160x120!=...`）不覆寫檔案。
- `request_params` 新增 `template`（canonical id 或 `null`）、`fps`、`fit`；同 cut 版本回執重播若這些參數不同回 409 `delivery_params_mismatch`（舊回執缺 key 視為 `null`；別名如 `fhd` 與 `1080p` 視為相同）。`template` 記錄**有效值**（含 `Settings.delivery_template` 預設），因此變更伺服器預設值後重播舊回執會回 `delivery_params_mismatch`（刻意設計：避免把不同模板的舊回執當成新預設結果）；呼叫端可明示 `template` 或用新 cut 版本。
- 降級 placeholder（`degraded=true`）分支不執行模板轉換：`delivery_template.applied=false`、`reason="degraded_placeholder"`；真實視訊但模板轉換失敗則直接 409（不產生 `applied=false` 的回執）。

## 2. 基礎剪輯效果

所有效果都放在 cut 的 `timeline` JSON（`POST /episodes/{ep}/cuts` 或 `PATCH /cuts/{id}`），由 `build_cut_timeline` 驗證並在 `POST /episodes/{ep}/assemble` 的 plan／execute 套用。凍結（approve）時會驗證 timeline；不合法回 422 `invalid_timeline`（欄位範圍錯誤則由 Pydantic 直接 422）。

```json
{
  "render_ids": ["r1", "r2", "r3"],
  "clips": [
    {"render_id": "r1", "total_frames": 294, "speed": 2.0, "preserve_pitch": true},
    {"render_id": "r2", "trim_head_frames": 12, "fade_in_frames": 6},
    {"render_id": "r3", "speed": 0.5, "preserve_pitch": false}
  ],
  "transitions": [
    {"type": "crossfade", "duration_frames": 12},
    {"type": "wipeleft", "duration_frames": 12}
  ],
  "overlays": [
    {"kind": "watermark", "path": "<data_root>/assets/logo.png", "position": "top_right",
     "width_pct": 0.12, "margin_px": 24, "opacity": 0.85, "start_sec": 0, "end_sec": 12.25},
    {"kind": "pip", "path": "<data_root>/clips/pip.mp4", "position": "bottom_left",
     "width_pct": 0.25, "margin_px": 16, "start_sec": 2.0, "end_sec": 8.0}
  ],
  "video_effects": {"sharpen": 0.3, "contrast": 1.05, "brightness": 0.0,
                    "saturation": 1.1, "gamma": 1.0,
                    "stabilize": {"shakiness": 5, "accuracy": 15, "stepsize": 6,
                                  "mincontrast": 0.25, "smoothing": 10,
                                  "optzoom": 1, "zoom": 0, "crop": "keep",
                                  "interpol": "bilinear"},
                    "lut": {"path": "<data_root>/luts/teal-orange.cube",
                            "interp": "tetrahedral", "intensity": 1.0}}
}
```

### 2.1 轉場（ffmpeg `xfade`／`acrossfade`）

- `transitions[]` 與主 clips 的邊界對齊：第 i 項是 clip i → clip i+1 的轉場；可少於 `len(clips)-1`（其餘為硬切），`type="cut"` 等同硬切（`duration_frames` 強制 0）。
- 可用 `type`：`fade`（crossfade）、`fadeblack`、`fadewhite`、`wipeleft`／`wiperight`／`wipeup`／`wipedown`、`slideleft`／`slideright`、`dissolve`、`smoothleft`／`smoothright`；別名 `crossfade→fade`、`wipe→wipeleft` 等。
- `duration_frames` 以 **timeline 輸出 fps** 計，是前後片段重疊長度：總時長與 `placements()` 起點會扣掉重疊，字幕 `retime_subtitles`、assemble expected frames/duration、音軌 mix 上限都同步縮短。限制：每個轉場 ≤ 前後片段長度；片段前後轉場重疊和 ≤ 該片段長度；超過 boundaries 數量或未知 type → 422 `invalid_timeline`。片頭／片尾 bookend 與主 clips 之間維持硬切（轉場只作用於主 clips 邊界）。
- 視訊用 `xfade=transition=<type>:duration=<秒>:offset=<目前長度-轉場>`，音訊用 `acrossfade=d=<秒>:c1=tri:c2=tri`；套轉場時每段視訊鏈會統一 `fps`／`settb=AVTB`。

### 2.2 速度調整（`setpts`／`atempo`／`asetrate`）

- `clips[].speed`：0.25–4.0 倍；`preserve_pitch`（預設 `true`）。片段 `duration_sec`、淡入淡出秒數、輸出幀數、timeline 總長、字幕重對齊（source 時間 ÷ speed）皆按速度調整。速度換算必須得到**整數輸出幀數**（`effective_frames / speed` 為整數，例：48 frames @2x→24），否則 approve/assemble 回 422 `invalid_timeline`；這可避免 xfade offset 與音訊 acrossfade 逐段漂移。
- 畫面：`setpts=PTS/<speed>,fps=<timeline fps>`；音訊鏈一律先 `aresample=<R>` 再處理速度：保持音調用 `atempo`（0.25x→`atempo=0.5,atempo=0.5`；4x→`atempo=2,atempo=2`），故為 `atrim,asetpts,aresample=R,atempo...`；`preserve_pitch=false`（變調）用 `atrim,asetpts,aresample=R,asetrate=<R*speed>,aresample=<R>`（先 resample 到專案率，修掉 44.1k 來源 2x 速度音訊 0.919s vs 視訊 1.000s 的漂移）。
- 無音訊片段（`has_audio=false`）產生的靜音軌長度也會依速度縮短。

### 2.3 畫中畫／水印（`overlay` + `scale2ref`）

- `overlays[]`：`kind="watermark"`（靜態圖片，自動 `-loop 1 -framerate <fps>` 並 trim 到片長）或 `kind="pip"`（影片，`start_sec` 時起播；PiP 音軌不混入，維持靜音）。
- 欄位：`path`（必須解析在 `data_root` 內；cut 建立／approve 驗證 `invalid_path`，runner sandbox 再檢查）、`position`（`top_left`／`top_right`／`bottom_left`／`bottom_right`／`center`）、`width_pct`（相對主畫面寬度，0.01–1.0）、`margin_px`（預設 24）、`opacity`（0–1，`colorchannelmixer=aa`）、`start_sec`／`end_sec`（`overlay enable='between(t,start,end)'`；未給 end 用片長）、可選 `x_px`／`y_px` 覆寫位置（必須小於系列寬高）。
- filter：`[ov][main]scale2ref=w=main_w*<pct>:h=-2` → `format=rgba` → `overlay=x=...:y=...:enable=...`；可與轉場、速度、video_effects 同時使用。
- 驗證：`start_sec` 必須小於 timeline 總時長（否則 overlay 永遠不會出現，approve 回 422 `invalid_timeline`；`x_px`／`y_px` 超出畫面同樣拒絕）。assemble `execute=true` 前會檢查 overlay 檔案：不存在回 `overlay_missing`、無法解碼或**沒有影像串流**（例如純音檔）回 `overlay_not_decodable`（`reasons` 含 `no_video_stream`；`execution.probes.overlays[]` 有明細；`strict=true` 轉 422 `assemble_preflight_failed`；deliver 視為硬錯誤 code）。
- PiP 影片比 `start_sec`–`end_sec` 窗口短時，`overlay` 預設 `eof_action=repeat`（重複最後一幀）；本版不提供 `eof_action` 參數，請確保 PiP 素材長度足夠（或接受凍結末幀）。`scale2ref` 已在 ffmpeg 9.0.1 驗證；新版 ffmpeg 標記 deprecated，Windows 主機 部署版本需再確認（見限制）。

### 2.4 畫面修飾（`unsharp`／`eq`）

- `video_effects`：`sharpen`（0–1.5，`unsharp=5:5:<amt>:5:5:0`）、`brightness`（-1–1）、`contrast`（0.1–3）、`saturation`（0–3）、`gamma`（0.1–10），後四者進 `eq=...`；全為預設值時不輸出 filter。套用順序：主畫面拼接／轉場 → `eq`／`unsharp` → overlays → `-16 LUFS` 母帶。
- `vidstab` 穩定與 LUT 見 §2.5；逐片段效果見 §2.8；其餘調色曲線、轉場以外的 NLE 特效仍未做。

### 2.5 影像穩定（vidstab 兩遍）與 3D LUT

`video_effects` 新增兩個可選子物件（`app/audio/timeline.py` 的 `StabilizeEffect`／`LutEffect`；API `StabilizeInput`／`LutInput`）。不合法欄位由 Pydantic 或 approve／assemble 的 timeline 驗證回 422 `invalid_timeline`／`invalid_path`。

- **`video_effects.stabilize`**（ffmpeg `vidstabdetect` + `vidstabtransform` 兩遍）：
  - 參數：`shakiness`（1–10，預設 5）、`accuracy`（1–15，預設 15）、`stepsize`（1–32，預設 6）、`mincontrast`（0–1，預設 0.25）、`smoothing`（0–100 幀，預設 10）、`optzoom`（0–2，預設 1）、`zoom`（-100–100，預設 0）、`crop`（`keep`／`black`，預設 `keep`）、`interpol`（`bilinear`／`bicubic`，預設 `bilinear`）、可選 `maxshift`（1–4096 px）、`maxangle`（0–10 rad）。只想用「強度」時調 `shakiness`（小晃→大晃 1→10）或 `smoothing`（越大越平滑）即可。
  - **Pass 1（analysis）**：`build_stabilize_analysis_commands(timeline, transform_files, allowed_roots=…)` 對每個主 clip 產生 argv：`ffmpeg -i <clip> -vf "trim=start_frame=HEAD:end_frame=END,setpts=PTS-STARTPTS,vidstabdetect=shakiness=…:accuracy=…:stepsize=…:mincontrast=…:result='<workspace>/stabilize_<rid>.trf':show=0" -an -sn -f null -`。分析範圍與 pass 2 讀取範圍一致（trim 後來源幀），每個 clip 一份 `.trf`，存放於 assemble workspace（`<job workspace>/stabilize_<render_id>.trf`），不是交付 artifact。
  - **Pass 2（transform）**：主 concat filter 在每個主 clip 的 `trim,setpts` 之後、速度／淡化／xfade 之前插入 `vidstabtransform=input='<workspace>.trf':smoothing=…:optzoom=…:zoom=…:crop=…:interpol=…`（有 `maxshift`／`maxangle` 才輸出）。bookend（intro／outro）不套穩定（文件中列為限制）。
  - **assemble**：`plan["commands"]` 變成 `[analysis 命令..., concat/mux 命令...]`；`plan["stabilize_commands"]`、`plan["stabilize"]`（config／transforms／analysis_commands）與回應／manifest `stabilize` 同步；`execution.commands` 依序記錄。
  - **preflight**：`execute=true` 時 `probes.video_effects.stabilize.filters = {"vidstabdetect": bool, "vidstabtransform": bool}`。ffmpeg 缺任一 filter（例如 macOS 這台 ffmpeg 9.0.1 沒 `--enable-libvidstab`）時不會靜默略過：非 strict 回 200 `executed=false`、`execution.status="unavailable"`、`reasons[].code="stabilize_filter_unavailable"`（含 `missing_filters`、`message`、`hint`：安裝 `--enable-libvidstab` 的 ffmpeg 或移除 stabilize）；`strict=true` 轉 422 `assemble_preflight_failed`；deliver 視為硬錯誤（`HARD_MEDIA_CODES`）。`FfmpegRunner.capabilities()["has_vidstab"]` 與 `probes` 可供 UI／診斷。
  - **本機／Windows 主機 冒煙**：macOS ffmpeg 9.0.1 無 vidstab → 真實測試驗證 preflight 回 `stabilize_filter_unavailable`；Windows 主機 ffmpeg 9.0-full_build 有 `vidstabdetect`／`vidstabtransform` → 隔離後端真實 1s 素材 assemble `executed=true`、`.trf` 非空、輸出 probe ok（見 §3.1）。
- **`video_effects.lut`**（3D LUT `.cube`）：
  - 參數：`path`（必須 `.cube` 且在 `data_root` 內；cut 建立／approve 檢查 `invalid_path`／`invalid_timeline`，runner sandbox 再驗 `lut3d=file='…'` 路徑）、`interp`（`nearest`／`trilinear`／`tetrahedral` 預設／`pyramid`／`prism`）、`intensity`（`(0,1]`，預設 1.0）。
  - filter：`lut3d=file='<escaped>':interp=<interp>`（套在 eq／unsharp 之後、overlays 之前）。`intensity < 1.0` 時 filter graph 以 `split` 分成原圖與 LUT 分支，再 `blend=all_mode=normal:all_opacity=<intensity>` 混合；`intensity=1.0` 直接線性接在 filter chain。
  - **preflight**：LUT 檔不存在 → `lut_missing`（hard error）；ffmpeg 無 `lut3d` filter → `lut_filter_unavailable`；`probes.video_effects.lut` 記 path／exists／interp／intensity／filter_available。Pydantic 擋非法 interp／intensity；`.cube` 副檔名與範圍在 timeline 驗證時檢查。
  - 真實 ffmpeg 測試：`test_assemble_real_ffmpeg_lut_intensity_blend`（0.5 強度 blend）在 macOS 與 Windows 主機 都通過。
- **filter 路徑沙箱**：`ffmpeg_runner` 的 filter path 驗證新增 `file=`／`input=`／`result=` 選項路徑（`lut3d`、`vidstabtransform`、`vidstabdetect`），所有 filter 內路徑仍必須解析在 `data_root` 內。

### 2.6 cut 片段播放器（前端時間線）

- `frontend/src/components/ClipPlayer.tsx`（`ClipPlayer` + pure `clipPlaybackWindow(edit, fallbackFrames, fps)`）嵌在 `LiveTimelinePage` 的時間線面板下方；選取任一片段即可看到範圍、來源長度與播放控制。mock 模式的 `TimelinePage` 也有對應的 mock 播放進度區塊（不發網路請求）。
- 播放來源：`GET /api/v1/assets/{render_id}/content`（現有 admin assets 端點可解析 render row），由 `api.fetchAssetBlob(renderId, 'content')` 帶 `Authorization: Bearer` 取得 Blob，再以 `BlobUrlRegistry` 建 `blob:` URL 給 `<video>`；**token 不進 URL**，切換片段／unmount 時 `revokeObjectURL`。
- 片段時間範圍：以 `timeline.clips[render_id]` 的 `trim_head_frames`／`trim_tail_frames`／`total_frames` 換算來源秒數 `startSec → endSec`（fps 與 timeline 同步），`playbackRate = clip.speed`（0.25–4；`ClipEditOut` 新增可選 `speed`／`preserve_pitch`）。metadata 載入後自動 seek 到 `startSec`；`timeupdate` 到 `min(endSec, 媒體長度)` 自動暫停並停在結尾；使用者拖曳超出範圍會被拉回；媒體比 trim 範圍短時在 UI 標示「媒體實際長度 …，播放將在 … 停止」。預覽為靜音 blob 播放，不影響交付輸出或 cut 版本。
- E2E：`frontend/e2e/timeline.spec.ts` 新增 `previews a single cut clip inside its trimmed time window`（把 clip trim 設為 12 幀＝0.5s，驗證 blob 載入請求帶 Bearer、`<video>` 從 ≥0.45s 播放、在 fixture 1.5s 媒體結尾自動暫停、回到片段開頭）與 `clip player surfaces asset content errors`（404 顯示錯誤）；fixture 以 `frontend/e2e/fixtures/tiny.webm`（1.5s VP8，9,512 B）作 `/assets/{render_id}/content` 回應，`e2e/mock-api.ts` 新增 `r_ep07_01`／`r_ep07_02` render assets 與 binary response 支援。不需要新路由（`GET /assets/{asset_id}/content` 已在 `fixture-routes.json`）。

### 2.7 assemble／resolve-export 與 ffmpeg 對照

| 效果 | ffmpeg filter | 備註 |
| --- | --- | --- |
| 轉場 | `xfade` + `acrossfade` | 需片段同解析度／pix_fmt（同系列生成通常一致） |
| 速度 | `setpts`、`fps`、`atempo`／`asetrate` | 輸出幀數與時長同步調整 |
| 水印／PiP | `-loop 1`、`scale2ref`、`overlay` | PiP 無聲；路徑受 sandbox |
|  sharpen／調色 | `unsharp`、`eq` | 套在主畫面後、overlay 前 |
| 影像穩定 | `vidstabdetect`（pass 1）+ `vidstabtransform`（pass 2） | 每 clip 一份 `.trf`；preflight 檢查 filter；bookend 不套 |
| 3D LUT | `lut3d`（+ `split`/`blend` 當 intensity<1） | `.cube` 限 `data_root`；preflight 檢查檔案／filter |
| 影片交付模板 | `scale`、`pad`／`crop`、`setsar`、`fps`、libx264 | 音訊 `-c:a copy`；模板＋字幕為單次 `-vf "<template>,ass=..."` |

- `POST /episodes/{ep}/assemble` 回應新增 `effects`（`transitions[]` 含 `duration_sec`、`overlays[]`、`video_effects`、非 1x 的 `clip_speeds`）；`timeline.to_dict()`／`assemble_manifest.json` 也含 `transitions`／`overlays`／`video_effects`。
- **FCPXML 原生轉場匯出（擴充）**：當 `format=fcpxml`、cut 只有可映射轉場且沒有速度／overlay／video_effects 時，`build_export_context` 採 `export_layout="fcpxml_transitions"`：
  - 主 clips 在 spine 以 butt-cut 排列，每個 outgoing 片段的 `duration` 減去其轉場重疊幀數（`configured_effective_frames` 保留原有效幀）；下一個 clip 的 `offset` 等於上一個 clip 結尾＝轉場起始；被減掉的尾部幀即 FCPXML transition 的 outgoing handle（`source_duration_frames - (start_frames + duration)` 必須 ≥ 轉場幀數）。
  - **映射表（`FCPXML_EFFECTS`／`FCPXML_TRANSITION_MAP`）**：所有 12 種 timeline xfade 型別都輸出 FCPXML `<effect>`＋`<transition><filter-video>`；FCP 內建 UID 取自外部公開的 Final Cut Pro `Filters.bundle` FxTransition 外掛清單（`FxPlug:` 前綴）。**Resolve Studio 21.2.0.5 headless 已逐類真機匯入驗證（2026-12-22，Windows 主機；詳見 [`NLE_IMPORT_VERIFICATION.md`](NLE_IMPORT_VERIFICATION.md)）**：12 個單類 3-clip FCPXML＋1 個 5-clip 混合 FCPXML，所有 transition item 位置／時長都與匯出預期完全一致（`36–48／12`、`78–84／6`），實際 Resolve 顯示名與正規 `TransitionType` 如下（FCP 本身未測，Slide 在 Resolve 被取代，故仍需正式用前在 FCP 確認）：
    | ffmpeg／timeline type | FCPXML effect name | uid | mapping | Resolve 21.2.0.5 真機結果（實際顯示名／TransitionType） |
    | --- | --- | --- | --- | --- |
    | `fade`、`dissolve` | `Cross Dissolve` | `FxPlug:4731E73A-8DAC-4113-9A30-AE85B1761265` | `exact` | **已驗**：`交叉叠化`／`Cross Dissolve`（offset/duration 完全吻合，參數保真 `exact`） |
    | `fadeblack`、`fadewhite` | `Fade To Color` | `FxPlug:F779C565-486D-4633-8035-0374B4DB8F5C` | `closest_builtin` | **已驗（近似）**：`浸入颜色叠化`／`Dip To Color Dissolve`；`fadeblack` 與 Resolve 預設黑吻合（`parameter_fidelity="default_black_matches"`、`verification_level="exact"`）；`fadewhite` 的白色不編碼（Resolve 用預設黑，`parameter_fidelity="colour_not_encoded"`、`verification_level="with_caveats"`） |
    | `wipeleft`、`wiperight`、`wipeup`、`wipedown`、`smoothleft`、`smoothright` | `Wipe`（FCP Edge Wipe） | `FxPlug:857E2FBA-98DB-411B-A88C-CE6ABC1F65D8` | `closest_builtin` | **已驗（近似）**：`边缘划像`／`Edge Wipe`；方向／柔和度不編碼（全部成為同一預設 Edge Wipe），`parameter_fidelity="direction_softness_not_encoded"` |
    | `slideleft`、`slideright` | `Slide` | `FxPlug:6AAB0D54-FCD8-4EBD-A62D-D352A5ED1648` | `closest_builtin` | **未驗（Resolve 取代）**：匯入成 `边缘划像`／`Edge Wipe`（不是 Slide）；`verified_in_nle=false`、`parameter_fidelity="direction_not_encoded_resolve_substitutes_edge_wipe"` |
  - 每個不重複的 `(name, uid)` 產生一個 `<effect id="rN" name="…" uid="…"/>`；spine 的 `<transition name="…" offset="…" duration="…"><filter-video ref="rN" name="…"/></transition>` 指向對應 effect（同型別共用、不同型別不同 ref）。所有映射缺失／未知型別（可在 runtime monkeypatch `FCPXML_TRANSITION_MAP` 觸發）維持近似回退並把該型別列 `transition_export.unsupported_types`／`effects_not_exported=["transitions"]`。
  - 回應新增/更新：`transition_export`（`format`、`mode="fcpxml_transition"`、`video_transitions_exported=true`、`nle_import_verified`：**只有全部實際使用的 effect 都逐類已驗才 true**（純 Cross Dissolve／Fade To Color／Wipe 為 true；含 Slide 為 false；EDL 見下）、`nle_import_exact`（=`nle_import_verified and not nle_import_caveats`，有 caveat 的已驗為 false，如 fadewhite／wipe／EDL fade）、`nle_import_verification_level`（`exact`｜`with_caveats`｜`unverified`，讓只讀單一欄位的呼叫方也能區分精確與有 caveat）、`nle_import_verified_with`（全部已驗時填 Resolve 字串，FCPXML 含 `(Final Cut Pro not tested)`，EDL 用 `RESOLVE_EDL_VERIFIED_WITH`；有 caveat 時加後綴 `; parameters not encoded: …`（FCPXML）或 `; caveats: …`（EDL））、`nle_import_verified_effects`／`nle_unverified_effects`（實際使用且已驗／未驗 effect name）、`nle_import_caveats`（不重複的參數／行為 caveat，如 `colour_not_encoded`／`direction_softness_not_encoded`／`direction_not_encoded_resolve_substitutes_edge_wipe`／EDL `center_aligned_offline_default_1080p_no_audio`；`fadeblack` 的 `default_black_matches` 不列 caveat）、`count`、`audio_crossfades_exported=false`、`edl_dissolve_exported=false`、`mappings[]`（`type`／`effect_name`／`effect_uid`／`mapping`／`verified_in_nle`／`verification_level`／`resolve_effect_name`／`resolve_transition_type`／`parameter_fidelity`／`note`）、`unsupported_types`、`note`；近似回退時 `mode="approximate_hard_cut"`、`nle_import_verified=false`）、`timeline.transitions[]`（`boundary_index`／`after_clip`／`before_clip`／`type`／`effect_name`／`effect_uid`／`mapping`／`mapping_note`／`verified_in_nle`／`verification_level`／`resolve_effect_name`／`resolve_transition_type`／`parameter_fidelity`／`offset_frames`／`duration_frames`）；relink manifest 與 export artifact metadata 同步；`validate_fcpxml` 檢查 `transition_count_matches`／`transition_times_parse`／`transition_fields_match`／`transition_effects_resolve`／`transition_effect_uids_match`（effect name＋uid 與 ctx 相符）／`transition_boundaries_match`／`transition_handles_fit`。
  - **真 Resolve 匯入驗證（2026-12-22，Windows 主機；詳見 [`NLE_IMPORT_VERIFICATION.md`](NLE_IMPORT_VERIFICATION.md)）**：以隔離 backend 產生 12 個單類 FCPXML（各 3 clips 各 48 幀＋同類轉場 12／6 幀、總 126 幀）＋1 個 5-clip 混合 FCPXML（fade／fadeblack／wipeleft／slideleft，總 192 幀），在單一 DaVinci Resolve Studio **21.2.0.5** headless session 以 `MediaPool.ImportTimelineFromFile` 匯入（每檔獨立專案，created/saved/deleted 全成功、無例外）：**15 個專案全部 `saved=true`／`deleted=true`**，影片軌 item 位置／時長都與匯出預期完全一致（clip1 `0–36`、transition `36–48／12`、clip2 `36–78／42`、transition `78–84／6`、clip3 `78–126／48`；音軌 3 個 clip）。Resolve 實際名稱：fade／dissolve→`交叉叠化`（Cross Dissolve，`verified_in_nle=true`）；fadeblack／fadewhite→`浸入颜色叠化`（Dip To Color Dissolve，`verified_in_nle=true`，但 `fadewhite` 白色不編碼）；wipe*／smooth*→`边缘划像`（Edge Wipe，`verified_in_nle=true`，方向／柔和度不編碼）；**slideleft／slideright→`边缘划像`（Edge Wipe，不是 Slide）→ `verified_in_nle=false`**。因此含 Slide 的匯出整體 `nle_import_verified=false`、`nle_unverified_effects=["Slide"]`；混合時間線中 fade／fadeblack／wipe 皆已驗、slide 未驗。先前的 `Cross Dissolve` bridge 真機演練（3-clip fade 12＋dissolve 6、`resolve_bridge.py --launch-nogui --stop-resolve --delete-project --expected-frames 126`，receipt `ok=true`／`verified=true`／`warnings=[]`、5 items）結果不變仍成立。
  - **Slide 實測細節**：`slideleft.fcpxml` 與 `slideright.fcpxml` 單獨匯入（以及混合時間線的最後一個轉場）都得到 `边缘划像`／`Edge Wipe`（`TransitionAlignment="right"`、位置／時長正確）。FCP 的 Slide UID 取自公開 `Filters.bundle` 清單，但 Resolve 21.2.0.5 沒有把它映射成滑移類轉場，因此在 Resolve 端視為未驗／語意不保真；文件與 API 都維持 `verified_in_nle=false`。
  - **限制**：FCPXML 只表示 video 轉場；我們 timeline 的 `acrossfade`（音訊交叉淡化）在 FCPXML 沒有對應（音訊層是 hard cut；`audio_crossfades_exported=false`），NLE 內可自行加 audio crossfade。Fade To Color 的顏色參數（`fadewhite` 白底）與 Wipe／Slide 的方向／柔和度參數不編碼；若 Resolve 匯入無效可改在手動 NLE 補（見下方步驟）。
  - **EDL CMX 3600 dissolve 匯出（新）**：`format=edl`、cut 只有 dissolve 類轉場（`fade`／`dissolve`／`fadeblack`／`fadewhite`）且沒有速度／overlay／video_effects、且轉場幀數 ≤ 999（CMX 3600 duration 欄 3 位數）時，`build_export_context` 採 `export_layout="edl_dissolves"`：
  - timeline 佈局與 FCPXML 相同（outgoing clip 縮短重疊幀、後續 clip offset＝cut），每個 incoming clip 仍是一筆事件；有 incoming 轉場的事件採**標準 CMX 3600 兩行 from/to 形式**（同一事件號）：先一行 outgoing clip 的零長度 cut `NNN  AX       V     C  <out_src> <out_src> <cut> <cut>`（out_src＝outgoing clip source out、cut＝dissolve 起點），再一行 incoming clip 的 `NNN  AX       V     D    NNN <src_in> <src_out> <rec_in> <rec_out>`（rec_in＝cut、rec_out＝rec_in＋visible frames、record 連續）；註解依序 `* FROM CLIP NAME: <outgoing>`、`* TO CLIP NAME: <incoming>`、兩個 `* SOURCE FILE:` 與 `* EFFECT NAME: CROSS DISSOLVE|DIP TO BLACK|DIP TO WHITE`。`fade`／`dissolve`→`CROSS DISSOLVE`、`fadeblack`→`DIP TO BLACK`、`fadewhite`→`DIP TO WHITE`。所有 C（cut）事件維持原單行格式；音軌註解不變。
  - 回應 `transition_export`：`format="edl"`、`mode="edl_dissolve"`、`video_transitions_exported=true`、`edl_dissolve_exported=true`、`edl_standard="CMX 3600"`、`nle_import_verified`（**只有全部實際使用的 EDL mapping 都已驗才 true**；純 fade／dissolve 為 true，含 fadeblack／fadewhite 為 false）、`nle_import_exact`（純 fade／dissolve EDL 因置中／離線／1080p／無音軌 caveat 仍為 false）、`nle_import_verification_level`（純 fade／dissolve 為 `with_caveats`，含 fadeblack／fadewhite 為 `unverified`）、`nle_import_verified_with`（全部已驗時填 `RESOLVE_EDL_VERIFIED_WITH`＋`; caveats: center_aligned_offline_default_1080p_no_audio`，註明 Resolve 版本＋置中／離線／預設 1080p／無音軌 caveat）、`nle_import_verified_effects`／`nle_unverified_effects`／`nle_import_caveats`、`mappings[]`（`fade`／`dissolve`→`mapping="cmx3600_dissolve"`、`verified_in_nle=true`、`verification_level="with_caveats"`、`resolve_effect_name="交叉叠化"`、`resolve_transition_type="Cross Dissolve"`、`parameter_fidelity="center_aligned_offline_default_1080p_no_audio"`；`fadeblack`／`fadewhite` 顏色過渡只是普通 dissolve 近似→`mapping="approximate_dissolve"`、**`verified_in_nle=false`**、`verification_level="unverified"`、`resolve_effect_name="交叉叠化"`、`parameter_fidelity="dip_colour_not_represented"`）、`edl_duration_overflow_frames`、`audio_crossfades_exported=false`；`timeline.transitions[]` 另有 `edl_effect_name`、`verification_level`、`resolve_effect_name`／`resolve_transition_type`／`parameter_fidelity`。`validate_edl` 新增／更新 `event_line_count_matches`（cut 1 行、dissolve 2 行）、`event_structure_valid`（每事件只允許 C 或 C+D 且 C 零長度）、`transition_duration_fields_valid`、`dissolve_events_match`（事件代碼、duration 欄、兩行 rec-in＝offset、incoming src/rec 範圍、`TO CLIP NAME`）／`dissolve_effect_names_match`；`clip_names_match` 改驗 cut FROM=clip、dissolve FROM=outgoing／TO=incoming；舊 C-only EDL 檢查保持不變。
  - **真 Resolve EDL 匯入驗證（2026-12-22，Windows 主機；詳見 [`NLE_IMPORT_VERIFICATION.md`](NLE_IMPORT_VERIFICATION.md)）**：Resolve scripting API 的 `MediaPool.ImportTimelineFromFile` 文件明列支援 `AAF/EDL/XML/FCPXML/DRT/ADL/OTIO`，實測 **EDL 可直接匯入**（第一次嘗試即回 timeline，無例外）。`dissolve_only.edl`（2 clips×48 幀＋dissolve 12 幀、總 84 幀）匯入後 timeline 0–84 幀、24fps，transition `交叉叠化`／`Cross Dissolve` 在 **36–48／12 幀（與預期一致）**；`dissolve.edl`（fade 12＋fadeblack 6、總 126 幀）transitions 在 **36–48／12** 與 **78–84／6**（都與預期一致）、全部 `交叉叠化`／`Cross Dissolve`。**caveats**：Resolve 把 dissolve 置中（`TransitionAlignment="center"`），clip 剪接點移到 `rec_in+dur/2`（樣本 r1 0–42、r2 42–81、r3 81–126，比 FCPXML 佈局晚半個 dissolve）；clip 離線（`GetMediaPoolItem=None`，`* SOURCE FILE:` 註解無效）；timeline 用預設 1920×1080；audio track 0 items；`* EFFECT NAME: DIP TO BLACK/WHITE` 註解被忽略（fadeblack／fadewhite 只得到平凡 Cross Dissolve）。因此 EDL fade／dissolve 標已驗（帶 caveat），fadeblack／fadewhite 維持未驗（近似），wipe／slide 仍不支援；Final Cut Pro／Premiere／Avid 未測。
  - wipe／slide／smooth 在 EDL 沒有忠實 CMX 3600 映射（CMX 3600 wipe 的代碼／方向語義與 ffmpeg 不等價），保留近似 hard-cut 1x 回退並列 `unsupported_types=["wipeleft",...]`、`mappings[].mapping="unsupported"`；混合 dissolve＋wipe 亦整體回退。**CMX 3600 規範依據**：兩個標準 golden 形式皆為同一事件號先零長度 C（outgoing source out 對 source out、cut 對 cut）再 `D NNN` incoming（例：`002 HARB02 V D 030 00:20:00:00 00:20:05:00 01:00:04:00 01:00:09:00` 前接 `002 HARB01 V C 00:10:04:00 00:10:04:00 01:00:04:00 01:00:04:00` 與 `* FROM/TO CLIP NAME`）；本匯出符合此兩行慣例，但 Resolve／Premiere／Avid 實際匯入行為仍待真機驗證（reviewer P1-1 修正）。
- **近似回退（保留）**：FCPXML 其餘特效（速度／overlay／video_effects／映射缺失轉場）與 EDL 的 wipe／slide／混合轉場／超長 dissolve（>999 幀）採明確的近似 hard-cut 1x 佈局：維持順序不重疊 offsets、`effective_frames` 使用來源有效幀（trim 後、不套速度）、總幀數為順序來源幀總和；回應與 relink manifest 加 `export_layout="approximate_hard_cut_1x"`、`effects_not_exported: ["speed","transitions",...]`（只列實際有使用的類別）與 `warning` 文字；`transition_export.mode="approximate_hard_cut"` 並列 `unsupported_types`。無特效的 cut 為 `export_layout="source_hard_cut"`、`effects_not_exported=[]`（與舊版輸出一致）。
- **快取布局版本與舊快取相容（PR #88 P0-1 修正＋本 PR 版本 3）**：export artifact metadata／relink manifest 新增 `layout_version=EXPORT_LAYOUT_VERSION`（目前 **3**，本 PR 因非 Cross Dissolve 映射與 EDL dissolve 語義變更而升版），`_find_cached_export` 只在 metadata 的 `export_layout` 與目前 ctx 一致（且若有 `layout_version` 必須等於目前版本）時才視為快取命中；若快取檔讀回驗證失敗（例如舊版近似 hard-cut 檔案 vs 新 transition ctx、或檔案損毀），只記 `logger.warning` 並落到重新生成分支（新 artifact version，回 `cached=false`），不再丟 500 `export_validation_failed`。回應頂層新增 `layout_version`；`tests/test_delivery_resolve_export.py` 保留 `test_fcpxml_cache_invalidated_when_transition_layout_changes`（模擬舊版 `FCPXML_TRANSITION_MAP={}` 先匯出 approximate，再恢復映射不帶 force 重匯出 → 200、`cached=false`、`export_layout=fcpxml_transitions`）與 `test_fcpxml_cached_validation_failure_regenerates_instead_of_500`（竄改快取檔內容 → 200 重新生成、不 500）。
- **在 DaVinci Resolve 補非支援特效的步驟**（文件化）：1) Import FCPXML → 檢查 timeline 上 Cross Dissolve 是否出現；2) 其他轉場（dip to colour／wipes）在 Edit page 的 Effects → Transitions 手動加在同一位址（Resolve FCP X XML 支援 Dip to Color Dissolve、Edge Wipe、Clock Wipe 等；本匯出只自動送 Cross Dissolve）；3) 速度：點選片段 → Change Clip Speed 依 cut 的 `clips[].speed`；4) overlays：把 watermark PNG／PiP 影片放上 V2 並用 Inspector 的 Transform／Opacity 對齊 `overlays[]` 的 position／width_pct／start/end；5) video_effects（sharpen／eq／LUT）在 Color page 或用 Fusion/OFX；6) 用 relink manifest／checksums 驗證媒體。
- 其他影響：`approve` 會驗 timeline；`impact` 計算 clips 時使用新的 `duration_sec`；`subtitles` retime 已按速度與重疊調整。

### 2.8 逐片段效果（per-clip video_effects／overlays）

除了全域 `video_effects`／`overlays`，`POST /episodes/{ep}/cuts`、`PATCH /cuts/{id}` 的 `clips[]`（`ClipEdit`）現在可直接帶：

```json
{
  "clips": [
    {
      "render_id": "r1",
      "video_effects": {"brightness": 0.1, "contrast": 1.2, "lut": {"path": "<data_root>/luts/look.cube", "intensity": 0.5}},
      "overlays": [
        {"kind": "watermark", "path": "<data_root>/assets/logo.png", "position": "top_right",
         "width_pct": 0.15, "opacity": 0.8, "start_sec": 0.25, "end_sec": 1.5}
      ]
    },
    {"render_id": "r2", "video_effects": {"saturation": 1.3, "sharpen": 0.2}}
  ]
}
```

- **video_effects**：與全域相同 schema（`sharpen`／`brightness`／`contrast`／`saturation`／`gamma`／`lut`），但只套在該 clip 的 filter chain（`trim`→速度→逐片段 eq/unsharp/LUT→fade→`format=yuv420p`）；`lut.intensity < 1` 只在該片段做 `split`/`blend` 分支。**clip 級 `stabilize` 不支援**：`_parse_clip_effects`／`Clip` 明確拒絕（422 `clip_stabilize_unsupported`／`invalid_timeline`），不做靜默丟棄；防抖仍用全域 `video_effects.stabilize`。clip 級 LUT 也納入 assemble preflight：缺檔或 ffmpeg 無 `lut3d` 回結構化 `lut_missing`／`lut_filter_unavailable`（reason 帶 `render_id`／`scope="clip"`，`probes.video_effects.clip_luts[render_id]` 有明細）。全域 `video_effects` 仍在 concat/轉場後套用，兩者可同時使用。
- **overlays**：`start_sec`／`end_sec` 是**相對該片段在 timeline 的 placement 起點**（秒；`end_sec=null` 到片段結尾），assemble 會換算成全域 `enable='between(t,start,end)'` 時間窗（`Timeline.effective_overlays()`）；路徑仍限 `data_root`、`x_px`／`y_px` 仍驗畫面範圍、`start_sec` 必須小於片段有效時長（approve/assemble 驗證 422 `invalid_timeline`），缺檔／壞檔 preflight 仍回 `overlay_missing`／`overlay_not_decodable`。註：與 `xfade` 轉場重疊的片段，placement 區間包含重疊段，逐片段 overlay 在重疊段會延伸到相鄰畫面（需要精確邊界時請用全域 overlay）。
- **manifest／回應**：`assemble` 回應與 `assemble_manifest.json` 的 `effects` 新增 `clip_video_effects{render_id: {...}}`、`clip_overlays{render_id: [...]}`、`effective_overlays[]`（換算後的全域時間窗）；`timeline.clips[]` 含逐片段 `video_effects`／`overlays`。
- **resolve-export**：FCPXML／EDL 不表示逐片段完稿效果，含 `clip_video_effects`／`clip_overlays` 的 cut 會落近似 hard-cut 1x 佈局並在 `effects_not_exported[]` 明列 `clip_video_effects`／`clip_overlays`；回應 `timeline.clips[]` 保留各片段設定值（`video_effects`／`overlays`）供手動重做。
- **測試**：`backend/tests/test_delivery_per_clip_effects.py`（純 filter graph／per-clip partial LUT／placement 換算、cut API＋approve 驗證、缺失逐片段 overlay preflight、resolve-export 近似回退與 `clip_video_effects`／`clip_overlays`、真實 ffmpeg 逐片段 eq/unsharp/overlay assemble 與 manifest）。

## 3. 測試與冒煙

- `backend/tests/test_delivery_templates.py`：模板目錄／別名（不再有 `source`/`original`）／32 倍數生成映射與 `auto_fit`、auto/pad/crop/stretch filter、1080p/4K/9:16 argv、`GET /delivery-templates`、未知模板與 `fps` 無模板 422、`Settings.delivery_template` 啟動驗證（非法值 ValidationError、別名正規化）、請求／回執參數不一致 409 `delivery_params_mismatch`（別名視為相同）、strict 下模板尺寸不符 409（含 `outputs` 雙變體）、fake runner 單次模板＋字幕燒錄（ASS 改寫與暫存清理）、adapt ASS PlayRes/字級/邊界單元測試、真實 ffmpeg 1080p（auto crop）／9:16（4:3 來源 auto pad）／4K（0.25s）輸出尺寸、**音訊 packet hash 與來源一致（copy 驗證）**、manifest/audit 模板欄位；libass 可用時另有真實單次模板＋燒錄測試；新增 `test_estimate_delivery_size_for_long_form_4k`（4K 120s／180s 估算：525 MB／787.5 MB 單一變體、1,050 MB／1,575 MB 兩變體）、`test_deliver_real_template_4k_duration_bitrate_and_size_validation`（2s 真實 4K 交付：3840×2160、48 幀、2.0s、平均碼率 2–45.5 Mbps、大小對估算 0.1–1.4 倍）與 opt-in `test_deliver_real_template_4k_long_form_optional`（設 `TELA_4K_LONG_SMOKE_SECONDS=120` 才跑，預設 skip）。
- `backend/tests/test_delivery_effects.py`：Clip 速度幾何、整數輸出幀驗證、Transition 重疊與 validation、xfade/atempo/asetrate（含 44.1k 修正順序）／overlay/unsharp filter 與 argv、PiP filter、字幕 retime（速度＋轉場）、cut API 效果 plan 與 invalid timeline、缺失 overlay preflight（`overlay_missing`）、overlay 路徑 sandbox／時間窗／x,y 邊界、純音檔 overlay preflight（`overlay_not_decodable` + `no_video_stream`）、真實 ffmpeg assemble（2 段 1s 素材：r1 2x 速度＋fade 轉場＋水印＋PiP＋sharpen/eq；另 44.1k 2x 變調測試音訊／視訊 1.0s 對齊）；新增 stabilize／LUT 7 個測試：模型範圍與 filter 字串（含路徑 escaping）、filter graph（`vidstabtransform`／`lut3d`＋`split`/`blend`，缺 transform 檔回 TimelineError）、`build_stabilize_analysis_commands` argv、runner filter 路徑沙箱（`file/input/result=` 擋 data_root 外）、cut API plan／`probes.video_effects`／fake runner 執行（analysis 先於 concat）／`stabilize_filter_unavailable`（strict 422）／`lut_filter_unavailable`、LUT 路徑政策（data_root 外 `invalid_path`、非 `.cube` `invalid_timeline`、缺檔 `lut_missing`）、真實 ffmpeg LUT 0.5 強度 blend，以及真實 stabilize 條件測試（有 libvidstab 就真跑兩遍並檢查 `.trf`；沒有就驗證清楚 preflight 錯誤）。
- `backend/tests/test_delivery_resolve_export.py`：速度≠1＋轉場 cut 的近似回退（`export_layout=approximate_hard_cut_1x`、`effects_not_exported=["speed","transitions"]`）；`test_fcpxml_export_native_cross_dissolve_transitions`（3 clips、fade 12 + dissolve 6：`export_layout=fcpxml_transitions`、126 幀、offsets/durations、`<transition>`×2、`<effect>` Cross Dissolve、filter-video ref、handle 檢查、`resolve_effect_name="交叉叠化"`／`resolve_transition_type="Cross Dissolve"`、relink manifest、cached 重播；**EDL 同一組轉場改驗 `edl_dissolves`、標準兩行事件（零長度 C from 行 `002 C 36..36 36..36` + `002 D 012` 等）、`TO CLIP NAME`、EFFECT NAME、`dissolve_events_match`／`event_line_count_matches`／`event_structure_valid`、cached，並驗 EDL 真機已驗標記（`nle_import_verified=true`、`nle_import_verified_with` 含 `EDL import`、`nle_import_caveats=["center_aligned_offline_default_1080p_no_audio"]`、`resolve_effect_name="交叉叠化"`）**）；`test_fcpxml_maps_fadeblack_fadewhite_wipe_and_slide_to_builtin_transitions`（5 clips × 4 轉場：`Fade To Color`／`Wipe`／`Slide` 3 個 `<effect>`、同 effect 共用 ref、`mapping="closest_builtin"`、`Fade To Color`／`Wipe` `verified_in_nle=true`（`浸入颜色叠化`／`Dip To Color Dissolve`、`边缘划像`／`Edge Wipe`）、`Slide` false（Resolve 取代成 `边缘划像`／`Edge Wipe`）、整體 `nle_import_verified=false`、`nle_unverified_effects=["Slide"]`、`nle_import_caveats`、`transition_effect_uids_match`）；`test_transition_mapping_table_matches_resolve_verification`（逐類 12 種 FCPXML＋4 種 EDL mapping 的實際 Resolve 顯示名／TransitionType／`verified_in_nle`／`verification_level`／`parameter_fidelity` 對照表，僅 Slide 在 FCPXML 未驗、EDL fade/dissolve 已驗帶 caveat、fadeblack/fadewhite 未驗；fadeblack `default_black_matches` 為 exact）；`test_single_transition_export_verification_levels`（單類匯出：fade → `nle_import_exact=true`／`exact`；fadeblack → exact＋caveats=[]；fadewhite → `with_caveats`＋caveats=`["colour_not_encoded"]`＋`nle_import_verified_with` 後綴「parameters not encoded: colour_not_encoded」；wipeleft → `with_caveats`；slideleft → `unverified`；EDL fade／dissolve → `with_caveats`＋caveats=`["center_aligned_offline_default_1080p_no_audio"]`＋後綴「caveats: …」；EDL fadeblack／fadewhite → `unverified`）；`test_fcpxml_mixed_cross_dissolve_and_builtin_reports_partial_verification`（fade＋slideleft：已驗＋未驗 effect 同時出現 → 整體 false、`nle_import_verified_effects=["Cross Dissolve"]`、`nle_unverified_effects=["Slide"]`）；`test_fcpxml_and_edl_fall_back_when_mapping_is_missing`（monkeypatch 移除 wipeleft FCP 映射 → 近似回退 `unsupported_types=["wipeleft"]`；EDL wipeleft 無映射 → 近似回退、無 D 行）；`test_edl_dissolve_export_and_wipe_fallback`（fade 12＋fadeblack 6 → 兩行事件 `002 C zero + 002 D 012`／`003 C zero + 003 D 006`、record-in/out 36/78/126、`FROM/TO CLIP NAME`、`CROSS DISSOLVE`／`DIP TO BLACK`、mapping `cmx3600_dissolve`（已驗）／`approximate_dissolve`（未驗、`dip_colour_not_represented`）、cached；wipeleft → EDL 近似回退）；`test_fcpxml_cache_invalidated_when_transition_layout_changes` 與 `test_fcpxml_cached_validation_failure_regenerates_instead_of_500`（舊／壞快取不 500）。
- 前端：`npm run build`（tsc＋vite）通過、`npm run smoke` 通過、`npx playwright test e2e/timeline.spec.ts` **7 passed**（含新增 2 個 clip player 測試）。
- 本機（macOS，ffmpeg 9.0.1（無 libass／無 libvidstab）、Python 3.15.2）：`ruff check . ../scripts/adapters ../scripts/resolve` 0 issues、`compileall` OK、完整 `pytest -q` 見 [`IMPLEMENTATION_STATUS.md`](IMPLEMENTATION_STATUS.md) §3.2（本次新增後於 §3.2 記錄最終數字；stabilize 真實測試在本機走 preflight 分支、LUT 真實測試通過）。
- **Windows 主機（`Windows 主機`／`<host>`）真機冒煙（2026-12-22，SSH 可用）**：在 `<tela-root>\tela-edit-leftovers-smoke-20261222-0635`（ASCII 暫存目錄，已清理）複製本分支 backend，使用 `<tela-root>\app\.venv\Scripts\python.exe`（Python 3.14.7、fastapi 0.168.3、pytest 9.2.0）＋ `<tela-root>\tools\ffmpeg\bin\ffmpeg.exe`（9.0-full_build，ffmpeg filters 有 `vidstabdetect`／`vidstabtransform`／`lut3d`／`xfade`／`unsharp`／`scale2ref`），`TMP/TEMP` 指向隔離目錄、`PYTHONDONTWRITEBYTECODE=1`，**未動 `<tela-root>\app` 部署檔、未用 8765／17860**：
  - `pytest tests/test_delivery_effects.py tests/test_delivery_templates.py tests/test_delivery_ffmpeg_runner.py`（隔離 backend 複本）：全部通過（含真實 4K 2s、1080p、9:16、LUT blend、**真實 vidstab 兩遍**）。
  - 另以獨立 `win_smoke.py`（FastAPI TestClient、獨立 data root、真實 ffmpeg）跑 2 段 1s 素材：`clips`: r1 2x 速度、r2 正常；`transitions`: fade 6 幀；`overlays`: watermark PNG（top_right 0.2、opacity 0.8）＋PiP（r2 bottom_left 0.25）；`video_effects`: sharpen 0.3／contrast 1.05／saturation 1.1；assemble `execute=true, strict=true` → `executed=true`、expected 30 幀／1.25s、實際 probe 30 幀／1.259s、輸出 35,268 B；再 `deliver`（`mode=strict`、`burn_in=false`、`include_stems=false`）分別 `template=1080p` 與 `template=vertical_1080`：`delivery_template.verified=true`、`full_subs`／`full_nosubs` 均為 1920×1080（978,053／978,055 B、30 幀、1.259s、~6.2 Mbps）與 1080×1920（406,014／405,901 B、30 幀、1.259s、~2.6 Mbps）。
  - 隔離目錄已整棵刪除（`Test-Path` 回 `False`）；無常駐 uvicorn／無端口佔用（TestClient 進程內）。
  - **真 Resolve 匯入驗證（P1-1）**：同一隔離 backend 產生 3-clip（各 48 幀）＋fade 12＋dissolve 6、總 126 幀 FCPXML，`ResolvePython.exe scripts/resolve/resolve_bridge.py --launch-nogui --stop-resolve --delete-project --expected-frames 126` 匯入 DaVinci Resolve Studio 21.2.0.5：`ok=true`／`verified=true`／`warnings=[]`、0–126 幀、video track 5 items：`r1.mp4`(0–36)、`交叉叠化`(36–48，12 幀)、`r2.mp4`(36–78)、`交叉叠化`(78–84，6 幀)、`r3.mp4`(78–126)，位置與時長完全吻合；Resolve／Fusion 進程 0、暫存目錄已刪除。
- CI：既有 `backend` job（ruff → compileall → pytest）會自動涵蓋新測試；測試在無 ffmpeg 時以 lavfi 真實渲染測試自動 skip，純 filter／argv／API 測試仍會執行。

### 3.1 長片 4K 驗證與估算

- **實測（macOS + Windows 主機 都跑）**：2s 160×120 testsrc → 4K 模板（`-b:v 35M -maxrate 35M -bufsize 70M`）單一變體實際大小約 **7.38 MB、平均 ~29.5 Mbps**（詳見 test 斷言範圍 2–45.5 Mbps；`test_deliver_real_template_4k_duration_bitrate_and_size_validation` 驗證 3840×2160、48 幀、2.0s、audio copy、size 對估算 0.1–1.4 倍）；0.25s 短冒煙仍保留（6 幀、832,503 B）。
- **估算器**：`app/delivery/templates.py::estimate_delivery_size(template, seconds)`（`parse_bitrate_bps` 解析 `35M` 等）以模板 video bitrate 估 video bitstream 大小（不含 container overhead／copied audio），並計 `full_subs`＋`full_nosubs` 兩變體：

| 模板 | 目標 video bitrate | 60s 單變體 | 120s（2 分）單變體 | 180s（3 分）單變體 | 120s 兩變體 | 180s 兩變體 |
| --- | --- | --- | --- | --- | --- | --- |
| `1080p`／`vertical_1080` | 8 Mbps | 60 MB | 120 MB | 180 MB | 240 MB | 360 MB |
| `4k` | 35 Mbps | 262.5 MB | **525 MB**（500.7 MiB） | **787.5 MB** | **1,050 MB** | **1,575 MB** |
| `default` | CRF 18（無目標 bitrate） | 不估 | 不估 | 不估 | 不估 | 不估 |

- **長片真渲（2026-12-22，Windows 主機 `tela-nle-verify`）**：以真實 Ollie 成片（`r_b61a84a5b873`，12.25s／1376×768／24fps）用 ffmpeg loop 成精確 **120.000s（2880 幀）** 與 **180.000s（4320 幀）** 的來源（隔離 data root 複本），在 `Windows 主機`（40 邏輯核、ffmpeg 9.0-full_build）走真實 `POST /episodes/EP01/deliver`：`mode=strict`、`template=4k`、`burn_in=false`、`include_stems=false`、Q3 review 以 API 開立並判 pass（producer／reviewer 不同 token）。兩個長度都 **200、`degraded=false`、四個 gates 全通過**（`cut_frozen`／`tracks_fresh`／`q3_review`／`audio_license`）、`delivery_template.verified=true`（3840×2160、24fps、`effective_fit=crop`、`full_subs`＋`full_nosubs` 兩變體都 `verified=true`）。實測：

| 長度 | deliver 實際耗時 | 變體 | 檔案大小 | 平均總碼率 | video stream | 對估算（35 Mbps，單變體） | 音量（EBU R128） |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 120s | **261.95s**（4m22s，含 assemble＋兩次 4K 編碼） | `full_subs` | **483.72 MB**（461.31 MiB；483,721,164 B） | 32.248 Mbps | 32.050 Mbps | 估計 525 MB → **0.921×**（−41.28 MB，−7.9%） | −16.1 LUFS／true peak −4.9 dBTP／LRA 3.7 LU |
| 120s | 同上 | `full_nosubs` | **484.37 MB**（461.93 MiB；484,371,702 B） | 32.291 Mbps | 32.093 Mbps | 0.923×（−40.63 MB） | 同上（audio copy） |
| 180s | **395.58s**（6m36s） | `full_subs` | **724.50 MB**（690.93 MiB；724,497,359 B） | 32.200 Mbps | 32.001 Mbps | 估計 787.5 MB → **0.920×**（−63.00 MB，−8.0%） | −16.1 LUFS／true peak −4.9 dBTP／LRA 3.7 LU |
| 180s | 同上 | `full_nosubs` | **725.53 MB**（691.92 MiB；725,533,599 B） | 32.246 Mbps | 32.047 Mbps | 0.921×（−61.97 MB） | 同上（audio copy） |

  - probe：兩個長度、兩個變體皆 **3840×2160／h264／yuv420p／24fps**，影片 2880／4320 幀、video duration 120.0／180.0s、container duration 120.088／180.048s（AAC 48 kHz stereo ~192.7／192.9 kbps，audio copy 自 assemble 的 −16 LUFS 母帶）；無 degrade、無 warning。
  - **與估算器對比**：實際碼率約 **32.0–32.3 Mbps**（35 Mbps ABR/maxrate 目標的 **0.915–0.923×**；`-maxrate 35M` 封頂，upscaled 1376×768 真實畫面在 `preset=medium` 下 libx264 略低於目標），單變體大小比 35 Mbps 估算少約 **7.7–8.0%**（120s −41 MB、180s −62 MB；兩變體合計 968.1 MB vs 1,050 MB、1,450.0 MB vs 1,575 MB）。估算表可視為**保守上限**（不會超估到失控，也不會低於 0.9×）；若要更貼近實測可乘 **~0.92**（但合成 testsrc 2s 樣本只有 ~0.84×，見上；不同內容仍會變動）。
  - **QA（`python -m app.qa`，`--expected delivery_manifest --loudness-target -16 --skip-asr --thumbnails 0`）**：120s `exit=0`／220.29s、180s `exit=0`／272.74s；兩者皆 **0 FAIL／0 hard failure**，13 PASS／4 SKIP／1 WARN（score 95，整體 `status=warn`，CI 硬門檻通過）。PASS 含 `container`／`video_stream`／`resolution`（3840×2160）／`fps`／`frame_count`（2880／4320）／`frame_timing`／`black_frames`／`freeze_frames`／`duration`／`audio_stream`／`silence`／`loudness_lufs`（−16.1 vs target −16±1）／`true_peak`（−4.9 ≤ −1）；SKIP 為 manifest 無期望規格的 `scene_cuts`／`audio_events`／`audio_sync`／`asr_alignment`。唯一 WARN 是 `subtitle_timing`：`burn_in=false` 時第一次 QA 回「no subtitle stream or sidecar file found」（未傳 observed sidecar）；以交付的 `EP01.srt` 作 `--subtitles` 重跑後改回「expected and observed subtitle files resolve to the same path; timing reconciliation skipped (independent expectation required)」（同源 SRT 不可自我對帳，硬失敗仍為 0，`status=warn`／score 95）。因此結論是：**strict deliver 通過；QA 硬門檻（exit 0／0 FAIL）通過，唯一 WARN 為字幕對帳（需獨立字幕期望或人工覆核，非交付內容缺陷）**。**注意 `burn_in=false`**：本次 4K 交付的 `full_subs` 與 `full_nosubs` 都沒有字幕流（內容等價，檔案大小僅差約 0.1%），**4K 字幕燒錄路徑的耗時／碼率未被本次驗收覆蓋**（`full_subs` 只是未燒錄副本＋SRT 側檔；4K＋`burn_in=true` 需另跑）。
- **opt-in 測試**：`test_deliver_real_template_4k_long_form_optional` 預設 skip；要真跑 2–3 分鐘 4K 時在隔離 data root／磁碟空間充足環境設 `TELA_4K_LONG_SMOKE_SECONDS=120`（或 180）跑該測試，會驗證 3840×2160、timeline 幀數 ±12、video/audio 時長 ±1s、平均碼率 1–45.5 Mbps、大小 0.1–1.4×估算，以及兩變體完整輸出。本次 120s／180s 真渲已在 Windows 主機 以真實 Ollie loop 素材完成（見上），資料與 QA 報告存於隔離工作區後已清除（摘要見 `docs/IMPLEMENTATION_STATUS.md` §11）。

## 4. 已知限制

1. 4K 自動測試預設以 2s 素材驗證碼率／時長／大小；120s／180s 長片真渲是 opt-in 測試（`TELA_4K_LONG_SMOKE_SECONDS`），本分支已在 Windows 主機 以真實 Ollie loop 素材真跑通過（120s 261.95s／483.7–484.4 MB、180s 395.58s／724.5–725.5 MB、平均 ~32 Mbps、−16.1 LUFS／−4.9 dBTP；strict deliver 與 QA 硬門檻均通過）；估算表基於目標 35 Mbps bitrate，實測約為 0.92×（`-maxrate 35M` 封頂與畫面複雜度影響），複雜畫面／container overhead 仍會有偏差。
2. 轉場只支援主 clips 邊界，不支援 intro/outro 之間的 xfade；FCPXML 全部 12 種 timeline 轉場型別都有 FCP 內建映射，且 12 類＋混合樣本已在 **Windows 主機 DaVinci Resolve Studio 21.2.0.5 headless 逐類真機匯入**（位置／時長全部吻合；詳見 [`NLE_IMPORT_VERIFICATION.md`](NLE_IMPORT_VERIFICATION.md)）：`fade`／`dissolve`→Cross Dissolve（`交叉叠化`，exact，已驗）；`fadeblack`／`fadewhite`→Fade To Color（`浸入颜色叠化`／Dip To Color Dissolve，`closest_builtin`，已驗；`fadeblack` 與 Resolve 預設黑吻合為 exact，`fadewhite` 顏色不編碼為 with_caveats）；`wipe*`／`smooth*`→Wipe（`边缘划像`／Edge Wipe，`closest_builtin`，已驗但方向／柔和度不編碼，Resolve 預設 Edge Wipe 方向與 ffmpeg 各方向的對應未做視覺驗證＝未知）；**`slide*`→Slide 在 Resolve 被匯入成 `边缘划像`／Edge Wipe（非 Slide），維持 `verified_in_nle=false`／Resolve 未驗**；Final Cut Pro 未測，UID 仍可能與實際 FCP 版本有出入。任何映射缺失／未知型別仍以近似 hard-cut 1x 回退並標 `effects_not_exported`／`unsupported_types`。EDL 只原生匯出 dissolve 類（**標準 CMX 3600 兩行**：零長度 C from 行＋`D NNN` incoming 行＋FROM/TO CLIP NAME＋EFFECT NAME）；**EDL 已在 Resolve 21.2.0.5 真機匯入**（`ImportTimelineFromFile` 直接支援 `.edl`）：`fade`／`dissolve` 的兩行事件匯入成 `交叉叠化`／Cross Dissolve，位置／時長／總幀數吻合（`verified_in_nle=true`），但 Resolve 會置中 dissolve（clip 剪接點移動半個 dissolve）、clip 離線、timeline 預設 1920×1080、audio track 0 items；`fadeblack`／`fadewhite` 的 `DIP TO BLACK/WHITE` 註解被忽略（只得到平凡 Cross Dissolve），維持 `approximate_dissolve`／`verified_in_nle=false`；wipe／slide／混合／>999 幀仍近似回退；audio acrossfade 在 FCPXML／EDL 均不匯出（audio hard-cut）；Premiere／Avid／Final Cut Pro 未測。`layout_version` 維持 3（匯出檔佈局未變，舊 v2 快取仍會自動重新生成）。
3. 影像穩定只在主 clips 套用（bookend intro/outro 不套），且需要 ffmpeg 有 `vidstabdetect`／`vidstabtransform`（本機 macOS ffmpeg 9.0.1 無；Windows 主機 ffmpeg 9.0-full_build 有並真跑通過）；LUT 只支援 3D `.cube`，`intensity<1` 用 split/blend（多一層 filter）；逐片段調色、PiP 音訊混音、旋轉／裁切自訂仍不做；`fit=crop` 跨比例（如 16:9→9:16）時字幕已改寫到目標 PlayRes 並單次燒錄，但原有換行寬度未重排，長句可能偏窄或溢出，建議交付前檢查或縮短行長。
4. 模板轉換是單次 libx264 重編碼；`default` 模板會重編成 1376×768，若只想原樣交付請不指定模板（`template=null`）。
5. 刪除 overlay／模板檔案的內容定址清理仍沿用既有 artifact 生命週期，無自動清理；bookend 路徑的舊有 sandbox 限制未改（overlay 已限制在 `data_root`）。
6. `scale2ref` 在 ffmpeg 9.0.1 可用但新版標記 deprecated；Windows 主機 ffmpeg 版本需確認，必要時改用新版 `scale` 相對寬度語法。
7. cut 片段播放器以 `GET /assets/{render_id}/content` 取整個 render 檔案成 blob URL（靜音、無縮圖／檔名 metadata、無 HLS/range streaming；大檔會整檔下載後才可播放），播放範圍靠 `<video>.currentTime` 在 trim 窗內 seek／停止；mock 模式只模擬進度；播放器不影響交付輸出。
