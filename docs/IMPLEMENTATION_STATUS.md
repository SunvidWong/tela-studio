# Tela Studio 實作狀態（Implementation Status）

本文件誠實記錄**目前 repo 真正實作到哪裡**：哪些是可用功能、哪些只有骨架、哪些仍是 deterministic fake／placeholder、哪些尚未在主機上驗證。設計規格與優先級見 [`tela-h3-development-plan.md`](tela-h3-development-plan.md)；端點細節見 [`API_AND_MCP.md`](API_AND_MCP.md)；Windows 運維見 [`OPERATIONS-P-WORKBENCH.md`](OPERATIONS-P-WORKBENCH.md)。

> **基準**：`origin/main` @ `80f139e`（PR #39；含 PR #32–#39：deploy-main、reviews-auto、delivery-real、library、produce-full、ui-library、docs、ruff 品質閘門，以及 W4 一致性補強）。更早的 W1/W2/W3 整合在 PR #12。
> **最後一次有完整紀錄的 Windows 主機部署驗證**：`main` @ `4d6fe84`（PR #12，見 [`../scripts/windows/DEPLOY-VERIFY-FINAL.md`](../scripts/windows/DEPLOY-VERIFY-FINAL.md)）。PR #32–#39 之後的內容（含本次 W4 一致性補強）**尚未重新部署到 gpu-host、也尚未在 Windows 上重跑全套測試**；本文件對這些內容的判斷來自程式碼與 Linux CI／本機測試設計，不假稱已於主機驗證。

狀態用語：
- **已完成**：程式碼、API、測試齊備且主要路徑可運作（仍可能只經過 mock/fake 測試）。
- **部分**：主體可運作，但有明確 mock／placeholder、缺少子功能、或真機／真實 adapter 尚未驗證。
- **骨架**：API／資料模型／流程存在，但核心工作由 fake 執行或只有規劃欄位。
- **未做**：目前 repo 沒有對應實作。

## 1. 功能矩陣

