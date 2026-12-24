# 多卡 GPU 調研與裝置選擇（tela 0.5.20）

本文件記錄 `tela-final-leftovers` 分支對「多卡 GPU」的調查結果、已落地的最簡裝置選擇（`TELA_TELA_GPU_INDEX`／request `gpu_index`／租約標註＋per-GPU admission），以及若要做到真正多卡需要補的東西。

## 1. 結論（TL;DR）

1. **tela 0.5.20 是「每個進程單卡」**：CLI 有全域 `--device <n>`（`tela doctor --device <n>` 實測可用），也可用 `CUDA_DEVICE_ORDER=PCI_BUS_ID`＋`CUDA_VISIBLE_DEVICES=<n>` 讓被選的卡在進程內成為 device 0；`tela serve` 一次只載入一份模型到一張卡，`/health` 只有單一 `gpu`／單一 render 佇列，沒有多卡池／多卡分派 API 或旗標。
2. **Windows 主機 有兩張卡但不是都可拿來生 H3**：`nvidia-smi --list-gpus` 回
   - GPU 0：`NVIDIA RTX 6000D`（cc 12.0、85,404 MiB、`tela doctor --json --device 0` 回 `ok=true`、`support="supported"`）；
   - GPU 1：`NVIDIA GeForce GTX 1660 Ti`（cc 7.5、6,143 MiB、`doctor --json --device 1` 回 `gpu.ok=true` 但 `support="untested"`）；
   以 `CUDA_DEVICE_ORDER=PCI_BUS_ID`＋`CUDA_VISIBLE_DEVICES=1` 跑 `doctor --json` 確認 tela 進程內 device 0 變成 `GTX 1660 Ti`（6,143 MiB），但 6 GB／cc 7.5 未獲支援、不足以跑 H3 生成，因此**本輪沒有在第二張卡上做真 H3 生成**。
3. **本分支已落地（含 PR #106 复核修正）**：請求可帶 `gpu.gpu_index`（0–31），環境變數 `TELA_TELA_GPU_INDEX` 可設預設；`gpu_index` 會寫入 response／job／sidecar（`gpu_index`＋`gpu_selection{index,source}`）、傳進 scheduler `LeaseRequest` 與 core `GpuLeaseRequest`，租約表（`gpu_lease.gpu_index`，library migration `0004_gpu_lease_gpu_index`）與 HTTP 租約端點都可標註／查詢。**安全閘門**：新增 `TELA_GPU_INDICES`（預設 `0`）作為實際存在／允許的 GPU 白名單，`gpu_index` 不在白名單一律 422 `gpu_index_unavailable`（`check_admission` 回 `(False, "gpu_index_unavailable")`），不再能靠不存在的卡號建立獨立 admission bucket 繞過 GPU0 的「一次一個 render／VRAM」閘門；tela render 另要求 `gpu_index`（或 env 預設）等於 active `tela serve` 綁定的 GPU（未設 serve profile 時用 `serve_profile_from_env()`，None＝GPU 0），不同則 422 `gpu_index_unavailable`（details 帶 `serve_gpu_index`）；`gpu_index=None`／未設時保持舊行為（GPU 0，response 不新增欄位）。`GpuLeaseManager`／`check_admission` 的 admission 與容量才以 `gpu_index` 分組（`None`＝GPU 0），且只限白名單內的卡；不同 GPU 可各有一個 render 租約並存只在 `TELA_GPU_INDICES` 明確列出多卡時才生效。`tela serve` profile 的 `gpu_index`（`TELA_SERVE_GPU_INDEX`／`ServeStartRequest.gpu_index`）在未設時 fallback `TELA_TELA_GPU_INDEX`，`build_serve_env()` 仍以 `CUDA_VISIBLE_DEVICES=<n>` 綁卡。
4. **尚未做的真正多卡**：單一 `TelaServeManager` 仍只管理一個 `tela serve` 進程；沒有多 serve 實例池（每卡一進程、各一 port）與按 `gpu_index` 把 render 路由到對應 serve 的机制；也沒有第二張 >=30 GB GPU 可實測。

## 2. 調研證據（Windows 主機，唯讀）

環境：`Windows 主機`（<host>）、Windows、`<tela-root>\tools\tela\bin\tela.exe` → `sfumato tela 0.5.20 (abi v5)`。所有指令唯讀，未啟 `tela serve`、未動部署 app／8765／17860／Ollama 例項。

