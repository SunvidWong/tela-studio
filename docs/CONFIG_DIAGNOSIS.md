# 配置级诊断（config_diagnosis）

主人新规则（2026-12-24）：「生成途中，如果发现两次都无法修复问题，应该要把问题指向配置，例如是不是 lora 不对，是不是加速不对」——同一镜/段连续 2 次尝试（换 seed/重试）仍不过时，不再盲试更多 seed，而是输出**配置级诊断**（`config_suspicion`），把问题指向 LoRA / 加速与采样 preset / 帧数 / 分辨率 / 首帧 / 音频 / 提示词 lint。

实现位置：`backend/app/qa/config_diagnosis.py`（纯函数、无副作用，可直接单测，不占 GPU）。

## 1. 输入

`diagnose_config(qa_report, *, sidecar, preset, request, prompt, first_frame, attempts, repeat_threshold, prompt_config, expected, config_context, filesystem_checks)`。所有参数都可选，拿到什么用什麼：

| 参数 | 来源示例 | 用途 |
| --- | --- | --- |
| `qa_report` | `qa_report.json` 或 render job / runner attempt（含 `checks`/`nonpass`/`measurements`） | 触发项、LUFS/静音/帧数/时长测量 |
| `sidecar` | render sidecar（`tela.render.sidecar/1`，自动归因 `preset/checkpoint/lora/sampling/audio_*`） | LoRA 是否被加载、实际采样、引擎归因 |
| `preset` | preset 文件路径、preset `key=value` 文本、或已解析 dict | `checkpoint/lora/knots/steps/sampler/shift/cfg/spark/...` |
| `request` | 提交给 `/api/v1/renders` 的请求（`prompt/frames/fps/sampling/refs/lora/audio/...`） | 请求侧配置与 sidecar 对比 |
| `prompt` / `prompt_config` | 提示词文本 + 系列 lint 配置（`trigger_token`、`required_fields`、`required_phrases`、`banned_terms`、`require_dialogue_tag`、`expected_shots`、`single_shot`） | 提示词 lint |
| `first_frame` | data URI、本机路径，或 `{path/data_uri, mode, bytes, sha256, exists, character}` | 首帧缺失/data URI/旧图/人设 |
| `expected` | expected spec（`video`/`shots`/`duration_sec`/`dialogue`） | 帧数/分辨率/fps/时长/镜头数 |
| `attempts` | 有序尝试历史（QA report、runner attempt 摘要、outcome signature/digest 均可，最新在最后） | 2 次失败策略 |
| `repeat_threshold` | 默认 `2`（必须 >=2） | 连续失败几次停止重试 |

`config_context` 可整体传入同名键（`sidecar/preset/request/prompt/first_frame/prompt_config/expected/attempts/qa_report`），另外支持：
`engine`、`lora_dirs`、`available_loras`/`lora_files`、`first_frame_*`、`serve_steps`、`loudness_target_lufs`、`filesystem_checks`。

## 2. 输出结构

```json
{
  "schema": "tela.qa.config_diagnosis/1",
  "green": false,
  "stop_retrying": true,
  "stop_reason": "consecutive_failures",
  "next_step": "fix_audio_or_prompt",
  "warn_only": false,
  "next_step_message": "检查音频与提示词：...",
  "attempts_evaluated": 2,
  "consecutive_failures": 2,
  "repeat_threshold": 2,
  "attempt_statuses": [{"green": false, "failure": true, "ratio_only": false, "hard_failure": true}],
  "config_suspicion": [
    {
      "code": "audio_near_silent",
      "severity": "error",
      "area": "audio",
      "message": "audio is effectively silent: integrated loudness -43.2 LUFS vs target -16.0 LUFS",
      "evidence": {"integrated_lufs": -43.2, "target_lufs": -16.0, "preset": "qfix-fl2va-s6.txt"},
      "suggested_fix": "这是配置/提示词层问题，不是换 seed 能修：..."
    }
  ],
  "suspicion_count": 1,
  "hard_failure_count": 1,
  "hard_failures": ["L1/loudness_lufs"],
  "soft_nonpass": [],
  "warn_nonpass": [],
  "trigger_ids": ["loudness_lufs"],
  "qa_outcome": {"digest": "sha256:...", "tokens": ["fail:L1/loudness_lufs"], "green": false},
  "suggested_next_steps": ["..."],
  "summary": "..."
}
```