| # | 模組（計劃書第六節） | 優先級 | 狀態 | 已實作（端點／模組／PR） | 仍缺／限制／測試 |
| --- | --- | --- | --- | --- | --- |
| 1 | 引擎管理 | P0-MVP | **部分** | `GET /engines`、`POST /engines/{id}/probe`、`POST /engines/{id}/free`（`app/generation`、`app/engine/{mock,tela}`）；tela 0.5.20 HTTP `/v1/*` 與 CLI adapter 依 M0 probe 對齊；doctor 探測與 provisional capability（`generation/engines.py`）；測試 `test_engine_*`、`test_generation_engines.py` | `tela` adapter 預設 disabled、capability 為 provisional；真機 probe／render 未在有模型的主機驗證（缺 `text_encoders`、preset checkpoint 不符）；ComfyUI 備援後端、tela serve 啟動/停止管理、多卡 P1 未做。 |
| 2 | 模型與資產庫 | P0-MVP | **部分** | Library：`/library/characters|scenes|models|checkpoints|loras|assets|uploads`、`/assets/{id}/license`、`/assets` 聚合、`/system/disk`（`app/library`、`app/admin_api/assets.py`；PR #35／#37）；訓練 Skill 登錄（見 #17） | 角色 embedding 相似度（P1）、字型庫、`tela quantize --lora` 真實烘焙、模型檔案管理／下載未做；參考圖只有 metadata 路徑（無內容端點）；磁碟保留策略只有 `low_space` 旗標。 |
| 3 | 專案與系列 | P0-MVP | **部分** | `GET/POST /series`、`GET/PATCH /series/{id}`、`PUT /series/{id}/audio-policy`、`GET/POST /series/{id}/episodes`、`GET /episodes/{id}`（`app/pipeline`；`test_pipeline_api.py` 等） | 從 Ollie 包／rea-video 結果匯入未做；集數 10 階段逐階段狀態未完整（summary 只有 status／script version）；批次排產未做。 |
| 4 | 劇本與分鏡 | P0-MVP | **部分** | `GET/PUT /episodes/{id}/script`、`GET/POST /episodes/{id}/storyboard`、`script:validate`、`script:generate`、`script/versions`、`script/diff`、`rule-sets`（`app/pipeline/rules.py`、`generator.py`、`provider_generator.py`；`test_pipeline_*`） | 預設 generator 是 deterministic／規則式；`provider_generator.py` 可接 provider 但真實本地 LLM 生成品質／多輪改寫未在主機驗證；`prompt_task.opened` 預警僅為事件；輸入 import、繁中釋義完整編輯流程未做。 |
| 5 | 提示詞工坊 | P0-MVP | **已完成（契約）／部分（真 LLM）** | `GET /prompt-tasks`、`claim`、`heartbeat`、`PUT /prompt-tasks/{id}`（lease／nonce／signature／`h3-prompt-writing` 來源憑證／`Idempotency-Key`）、Q0 結構校驗（12.25s、必要欄位）與 provenance 檢查（`app/api/routes.py`、`core/prompt_validation.py`、`reviews/q0.py`；`test_api_core.py`、`test_reviews_checks.py`、`test_w3_wiring_fixes.py`） | 手動 release lease 端點、`prompt.rewrite` 自動改寫、prompt_task 版本歷程（只保留目前列＋request_id）未做；提示詞品質依賴外部 agent；實際提交由 MCP `submit_prompt` 測試覆蓋（fake provider）。 |
| 6 | 生成任務 | P0-MVP | **部分** | `POST /shots/{id}/render`、`retake`、`POST /renders`、`GET /renders/{id}`、`GET /shots/{id}/renders`、`GET /jobs`、`GET /jobs/{id}`、`POST /jobs/{id}/cancel`、`PATCH /jobs/{id}`（`app/generation/service.py`、`gpu_bridge.py`、`worker.py`）；送出 render 前的 Q0 gate（`generation/prompt_gate.py`，409 `q0_blocked`／422 `prompt_required`）；sidecar 原子寫入（`test_generation_sidecar_race.py`）、seed lineage、retake 舊版 stale；`TELA_GENERATION_WORKER` 背景 worker | 預設引擎是 `mock`（寫小檔）；`tela` 真 render 未驗證；批次提交、預估時間、首幀替換時的完整影片作廢流程（部分）未完整；GPU 真機排程只經 mock 測試。 |
| 7 | 排程器 | P0-MVP | **部分** | 優先級佇列（aging、redo bonus、model 分組）、lease/heartbeat、崩潰後孤兒檔對帳（`jobs/queue.py`、`scheduler.py`、`jobs/subprocess_runner.py`）、`gpu_lease`（`core/gpu_lease.py`＋`gpu_bridge.py`，shared/exclusive、train 必須 exclusive、VRAM 限制；`test_jobs_*`、`test_generation_gpu.py`）；**Windows Job Object 已接 runner**：`jobs/subprocess_runner.py` 在 Windows 以 `CREATE_SUSPENDED` 啟動、`AssignProcessToJobObject` 後 `NtResumeProcess`，timeout／cancel 以 `TerminateJobObject` 終止整棵子行程樹，Job Object 不可用／指派失敗才退回 `taskkill /F /T /PID`；POSIX 維持 `os.killpg` process group；`core/jobobject.py` 提供可注入 API 的 `WindowsJobObject`；測試 `test_jobs_subprocess.py`（假 Job Object／monkeypatch platform 驗證選用、fallback、timeout／cancel／正常結束清理）與 `test_core_base.py` | **Windows Job Object 路徑尚未在 gpu-host 真機驗證**（自動化測試以假 Job Object／monkeypatch 驗證）；夜間／白天時段規則、多卡實例未做。 |
| 8 | 審核中心 | P0-MVP | **部分** | `GET /reviews/queue`、`POST /reviews`、`GET /reviews/{id}`、`POST /reviews/{id}/verdict`、`POST /renders/{id}/vlm-review`、`GET /episodes/{ep}/audit-report`（`app/reviews`）；Q0／Q1（ffprobe）／Q1a（音訊技術檢查）／Q2／Q3 gates；自動建立 Q1／Q1a／pending Q2（`automation.py`，`TELA_REVIEWS_AUTOMATION`）；VLM 影子 runner（`vlm_runner.py`，`shadow_only`，`test_reviews_*`；PR #33） | VLM 僅影子、預設未配置（503 `vlm_not_configured`）；Q2／Q3 仍需人工 verdict（自審回 403 `self_review_forbidden`、Q2 帶 `model_name` 回 403 `human_review_required`，見 `reviews/repository.apply_verdict`）；contact sheet 只支援 URL 欄位（無自動產生圖檔端點）；金標校準、抽查比例、手機 PWA、鍵盤快捷鍵（mock UI 有）未做；VLM 真機（`qwen3-vl:8b`）未在主機驗證。 |
| 9 | 後期與剪輯 | P0-MVP | **部分** | cuts／tracks（`native`/`dialogue`/`music`/`sfx`）、approve 凍結、impact 影響預覽、assemble（plan／真 ffmpeg 執行）、subtitles（SRT／ASS、retime／snap／safe area、Whisper hook）、dialogue-check、artifacts、`resolve-export`（FCPXML／EDL＋讀回驗證）（`app/delivery`；`test_delivery_*`；PR #34）；CI 安裝 ffmpeg 跑真實 media tests；音訊 timeline／mix 有 -16 LUFS／true peak／sidechain ducking 設定與 ffmpeg filter 產生（`app/audio/timeline.py`） | ASR 未配置（無 `TELA_WHISPER_CMD` 或注入 provider）時字幕不重對齊、dialogue-check 回報無 transcript；無 libass 的 ffmpeg 不燒錄（回 `subtitle_burn_in_unsupported`）；進階剪輯效果、1080p/4K／9:16 模板、聲音連續性 P1、cut 片段播放器未做（部分）。 |
| 10 | 交付 | P0-MVP/P1 | **部分** | `POST /episodes/{ep}/deliver`（gates：`cut_frozen`／`tracks_fresh`／`q3_review`／`audio_license`／`materialization`；deliverables：`full_subs`、`full_nosubs`、`srt`、`ass`、stems、manifest、checksums、audit_report；`mode=auto|strict`）、`GET /resolve-export`（FCPXML／EDL 匯出＋驗證＋relink／checksums）、`GET /delivery-audit`、`GET /artifacts*`（`delivery/deliver.py`、`resolve_export.py`、`audit.py`、`media_ops.py`；`test_delivery_deliver.py`、`test_delivery_real_pipeline.py`） | `resolve_bridge.status=planned`：無 Resolve Bridge 腳本、無推送 `127.0.0.1` 回執、無 DaVinci 端驗證；`full_subs` 在無 libass 時為 sidecar 字幕＋複製影片並標 degraded reason；mock 引擎輸出在 `mode=auto` 可能降級 placeholder（`degraded:true`）；無 Webhook 交付通知。 |
| 11 | 接口層 | P0-MVP | **部分** | REST `/api/v1`（OpenAPI 3.1）、SSE `/events`（cursor、`since`／`Last-Event-ID`、≤25s、410 `cursor_expired`）、API keys hash＋scope（`read`/`produce`/`review`/`models`/`train`/`voice`/`admin`）、rate limit／daily write limit、統一錯誤（`code`/`details`/`request_id`）、`Idempotency-Key`、`expected_version`、lease、MCP server（stdio＋HTTP，7 MVP＋83 REST＝90 工具，預設 base URL 對齊後端 8000；`test_mcp_*`、`test_agent_e2e_*`）；**`api_key.last_used_at` API 序列化統一為 ISO 8601 UTC 字串**（DB 仍 SQLite REAL epoch 秒，null 保持 null）；**`events.cleanup()` 已排程**：lifespan 啟動先清一次（worker thread、失敗不阻擋啟動），再依 `TELA_EVENT_CLEANUP_INTERVAL_SEC`（預設 3600 秒，0 停用週期 task）循環，保留天數 `TELA_EVENT_RETENTION_DAYS`（預設 30），shutdown 會 cancel 並 await task；測試 `test_core_base.py` | 部分路由未消費 `Idempotency-Key`（見 `API_AND_MCP.md` §3.1）；分頁 header 未在 CORS `expose_headers`；Webhook、CLI、OpenAPI 摘要 API、MCP resources/prompts、MCP 狀態查詢路由未做；無 log rotation。 |
| 12 | 監控與報告 | P0-上線/P1 | **骨架** | `GET /system/disk`（真實 disk_usage）、`GET /system/c-scan`（只讀 baseline／allowlist 摘要，`status=unknown` 不偽造）、`GET /system/backups`（只讀 `logs/**/*backup*.json`，`none` 空狀態）、`GET /gpu/leases`（唯讀，token 只回 presence）（`app/library/ops.py`；`test_library_ops.py`、PR #35）；事件表、audit events（`admin_api/audit.py`） | 無 GPU 即時使用率／顯存端點、無 C: 掃描執行端點、無備份執行／還原驗證、無 GPU 租約申請／釋放 HTTP、無日報／推送／ETA／每段耗時統計、無告警。 |
| 13 | 模型服務與路由 | P0-MVP | **部分** | `app/providers`：`OllamaProvider`、`OpenAICompatibleProvider`、`FakeProvider`、`ProviderRouter`（local_only、per-series／per-data-type egress allowlist、budget preauthorize、ledger、model snapshot 禁靜默換模型、`model.downgraded`）、路由／用量 API（`/providers*`、`/model-routes*`、`/usage`）；`ProviderRuntime` 以 SQLite `provider_call_ledger` 為權威並鏡射 core `provider_call`（`test_providers_*`、`test_generation_providers.py`） | `ProviderRuntime` 預設只註冊 `FakeProvider("fake", ["fake-chat","fake-vl"])`；真實 Ollama／線上 provider 需由呼叫端／測試注入（目前沒有開機自動註冊設定）；Ollama 真連線（`http://127.0.0.1:11434`）與線上 API（DashScope 等）未在主機驗證；Anthropic／Google 原生 adapter P1 未做；`POST /providers` 新增供應商、金鑰管理、預算調整端點未做。 |
| 14 | 選片與版本管理 | P0-MVP | **部分** | `episode_cut` 建立／編輯／approve 凍結、tracks 版本與 `stale_cuts`、`POST /cuts/{id}/impact` 變更影響預覽、過期簽核（409 `stale_version`／`cut_frozen`）、`resolve-export` 讀回驗證、單集 `audit-report`（`delivery/cuts.py`、`impact.py`、`reviews/audit.py`、`delivery/audit.py`） | 舊版 cut 回滾 UI／端點、`episode_cut` 版本歷程列表、完整「換首幀作廢舊簽核」端到端流程未經主機實測；跨集版本比較未做。 |
| 15 | 運維與安全 | P0-MVP | **部分** | `<tela-root>` 目錄／env／工具與模型搬移、`acl-probe`、`zero-c-scan`、`verify-tools`、`probe-tela`、`deploy-app`、`apply-owner-m0-decisions`（secrets ACL 收緊、Ollama 切 P:、停用 19 個舊排程）；`Settings.data_root` 拒 C:；**`core/guards.py` 的 `build_env()` 已與 `scripts/windows/env.ps1` 對齊同一套 P: layout**（`temp`、`cache/*`、`models/ollama`、`models/h3`、`projects/tela-output`、`cache/tela[/spill]`、`TELA_WORKBENCH_ROOT`、`COMFYUI_MODELS=off`；另保留 POSIX `TMPDIR` 別名）；`build_env` 啟動自檢建目錄；路徑沙箱（delivery／library／admin assets `safe_path`）；SQLite WAL＋busy_timeout=5000＋foreign_keys；`TelaOllama` 排程（`scripts/windows/*`、報告）；Windows Job Object 已接 `subprocess_runner`（見 #7） | **每日備份到 `B:` 與還原驗證未做**；`<tela-root>` 除 `secrets` 外 ACL 仍寬鬆；`TelaOllama` AtStartup 未經實機 reboot 驗證；`C:\Users\user` 桌面程式寫入未停用、未加 allowlist；**Windows Job Object 已接 runner 但需 gpu-host 真機測試**（見 #7）；`USERPROFILE`／`LOCALAPPDATA` 全機重導未做；SQLite 單一寫入者為應用層約定，未做多程序鎖測試。 |
| 16 | Agent 控制接入 | P0-MVP | **部分** | `tela-studio` MCP server（stdio／Streamable HTTP；7 MVP＋83 REST 工具＝90，以 `tool_specs.TOOL_NAMES` 實際註冊為準；`get_production`、`produce_episode`、`create_review`；`mcp_server/README.md` 與 `API_AND_MCP.md` 工具數量／清單同步並有測試 `test_documented_tool_catalog_matches_registered_tools`；預設 base URL `http://127.0.0.1:8000/api/v1` 對齊後端）；API keys／scope／系列範圍／rate limit／daily write limit／audit 身分；`/agents/connections`；approval 審批佇列；`test_mcp_*`、`test_agent_e2e_*`（REST／MCP／auth／security）；Agent A／Agent C／agent-b／Claude／Codex 設定範例 | `approve_approval`／`reject_approval`／`patch_model_routes` 需 admin（僅本機 REST，不應給 MCP）；Webhook、MCP resources/prompts、MCP 狀態查詢路由、串接 smoke 自動化未做；agent 把工單外送的外部模型白名單（data type `agent_ticket`）有資料類型定義但未見 MCP 路徑實際使用；與 Agent A／Agent C 的 live 實測未記錄（僅設定範例與 in-process 測試）。 |
| 17 | 訓練 Skill 工坊 | P1 | **骨架** | `training` 全套端點：datasets（建立／items／snapshot／manifest、dedup／split／授權檢查）、jobs（建立／取消／重試／checkpoint 清單／eval）、skills（建立／PATCH metadata／promote／bake／retire／export）、approval 整合；schema／版本／trigger_word 衝突檢查；`test_training_*`（PR #35 加入 Skill PATCH） | **trainer／evaluator／baker／gpu_lease client 全為 deterministic fake**（`result.simulated=true`、placeholder checkpoint、`fake_tela_quantize`）；無真實外部 trainer（miles-diffusion／ai-toolkit／musubi／Unsloth）、無 caption 編輯／item 刪除、無 A/B 盲審提交端點、無 `tela quantize --lora` 真烘焙、無 tela 升版回歸標記、無資料集匯出檔案下載（僅 manifest）。 |
| 18 | 音樂與音效 | P0-上線 | **骨架** | `POST /audio/music:generate`、`POST /audio/sfx:generate`、`GET /audio/generations/{id}`、`GET /audio/tracks`、`GET /library/music`、`POST /episodes/{ep}/music:select`、`GET /audio/delivery-gate`、`POST /audio/dialogue-strategy`；license 預設 `unverified`、delivery gate 阻擋未驗證／stale／同意無效；`audio/contracts.py`／`timeline.py`（-16 LUFS、true peak、ducking filter）；`test_audio_*` | **TTS／音樂／音效 adapters 為 deterministic fake**（placeholder 音檔、`metadata.placeholder=true`）；無真實 ACE-Step 1.5、無線上 Suno／ElevenLabs／Lyria、無多候選試聽、音檔上傳、loop／fade 細項、音樂庫標籤編輯、串流試聽；真實 loudness 量測未在主機驗證。 |
| 19 | 配音與聲音克隆 | P0-上線（多語言／lip sync P1） | **骨架** | 聲音卡 CRUD（`/voices`、`:design`、`PATCH`、`consent`、`clone`、`revoke`）、同意 gate（hash／scope／expiry／撤銷級聯）、approval（`voice_clone` 核准時執行 clone adapter）、配音工單（`/dubbing/jobs`、`/episodes/{ep}/dub`、`:cancel`）、句子時間窗與時長適配（`audio/dubbing.py`、`timeline.py`）、`/audio/delivery-gate`、`/audio/dialogue-strategy`、`/audio/lipsync` 固定 501 `lipsync_planned`；`test_audio_api_*`、`test_dubbing_*`、`test_library_voice_patch_consent.py` | **TTS／voice cloner 為 deterministic fake**；無真實 Qwen3-TTS／VoxCPM2／線上 TTS／Dubbing provider；多語言翻譯配音與時間重排、單句重跑、回聽 QA、同意文件上傳（僅 metadata）、口型同步（TBDub，P1）未做；`POST /audio/dialogue-strategy` 判定為**純規劃唯讀**（不寫 DB／不發事件／不呼叫 provider），維持 `read` scope 並在 API 文件與測試明記（若未來加入狀態變更才改 `produce`）。 |

