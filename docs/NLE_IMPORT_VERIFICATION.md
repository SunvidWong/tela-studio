# FCPXML / EDL 轉場真機匯入驗證（DaVinci Resolve Studio 21.2.0.5）

本報告記錄 2026-12-22 在 `Windows 主機`（`<host>`）以 **真實 DaVinci Resolve Studio 21.2.0.5 headless** 匯入 Tela Studio 匯出的每一類轉場 FCPXML 與 CMX 3600 EDL dissolve 的結果。所有結果都是實際匯入後從 Resolve scripting API 讀出的 timeline items（名稱／位置／時長／TransitionType），並回寫到 `backend/app/delivery/resolve_export.py` 的映射表與 `transition_export` 回應欄位。

> **NLE 範圍**：本專案（含 Tela Studio 的交付、`resolve-export`、`resolve_bridge`）的剪輯與交付目標 **只有 DaVinci Resolve**（Windows 主機 headless 與 macOS 開發機互動桌面 GUI，21.2.0.5）；**Final Cut Pro 不適用、不列入支援**——FCPXML 只是交換格式的名稱由來，FCP 的 FxPlug UID 取自公開 `Filters.bundle` 清單，FCP 本身未實測、也不在驗收範圍。`nle_import_verified_*` 一律以 Resolve 為準。

> 對應程式碼：`backend/app/delivery/resolve_export.py`（`FCPXML_EFFECTS`、`FCPXML_TRANSITION_MAP`、`EDL_DISSOLVE_VERIFICATION`、`_transition_mapping_entry`、`build_export_context`）。
> 對應測試：`backend/tests/test_delivery_resolve_export.py`（`test_transition_mapping_table_matches_resolve_verification` 及轉場／EDL 匯出測試）。
> 相關文件：[`EDITING_EFFECTS_AND_TEMPLATES.md`](EDITING_EFFECTS_AND_TEMPLATES.md) §2.7、[`RESOLVE_BRIDGE_AND_WEBHOOK.md`](RESOLVE_BRIDGE_AND_WEBHOOK.md) §A。

## 1. 環境與隔離

| 項目 | 實際值 |
| --- | --- |
| 主機 | `Windows 主機`（`<host>`），SSH `owner` |
| Resolve | `A:\app\Blackmagic Design\DaVinci Resolve\Resolve.exe -nogui`；`resolve.GetVersionString()` 回 **21.2.0.5**（Resolve Studio） |
| Resolve Python | `ResolvePython\ResolvePython.exe` 載入 `DaVinciResolveScript`；匯入以 `MediaPool.ImportTimelineFromFile(filePath, importOptions)` 進行 |
| 隔離工作區 | `<tela-root>\tela-nle-verify-20261222`（ASCII 暫存，已於演練後整棵刪除） |
| 受測程式碼 | 本分支 HEAD 的 `backend`／`scripts`／`sdk` 以 `git archive` 複製到 `<tela-root>\tela-nle-verify-20261222\src`（未改動 `<tela-root>\app` 部署檔） |
| Python 執行環境 | `<tela-root>\app\.venv\Scripts\python.exe`（僅唯讀使用既有 venv 套件）＋ `<tela-root>\tools\ffmpeg\bin\ffmpeg.exe`（9.0-full_build） |
| 資料隔離 | 獨立 data root `<tela-root>\tela-nle-verify-20261222\data`（SQLite＋artifacts），未寫入正式 DB／`projects\` |
| 資源 | 未佔用 8765／17860，未觸碰 Ollama 11434；Resolve 由 probe 腳本啟動並在結束時以 `taskkill /F /T` 整棵關閉 |

### 1.1 匯出樣本

以真實 app 程式碼（`create_app` + FastAPI `TestClient`，隔離 data root）建立 3 段真實媒體片段（ffmpeg `testsrc2` 1376×768／24fps／48 幀，含 AAC 音訊），系列 1376×768／24fps／native 音訊，對每類轉場建立一個 `POST /episodes/EP01/cuts` → `POST /cuts/{id}/approve` → `GET /episodes/EP01/resolve-export`：

- **12 個單類 FCPXML**：`fade`、`dissolve`、`fadeblack`、`fadewhite`、`wipeleft`、`wiperight`、`wipeup`、`wipedown`、`smoothleft`、`smoothright`、`slideleft`、`slideright`；每支 3 clips 各 48 幀、兩個同類轉場（12 幀與 6 幀），匯出預期：clip1 `0–36`、transition `36–48`（12 幀）、clip2 `36–78`、transition `78–84`（6 幀）、clip3 `78–126`，總 **126 幀**。
- **1 個混合 FCPXML**：5 clips 各 48 幀，依序 `fade`(12)、`fadeblack`(12)、`wipeleft`(12)、`slideleft`(12)，預期 transitions 在 `36//12`、`72/12`、`108/12`、`144/12`，總 **192 幀**。
- **2 個 CMX 3600 EDL（dissolve）**：
  - `dissolve.edl`：3 clips（各 48 幀）＋ `fade` 12 幀 ＋ `fadeblack` 6 幀（總 126 幀；標準兩行 `C` zero-length from 行 ＋ `D NNN` incoming 行；`EFFECT NAME: CROSS DISSOLVE`／`DIP TO BLACK`）。
  - `dissolve_only.edl`：2 clips（各 48 幀）＋ `dissolve` 12 幀（總 84 幀）。

