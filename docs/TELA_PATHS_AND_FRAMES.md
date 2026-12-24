# Tela 路徑別名與幀數／尺寸／分窗數學

> 本文件對應 `REPORT.md`（H3-tela-Studio 分析）的 **P0-3（Windows 非 ASCII 路徑兼容）**、**P1-1（幀數／尺寸／顯存／分窗規整）**，並附帶收錄 **P1-5** 的 `--vram-budget` 自動餘量公式。
>
> 新增程式（皆為獨立實作，未複製上游任何程式碼／文案／圖片；上游 `FX-FeiHou/H3-tela-Studio` 沒有 LICENSE，只能採用 REPORT.md 整理的事實與思路）：
>
> - `backend/app/core/paths.py` — Windows ASCII 路徑別名層、LoRA 絕對路徑、env 轉換、代碼頁診斷
> - `backend/app/engine/tela_frames.py` — 合法幀數 `17k+5`、時長換算、32 倍數尺寸、顯存分檔、分窗規劃、裁尾資訊
> - `backend/tests/test_core_paths.py`、`backend/tests/test_engine_tela_frames.py` — 單元／性質測試
>
> 本任務只新增以上檔案與本文件，沒有修改 `engine/tela.py`、`engine/base.py`、`generation/**`、`main.py`、`docs/API_AND_MCP.md`、`IMPLEMENTATION_STATUS.md`、`scripts/windows/README.md` 等 PR #61/#62 會動到的檔案。

## 1. 事實來源（REPORT.md）

### 1.1 P0-3 非 ASCII 路徑

- tela／ffmpeg 在 Windows 以**系統本地代碼頁（ACP／OEMCP）**開檔，工作台傳 UTF-8 路徑；路徑含中文（`<tela-root>`、模型／素材／輸出／快取／TEMP）時可能出現 `error 1113` 或 `No mapping for the Unicode character exists in the target multi-byte code page`。
- 上游思路：對含非 ASCII 的目錄建 **Windows junction**（不需管理員、不佔額外空間、原目錄不動）；對含非 ASCII 的檔名建**同盤硬連結**，別名保留原副檔名與可辨識的英文／數字前綴加短雜湊（tela 會由檔名辨認模型類型）；硬連結不可用（exFAT／FAT／跨盤）且檔案 ≤ 4 GiB 時複製到 alias cache。
- 啟動 tela 前把 `TELA_CACHE`、`TEMP`、`TMP` 等路徑換成 ASCII 別名；LoRA 在 tela 0.5.18+ 會把含 `/` 的名字當相對路徑，要傳**絕對路徑**；啟動失敗日誌出現 1113 時做代碼頁自檢（Windows build、ACP／OEMCP、哪些啟動參數含非 ASCII）。
- 我們原本沒有這層（全倉 `ascii` 多半只是 JSON 序列化選項），而 Windows 工作台預設資料根目錄就是 `<tela-root>`（見 `backend/app/core/config.py`），屬於換機器／換地區設定就可能投不上的隱患。

### 1.2 P1-1 幀數／尺寸／分窗

- `FPS = 24`、`MAX_SEC = 600`。
- 合法幀數只能是 **`17k + 5`**：`22, 39, 56, …, 14404`（k = 1…847；最大值 14404 是 600 s × 24 fps = 14400 往上取到合法檔）。
- 請求時長往下換算成幀數時**往上取到下一檔**；多出來的尾巴由後續 delivery 只重編碼視頻、複製音軌裁掉（`trim_extra_frames` 提供超出幀數）。
- 尺寸寬高都取 **32 的倍數**，範圍 **256–4096**；預設 `nearest`、同距（tie）向下，例如 1280×720 → 1280×704（720 距 704／736 各 16，取下），1248×704 不變。
- 單次生成幀數上限按顯存總量分檔：`≥ 30 GB → 651`、`≥ 22 → 481`、`≥ 14 → 362`、`≥ 10 → 243`、其餘 `141`。
- 長視頻分窗：窗口幀數與重疊幀數都必須是 `17n + 5`；預設窗口 preset `141 / 243 / 362 / 481`，重疊固定 `39`；步長 = `(窗口 - 重疊)` 向下取 17 的倍數（至少 17）；**最後一個窗口貼齊結尾**（不是從頭硬切）；成片 = 第一段整段 + 後續每段在上一次結束之後的新內容。
- P1-5 額外事實：`--vram-budget` 的「自動」= 顯卡總量減餘量；餘量 `≤ 8 GB 留 1 GB`、`8–24 GB 留 1.5 GB`、`≥ 24 GB 留 2 GB`，向下取 256 MB，下限 3072 MB。