### 1.1 跨模組與 W4 新增（PR #32–#37）

| 項目 | 狀態 | 說明／測試 |
| --- | --- | --- |
| 一鍵製作 `POST /episodes/{ep}/produce`＋`GET /productions/{id}` | **部分（可運作，預設 mock 渲染）** | validate → prompt tasks（`auto_prompt` 可自動撰寫）→ 渲染（預設 mock engine）→ 自動 Q0/Q1/Q1a/Q2 → 草稿 cut → assemble（plan；`assemble_execute` 才真 ffmpeg，草稿 cut 會降級記錄）→ subtitles → dialogue-check → 停在 `awaiting_human_review`；不自動放行 Q2/Q3、不 freeze cut、不 deliver（`not_implemented`／handoff 列出）。測試 `test_produce_flow.py`、`test_produce_stages.py`、`test_produce_auto_prompt.py`、`test_produce_mcp.py`。 |
| 審核自動化／預設 VLM runner | **部分** | Q1／Q1a／pending Q2 自動建立（`TELA_REVIEWS_AUTOMATION` 預設 on）；VLM 影子 runner 預設 lazy 解析（`review.vlm` route 或 `TELA_VLM_PROVIDER`/`TELA_VLM_MODEL`），未配置回 503；外部 VLM 預設拒絕。測試 `test_reviews_automation.py`、`test_reviews_vlm_runner.py`。 |
| 真實交付（ffmpeg assemble、subtitle burn-in 條件式、stems、audit） | **部分** | CI 安裝 ffmpeg 後可跑真實媒體測試；無 libass 時不燒錄（明確 reason）；`resolve_bridge.status=planned`。測試 `test_delivery_real_pipeline.py`、`test_delivery_deliver.py`、`test_delivery_subtitles.py`。 |
| Library／Operations 唯讀 | **部分** | 角色卡／場景卡／模型註冊／上傳與資產／license／`system/disk`、`system/c-scan`、`system/backups`、`gpu/leases`；Operations 皆唯讀，不執行掃描／備份／租約操作。測試 `test_library_*`。 |
| 前端 W4 live wiring | **部分** | 15 頁皆有 live 分支或明確 mock 標示；角色卡／場景卡／模型註冊／Library 上傳與資產／聲音卡 PATCH／同意 metadata／Skill PATCH／Operations 唯讀已接；`frontend/README.md` 列有仍缺端點清單；`npm run smoke` 只做 SSR／mock 形狀／fake fetch，不發真 HTTP。 |