- `config_suspicion[*]` 固定包含 `code/severity/area/message/evidence/suggested_fix`；按 `severity`（error > warning > info）→ `area` → `code` 排序去重。
- `next_step`：`none` / `retry_once_then_diagnose` / `ignore_ratio_soft_metric` / `check_lora` / `fix_sampling_or_change_preset` / `fix_frames_resolution_fps` / `check_first_frame` / `fix_audio_or_prompt` / `fix_prompt` / `review_config`。

## 3. 检查项（`code`）

### a) LoRA（area `lora`）

| code | 含义 |
| --- | --- |
| `lora_not_loaded` | preset/请求声明了 LoRA，但 sidecar 观察到的 LoRA 为空或缺少对应条目（含归因 unknown） |
| `lora_file_missing` | 给定 `lora_dirs` / `available_loras`（或 `filesystem_checks`）时 LoRA 文件不存在 |
| `lora_trigger_word_missing` | 有 LoRA 时提示词缺触发词（默认 `3dsrx`，`prompt_config.trigger_token` 可覆盖） |
| `prompt_trigger_word_missing` | 显式配置 `trigger_token` 但没有 LoRA 上下文时的缺触发词 |
| `lora_trigger_word_position` | 触发词存在但不在提示词开头 |
| `lora_weight_unusual` / `lora_weight_not_recommended` | 权重不在 `(0,2]`；3dsrx 权重偏离参考值 1.0 |
| `lora_checkpoint_family_mismatch` | `ref2va`/`fl2va` 家族错配；3dsrx LoRA 配了 Ref2VA checkpoint |
| `checkpoint_trim_unsupported` | 42-block FastH3 trim checkpoint（tela 0.5.20 不支持） |

### b) 加速 / 采样（area `sampling` / `acceleration`）

| code | 含义 |
| --- | --- |
| `preset_steps_not_applied` | preset 期望 steps 与 render 实际 steps 不符（例如 preset `steps=8` 但 serve 用默认 6 步）；无实测时在非绿 QA 下提示默认 6 步风险 |
| `preset_steps_defaulted` | 加速模型/preset 名隐含 8/4 步，但 preset 没写 steps/knots |
| `request_overrides_preset_steps` | 请求 sampling steps 覆盖了 preset steps |
| `sampler_mismatch` / `shift_mismatch` / `cfg_mismatch` | 配置与实测采样参数不一致 |
| `scheduler_not_supported` | 指定了 `beta` 等 tela 0.5.20 serve 没有的 scheduler |
| `cfg_le_one_negative_prompt_ineffective` | `cfg<=1` 时负向提示词不生效 |
| `cfg_le_one_guidance_dropped` | `cfg<=1` 时 `guidance/slg` 会被 tela 丢弃 |
| `spark_mismatch` / `spectral_mismatch` | spark/spectral 开关与 preset 不一致 |
| `spectral_config_incompatible` / `step_cache_config_incompatible` | 加速开关与 sampler/步数白名单冲突（如 spectral 要求白名单 sampler 且 steps>=10） |
| `acceleration_lora_missing` / `acceleration_lora_mismatch` | 4-step/DMAD 加速配方缺对应加速 LoRA，或只有普通风格 LoRA |
| `acceleration_renoise_missing` | 4-step/DMAD 缺配套 renoise/denoise |
| `acceleration_cfg_incompatible` | 4-step/DMAD 配方却设 `cfg>1`（通常应为 1） |
| `engine_option_corrections` | sidecar/option_validation 显示引擎自动 drop/override 了选项 |

### c) 帧数 / 分辨率 / fps（area `geometry`，仅 tela 上下文；engine 为 mock 等时跳过）

| code | 含义 |
| --- | --- |
| `frames_not_17k_plus_5` | 请求/实际帧数不是 `17k+5`（如 288 → snap 294 导致时长/切点/QA 不符） |
| `resolution_not_multiple_of_32` | 宽或高不是 32 的倍数 |
| `fps_not_24` | fps 不是 24（tela 固定 24fps） |

### d) 首帧 / 参考图 / 音频（area `first_frame` / `reference` / `audio`）