### 1.3 許可證界線

REPORT §5 明確：上游倉庫**沒有 LICENSE**，預設全部權利保留，不可複製其代碼、中文文案、圖片、字體、圖示或編譯產物。本實作只採用「事實與思路」（引擎參數、數學公式、Windows 系統 API 行為、診斷知識），結構、命名、API 與測試均自行設計；本文件也不貼上游代碼或長段原文。

## 2. `backend/app/core/paths.py`

### 2.1 平台行為

| 平台／輸入 | `to_ascii_path(...)` 行為 |
| --- | --- |
| POSIX／macOS | **純 no-op**：原樣回傳輸入文字（不 resolve、不 absolute、不建立 alias root） |
| Windows，路徑全 ASCII | 原樣回傳輸入（不建立 alias root） |
| Windows，含非 ASCII 目錄 | 在 `alias_root/dirs/<10 位 sha1>` 建 **directory junction**，回傳 ASCII 絕對路徑 |
| Windows，含非 ASCII 檔案 | 建立**同盤硬連結**於 `alias_root/files/<10 位 sha1>/<ASCII 安全檔名>` |
| 硬連結失敗（exFAT／FAT／跨盤）且檔案 ≤ 4 GiB | 複製到同一 cache 路徑（`file-copy`）；> 4 GiB 則 fallback 回原路徑 |
| 任何失敗 | **不丟例外**：回傳原路徑，`AliasResult.kind = "fallback"` 並附 `reason` |

- `alias_root` 預設為 `data_root/cache/path-aliases`（`default_alias_root`），可用 `alias_root=` 參數、`data_root=` 參數或 `TELA_PATH_ALIAS_ROOT`／`TELA_DATA_ROOT` 環境變數覆寫；**不寫 `C:/ProgramData`**（`C:/ProgramData/**` 與 `C:/Windows/**` 會被拒絕並回 `alias_root_forbidden`），測試也不寫 C:。
- 若 `alias_root` 本身含非 ASCII（例如預設的 `<tela-root>\cache\path-aliases`），實體別名仍建在 `alias_root` 內，但對外透過同磁碟的 ASCII junction 錨點（預設 `<tela-root>\.tela-path-aliases\root-<hash>`，或由 `anchor_root=` 指定；C: 不做錨點）暴露成純 ASCII 路徑。錨點建立失敗時回 structured fallback。
- 檔名語意：`_ascii_safe_name` 保留原 ASCII 副檔名、抽出原檔名中可辨識的英文／數字片段作前綴（例如 `模型_v2.safetensors` → `v2-<8hex>.safetensors`），完全沒有可用前綴時用 `file-<8hex>`；同一來源路徑重複呼叫會重用同一個別名（`AliasResult.reused = True`），因為目標路徑由正規化絕對路徑的 SHA-1 前 10 位決定（目錄）／前 8 位（檔名）決定，本身就是冪等的 alias cache。
- 安全：不接受路徑穿越，alias 子目錄建立時逐層檢查不得是 symlink／reparse point，並確認 realpath 仍在 alias root 內（違者 `path_escape`）；alias root 本身是 symlink／reparse 時拒絕（`unsafe_alias_root`）；目標已存在但指向別的來源時回 `alias_conflict`，不覆蓋。

