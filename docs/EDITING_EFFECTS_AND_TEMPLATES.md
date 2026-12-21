# 剪輯效果與交付模板（Editing Effects & Delivery Templates）

本文件說明本分支新增的**進階剪輯效果**（`app/audio/timeline.py`、`app/delivery/timeline_build.py`、`app/delivery/assemble.py`）與**交付／匯出制式模板**（`app/delivery/templates.py`、`app/delivery/deliver.py`）。所有效果皆在既有 `POST /episodes/{ep}/cuts` / `PATCH /cuts/{id}` 的 `timeline` 設定內介面化，assemble 產生 deterministic ffmpeg plan 並在 `execute=true` 時真實執行；所有命令皆為 argv list（無 shell）、路徑受 `data_root` sandbox 限制。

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
                    "saturation": 1.1, "gamma": 1.0}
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
- PiP 影片比 `start_sec`–`end_sec` 窗口短時，`overlay` 預設 `eof_action=repeat`（重複最後一幀）；本版不提供 `eof_action` 參數，請確保 PiP 素材長度足夠（或接受凍結末幀）。`scale2ref` 已在 ffmpeg 9.0.1 驗證；新版 ffmpeg 標記 deprecated，gpu-host 部署版本需再確認（見限制）。

### 2.4 畫面修飾（`unsharp`／`eq`）

- `video_effects`：`sharpen`（0–1.5，`unsharp=5:5:<amt>:5:5:0`）、`brightness`（-1–1）、`contrast`（0.1–3）、`saturation`（0–3）、`gamma`（0.1–10），後四者進 `eq=...`；全為預設值時不輸出 filter。套用順序：主畫面拼接／轉場 → `eq`／`unsharp` → overlays → `-16 LUFS` 母帶。
- 未做：`vidstab` 穩定（需要 libvidstab 且兩遍分析）、LUT／調色曲線、逐片段效果、轉場以外的 NLE 特效。

### 2.5 assemble／resolve-export 與 ffmpeg 對照

| 效果 | ffmpeg filter | 備註 |
| --- | --- | --- |
| 轉場 | `xfade` + `acrossfade` | 需片段同解析度／pix_fmt（同系列生成通常一致） |
| 速度 | `setpts`、`fps`、`atempo`／`asetrate` | 輸出幀數與時長同步調整 |
| 水印／PiP | `-loop 1`、`scale2ref`、`overlay` | PiP 無聲；路徑受 sandbox |
|  sharpen／調色 | `unsharp`、`eq` | 套在主畫面後、overlay 前 |
| 影片交付模板 | `scale`、`pad`／`crop`、`setsar`、`fps`、libx264 | 音訊 `-c:a copy`；模板＋字幕為單次 `-vf "<template>,ass=..."` |

- `POST /episodes/{ep}/assemble` 回應新增 `effects`（`transitions[]` 含 `duration_sec`、`overlays[]`、`video_effects`、非 1x 的 `clip_speeds`）；`timeline.to_dict()`／`assemble_manifest.json` 也含 `transitions`／`overlays`／`video_effects`。
- `GET /episodes/{ep}/resolve-export`（FCPXML／EDL）在有速度／轉場／overlay／video_effects 時採**明確的近似 hard-cut 1x 佈局**：維持順序不重疊 offsets、`effective_frames` 使用來源有效幀（trim 後、不套速度）、總幀數為順序來源幀總和；回應與 relink manifest 加 `export_layout="approximate_hard_cut_1x"`、`effects_not_exported: ["speed","transitions",...]`（只列實際有使用的類別）與 `warning` 文字；FCPXML 轉場節點／EDL dissolve 仍未輸出，NLE 內需自行重建特效。無特效的 cut 為 `export_layout="source_hard_cut"`、`effects_not_exported=[]`（與舊版輸出一致）。
- 其他影響：`approve` 會驗 timeline；`impact` 計算 clips 時使用新的 `duration_sec`；`subtitles` retime 已按速度與重疊調整。

## 3. 測試與冒煙