| 探測 | 結果 |
| --- | --- |
| `nvidia-smi --list-gpus` | `GPU 0: NVIDIA RTX 6000D (UUID GPU-9966f08f-…)`、`GPU 1: NVIDIA GeForce GTX 1660 Ti (UUID GPU-48d89a84-…)` |
| `tela doctor --json --device 0` | `version=0.5.20`、`gpu={device:0, name:"NVIDIA RTX 6000D", cc:120, ok:true, support:"supported", vram_total_mb:85404, vram_free_mb:83157}` |
| `tela doctor --json --device 1` | `gpu={device:1, name:"GTX 1660 Ti", cc:75, ok:true, support:"untested", vram_total_mb:6143, vram_free_mb:5134}` |
| `CUDA_DEVICE_ORDER=PCI_BUS_ID`＋`CUDA_VISIBLE_DEVICES=1`＋`tela doctor --json` | `gpu={device:0, name:"GTX 1660 Ti", cc:75, ok:true, support:"untested", vram_total_mb:6143}`（證明 env 選卡有效，被選卡在進程內成為 0 號） |
| `docs/TELA_RULES_CAPS_PARAMS.md` | CLI 旗標含 `--device`、`--gpu-limit`；`served` 用法只有 `--models`／`--checkpoint|--preset`／`--port|--listen`／`--api-key` 等，無多卡旗標；`doctor` 支援 `--device <n>` |
| `docs/TELA_RULES_CAPS_PARAMS.md` §1.5 | 已知選卡方式為 `CUDA_DEVICE_ORDER=PCI_BUS_ID`＋`CUDA_VISIBLE_DEVICES=<n>`（讓選中卡在 tela 內成為 0 號）；`--gpu-limit` 是使用率百分比不是卡號 |

### 2.1 現有相關欄位盤點（本分支前）

- `TelaServeProfile.gpu_index`（`engine/tela_serve.py`）＋`TELA_SERVE_GPU_INDEX`＋`ServeStartRequest.gpu_index`（`generation/schemas.py` 0–31）：已存在，`build_serve_env()` 會設 `CUDA_DEVICE_ORDER=PCI_BUS_ID`／`CUDA_VISIBLE_DEVICES=<n>`。
- `GET /system/gpu`／`/system/gpu/history` 早已支援多卡列表與 `gpu_index` 查詢（唯讀 `nvidia-smi`）。
- 缺少：render 請求／GPU 租約／scheduler／generation 回應與 sidecar 完全沒有 `gpu_index`；`GpuLeaseManager` 與 `check_admission` 是單卡容量（任何兩個 render 都互斥）；沒有 `TELA_TELA_GPU_INDEX`。

## 3. 本分支實作（最簡裝置選擇）

| 層 | 變更 |
| --- | --- |
| 請求 | `GpuSpec.gpu_index`（`POST /shots/{id}/render`、`POST /renders`、`POST /shots/{id}/retake` 的 `gpu.gpu_index`，0–31，`None` 依 env／預設）；非 `gpu` 其他欄位不變 |
| 環境變數 | `TELA_TELA_GPU_INDEX`（0–31，非法／越界忽略）：render 未帶 `gpu_index` 時的預設；`serve_profile_from_env()` 在 `TELA_SERVE_GPU_INDEX` 未設時 fallback 此值 |
| 環境變數（复核＋二輪 N1） | `TELA_GPU_INDICES`（逗號分隔 0–31）：實際存在／允許調度的 GPU 白名單；**未設時預設為 `{0} ∪ {serve GPU}`**（`TELA_SERVE_GPU_INDEX` → `TELA_TELA_GPU_INDEX`，並由 runtime 把 active serve profile GPU 動態併入 `CoreGpuLeaseClient` 允許集合），因此 serve 綁非 0 GPU 未設白名單時 render/lease 一致、不再永久排隊；明示設定時即權威清單，白名單外 index 一律拒絕（422／`gpu_index_unavailable`），明示白名單不含 serve GPU 時 render 提交即 422（details 帶 `serve_gpu_index` 與加卡提示） |
| 歸因／記錄 | generation 回應與 `GET /jobs/{id}` 的 `gpu`（只在 `gpu_index` 非 `None` 時新增 `gpu_index`／`selection` 以維持既有精確形狀相容）、`gen_job.payload`、render sidecar 的 `gpu_index`／`gpu_selection{gpu_index,source}`（`source`＝`request`／`env:TELA_TELA_GPU_INDEX`／`default`） |
| 排程／租約 | scheduler `LeaseRequest.gpu_index` ← job payload；`CoreGpuLeaseClient._to_core/_from_core` 保留 `gpu_index`；`core.models.GpuLeaseRequest.gpu_index`（0–31）；內部租約持久化在 `gpu_lease.gpu_index`（欄位存在時） |
| 租約 admission（复核＋二輪 N1） | `jobs.gpu.check_admission` 與 `core.gpu_lease.GpuLeaseManager` 先拒絕允許集合（`TELA_GPU_INDICES` 明示清單或預設 `{0} ∪ {serve GPU}`／`CoreGpuLeaseClient` 動態 active serve GPU）外的 index（`gpu_index_unavailable`）；集合內才按 `gpu_index`（`None`==0）分組：同 GPU 維持「一次一個 render」與容量限制；不同 GPU 的 exclusive 不互相阻擋（僅在 `TELA_GPU_INDICES` 明示多卡時可並存）；每卡 capacity 仍用同一 `capacity`（預設 RTX 6000D 85,651 MB）。generation tela render 還必須與 active serve GPU 相同（見上） |
| HTTP 租約 | `POST /gpu/leases` 新增可選 `gpu_index`（0–31）；`GET /gpu/leases` 每筆回 `gpu_index`；`gpu.lease.acquired` 事件含 `gpu_index`；`gpu_lease` migration 0004 加欄位；舊列 `gpu_index=null`（視為 GPU 0） |
| tela serve | `TelaServeProfile` 未改；`TELA_SERVE_GPU_INDEX` → 未設時讀 `TELA_TELA_GPU_INDEX`；`ServeStartRequest.gpu_index` 本來就存在；`build_serve_env` 仍設 `CUDA_VISIBLE_DEVICES` |
| 測試 | `backend/tests/test_gpu_index_selection.py`：per-GPU `check_admission`（含預設只允許 GPU0／`gpu_index=7` 拒絕）、`GpuLeaseManager` 並存／衝突（`TELA_GPU_INDICES=0,1`）、HTTP 租約標註與 `gpu_busy`／`gpu_index_unavailable`、request／env `gpu_index` 流到 job response＋sidecar、tela serve GPU mismatch 422、serve profile env fallback／優先序、`ServeStartRequest.gpu_index` |