### 2.2 主要 API

```python
from app.core.paths import (
    AliasResult, PathOps, to_ascii_path, to_ascii_path_info,
    ascii_lora_arg, build_ascii_env, prepare_tela_paths, cleanup_aliases,
    cleanup_anchor,
    codepage_diagnostics, default_alias_root,
)
```

- `to_ascii_path(path, *, is_dir=None, alias_root=None, data_root=None, anchor_root=None, create_missing=False, max_copy_bytes=4 GiB, ops=None) -> str`：回傳可直接交給 tela／ffmpeg 的路徑；`to_ascii_path_info(...) -> AliasResult` 回傳結構化結果（`source`, `path`, `kind`, `aliased`, `reused`, `reason`, `source_abspath`）。
- `ascii_lora_arg(path, *, ...) -> str`：回傳 LoRA 用的**絕對 ASCII 路徑**；輸入若帶 `:<strength>[:fold|branch|ref]` 後綴會先拆出、Alias 後再原樣接回（保留 `:` 分隔符）；POSIX 只做絕對化，不改字元。
- `build_ascii_env(env=None, paths=None, *, data_root=None, alias_root=None, ...) -> dict[str, str]`：複製 `env`（`None` 時用 `os.environ` 複本），只轉換已知路徑變數（`TELA_CACHE`、`TEMP`、`TMP`、`TMPDIR`、`TELA_MODELS`、`TELA_OUTPUT_DIR`、`TELA_SPILL_DIR`、`H3_MODELS`、`TELA_PRESET`、`TELA_CONVERTED_DIR` 等）與 `paths` 額外項目；**無關 env 原樣保留**，不覆寫、不印出、不記錄 secrets。
- `prepare_tela_paths(*, data_root=None, models_dir=None, cache_dir=None, output_dir=None, temp_dir=None, preset=None, converted_dir=None, env=None, ...) -> PreparedTelaPaths`：把語意路徑（`models_dir`、`cache_dir`、`preset`、`converted_dir` 等）先過別名，回傳 `.env`／`.paths`／`.results`（`.to_dict()` 可序列化），並映射到 `TELA_MODELS`、`TELA_CACHE`、`TELA_OUTPUT_DIR`、`TEMP`/`TMP`/`TMPDIR`、`TELA_PRESET`、`TELA_CONVERTED_DIR`。
- `cleanup_aliases(alias_root, *, include_copies=False) -> CleanupReport`：只刪 symlink／junction／reparse point（不跟隨、不進入）與 `st_nlink > 1` 的硬連結；`st_nlink == 1` 的一般檔案（包含複製型 alias）預設**一律保留**，確保絕不誤刪真實檔案；`include_copies=True` 才額外刪除 `<alias_root>/files/` 下的單連結複製檔。alias root 本身是 symlink 時拒絕（`refused="unsafe_alias_root_symlink"`）。
- `cleanup_anchor(alias_root, *, anchor_root=None, ops=None) -> AnchorCleanupReport`：移除 `_prepare_alias_root` 為非 ASCII `alias_root` 在 ASCII anchor 目錄（預設 `<drive>:\.tela-path-aliases`）建立的 `root-<digest>` junction 錨點；只刪那個 reparse point（不穿越、不刪實體 alias root、不刪真目錄；同名真目錄回 `reason="anchor_not_reparse"`；刪除前核對 `same_target`，同名但指向別處的連結回 `reason="anchor_target_mismatch"` 不刪）；POSIX 回 `reason="posix_noop"`，ASCII alias_root 回 `reason="alias_root_ascii"`。
- `codepage_diagnostics(text=None, args=None, *, ops=None) -> dict`：非 Windows 回 `platform="posix"`、`noop=True`；Windows 回報 `windows_build`、`acp`、`oemcp`、`utf8_codepage_active`，並在文字含 `1113` 或 `No mapping for the Unicode` 時產生繁中建議（Windows build < 18362 提示過舊、ACP ≠ 65001 建議開 UTF-8 Beta 或改用 ASCII alias、列出含非 ASCII 的啟動參數索引）；`non_ascii_args[]` 同時給 `index`、`flag`（`--flag value` 分離寫法會代入前一個 `--*` 旗標名）與 `value`；敏感旗標（`--api-key`／`--token`／`--password` 等）的值會遮蔽為 `[redacted]`；不呼叫網路。