| code | 含义 |
| --- | --- |
| `first_frame_missing` | I2VA（`<Picture 1>`/first_frame）但没给首帧 |
| `first_frame_not_data_uri` | 首帧是路径/HTTP URL（tela HTTP 要 data URI 或 refstore digest） |
| `first_frame_data_uri_invalid` | data URI 格式错误 |
| `first_frame_size_unusual` | data URI/图片字节数过小或过大（<1KiB 或 >25MiB） |
| `first_frame_file_missing` | 元数据 `exists=false` 或开启文件检查时文件不存在 |
| `first_frame_stale` | 请求/期望/sidecar 记录的首帧 sha256 不一致（旧图） |
| `first_frame_persona_mismatch` | 首帧文件名/元数据角色与提示词角色（Ollie/Pinch/Stella）不一致 |
| `reference_images_missing` / `refs_not_data_uri` | Ref2VA 缺参考图；refs 是普通路径 |
| `audio_disabled` / `audio_stream_missing` | audio=none/audio_present=false；QA 无音频流 |
| `audio_near_silent` | LUFS <= -30 或比目标低 >10 LU（如 -43.2 LUFS）：指向提示词/采样/preset 而不是换 seed |
| `audio_silence_gaps` | QA `silence` WARN/FAIL：句间/片尾静音 |
| `audio_prompt_missing_cues` / `audio_prompt_no_audible_cues` | 提示词缺 `overall_soundscape`/`non_diegetic_music` 或没有可闻声源描述 |
| `audio_mode_mismatch` | 请求 audio 与 sidecar audio_mode 不一致 |

### e) 提示词 lint（area `prompt`）

`prompt_empty`、`prompt_missing_field`（复用 `app.reviews.q0.validate_prompt_structure` 的字段/时间轴规则）、`prompt_stable_phrase_missing`、`prompt_banned_term`、`prompt_missing_dialogue_tag`（缺 `<d>`）、`prompt_unexpected_multiple_shots`（spec 单镜头但提示词有 `[Shot 2+]`）、`prompt_shot_count_mismatch`、`prompt_timeline_mismatch`。

## 4. 2 次失败策略与 ratio 非硬指标

- `attempts` 按顺序评估，最新在最后（POST 最多 50 条，超出 422）。一个 attempt「失败」= 含非 ratio 的 **QA FAIL**（或 render 失败/显式 error）；**WARN-only 不算失败**（runner 仍会继续换 seed 直到 0 FAIL 0 WARN 或扫完 seed）。空 dict/无法识别的残缺结构是 `unknown`，既不算失败也不打断统计（最新是 unknown 时 `stop_reason: "unknown_attempt"`）。
- 连续 **2** 次失败（`repeat_threshold=2`）→ `stop_retrying: true`、`stop_reason: "consecutive_failures"`，并自动带上当前 `config_suspicion` 与按主要 area 映射的 `next_step`。
- 只有 1 次失败 → `stop_retrying: false`、`next_step: "retry_once_then_diagnose"`，但仍会列出配置疑点。
- 最新一次全绿 → `stop_retrying: false`、`stop_reason: "green"`、`next_step: "none"`。
- 最新一次只有 WARN（无 FAIL）→ `stop_retrying: false`、`stop_reason: "warn_only_soft_metric"`、`next_step: "ignore_warn_only_soft_metric"`，`warn_only: true`，WARN 项列在 `warn_nonpass`；WARN seed 也会打断连续 FAIL 计数。
- **ratio 类非硬指标**（检查 id 含 `ratio`，或 `details.metric_kind == "ratio"`）按之前约定不当硬失败：仅 ratio 指标未过时 `stop_retrying: false`、`stop_reason: "ratio_only_soft_metric"`、`next_step: "ignore_ratio_soft_metric"`，并记在 `soft_nonpass`，不进入 `hard_failures`。
- **同一配置才算连续**：`GET /api/v1/jobs/{id}/diagnosis` 只统计与当前 render 配置指纹（engine/checkpoint/preset/lora/sampling/prompt sha256/frames/fps/refs/audio；sidecar 的 observed preset/checkpoint/lora 在两侧都存在时也比对）一致的连续 sibling；配置变了（改 preset/sampling/prompt 等）重新计数。sibling 查询按当前 job 的 `series_id` 过滤 owner，只返回同一 series 的记录。
- **NULL shot_id/series_id 的 job（daily-english runner 等 free render）**：`gen_render.shot_id/series_id` 为 NULL 时没有 shot 行可归集，`GET /api/v1/jobs/{id}/diagnosis` 改为按「段身份」找 sibling：同一 `type` + 归一化后的 prompt 文本 sha256 + 首帧 sha256（`sampling.first_frame`）+ refs 指纹（`refs_json`）。身份不含 seed/preset/sampling 等生成参数，所以同一段换 seed / 换 preset 的重复尝试会被找到，随后仍走上面的配置指纹截断（配置一变就重新计数）。prompt、首帧或 refs 不同的 job 不会归到一起；prompt/首帧/refs 全空的 free render 不做归集。查询按 `rowid DESC` 取当前 render 及更早的最近 200 条同类型同 series 归属的 free render，再按段身份过滤，最多取最近 8 条；当前 job 较旧时，之后提交的其他段 job 不会把它挤出窗口。