## 2. 仍 mock／placeholder／未驗證清單（集中版）

### 2.1 明確的 mock／fake adapters（不是真實生成）
- **Generation 引擎**：預設 `mock` engine（`app/engine/mock.py`）；`tela` adapter 預設 disabled/provisional。
- **Audio**：`FakeTTSProvider`、`FakeVoiceCloner`、`FakeVoiceDesigner`、`FakeMusicProvider`、`FakeLLMShortener`（`app/audio_api/adapters.py`）；輸出 placeholder bytes／`metadata.placeholder=true`。
- **Training**：`FakeTrainer`、`FakeEvaluator`、`FakeBaker`（`app/training/adapters.py`）、`FakeGpuLeaseClient`、`FakeSourceLookup`；`result.simulated=true`、placeholder checkpoint、`fake_tela_quantize`。
- **Providers**：`ProviderRuntime` 預設只註冊 `FakeProvider`；`OllamaProvider`／`OpenAICompatibleProvider` 程式碼存在但開機未自動註冊、未在主機真連線驗證。
- **Script generator**：預設 deterministic／規則式 generator；`provider_generator.py` 可接 provider 但未經真 LLM／主機驗證。
- **VLM**：僅影子 runner；未配置（無 route/env）時 503；真 `qwen3-vl:8b` 未驗證；線上 VLM 需白名單（預設拒絕）。
- **交付 placeholder**：`deliver` 在 `mode=auto` 且 mock engine 產物無法解碼時可降級 placeholder（`degraded:true`、`video.real:false`）；`mode=strict` 拒絕。