### 1.2 匯入與讀取方式

`nle_resolve_probe.py`（工作區內暫存腳本，重用 `scripts/resolve/resolve_bridge.py` 的 `detect_install_dir`／`build_script_env`／`launch_resolve_nogui`／`wait_for_resolve`／`stop_process_tree`）啟動一次 Resolve headless，對每個匯出檔在獨立新專案中呼叫 `ImportTimelineFromFile(path, {"timelineName": ..., "importSourceClips": True, "sourceClipsPath": ...})`，然後遍歷 `Timeline.GetItemListInTrack("video"|"audio"|"subtitle", track)` 讀取每個 item 的：

- `GetType()`（`video`／`transition`／`audio`）
- `GetName()`（Resolve 實際顯示名稱，本機中文 UI：`交叉叠化`／`浸入颜色叠化`／`边缘划像`）
- `GetStart()`／`GetEnd()`／`GetDuration()`（影格）
- `GetMediaPoolItem()`（是否連結到 media pool；EDL 為 `None`＝離線）
- `GetProperties()`（`TransitionType` 正規英文名、`TransitionDuration`、`TransitionAlignment`）

每個專案匯入後 `SaveProject()`、`CloseProject()`、`DeleteProject()` 全部成功（`saved=true`、`deleted=true`），沒有匯入例外或 warning。

## 2. FCPXML 逐類結果（Resolve 21.2.0.5）

### 2.1 匯入結果總表

所有 12 類 FCPXML 匯入後 timeline 皆為 **126 幀／24fps／1376×768**、video track 1（5 items）、audio track 1（3 個 clip items，0–36／36–78／78–126 與輸出預期一致）。每個 transition item 的位置／時長都與匯出預期完全一致：`start=36/end=48/dur=12` 與 `start=78/end=84/dur=6`。