## 5. API 与 QA report 内嵌

- `POST /api/v1/qa/diagnose`（read scope）：请求体字段 `qa_report/sidecar/preset/request/prompt/first_frame/attempts/prompt_config/expected/config_context/repeat_threshold`，返回诊断 JSON。
- `GET /api/v1/jobs/{job_id}/diagnosis?repeat_threshold=2`（read scope）：读取该 job 的 render 行、sidecar 文件（`<render_id>.sidecar.json`）及**同 series、同 shot（或 NULL shot 按段身份）、同配置的连续** sibling（最多取最近 8 个 render 查询，再按配置指纹截断）的 QA 报告/失败记录作为 `attempts`；返回诊断 JSON，并附加 `job_id/job_status/render_id/sidecar_path/sidecar_found/qa_report_found/reported_attempts/preset/preset_source`。**预设来源**：诊断历史 job 一律以该 job 自身记录为准（sidecar `preset`/`attribution_source`、render 行 `observed_preset`/`preset`、job result `attribution`），sidecar 只记录 preset 名（如 `qfix-fl2va-s6.txt`）时按 `<data_root>/config/tela-presets`、`<data_root>/tools/tela/presets`、`<data_root>` 等同名文件解析内容；仅当 job 完全没有任何预设记录时才回退当前进程 `TELA_SERVE_PRESET`/active serve profile，再退回默认（无 preset）。`preset_source` 标出实际采用的来源（`sidecar:serve_preset`/`sidecar:engine`/`sidecar:serve_profile`/`sidecar:request`/`render:preset`/`job_result:*`/`runtime_env`/`runtime_serve_profile`/`default`）；当前进程 env 设成其它 preset 不会覆盖历史 job 的归因（例如 qin-v2-S08 seed47 用 `qfix-fl2va-s6.txt` 而非 env 的 3dsrx 8-step）。sidecar 支持内嵌 `qa_report`（对象或 JSON 字符串），或放在 render 输出旁且带 `checks`/`layers` 的 `*.qa_report.json` / `qa/<render_id>/qa_report.json` / `<render_id>_qa/qa_report.json`（不读取无关 JSON）。
- **runner 的 QA 报告位置**：daily-english runner 把 QA 报告写在 `<tela-root>\projects\tela-output\qa\daily-english-runner\<run>\<seed>\qa\qa_report.json`，不在 render 旁也不嵌入 sidecar。`GET /jobs/{id}/diagnosis` 在 sidecar/输出旁都找不到报告时，会扫描 QA 报告目录（默认 `<data_root>/projects/tela-output/qa` 与 `<output_dir>/qa`，可用环境变量 `TELA_QA_REPORT_DIRS` 追加目录，按 `os.pathsep` 分隔），只读取含 `checks`/`layers` 的 `qa_report.json`，按报告里的 `video.path` / `video.media.path` / `render_id` 与当前 render 的 `output_path`（或 sidecar `output`）/ render id 匹配；同一 render 有多份报告时取 mtime 最新的。扫描结果按文件 mtime/size 增量缓存（15 秒 TTL），不修改任何文件。
- `POST /api/v1/qa/diagnose`：`attempts` 上限 50 条（`max_length=50`）。`GET` 端点 sibling 查询带 series/owner 过滤，不会读取其他 series 的 render。
- QA report 内嵌：`build_report_dict` 始终写入 `config_diagnosis`（嵌套完整诊断）、`config_suspicion`（列表）、`stop_retrying`；诊断内部异常不会影响 QA 报告生成，失败时 `config_diagnosis` 写 `error` 且 `config_suspicion=[]`/`stop_retrying=false`。CLI 文本与 HTML report 在有问题时显示「Configuration diagnosis」段落（全绿且无配置上下文时输出不变）。
- CLI 新增可选参数，便于把生成端上下文带入 QA：`--sidecar <sidecar.json>`、`--preset-config <preset.txt>`、`--prompt-file <prompt.txt>`。