### 2.2 已存在但尚未在 Windows 主機真機驗證
- tela 0.5.20 真正 render（`--frames 294`／`--frames 1`、`--audio`、`--lora`、`--vram-budget`、長片視窗）：**未驗證**；`/v1/videos` 成功 schema、SSE 事件序列、取消進行中 job、`/free` 成功回應皆 unknown（見 `TELA-0.5.20-PROBE.md`）。
- tela 模型：`<tela-root>\models\h3\text_encoders` 仍空（`tela doctor` `missing_components=["text_encoders"]`）；`tela serve` 預設 preset 期待的 `Minimax-h3_Singularity_ref2va_Pruned_v1.3_int8.safetensors` 不在目錄；checkpoint 只有 symlink 到 `S:` 的 int8 檔（P: 不自包含）。
- Ollama 真模型推論（`qwen3-vl:8b`、`qwen3.5:27b`）與 VLM 抽幀流程未在主機驗證；`TelaOllama` 的 AtStartup **未經實機 reboot 驗證**（已驗證 stop/start 循環）。
- 真實 Whisper 轉錄（需 `TELA_WHISPER_CMD` 或注入 provider；repo 未附模型、未下載）。
- PR #32–#37 的程式碼尚未重新部署到 `<tela-root>\app` 並在 gpu-host 重跑 pytest／uvicorn／前端 build（最後紀錄為 `main` @ `4d6fe84`：630 passed）。