| ffmpeg／timeline type | FCPXML effect（uid） | Resolve `GetName()`（實際顯示名） | Resolve `TransitionType` | `TransitionAlignment` | `verified_in_nle` | `verification_level` | `parameter_fidelity` |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `fade` | Cross Dissolve `FxPlug:4731E73A-…-AE85B1761265` | **交叉叠化** | `Cross Dissolve` | `right` | **true** | `exact` | `exact` |
| `dissolve` | Cross Dissolve（同上） | **交叉叠化** | `Cross Dissolve` | `right` | **true** | `exact` | `exact` |
| `fadeblack` | Fade To Color `FxPlug:F779C565-…-0374B4DB8F5C` | **浸入颜色叠化** | `Dip To Color Dissolve` | `right` | **true** | `exact` | `default_black_matches`（與 Resolve 預設黑吻合） |
| `fadewhite` | Fade To Color（同上） | **浸入颜色叠化** | `Dip To Color Dissolve` | `right` | **true** | `with_caveats` | `colour_not_encoded`（**白色不編碼**，Resolve 用預設黑；需在 NLE 手動改白） |
| `wipeleft` | Wipe `FxPlug:857E2FBA-…-CE6ABC1F65D8` | **边缘划像** | `Edge Wipe` | `right` | **true** | `with_caveats` | `direction_softness_not_encoded`（方向對應未知） |
| `wiperight` | Wipe（同上） | **边缘划像** | `Edge Wipe` | `right` | **true** | `with_caveats` | `direction_softness_not_encoded`（方向對應未知） |
| `wipeup` | Wipe（同上） | **边缘划像** | `Edge Wipe` | `right` | **true** | `with_caveats` | `direction_softness_not_encoded`（方向對應未知） |
| `wipedown` | Wipe（同上） | **边缘划像** | `Edge Wipe` | `right` | **true** | `with_caveats` | `direction_softness_not_encoded`（方向對應未知） |
| `smoothleft` | Wipe（同上） | **边缘划像** | `Edge Wipe` | `right` | **true** | `with_caveats` | `direction_softness_not_encoded`（方向對應未知） |
| `smoothright` | Wipe（同上） | **边缘划像** | `Edge Wipe` | `right` | **true** | `with_caveats` | `direction_softness_not_encoded`（方向對應未知） |
| `slideleft` | Slide `FxPlug:6AAB0D54-…-D352A5ED1648` | **边缘划像** | `Edge Wipe` | `right` | **false** | `unverified` | `direction_not_encoded_resolve_substitutes_edge_wipe`（**Resolve 用 Edge Wipe 取代 Slide**） |
| `slideright` | Slide（同上） | **边缘划像** | `Edge Wipe` | `right` | **false** | `unverified` | `direction_not_encoded_resolve_substitutes_edge_wipe`（**Resolve 用 Edge Wipe 取代 Slide**） |

- `verified_in_nle=true` 的定義：Resolve 匯入後轉場 **effect 類別符合映射**（Cross Dissolve／Dip To Color Dissolve／Edge Wipe）、**位置與時長與匯出預期完全一致**。FCPXML 未能編碼的參數（`fadewhite` 顏色、wipe 方向／柔和度、slide 方向）記錄在 `parameter_fidelity`，不影響「已匯入且落在正確位置／時長」的判定。
- **`verification_level` 區分「精確」與「有 caveat」**：`exact`＝已驗且無 caveat（`parameter_fidelity` 為 `exact` 或 `default_black_matches`）；`with_caveats`＝已驗但 `nle_import_caveats` 非空（fadewhite、wipe*／smooth*、EDL fade／dissolve）；`unverified`＝有未驗 effect 或未驗 mapping（Slide、EDL fadeblack／fadewhite）。頂層另提供 `nle_import_exact`（=`nle_import_verified and not nle_import_caveats`）；有 caveat 時 `nle_import_verified_with` 會加上後綴 `; parameters not encoded: …`（FCPXML）或 `; caveats: …`（EDL），呼叫方不必只憑 `nle_import_verified` 猜測保真度。
- **Slide 是唯一未通過的類別**：Resolve 21.2.0.5 把 FCP `Slide`（`FxPlug:6AAB0D54-…`）匯入成 `边缘划像`（`Edge Wipe`），而不是任何滑移類轉場（單獨 `slideleft.fcpxml`、`slideright.fcpxml` 與混合時間線都得到相同結果）。因此 `slideleft`／`slideright` 的 `verified_in_nle=false`，含 Slide 的匯出整體 `nle_import_verified=false` 並列在 `nle_unverified_effects=["Slide"]`。
- `fadewhite` 仍標 `verified_in_nle=true` 僅代表 Resolve 辨識為 `Dip To Color Dissolve` 且位置／時長正確；**顏色參數不編碼**（Resolve 用預設黑色 dip），`parameter_fidelity="colour_not_encoded"`、`verification_level="with_caveats"`、`nle_import_caveats` 會明確列出，`nle_import_exact=false`。若需要白色過場請在 Resolve Inspector 改顏色（或視為近似）。`fadeblack` 則因 Resolve 預設黑 dip 與 ffmpeg fadeblack 吻合，`parameter_fidelity="default_black_matches"`、`verification_level="exact"`、不列入 caveat。

### 2.2 混合時間線（5 clips × 4 類）

`mixed_fade_fadeblack_wipe_slide.fcpxml`（總 192 幀、24fps、1376×768）video track 1 共 9 items：

