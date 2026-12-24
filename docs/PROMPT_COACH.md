# promptCoach：提示词扩写的格式锚点保护

> 「更有画面感」式的扩写不能把原文格式改坏：不能把三段改成六段、不能删掉 `<d>`、不能改 `[Shot 1]` / 时间范围的写法，也不能把思维过程写进提示词正文。本模块把 AI-Short-Drama-Studio 的 `promptCoach` 设计移植为 Tela 的独立 Python 模块、CLI 与 REST 守卫端点。

## 1. 位置与许可

- 模块：`backend/app/prompts/coach.py`
- 设计参考 AI-Short-Drama-Studio 的 `src/services/ai/promptCoach.ts`（MIT）；代码与提示词文本独立编写，未复制上游内容。
- 当前 Tela 后端**没有**独立的「提示词润色 / 分镜改写 / 单镜返修」LLM 入口（`production/prompt_writer.py` 是确定性本地 writer；`pipeline/windowing.py` 只做拆分），因此本次提供独立模块 + CLI + REST 守卫端点，并给出可直接接入未来入口的 `optimize_with_guard` / `guard_expansion` API。

## 2. 它解决什么

| 问题 | 代码里的 Guard |
| --- | --- |
| 扩写模型把六段/三段字段改掉、删掉标题、换模板 | `extract_format_anchors` + `has_anchor` + `format_break_reason` |
| 扩写后丢了 `[Shot 1]`、时间范围或 `图1=` 指代 | `missing_anchors`（返回缺失锚点列表与中文反馈）；`anchor_sequence_issues` 检查重复次数与顺序（两个 `[Shot 1]` 少一个、`[Shot 2]` 排到 `[Shot 1]` 前面都会拦） |
| 模型把分析过程/思考过程写进 `prompt` 正文 | `is_reasoning_dump`（长度 ≥40 且命中 ≥2 个推理标记） |
| 第一次扩写不合格 | `optimize_with_guard` 自动带反馈重写一次（默认 `max_attempts=2`） |

## 3. 锚点规则

`extract_format_anchors(text)` 提取并去重（大小写不敏感）：

- H3 字段标题（行首、允许 markdown `#`/`**`）：`subject_definitions:`、`summary:`、`retention_analysis:`、`detailed_description:`、`integrated_multimodal_description:`、`overall_soundscape:`、`non_diegetic_music:`、`dialogue:`；
- 中文分段标签：`画面：`、`镜头：`、`声音：`、`对白：`、`台词：`、`运镜：`、`参考图：`（记为标签名本身）；
- `[Shot …]` 标记（原样保留）；
- 时间范围：`0.00-2.00`、`0.00 to 1.50`（`-`/`–`/`—`/`to`）；
- 参考图指代：`图1=`（去掉空白后记为 `图1=`）。

匹配时先做去空白、统一破折号、小写归一化比对；不中再退回带 `\s*` 的宽松正则。原文没有任何锚点、而扩写结果突然出现 H3 字段标题 → 判定「扩写把原文改成了另一套分段格式」。

`extract_anchor_sequence(text)` 保留锚点出现顺序与重复次数；`anchor_sequence_issues(original, candidate)` 先比对每个锚点的次数（如 `[Shot 1]` 应出现 2 次实际 1 次），再按原文顺序在候选里做子序列匹配（允许在两锚点之间插入新标记，但调换原顺序会报「扩写改变了原格式的顺序」）。`format_break_reason` / `guard_expansion` 会把这些检查合并进 `break_reason` 与 `feedback`。

## 4. 主要 API

```python
from app.prompts import coach

anchors = coach.extract_format_anchors(original)
missing = coach.missing_anchors(original, candidate)
check = coach.guard_expansion(original, candidate)        # CoachCheck
dump = coach.is_reasoning_dump(candidate)

# 注入任意扩写函数（返回 str / mapping / (content, note)）
result = coach.optimize_with_guard(
    original,
    expand_fn,                 # messages -> content
    hint="更有画面感，保留台词和参考图指代",
    kind="video",              # 或 "image"
    duration=8,
    max_attempts=2,            # 缺锚点/思考泄漏时带反馈重写一次
)
```