### 2.3 明確的 P1／上線版／未做
- Resolve Bridge 腳本與交付回執（`resolve_bridge.status=planned`；目前只做 FCPXML／EDL 匯出與讀回驗證）。
- 口型同步（`POST /audio/lipsync` 回 501 `lipsync_planned`）、多語言翻譯配音與時間重排。
- 線上音樂／TTS／Dubbing 供應商、Anthropic／Google 原生 adapter、Gemini 整集第二意見。
- Webhook（`POST /webhooks`）、Python SDK、CLI、MCP resources/prompts、MCP 狀態查詢路由、OpenAPI 摘要 API。
- GPU 即時使用率／顯存、C: 掃描執行端點與告警歷史、備份執行／還原驗證、GPU 租約申請／釋放 HTTP、每日報表推送、log rotation。
- 每日備份到 `B:`（目前無自動備份）、`<tela-root>` 其他目錄 ACL 收緊、`C:\Users\user` 桌面程式 allowlist／停用、全域環境變數重導。
- 多卡 GPU、PWA 離線審核、進階剪輯效果、角色 embedding 相似度、A/B 盲審提交端點、同意文件上傳與內容端點、artifact／render 刪除、Webhook 簽章重試。
- SQLite 無自動備份（`events.cleanup()` 已由 lifespan 排程，見 #11）。

## 3. 測試與 CI 狀態

### 3.1 CI（`.github/workflows/ci.yml`）

| Job | Runner | 內容 |
| --- | --- | --- |
| `backend` | ubuntu-latest、Python 3.12 | `pip install -e ".[mcp,test]"` → `python -m ruff check .`（gating lint，`ruff==0.17.8`）→ 安裝 ffmpeg（含 `fonts-dejavu-core`，供真實 delivery 媒體測試）→ `python -m compileall -q app tests` → `python -m pytest -q`（全部 mock／fake，不用 GPU、tela、Ollama 或網路） |
| `frontend` | ubuntu-latest、Node 22 | `npm ci` → `npm run build`（`tsc --noEmit -p tsconfig.json && vite build`） |
| `detect-windows-scripts` | ubuntu-latest | 檢查 `scripts/windows` 是否有追蹤的 `.ps1`／`.psm1`，輸出 `has_scripts` |
| `windows-scripts` | windows-latest（`has_scripts=true` 時） | 以 PowerShell Parser 解析 `scripts/windows/**/*.ps1|psm1` 語法，並以 `scripts/ci/validate_yaml.py` 檢查 YAML |

- 觸發：`pull_request` 與 `push`（`main`、`SunvidWong/**`、`feature/**`、`w*`）；僅 `contents: read` 權限，不用 secrets；concurrency 取消重複 PR runs。
- Ruff gating lint 已於 PR #39 加入（`cd backend && ruff check .` 必須 0 issues；設定在 `backend/pyproject.toml`）；**沒有** coverage 上傳或 artifact、**沒有** Windows 上的 backend／frontend 測試（只有 PowerShell 語法＋YAML）。前端 `npm run smoke` 不在 CI job 內（本機指令）。
- 本機重現：`scripts/ci/run_backend_tests.sh`、`scripts/ci/run_frontend_build.sh`、`.venv/bin/python scripts/ci/validate_yaml.py`。

### 3.2 測試規模與最近實跑紀錄