### 2.3 Windows 實作細節與限制

- 目錄連結優先呼叫 `_winapi.CreateJunction(source, dest)`，失敗才退回 `cmd /c mklink /J dest source`；junction 不需管理員權限、不佔額外空間、不改原目錄。**不使用 POSIX symlink 冒充 Windows junction**；`PathOps` 將所有 OS 呼叫抽象成可注入方法，測試在非 Windows 以 `PathOps(platform="win32")` 加 symlink 只驗證決策流程並明確標註，Windows 真 junction／硬連結由 `skipif sys.platform != "win32"` 的測試覆蓋。
- 硬連結需同磁碟且檔案系統支援（NTFS 可以；exFAT／FAT 不行），失敗時才複製；複製上限預設 4 GiB（`MAX_COPY_BYTES`），可用 `max_copy_bytes` 覆寫。
- **Windows 真機驗證狀態（2026-12-21，<tela-root>）**：原列 1–5 項（junction／錨點權限、isjunction／rmdir cleanup、NTFS 硬連結與複製回退、ACP/OEMCP/build）已實測通過（真 `_winapi.CreateJunction` junction、硬連結、複製 fallback、`cleanup_aliases` 不穿越 junction、ACP=936；見 `TELA_LEARN_INTEGRATION.md` §8.10）。實測注意事項：
  - `<tela-root>\.tela-path-aliases` 錨點目錄繼承 `<tela-root>\` 根的 ACL（例如 `Everyone:(I)(OI)(CI)(M)`、`Authenticated Users:(I)(M)`、`Users:(I)(RX)`），實體 alias root（`<tela-root>\cache\path-aliases`）為 `Administrators/SYSTEM/owner` 全控；功能正常。若需更嚴格，可用 `icacls <tela-root>\.tela-path-aliases /inheritance:r ...` 顯式收緊（本專案未自動修改 ACL）。
  - `cleanup_aliases` 只清 alias root 內的 links／hardlinks，不會清共享 anchor 目錄；alias root 變動或 pytest tmp 造成的 dangling `root-*` 錨點請用 `cleanup_anchor(alias_root)` 移除（支援重複呼叫；不可穿越；同名替換連結不刪）。Windows 測試在 `tests/conftest.py` 有 autouse 清理 fixture：只追蹤本測試新建、名稱 `root-*`、且目標仍指向本測試 `tmp_path` 內的錨點；枚舉失敗即跳過，不動其他 pytest／serve 的錨點；另提供 `ascii_tmp` fixture 給路徑 alias 測試使用獨立 ASCII 暫存根。
  - `prepare_serve_paths` 實測 `extra_args` 的 `--spill-dir` 與 `--tokenizer` 需列入 path flags 才會 alias（現已補，兩者為目錄）。

### 2.4 `error 1113` 診斷示例

```python
diag = codepage_diagnostics(
    "error 1113: No mapping for the Unicode character exists...",
    args=["tela", "serve", "--models", r"<tela-root>\models\h3"],
)
# 非 Windows: {"platform": "posix", "noop": True, ...}
# Windows: windows_build / acp / oemcp / error_1113_detected=True / non_ascii_args=[{index:3,...}]
#          messages 會提示 build<18362、ACP≠65001 與 ASCII 別名建議
```

## 3. `backend/app/engine/tela_frames.py`

### 3.1 常數

| 常數 | 值 | 說明 |
| --- | --- | --- |
| `FPS` | 24 | tela 固定帧率 |
| `MAX_SECONDS` / `MAX_SEC` | 600 | 單次上限秒數 |
| `FRAME_STEP` / `FRAME_OFFSET` | 17 / 5 | 合法幀數 `17k+5` |
| `MIN_FRAMES` | 22 | k ≥ 1；**5 幀（k=0）明確不合法**，因 REPORT 的合法清單由 22 起 |
| `MAX_FRAMES` | 14404 | `snap_up(600×24=14400)` = `17×847+5` |
| `WINDOW_OVERLAP` | 39 | 預設重疊 |
| `WINDOW_PRESETS` | `(141, 243, 362, 481)` | 分窗窗口 preset，全部是 `17n+5` |
| `SIZE_MULTIPLE` / `MIN_SIDE` / `MAX_SIDE` | 32 / 256 / 4096 | 尺寸規整 |
| `SINGLE_MAX_BY_VRAM` | `(30,651),(22,481),(14,362),(10,243),(0,141)` | 顯存分檔 |

### 3.2 函式與邊界

- `is_valid_frames(n, *, max_frames=14404)` / `valid_frames(max_seconds=600, *, fps=24)`：`valid_frames()` 回傳 22…14404 共 847 個值；`max_seconds` 與 `snap_seconds_to_frames` 一致採「往上取到合法檔」，故 600 s 結尾為 14404、8 s 結尾為 192、12.25 s 結尾為 294。
- `snap_frames(frames)`：往上取到 `17k+5`；非正整數、非整數或 > 14404 丟 `ValueError`。例：23→39、168→175、288→294、14400→14404。
- `snap_seconds_to_frames(seconds, fps=24)`：先 `ceil(seconds×fps)` 再 `snap_frames`；8 s→192、12.25 s→294、1 s→39、3 s→73、7 s→175、600 s→14404；≤0／NaN／∞／>600 s 丟 `ValueError`。
- `snap_dim(value, multiple=32, min_side=256, max_side=4096, mode="nearest"|"floor"|"ceil")` / `snap_size(w,h,...)`：回傳 32 倍數且夾在 256–4096 內；`nearest` 同距向下：1280×720 → **1280×704**，1248×704 不變；支援非 16:9；超下限夾到 256、超上限夾到 4096。`is_32_multiple(value)` 檢查正整數是否 32 倍數。
- `single_max_frames(vram_gb)`：`≥30→651`、`≥22→481`、`≥14→362`、`≥10→243`、其餘 `141`（9.9→141、10→243、14→362、22→481、30→651）；`needs_windowed(frames, vram_gb)` 判斷是否超過單次上限。
- `auto_vram_budget_mb(vram_total_mb, reserve_gb=None)`（P1-5）：總量 ≤8 GB 留 1 GB、8–24 GB 留 1.5 GB、≥24 GB 留 2 GB（24 GB 整走 ≥24 規則）；預算向下取 256 MB 倍數，下限 3072 MB。例：8192 MB→7168、16384 MB→14848、24575 MB→22784、24576 MB→22528、85404 MB→83200、2048 MB→3072（套用下限）。
- `plan_windows(total_frames, *, vram_gb=None, window_frames=None, overlap_frames=39) -> list[WindowPlan]`：
  - `total_frames`、`window_frames`、`overlap_frames` 都必須合法 `17k+5`；`overlap >= window`、`overlap` 非合法、`window` 非合法、`window_frames > single_max_frames(vram_gb)` 都丟 `ValueError`。
  - `window_frames` 省略時：有 `vram_gb` 用 `single_max_frames(vram_gb)`，否則用預設 481（`DEFAULT_WINDOW_FRAMES`）。
  - `total_frames <= window_frames` 回單窗（`start=0, end=total_frames, length=total_frames`）。
  - 分窗：`step = max(17, ((window - overlap) // 17) * 17)`（即 `(window - overlap)` 向下取 17 的倍數）；中間窗口起點 `0, step, 2*step, ...`；最後一窗 `start = total_frames - window_frames`（**貼齊結尾**），`end = total_frames`。
  - `WindowPlan` 欄位：`index`、`start_frame`、`end_frame`（半開區間 `[start,end)`）、`effective_start`／`effective_end`（新內容區間）、`length`、`effective_length`（property）、`overlap_prev`、`overlap_next`、`duration_seconds`／`effective_duration_seconds`（property）、`to_dict()`。第一窗 `overlap_prev=0`；其後 `effective_start = 前一窗 end_frame`、`overlap_prev = 前一窗 end_frame - 本窗 start_frame ≥ overlap_frames`。
  - 範例：`294` 幀、窗口 `141`、重疊 `39` → starts `[0,102,153]`、ends `[141,243,294]`、effective lengths `[141,102,51]`、`overlap_prev=[0,39,90]`（末窗貼尾所以重疊 90）；`651` 幀、窗口 `141` → 6 窗 starts `[0,102,204,306,408,510]`、末窗剛好 end 651；`14404` 幀、`vram_gb=30`（窗口 651、步長 612）→ 24 窗，最後 start `13753`、`overlap_prev=362`、effective 長度合計 14404。
  - `validate_windows(plans, total_frames)` 可檢查完整覆蓋、新內容區間連續無縫、`overlap_prev`／`overlap_next` 一致。
- `trim_extra_frames(total_frames, target_frames) -> int` / `trim_tail_info(...) -> TrimInfo`：回傳超出目標幀數（`total - target`）；`target > total` 或非正整數丟 `ValueError`。範例：`snap_seconds_to_frames(12.25)=294`、目標 `12 s = 288` 幀 → 裁尾 6 幀；`trim_tail_info` 另給 `generated_seconds`、`target_seconds`、`needs_trim`。

## 4. 測試與驗證

- 新增測試：`backend/tests/test_core_paths.py`（POSIX no-op、ASCII 判斷、檔名與 hash 決定性、副檔名保留、路徑穿越／symlink 防護、cache 重用、hardlink／copy fallback、alias root 錨點、cleanup 不誤刪真檔、env／prepare 路徑映射、LoRA 絕對路徑與 `:` 後綴、1113／ACP／build mock 診斷、敏感參數遮蔽；2 個 Windows 真機測試在非 Windows skip）。
- 新增測試：`backend/tests/test_engine_tela_frames.py`（常數、合法幀數邊界、`snap_frames`／`snap_seconds`、尺寸 32 倍數與 1280×720→1280×704、顯存分檔邊界、vram budget、分窗多組資料與 matrix property invariants、非法輸入、裁尾）。
- 驗證指令（`backend/` 目錄）：
  - `ruff check .`（0 issues）
  - `python -m compileall -q app tests`
  - `python -m pytest -q` 連跑 2 次全綠（環境缺 `mcp` 套件時相關測試會 skip，本任務未安裝新套件、未改 `pyproject.toml`）。

## 5. 第一階段整合狀態（H3-tela-Studio 學習落地）

- **P0-3 路徑 alias**：`core/guards.py` 已新增 opt-in `apply_ascii_path_env(...)` 與 `build_env(..., ascii_paths=False, alias_root=None)`；POSIX 為 no-op、不改預設 env/既有 tests，Windows 或 `force=True` 時走 `core.paths.build_ascii_env`（與 `prepare_tela_paths` 同一別名層）。真正 tela spawn 在保留檔 `engine/tela.py` / `engine/tela_serve.py`，**尚未呼叫**，列第二階段待接。
- **P1-1 幀數規整 / P1-5 VRAM 預算**：`engine/base.py` 的 `RenderSpec` 已新增不破壞的 `is_static_image`、`validate_video_frames()`、`effective_frames()`、`needs_windowed(vram_gb)`、`window_plan(vram_gb=..., window_frames=..., overlap_frames=...)`；`__post_init__` 僅保留原有 `frames<=0`/`fps<=0` 拒絕，**不強制**所有 spec 改 `17k+5`（靜態圖 `frames=1` 仍合法），真正的自動 snap/拒絕與 `--vram-budget` 接入在 `generation/**`/`tela_serve.py`（第二階段，等 PR #62）。
- **P1-2 分窗提示詞**：pipeline 已新增 `window_service.plan_prompt_windows`、`POST /api/v1/pipeline/window-plan`、prompt task opt-in `windowed`/`window_frames`/`window_overlap_frames`/`vram_gb`。詳細資料流、端點契約與錯誤碼見 [`TELA_LEARN_INTEGRATION.md`](TELA_LEARN_INTEGRATION.md)。

## 6. 第二階段整合狀態（本 PR 已接線）

詳細資料流、新 env 與 sidecar/job 欄位見 [`TELA_LEARN_INTEGRATION.md`](TELA_LEARN_INTEGRATION.md) §8。摘要：

- **P0-3 路徑 alias**：
  - `engine/tela_serve.py` 新增 `prepare_serve_paths`（`ServePathPlan`）與 `build_serve_command`/`build_serve_env` 可注入參數；Windows 啟動 tela 前把 `models_dir`、`preset`/`checkpoint`/`text_encoder`、`cache_dir`、path-like `loras`、`extra_args` 已知路徑旗標（含 `--spill-dir`/`--tokenizer`）與 `TEMP/TMP/TELA_CACHE/...` env 轉 ASCII alias（POSIX no-op）；**executable 不 alias**（tela 0.5.20 由真實 exe 位置找 bundled `assets/qwen2-tokenizer` 與 presets）。別名失敗保留原路徑但回 structured `warnings`、記 launch log 與 status `path_aliasing`（不靜默）。`TelaServeManager` 啟動失敗若日誌含 `1113`/`No mapping for the Unicode` 會附 `codepage_diagnostics` 中文處置。
  - `engine/tela.py` HTTP/CLI adapter 接路徑 alias（runner env／CLI 命令與輸出目錄／payload 絕對非 ASCII 路徑；**doctor/CLI 執行檔保留原路徑**）；HTTP `/v1/videos` 不送 `lora`（真 0.5.20 400 `lora` not allowed over HTTP），遇 `spec.lora` 回結構化 `lora_not_allowed_over_http`（提示用 serve profile／預設），CLI `--lora` 不變；CLI `--size/--width/--height` 由 sampling 發出並記未知選項 note。1113 失敗文字附 `codepage_diagnostics` 於 job error／engine metadata。
  - `core/paths.py` 新增公開 `is_codepage_error(text)`。
- **P1-1 幀數／尺寸／分窗**：
  - `engine/tela.py` 新增 `build_video_frame_plan()` 與 `prepare_video_submission()`：tela 影片（非靜態 `frames=1`）預設 snap 到 `17k+5`（`TELA_FRAME_SNAP` 可關；>14404 結構化錯誤）、記錄 requested→effective＋`trim_extra_frames`、尺寸/`size` snap 到 32 倍數、超過 `single_max_frames(vram_gb)` 記 `needs_windowed` 建議（`TELA_AUTO_WINDOW=1` 才自動加 `window_frames`）。
  - `generation/service.py` 對 tela video 在建立 job 前套同一套 snap／驗證，`gen_render.frames`／job spec 用 effective frames；`frame_plan`／`windowing`／`dimension_plan` 寫入 sidecar 與 job result。mock 引擎完全不改（frames=24 仍通過）。
  - 靜態圖 `frames=1` 不受影響。
- **Windows 真機待驗**：真正 Win32 junction／硬連結／複製 fallback、`<tela-root>` 中文路徑 `tela serve` 啟動、ACP=936 1113 實機輸出、`tela.exe` 0.5.20 binary 特徵表校正與 `--vram-budget` 真機行為（清單見 [`TELA_LEARN_INTEGRATION.md`](TELA_LEARN_INTEGRATION.md) §8.8）。