- `guard_expansion` 返回 `ok / anchors / missing / reasoning_dump / break_reason / needs_retry / feedback / prompt / note`；
- `optimize_with_guard` 成功后返回 `CoachResult(prompt, note, anchors, attempts)`；两次都不合格抛 `PromptCoachError`（`code=format_broken` 或 `reasoning_dump`，正文为空时 `empty_prompt`）；
- `parse_expansion_output` 支持严格 JSON（`prompt` / `optimizedPrompt` / `optimized_prompt` + `note`）、代码围栏包裹的 JSON，以及非 JSON 的纯文本正文（但会拒绝以 `{` 开头的坏 JSON 和思考泄漏）；
- `build_format_rules` / `build_expansion_messages` 生成给扩写模型的 system/user 提示（`kind=image|video`；视频版要求逐拍补景别/机位/焦点/运镜起落/动作/同步声、不把连续运镜变硬切、不把镜头压成摘要；静帧版禁止写时间流逝）。

## 5. 怎么接到分镜改写 / 提示词优化 / 单镜返修

Tela 目前没有现成 LLM 改写入口；接入时在任意「调用 LLM 产出新提示词」的位置使用二选一：

```python
# A. 直接替换原来的「调一次 LLM」：
from app.prompts.coach import optimize_with_guard

result = optimize_with_guard(
    original_prompt,
    expand_fn=lambda messages: llm_call(messages),  # 你现有的 LLM 客户端
    hint=user_hint,
    script=script_excerpt,
    duration=shot.duration,
)
new_prompt = result.prompt

# B. 已有自己的重试逻辑：只挂守卫：
check = guard_expansion(original_prompt, candidate)
if not check.ok:
    candidate = call_llm_again(extra=check.feedback)
```

适用场景：

- 分镜/提示词扩写：`optimize_with_guard(original=当前提示词, ...)`；
- 单镜返修（只改一镜）：把 `original` 换成该镜当前提示词，把返修意见放进 `hint`；
- 已有提示词端点/代理：在拿到候选全文后先 `guard_expansion`，不合格再重写一次。

## 6. REST 端点

`POST /api/v1/prompts/coach`（`read` scope，纯计算）：

```json
{
  "original": "subject_definitions:\n...\n\n[Shot 1] ...",
  "candidate": "扩写后的候选全文（可选）",
  "kind": "video",
  "duration": 8,
  "include_rules": true
}
```

响应：`{ok, anchors, missing, reasoning_dump, break_reason, needs_retry, feedback, note, rules}`。
只传 `original` 时返回锚点（及可选 `rules` system prompt）；传 `candidate` 时执行守卫（`ok=false` 时 `needs_retry=true`，`feedback` 可直接作为重写提示）。

## 7. CLI

```bash
cd backend
python -m app.prompts.coach anchors prompt.txt --json
python -m app.prompts.coach check --original original.txt --candidate expanded.txt
python -m app.prompts.coach check --original original.txt --candidate expanded.txt --json
python -m app.prompts.coach rules --original original.txt --kind video --duration 8
```

`check` 通过退出码 0，不合格退出 1 并打印缺失锚点/重写反馈；文件读取失败退出 2。

## 8. 限制

- 本模块不直接调用 LLM，扩写由调用方注入；REST 端点只做守卫/锚点与规则导出，不代调模型。
- `is_reasoning_dump` 是启发式（中文 + 少量英文思考标记，≥40 字符且 ≥2 个命中）；不会覆盖所有模型泄漏形式，仍建议人工抽看。
- 扩写不会自动修好模型丢掉的内容——它只检测并触发一次带反馈重写，仍失败就抛错/返回 `needs_retry`。
- 不改变现有 `production` / `pipeline` 的提示词生成结果。