- 目前 repo 靜態統計（`main` @ `80f139e`＋W4 一致性補強）：`backend/tests` 共 **83 個測試檔**、**699 個 `def test_` 函式**（`parametrize` 會再放大實際案例數；本機實跑 **743 passed**）；涵蓋 core／pipeline／generation／reviews／delivery／audio／audio_api／training／library／admin／production／MCP／agent E2E（`test_agent_e2e_*.py`）／integration smoke（`test_integration_smoke.py`、`test_w2_integration_smoke.py`、`test_w3_wiring_fixes.py`）。
- 最近一次有完整紀錄的 Windows 實跑（`DEPLOY-VERIFY-FINAL.md`，`main` @ `4d6fe84`）：**630 passed in 108.04s**（exit 0，0 failed／0 skipped／0 xfailed）；`pip install -e ".[test,mcp]"` exit 0；uvicorn smoke：`/api/v1/health` 200、`/openapi.json` 200（110 paths）、未帶 Bearer 的 `/engines`／`/series`／`/providers`／`/jobs` 皆 401；前端 `npm ci`＋`npm run build` exit 0；`tela doctor --json` exit 0、`ok=true`、`abi_version=5`、`text_encoders=[]`；Ollama `/api/tags` 3 模型；C: 掃描 `C:\Users\user` 0、`C:\Windows\Temp` 0、`C:\Users\user` 僅桌面程式背景寫入。
- W3 紀錄（`DEPLOY-VERIFY-W2.md`）：Windows 相容修正（delivery／training 文字產物固定 LF、`relative_name` 用 POSIX 分隔線、`test_generation_worker` 等待計數）後 **525 passed, 2 xfailed**；`env.ps1` 已補 `NODE_COMPILE_CACHE`。
- MCP README 紀錄：`tests/test_mcp_*.py` **97 passed**（`mcp 2.4.0`、Python 3.12 venv，W4 一致性 worktree）；`test_mcp_expansion.py` 以真 `create_app()`＋真 token scope 跑 in-process ASGI E2E，並驗證 MCP 文件工具數／名稱與實際註冊一致。
- W4 一致性 worktree 本機驗證（macOS、Python 3.12 venv，非 gpu-host）：`cd backend && ruff check .` 0 issues；`python -m compileall -q app tests` OK；完整 `python -m pytest -q` 連跑 2 次 **743 passed**（0 failed／0 skipped）；未執行 frontend build（本 PR 未改 frontend 程式碼，只更新 `frontend/README.md` 與後端／docs）。
- 前端：`npm run typecheck` 0 錯誤、`npm run build` 成功、`npm run smoke` 成功（15 頁 mock＋14 頁 live loading＋Mock／Http client 形狀與 fake fetch、0 次真 HTTP；詳見 `frontend/README.md`）。
- **尚未重新驗證**：PR #32–#39 合併後的完整 backend pytest 在 Windows 主機與 CI 上的實際結果未記錄於本文件；依 CI 設定，PR 會跑 Ubuntu Python 3.12 ruff＋全套 pytest（含 ffmpeg）與前端 build，請以 GitHub Actions 實際 run 為準。

## 4. 下一步建議（依風險與解鎖順序）

1. **補齊 tela 模型與 preset**（owner／引擎組）：官方 text encoder、決定 checkpoint（int4／int8、是否把 `S:` 的 20.97 GB 複製進 P: 使 P: 自包含）、對齊 `default` preset；然後在 RTX 6000D 用真模型跑一次 `probe_engine`／`render`（含 `--frames 1` 首幀、`--frames 294` 影片、`--audio`），把 `/v1/videos` 成功 schema、SSE 序列、取消與 `/free` 回應寫回 `TELA-0.5.20-PROBE.md`。
2. **把真實 adapters 接上**：`ProviderRuntime` 開機依設定註冊 Ollama／OpenAI-compatible provider（含金鑰由 env／`secrets` 讀取）；ACE-Step／Qwen3-TTS／VoxCPM2 或外部 command adapter（先以可注入介面＋假資料以外的第一條真路徑）；外部 trainer adapter 先做 prepare／run 介面不改 fake 測試。
3. **重新部署 main 到 gpu-host 並重跑全套驗證**（PR #32–#37 後）：`deploy-app.ps1` → `pip install -e` → `pytest` → uvicorn smoke → 前端 build → `zero-c-scan` → `tela doctor`／Ollama `/api/tags`；更新 `DEPLOY-VERIFY-*.md`。
4. **CI／品質**：把 `npm run smoke` 放進 CI frontend job、評估 Windows job 跑 backend pytest／Job Object 真機測試；補 coverage 報告（可選）。
5. **維運缺口**：實機 reboot 驗證 `TelaOllama`；為 `<tela-root>\{tools,models,temp,logs,projects,cache}` 逐目錄收緊 ACL（owner 同意後）；決定 `C:\Users\user` 桌面程式／`StartupProfileData` 的 allowlist 或停用策略；實作每日備份（`studio.db`、`secrets`、`config`、manifest）＋還原驗證，並把 `GET /system/backups` 接上真實 manifest；補 C: 掃描／備份的執行端點或排程工作。
6. **前端 live 收尾**：依 `frontend/README.md` 的「仍為 mock／後端待接」清單逐項補端點或維持明確標示；把 `GET /assets` 分頁 header 加入 CORS `expose_headers`（或統一走同源 proxy）。
7. **契約一致性（W4 已完成大部分）**：MCP 預設 base URL 已對齊 8000、工具數／README 已同步（7＋83＝90）、`api_key.last_used_at` API 已改 ISO 8601 UTC、`guards.py` 已對齊 `env.ps1` layout、Job Object 已接 runner、`events.cleanup()` 已排程、`POST /audio/dialogue-strategy` 確認為唯讀 `read` scope。**仍待辦**：補上 `POST /jobs/{id}/cancel`、`PATCH /jobs/{id}` 等路由的 `Idempotency-Key` 消費；在 gpu-host 真機驗證 Job Object 子行程樹與新的 event cleanup 行為。