| 類型 | 名稱 | Resolve `TransitionType` | start–end／dur（幀） | 預期 |
| --- | --- | --- | --- | --- |
| video | `clip1.mp4` | — | 0–36／36 | 0–36／36 |
| transition | 交叉叠化 | Cross Dissolve | 36–48／12 | 36–48／12 |
| video | `clip2.mp4` | — | 36–72／36 | 36–72／36 |
| transition | 浸入颜色叠化 | Dip To Color Dissolve | 72–84／12 | 72–84／12 |
| video | `clip3.mp4` | — | 72–108／36 | 72–108／36 |
| transition | 边缘划像 | Edge Wipe | 108–120／12 | 108–120／12 |
| video | `clip4.mp4` | — | 108–144／36 | 108–144／36 |
| transition | 边缘划像 | Edge Wipe | 144–156／12 | 144–156／12（slideleft → Resolve 仍為 Edge Wipe） |
| video | `clip5.mp4` | — | 144–192／48 | 144–192／48 |

混合時間線整體 `nle_import_verified=false`（因含 Slide）、`nle_import_verified_effects=["Cross Dissolve","Fade To Color","Wipe"]`、`nle_unverified_effects=["Slide"]`。

## 3. EDL dissolve 真機匯入結果（Resolve 21.2.0.5）

### 3.1 API 支援與嘗試

- Resolve scripting API 文件（`DaVinciResolveScript.pyi` 的 `MediaPool.ImportTimelineFromFile`）明載支援 `AAF/EDL/XML/FCPXML/DRT/ADL/OTIO`；實測 **EDL 可直接由同一個 `ImportTimelineFromFile` 匯入**（不需要另外的 Media Storage API）。第一次嘗試即回傳 timeline（無例外、無 fallback 嘗試）。
- 匯入時帶 `importSourceClips=true` 與 `sourceClipsPath`；Resolve 仍沒有把 EDL 的 `* SOURCE FILE:` 註解連結回真實媒體（`GetMediaPoolItem()` 全部 `None`，clip 名稱為 EDL 的事件 clip 名 `r1`／`r2`／`r3`——離線 clip）。

### 3.2 實際 timeline items

**`dissolve_only.edl`**（2 clips × 48 幀 ＋ `D 012`；匯出預期總 84 幀、dissolve 在 36–48）：

| item | 名稱 | Resolve `TransitionType` | start–end／dur（幀） | `GetMediaPoolItem` |
| --- | --- | --- | --- | --- |
| video | `r1` | — | 0–42／42 | `None`（離線） |
| transition | 交叉叠化 | Cross Dissolve（alignment=`center`） | **36–48／12** | — |
| video | `r2` | — | 42–84／42 | `None`（離線） |

- timeline 總長 **84 幀**（`GetStartFrame=0`／`GetEndFrame=84`）、24fps，但解析度為 Resolve 預設 **1920×1080**（EDL 不帶尺寸）、audio track 1 但 **0 items**（EDL 匯出只含 video 事件）。
- **dissolve 的 offset／duration 與匯出預期一致（36–48／12 幀）**，總幀數也一致。

**`dissolve.edl`**（3 clips × 48 幀 ＋ `fade` 12 幀 ＋ `fadeblack` 6 幀；匯出預期總 126 幀、transitions 36–48／78–84）：

| item | 名稱 | Resolve `TransitionType` | start–end／dur（幀） | 備註 |
| --- | --- | --- | --- | --- |
| video | `r1` | — | 0–42／42 | 離線；比 FCPXML 佈局多 6 幀（半個 dissolve） |
| transition | 交叉叠化 | Cross Dissolve（`center`） | **36–48／12** | 與預期一致 |
| video | `r2` | — | 42–81／39 | 離線；邊界被置中 |
| transition | 交叉叠化 | Cross Dissolve（`center`） | **78–84／6** | 與預期一致；**`DIP TO BLACK` 被忽略** |
| video | `r3` | — | 81–126／45 | 離線 |

- timeline 總長 **126 幀**、24fps、1920×1080、audio track 0 items。
- **Resolve 會把 EDL dissolve 置中（`TransitionAlignment="center"`）**：transition item 仍在 `[rec_in, rec_in+dur]`（36–48、78–84 與預期相同），但兩個 clip 的剪接點移到 `rec_in + dur/2`（42、81），代表剪接點比 FCPXML 佈局晚半個 dissolve、過場前後用到的素材幀與 FCPXML 佈局不同（差異為 12 幀轉場偏移 6 幀、6 幀轉場偏移 3 幀）。
- **`* EFFECT NAME: DIP TO BLACK` 註解被 Resolve 忽略**：兩個 dissolve 都匯入成平凡的 `交叉叠化`（`Cross Dissolve`），`fadeblack`／`fadewhite` 的調色 dip 沒有被表示。