- `backend/tests/test_delivery_templates.py`：模板目錄／別名（不再有 `source`/`original`）／32 倍數生成映射與 `auto_fit`、auto/pad/crop/stretch filter、1080p/4K/9:16 argv、`GET /delivery-templates`、未知模板與 `fps` 無模板 422、`Settings.delivery_template` 啟動驗證（非法值 ValidationError、別名正規化）、請求／回執參數不一致 409 `delivery_params_mismatch`（別名視為相同）、strict 下模板尺寸不符 409（含 `outputs` 雙變體）、fake runner 單次模板＋字幕燒錄（ASS 改寫與暫存清理）、adapt ASS PlayRes/字級/邊界單元測試、真實 ffmpeg 1080p（auto crop）／9:16（4:3 來源 auto pad）／4K（0.25s）輸出尺寸、**音訊 packet hash 與來源一致（copy 驗證）**、manifest/audit 模板欄位；libass 可用時另有真實單次模板＋燒錄測試。
- `backend/tests/test_delivery_effects.py`：Clip 速度幾何、整數輸出幀驗證、Transition 重疊與 validation、xfade/atempo/asetrate（含 44.1k 修正順序）／overlay/unsharp filter 與 argv、PiP filter、字幕 retime（速度＋轉場）、cut API 效果 plan 與 invalid timeline、缺失 overlay preflight（`overlay_missing`）、overlay 路徑 sandbox／時間窗／x,y 邊界、純音檔 overlay preflight（`overlay_not_decodable` + `no_video_stream`）、真實 ffmpeg assemble（2 段 1s 素材：r1 2x 速度＋fade 轉場＋水印＋PiP＋sharpen/eq；另 44.1k 2x 變調測試音訊／視訊 1.0s 對齊）。
- `backend/tests/test_delivery_resolve_export.py`：新增速度≠1＋轉場 cut 的 FCPXML／EDL 匯出測試：順序 offsets、來源幀範圍、`total_frames=180`、`export_layout=approximate_hard_cut_1x`、`effects_not_exported=["speed","transitions"]`、warning 與 relink manifest 一致。
- 本機（macOS，ffmpeg 9.0.1（無 libass）、Python 3.15.2）：`ruff check . ../scripts/adapters` 0 issues、`compileall` OK、完整 `pytest -q` **1624 passed, 4 skipped in 198.38s**（4 skip 含 libass 單次模板燒錄測試與平台守衛）。真實 4K 手動冒煙：0.25s 160×120 素材 → 3840×2160、6 幀、832,503 bytes、0.25s。
- Windows 主機（`127.0.0.1`）本次**未跑**（環境 SSH 回 `Permission denied (publickey,password,keyboard-interactive)`，無法在不動部署 app 的前提下遠端執行）；真機冒煙待有權限時以隔離 data root 重跑 `pytest tests/test_delivery_templates.py tests/test_delivery_effects.py`。
- CI：既有 `backend` job（ruff → compileall → pytest）會自動涵蓋新測試；測試在無 ffmpeg 時以 lavfi 真實渲染測試自動 skip，純 filter／argv／API 測試仍會執行。

## 4. 已知限制

1. 4K 自動測試只用 0.25s 短素材；長片 4K 編碼時間／碼率驗收未在主機量測。
2. 轉場只支援主 clips 邊界，不支援 intro/outro 之間的 xfade；resolve-export 以近似 hard-cut 1x 匯出（`effects_not_exported` 明示），不輸出 FCPXML transition／EDL dissolve。
3. 影像穩定（vidstab）、LUT、逐片段調色、PiP 音訊混音、旋轉／裁切自訂、cut 片段播放器前端未做；`fit=crop` 跨比例（如 16:9→9:16）時字幕已改寫到目標 PlayRes 並單次燒錄，但原有換行寬度未重排，長句可能偏窄或溢出，建議交付前檢查或縮短行長。
4. 模板轉換是單次 libx264 重編碼；`default` 模板會重編成 1376×768，若只想原樣交付請不指定模板（`template=null`）。
5. 刪除 overlay／模板檔案的內容定址清理仍沿用既有 artifact 生命週期，無自動清理；bookend 路徑的舊有 sandbox 限制未改（overlay 已限制在 `data_root`）。
6. `scale2ref` 在 ffmpeg 9.0.1 可用但新版標記 deprecated；gpu-host ffmpeg 版本需確認，必要時改用新版 `scale` 相對寬度語法。