## 5. 一致性修正紀錄（W4 Consistency）

下表記錄原本的程式／文件不一致與本次最終決定（已同步 `API_AND_MCP.md`、`OPERATIONS-P-WORKBENCH.md`、`README.md`、`frontend/README.md`、`mcp_server/README.md`）：

| 項目 | 修正前 | W4 最終決定 |
| --- | --- | --- |
| MCP 預設 base URL | `client.py` 預設 `http://127.0.0.1:7860/api/v1`，後端 `Settings.port` 預設 8000 | 預設改為 `http://127.0.0.1:8000/api/v1`，與後端一致；仍可用 `TELA_STUDIO_API_URL`／`TELA_STUDIO_BASE_URL`／`--base-url` 覆寫；測試比對 `Settings.port` 預設避免再漂移。 |
| MCP 工具數／README | `rest_specs.py` 實際 83 REST（＋7 MVP＝90），README §4.2 與測試描述誤寫 82 | README／`API_AND_MCP.md` 統一為 7 MVP＋83 REST＝90，並以測試 `test_documented_tool_catalog_matches_registered_tools` 檢查計數與全部工具名稱存在。 |
| `POST /audio/dialogue-strategy` scope | 使用 `require("read")`，但文件未說明為何不是 `produce` | 端點只讀 episode 的 `audio_policy` 並計算策略，**不寫 DB／不發事件／不呼叫 provider**，確認為唯讀規劃，保留 `read` scope；文件與測試明記「若未來加入狀態變更才改 `produce`」。 |
| `api_key.last_used_at` 型別 | DB 為 SQLite `REAL`，API 直接回數字，與其他 ISO 時間欄位不一致 | API 序列化層（`admin_api/keys.py` `serialize_key`）統一轉為 **ISO 8601 UTC 字串**（`+00:00`，`null` 保持 `null`）；DB 欄位不遷移（仍 `REAL`）；前端 `formatTimestamp()` 已 tolerant，未改 frontend 程式碼，僅更新 `frontend/README.md`。 |
| `env.ps1` 與 `core/guards.py` 目錄 | `guards.py` 用 `tmp`、`outputs`，缺 `NODE_COMPILE_CACHE`／`TELA_MODELS`／`TELA_CACHE`／`TELA_SPILL_DIR`／`TELA_WORKBENCH_ROOT`／`COMFYUI_MODELS` | `guards.py` 全面對齊 `env.ps1` 的 `<tela-root>` layout（`temp`、`projects/tela-output`、`cache/tela[/spill]`、`models/h3` 等），並保留 POSIX `TMPDIR` 別名；`env.ps1` 不變（保持 M0／TelaOllama 實機相容）；測試直接解析 `env.ps1` 驗證 mapping。 |
| Windows Job Object | `core/jobobject.py` 有 helper，但 `jobs/subprocess_runner.py` 在 Windows 只用 `taskkill /F /T` | `subprocess_runner.py` Windows 路徑已接 Job Object（`CREATE_SUSPENDED`→assign→resume；timeout／cancel 用 `TerminateJobObject` 整樹終止；正常結束也清理 Job Object；失敗才降級 `taskkill /F /T`）；POSIX 維持 process group。自動化測試以假 Job Object／monkeypatch 驗證；**gpu-host 真機測試仍待辦**。 |
| `events.cleanup()` | 有 30 天保留實作與測試，但沒有排程呼叫 | lifespan 啟動先清一次（`asyncio.to_thread`、失敗只 log 不擋啟動），其後依 `TELA_EVENT_CLEANUP_INTERVAL_SEC`（預設 3600 秒；`0` 停用週期 task）循環；保留天數 `TELA_EVENT_RETENTION_DAYS`（預設 30）；shutdown cancel＋await task；測試涵蓋啟動、週期、關閉無殘留與失敗不影響啟動。 |
| CI／lint 文件 | README／本文件仍寫「沒有 ruff gating job」 | PR #39 已加入 `ruff check .` gating job；文件改為反映實際 CI（backend：ruff→compileall→pytest）。 |
| `TELA_WHISPER_CMD`／VLM 預設 | 未設定時明確回報無 transcript／503 | 不變：屬選配，未配置時不偽造結果。 |
| `apply-owner-m0-final.ps1` | repo 中不存在此檔 | 不變：實際存在的是 `apply-owner-m0-decisions.ps1`；本文件不引用不存在的腳本。 |
