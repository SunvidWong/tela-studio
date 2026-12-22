# `scripts/resolve/resolve_bridge.py`

把 Tela Studio 的 FCPXML／EDL 精修包匯入本機 DaVinci Resolve，並輸出 JSON 回執。完整說明與 gpu-host 真機演練見 [`../../docs/RESOLVE_BRIDGE_AND_WEBHOOK.md`](../../docs/RESOLVE_BRIDGE_AND_WEBHOOK.md)。

## 需求

* DaVinci Resolve Studio 21.x（含 `fusionscript.dll` 與 Developer Scripting API；21.1+ 內建 `ResolvePython` 可直接 `import DaVinciResolveScript`）
* Resolve 需在執行中（GUI 或 `Resolve.exe -nogui`），或使用 `--launch-nogui` 由腳本啟動
* 以 GUI 既有實例連接時，需在 Resolve Preferences > System > General > External scripting 設為 `Local`

## 直接執行

```powershell
# 方式 1：用 Resolve 內建 Python（21.1+ 不需設環境變數）
$wd = 'A:\app\Blackmagic Design\DaVinci Resolve'
& "$wd\ResolvePython\ResolvePython.exe" scripts\resolve\resolve_bridge.py `
    --export '<tela-root>\...\EP01_fcpxml_export1.fcpxml' --format fcpxml `
    --project tela_EP01 --timeline EP01_cut_v1 --expected-frames 294 `
    --launch-nogui --stop-resolve --delete-project `
    --receipt '<tela-root>\temp\bridge_receipt.json'

# 方式 2：一般 Python 3.12+（需自行設定 API 路徑）
$env:RESOLVE_SCRIPT_API = 'C:\ProgramData\Blackmagic Design\DaVinci Resolve\Support\Developer\Scripting'
$env:RESOLVE_SCRIPT_LIB = 'A:\app\Blackmagic Design\DaVinci Resolve\fusionscript.dll'
$env:PYTHONPATH = "$env:RESOLVE_SCRIPT_API\Modules"
python scripts\resolve\resolve_bridge.py --export ... --project ... --timeline ...

# 只探測 Resolve 連線
& "$wd\ResolvePython\ResolvePython.exe" scripts\resolve\resolve_bridge.py --probe
```

常用參數：

| 參數 | 說明 |
| --- | --- |
| `--export PATH` | FCPXML／EDL 檔（必填，除非 `--probe`） |
| `--format fcpxml\|edl` | 未指定時依副檔名判斷 |
| `--project NAME`／`--timeline NAME` | 專案／時間線名稱；未指定時以匯出檔名＋時間戳產生 |
| `--expected-frames N` | 匯入後比對時間線長度（容差 ±1 frame），不符記 warning |
| `--subtitle SRT` | 嘗試以 scripting API 匯入 SRT（見下方限制） |
| `--include-subtitle-track` | 加一條空字幕軌 |
| `--export-project FILE.drp` | 另存 Resolve 專案 `.drp` |
| `--delete-project` | 匯入驗證／存檔後刪除專案（**只在本次新建立且名稱相符的專案**；既有同名專案只 warning、不刪除） |
| `--launch-nogui`／`--stop-resolve` | 自動啟動 `Resolve.exe -nogui`／結束時整樹關閉 |
| `--connect-timeout SEC` | 等待 Resolve scripting 就緒秒數（預設 120） |
| `--resolve-install-dir DIR` | 指定 Resolve 安裝目錄（預設由 `TELA_RESOLVE_INSTALL_DIR`／標準路徑／磁碟探測） |
| `--receipt PATH` | 寫出 JSON 回執（stdout 亦印最後一行 JSON） |
| `--probe` | 只檢查 Resolve 連線與版本 |

## 回執格式

`ok`、`verified`、`subtitles_imported`、`status`（`pushed`／`pushed_unverified`／`failed`／`probe_ok`）、`resolve`（version／launch_nogui／connect_wait_sec）、`export`（path／format／sha256／size_bytes）、`project`（created／saved／exported／deleted／delete_skipped_reason）、`timeline`（start/end/reported_frames、track_counts、tracks、settings）、`subtitles`、`verification`（expected/reported frames、duration.matches、`checks{expected_frames_provided,frame_count_matches,project_saved,subtitle_import_ok,subtitles_content_imported}`、`verified`）、`warnings`、`error{code,message,details}`。

`ok=true` 只表示匯入流程完成；**`verified` 才是檢查結果**：frame 數必須有 `--expected-frames` 且相符、`SaveProject()` 必須成功、SRT 若觸發 rollback 必須成功還原 timeline 長度，且若指定了 `--subtitle`，SRT 內容必須真的匯入（`subtitles_content_imported=true`，被 rollback 則 `subtitles_imported=false`）。任一不符 → `verified=false`、`status=pushed_unverified`（程序 exit code 仍 0，供 API 寫回降級回執）。連線／匯入失敗時 exit code 非 0（`resolve_not_running`／`resolve_script_api_missing` 等為 2）。

## 已知限制

* Resolve 21.2 的 scripting API 匯入 SRT 會把字幕 cues 附加在時間線末端並延長 timeline；bridge 會自動 rollback（刪除字幕軌、還原長度）並記 warning，只保留空字幕軌。SRT 請在 Resolve UI 手動拖入（或待 Blackmagic 修正 API）。
* Resolve 啟動需要完整系統環境變數；bridge 以完整 env 啟動，但會過濾 `PYTHON*`／`RESOLVE_SCRIPT_*` 避免影響 Resolve 內嵌 Python。
* `--project`／`--timeline` 限 `^[\w .\-()]+$`、≤120 字、不得以 `-` 開頭；`TELA_RESOLVE_BRIDGE_CMD` 模板雖逐 token 替換，**不要**把 placeholder 包進 `cmd /c`／`powershell -Command` 等 shell。
* API `POST /resolve-bridge` 另有同 data_root 進程內鎖（並發 409 `resolve_bridge_busy`）與 `Idempotency-Key` 支援；本 CLI 本身不處理解決方案鎖。
* 真機演練已驗證 FCPXML（12 類轉場＋混合時間線）與 EDL dissolve（`MediaPool.ImportTimelineFromFile` 直接支援 `.edl`；Resolve 會置中 dissolve、clip 離線、timeline 預設 1920×1080、無音軌事件、`DIP TO BLACK/WHITE` 註解被忽略），詳見 [`../../docs/NLE_IMPORT_VERIFICATION.md`](../../docs/NLE_IMPORT_VERIFICATION.md)；Resolve 內渲染輸出仍未實測。