### 3.3 結論與映射表更新

- EDL `fade`／`dissolve`（`mapping="cmx3600_dissolve"`）：`verified_in_nle=true`、`verification_level="with_caveats"`、`nle_import_exact=false`（Resolve 21.2.0.5 真機匯入，Cross Dissolve 位置／時長／總幀數吻合，但 `parameter_fidelity="center_aligned_offline_default_1080p_no_audio"`、`nle_import_caveats` 會帶出；`nle_import_verified_with` 附 `; caveats: center_aligned_offline_default_1080p_no_audio`）。
- EDL `fadeblack`／`fadewhite`（`mapping="approximate_dissolve"`）：**維持 `verified_in_nle=false`**（`parameter_fidelity="dip_colour_not_represented"`）；Resolve 實際得到 `交叉叠化`／`Cross Dissolve`，`DIP TO BLACK/WHITE` 註解無效。
- EDL wipe／slide／混合／>999 幀：維持近似 hard-cut 回退（無 `D` 行）。
- 混合 EDL（同時有 fade＋fadeblack）整體 `nle_import_verified=false`、`nle_import_verified_effects=["CROSS DISSOLVE"]`、`nle_unverified_effects=["DIP TO BLACK"]`；純 fade／dissolve 的 EDL 整體 `nle_import_verified=true` 並帶 EDL caveats。
- 先前文件寫「EDL 尚未在 Resolve 真機匯入」已更新；**Final Cut Pro 不適用（未列入支援、未實測）**，本專案剪輯用 DaVinci Resolve。EDL 的額外限制（置中、離線 clip、預設 1920×1080、無音軌事件）使 FCPXML 仍是 Resolve 的首選交換格式。

## 4. 對程式碼與 API 的影響

- `FCPXML_EFFECTS` 每個 effect 新增：`resolve_effect_name`（實際 Resolve 顯示名，本機中文 UI）、`resolve_transition_type`（`GetProperties()["TransitionType"]` 正規英文名）、`parameter_fidelity`；`verified_in_nle` 按實際結果逐類設定：
  - `cross_dissolve`／`fade_to_color`／`wipe` → `true`；`slide` → `false`。
- 新增 `EDL_DISSOLVE_VERIFICATION`：`fade`／`dissolve` → `verified_in_nle=true`、`verification_level="with_caveats"`（caveat：`center_aligned_offline_default_1080p_no_audio`）；`fadeblack`／`fadewhite` → `verified_in_nle=false`、`verification_level="unverified"`（`dip_colour_not_represented`）。
- `transition_export.mappings[]` 與 `timeline.transitions[]` 新增 `resolve_effect_name`、`resolve_transition_type`、`parameter_fidelity`、`verification_level`；新增 `FCPXML_TRANSITION_FIDELITY_OVERRIDES` 讓 `fadeblack` 標 `default_black_matches`（不列 caveat）。
- `transition_export` 新增 `nle_import_caveats`（不重複的參數／行為 caveat 清單）、`nle_import_exact`、`nle_import_verification_level`；`nle_import_verified`／`nle_import_verified_with`／`nle_import_verified_effects`／`nle_unverified_effects` 現在同時涵蓋 FCPXML 與 EDL（EDL 用 `RESOLVE_EDL_VERIFIED_WITH`），不再一律把 EDL 標 false，也不再一概把 FCPXML 全部標 true（Slide 例外）；有 caveat 時 `nle_import_verified_with` 會加上後綴（FCPXML `; parameters not encoded: …`、EDL `; caveats: …`）。
- `EXPORT_LAYOUT_VERSION` 維持 3（匯出的 FCPXML／EDL 檔案內容與佈局未變，改變的是回應的驗證標記；舊快取重讀仍由目前 ctx 重新產生 `transition_export`）。

## 5. 重現與清理