## 4. 若要做到真正多卡（待辦）

1. **每卡一個 `tela serve` 進程**：`TelaServeManager` 從單一 profile 改為 keyed pool（`gpu_index -> profile/process/port`），每個 profile 用不同 `gpu_index`（`CUDA_VISIBLE_DEVICES`）與不同 port；`GET /engines/tela/serve` 回多實例狀態；`POST /engines/tela/serve/start` 可指定多個或 `all`。
2. **依 `gpu_index` 路由 render**：`EngineManager`／`TelaAdapter` 目前只有單一 base_url；需 per-GPU adapter（或動態 rebind per job），scheduler 取得租約後（租約已帶 `gpu_index`）把 render 送到同卡 serve；`retake`／probe／free／cancel 亦需指定卡。
3. **每卡容量/模型**：`GpuLeaseManager` 目前每卡共用同一 capacity／light limit；多卡不同 VRAM（如 24G＋48G）需 per-GPU capacity 設定；不同 checkpoint 是否已載入也要納入 scheduler 分組。
4. **訓練／其他 GPU 任務**：`TELA_AI_TOOLKIT_DEVICE=cuda:<n>`（`scripts/adapters/ai_toolkit_trainer.py`）、Qwen3-TTS `TELA_QWEN_TTS_DEVICE=cuda:<n>`、Wav2Lip `--device cuda` 已支援裝置字串，但尚未統一吃 `gpu_index`／租約；多卡訓練（DDP／FSDP）沒有。
5. **真機驗收**：需要第二張 >=30 GB（或至少能載入目標 checkpoint）的 NVIDIA GPU；本機 Windows 主機 的 GPU 1 是 6 GB GTX 1660 Ti（cc 7.5、`support=untested`），只能證明選卡路徑可用，不能當 H3 多卡生成實測。

## 5. 限制

- `gpu_index` 是**裝置選擇與租約標註**；單一 `tela serve` 仍只綁一張卡。复核後：不在允許集合（明示 `TELA_GPU_INDICES` 或未設時預設 `{0} ∪ {serve GPU}`）的卡號一律 422 `gpu_index_unavailable`，tela render 的 `gpu_index` 與 serve 綁定卡不符也 422，不會再出現「用 gpu_index=7 繞過 GPU0 閘門」；serve 綁非 0 GPU 且未設白名單時 render/lease 一致（二輪 N1 修正），不再永久排隊；真多卡仍要等上述多 serve 路由。
- `GpuLeaseManager.draining` 仍是單一 slot（記錄最後要求 exclusive 的 GPU），不同 GPU 同時 exclusive 的邊界競態未細分；一般混合 shared/exclusive 場景已按 GPU 分組。
- `TelaServeProfile.__post_init__` 只驗 `gpu_index >= 0`（env fallback 也是），`ServeStartRequest`／請求 schema 上限 31；超過 31 的 env 值在 serve profile 不會被 clamp，只會被忽略於 render 請求。
- 未在 Windows 主機 部署新端點、未重啟任何服務；本輪只做唯讀 doctor／`nvidia-smi` 探測。