示例：

```bash
curl -sS -X POST http://127.0.0.1:17860/api/v1/qa/diagnose \
  -H "Authorization: Bearer $TELA_TOKEN" -H 'Content-Type: application/json' \
  -d '{
    "qa_report": {"checks": [{"id":"loudness_lufs","layer":"L1","status":"fail","hard_fail":true,"actual":{"integrated_lufs":-43.2},"expected":{"target_lufs":-16.0}}]},
    "sidecar": {"engine": {"id": "tela"}, "sampling": {"steps": 6}, "audio_mode": "generate"},
    "preset": {"name": "qfix-fl2va-s6.txt", "steps": 8, "sampler": "euler"},
    "request": {"engine": "tela", "frames": 73, "fps": 24, "size": "1632x928", "sampling": {"steps": 6}},
    "attempts": [{...}, {...}]
  }'
```

## 6. 流水线接入（bot home，不在 repo）

- 共享模块：`evals/daily-english-pipe/config_diag.py`（标准库，纯函数，和本模块同一套 code/策略），`runner/tela_runner.py` 在**连续 2 个 seed 不绿**时停止 seed 扫描、写 `config_diagnosis.json` 到 run 目录并写入 `attempts.md` / `attempts.json` / 日志，返回 `EXIT_NO_GREEN`；`run_claude_episode.py` 把该诊断附在段结果与报告里。
- 小说/验收（qin）流水线可复用 `config_diag.py` CLI/hook（见 `acceptance-novel-to-video-v2/qin/CONFIG-DIAGNOSIS.md`），不需要改正在跑的 worker 脚本。
- 约定：视觉（VLM）复核仍是 shadow/非硬门槛（QA 0 FAIL 0 WARN 才是绿）；`quality_check.py` 的 `--ref-ratio` 属 ratio 类非硬指标，不单独触发硬失败或 2 次停止。

## 7. 限制

- 未提供 sidecar/preset/request 时只能基于 QA 结果做有限诊断（音频/静音等）；tela 专有几何检查在 engine 明确非 tela 时跳过。
- tela 0.5.20 preset 的 `steps=` 是否被 serve 解析取决于引擎版本；sidecar/请求不回显 steps 时，诊断只能给出「默认 6 步风险」提示（非绿 QA 下为 warning）。
- 首帧文件存在性检查默认只在提供 `available_loras`/`lora_dirs`/`filesystem_checks` 时执行（避免跨平台路径误报）；data URI 只做格式/长度近似校验，不做图像内容识别。
- VLM shadow review 不参与硬失败；比例/ratio 指标与 WARN-only 不作为硬失败（`soft_nonpass`/`warn_nonpass` 分列，不触发 2 次失败停止）。
- 配置指纹基于提交请求字段与 sidecar 可见归因；若 sidecar 缺失且请求字段相同，仍视为同一配置。
- NULL shot_id/series_id 的段身份依赖 `gen_render.prompt` 与 `sampling_json`/`refs_json` 里的首帧/参考图指纹：若外部调用方提交同一段时改了 prompt 文本或用未物化（无 sha256）的首帧/refs 描述，可能被当成新段而重新计数。runner 的 QA 报告索引首次扫描会解析目录下所有 `qa_report.json`（本机 474 份约 1 秒，之后走缓存）；`TELA_QA_REPORT_DIRS` 可追加更多 QA 报告目录（默认目录仍会扫描）。

## 8. 测试

```bash
cd backend
python -m ruff check .
python -m pytest -q tests/test_qa_config_diagnosis.py
```

测试覆盖各诊断分支（LoRA/触发词/家族/文件、steps/sampler/scheduler/cfg/spark/spectral/step_cache、DMAD 4-step、17k+5/32 倍数/24fps、首帧 data URI/旧图/人设/refs、近静音/静音/音频字段、提示词 lint）以及连续 2 次失败停止、ratio 指标不触发硬失败、QA report 内嵌和两个 API 端点；另覆盖 NULL shot_id/series_id（free render）按段身份归集 2 次非 ratio FAIL → `stop_retrying`、ratio/WARN-only 不触发、不同 prompt/首帧不误并，以及从 `<data_root>/projects/tela-output/qa` 扫描 runner QA 报告；全部用伪造 QA/preset/sidecar 构造，不需要 GPU 或 ffmpeg。