- 隔離工作區 `<tela-root>\tela-nle-verify-20261222`（`src`、`media`、`out`、`data`、`data4k_*`）與腳本 `gen_exports.py`／`nle_resolve_probe.py`／`longform4k.py` 均為暫存，**演練完成後已整棵刪除**（見下方清理紀錄）。
- probe 結束時已關閉由它啟動的 Resolve（`taskkill /F /T`）；Probe 結果中每個匯入的 `saved=true`、`deleted=true`，Resolve 專案庫沒有殘留專案。
- **清理紀錄（2026-12-22）**：`<tela-root>\tela-nle-verify-20261222` 與上傳的 `<tela-root>\tela-nle-verify-src.tgz` 已刪除（`Test-Path` 回 `False`）；Resolve／Fusion／ffmpeg 行程數 **0**；本機 8765／17860／17861 無本次 listener；Ollama 服務未被重啟或修改（僅既有 `ollama` 服務本身）。
- 未動 `<tela-root>\app` 部署檔、未佔用 8765／17860、未觸碰 Ollama 11434。

## 6. 限制

1. **Final Cut Pro 不適用**：本專案的剪輯／交付以 DaVinci Resolve 為唯一目標 NLE（見開頭「NLE 範圍」）；`nle_import_verified_*` 只代表 DaVinci Resolve Studio 21.2.0.5（Windows 主機 headless 與 macOS 開發機互動桌面 GUI 均已實測，見 [`RESOLVE_BRIDGE_AND_WEBHOOK.md`](RESOLVE_BRIDGE_AND_WEBHOOK.md) §A.9–§A.10）。FCP 的 FxPlug UID 來自公開 `Filters.bundle` 清單，Slide 在 Resolve 已被證實被替換成 Edge Wipe，FCP 本身未測、不列入支援。
2. **本文件當時只驗證 timeline item 結構**（名稱／類型／位置／時長／alignment／media pool 連結），沒有在 Resolve 內 render 或逐幀比對過場畫面；方向／顏色等參數未做視覺驗證（且 FCPXML 未編碼，已標在 `parameter_fidelity`）。後續 `tela-resolve-more` 已在同一台 Resolve 21.2.0.5 headless 真機用 Project Render API 渲染 Ollie 294 幀 FCPXML 成 MP4 H.264（1376×768／24fps／294 幀，ffprobe 驗證）並驗 SRT cues 置入與 burn-in（見 [`RESOLVE_BRIDGE_AND_WEBHOOK.md`](RESOLVE_BRIDGE_AND_WEBHOOK.md) §A.6–§A.7）；轉場本身的逐幀影像比對仍未做。
3. **Resolve 顯示名為中文 UI 字串**（`交叉叠化`／`浸入颜色叠化`／`边缘划像`）；正規英文名來自 `GetProperties()["TransitionType"]`（`Cross Dissolve`／`Dip To Color Dissolve`／`Edge Wipe`），不同 UI 語言版本的 `GetName()` 可能不同。
4. **EDL caveats**：Resolve 將 dissolve 置中（clip 邊界移動半個 dissolve）、clip 離線（`* SOURCE FILE` 註解無效）、timeline 預設 1920×1080、沒有音軌事件；`DIP TO BLACK/WHITE` 註解被忽略。
5. 本次只測 24fps／1376×768／12 與 6 幀轉場的樣本，未測其他 fps、解析度、超長 dissolve 或逐片段多軌情境。
6. 後續 `tela-resolve-more` 已補：headless Resolve 21.2.0.5 真渲染 Ollie FCPXML（MP4/H.264）與 `ExportProject` `.drp`、SRT cues 以 `Timeline.MoveItems` 校正、`--launch-gui` 與 External scripting 診斷（GUI 在非互動 SSH session 只驗連線／probe，專案庫寫入未驗）；詳見 [`RESOLVE_BRIDGE_AND_WEBHOOK.md`](RESOLVE_BRIDGE_AND_WEBHOOK.md) §A.6–§A.9。
7. macOS 開發機互動桌面 GUI（Resolve 21.2.0.5，非 headless）已於 2026-12-25 真機驗證 `CreateProject` → 兩個 FCPXML 匯入（126 幀含兩種轉場／96 幀硬切）→ `ExportProject` `.drp`＋`ArchiveProject` `.dra` → `CloseProject` → `DeleteProject`，timeline items 與 headless 逐類結果一致；詳見 [`RESOLVE_BRIDGE_AND_WEBHOOK.md`](RESOLVE_BRIDGE_AND_WEBHOOK.md) §A.10。
