# H3 提示词「代码兜底」编译层（H3 Prompt Compile）

> 给 Tela Studio 的 Python 后端加一层**确定性的 H3 提示词编译 / 修补 / 校验**：不靠模型自觉，代码直接生成/修复硬结构（六段 vs 三段互斥、`subject_definitions`/`summary`/`retention_analysis`、`(S#)` 身份块、`(P#)` 道具标签、`<d>` 可信台词重写、中文只留 `<d>`、`[Shot 1]` 强制、I2VA/FL2VA/L2VA 对齐句、`non_diegetic_music: N/A`）。

## 1. 设计与许可

- 设计思路参考 AI-Short-Drama-Studio（MIT，`src/services/ai/h3Prompt.ts`）的「代码兜底」做法；**本目录 Python 代码与规则表达均为独立编写**，没有复制其 TypeScript 源码或上游 skill 文本。
- 规则口径对齐 Tela 现有 H3 提示词校验脚本（`h3-storyboard-prompt` 的 `check_h3_prompt.py` / `lint_h3_risks.py`）与官方格式要求，但用本仓库自己的函数/数据结构表达；不依赖外部脚本路径即可运行。
- 不修改现有 `production/prompt_writer.py`、Q0 gate、`pipeline/windowing.py` 的默认输出；新能力通过独立模块、REST 端点与 CLI 提供，可由调用方按需接入。

## 2. 模块与入口

| 入口 | 位置 | 说明 |
| --- | --- | --- |
| Python 模块 | `backend/app/prompts/h3_compile.py` | 编译、修补、校验、风险扫描、内部镜号计划 |
| REST | `POST /api/v1/prompts/compile` | 结构化编译或修补已有提示词（read scope，纯计算、不写 DB） |
| REST | `POST /api/v1/prompts/validate` | 校验硬结构 / 台词标签 / 素材上限，可附带风险扫描 |
| REST | `GET /api/v1/prompts/shot-qa` | 逐镜 QA 6 项模板（见 [`SHOT_QA_REVIEWER_TEMPLATE.md`](SHOT_QA_REVIEWER_TEMPLATE.md)） |
| CLI | `python -m app.prompts.h3_compile` / `tela-h3-compile` | `compile` / `validate` / `risks` 子命令 |
| 测试 | `backend/tests/test_prompts_h3_compile.py`、`backend/tests/test_prompts_api.py` | 正反例、CLI、API |

## 3. 模式与互斥

- 模式：`T2VA`、`I2VA`、`FL2VA`、`L2VA`（三段式 `integrated_multimodal_description` / `overall_soundscape` / `non_diegetic_music`）与 `R2VA`（六段式 `subject_definitions` / `summary` / `retention_analysis` / `detailed_description` / `overall_soundscape` / `non_diegetic_music`）；官方别名 `Ref2VA` 照常接受，输出统一为 `R2VA`（API/CLI/校验均支持 `Ref2VA`）。
- **六段与三段互斥**：显式 `mode` 优先；未给 `mode` 且没有可识别的已有提示词时，按参考图槽推断：有任意参考类槽（`character`/`scene`/`prop`/`board`/`keyframe`/`extra`）→ `R2VA`；只有 `start_frame`/`end_frame` 时判 `I2VA`/`FL2VA`/`L2VA`；都没有则 `T2VA`。
- 让位规则：显式三段模式即使带了多张参考图也只输出三段字段；显式 `R2VA` 必须至少有一个参考图槽（否则报 `missing_references`，HTTP 422）。
- 校验会拒绝同一份提示词同时出现 `integrated_multimodal_description` 与 `subject_definitions`/`detailed_description`/`retention_analysis` 的混写，或对应模式缺字段。

## 4. 参考图槽与代码生成的绑定

`references` 按提交顺序编号为 `<Picture 1..N>`：

| `kind` | 六段 `subject_definitions` | 三段身份块 / 保留关系 |
| --- | --- | --- |
| `character` | `<Subject s> is Name (S#) in <Picture N>. ...` | `(S#) is Name / <Picture N>. ...`；`fully_preserved` |
| `scene` | `<Subject s> is Place in <Picture N>, one continuous location [with light]. ...` | `<Picture N> is the location ...`；`fully_preserved` |
| `prop` | `<Picture N> is the recurring prop Name (P#). ...` | `(P#) is Name / <Picture N>. ...`；`fully_preserved` |
| `board` / `storyboard` | `<Picture N> is a storyboard reference for [Shot 1] ...` | `weak_reference`（永不出现在成片） |
| `keyframe` | `<Picture N> is a 2x2 four-panel keyframe plan ...` | `weak_reference` |
| `extra` | 额外用户参考（不是首帧/不是格子） | `(extra)`；`fully_preserved` |
| `start_frame` / `end_frame` | 首帧 / 尾帧锚点 | 对应 I2VA / FL2VA / L2VA 对齐句 |

细节：

- `(S#)` 按人物图顺序分配，跟人走，不按台词顺序重排；`(P#)` 用图片序号绑定道具（如 `P3`）。
- 中文/非 ASCII 名字不会写进英文正文：优先使用 `name_en`，否则回退为 `Person N` / `Place N` / `Prop N`；台词说话人匹配仍可用原始中文名（`speaker: "林晚"`）。
- 六段 `summary` 以 `[reference generation]` 开头（可用 `task_types` 指定合法任务类型组合，如 `["reference generation","audio reference"]`）。
- 六段 `retention_analysis` 每行一个标签，视觉用 `fully_preserved`/`partially_preserved`/`attribute_transfer`/`weak_reference`，`<Audio N>` 用 `fully_copy`/`partially_copy`/`reference`/`weak_reference`；不出现 `(S#)`。
- 参考图仍按 H3 上限控制：图 ≤9、音频 ≤3、视频 ≤3、混合文件 ≤12。

## 5. 编译与修补行为

### 5.1 结构

- 强制 `[Shot 1]`：没有镜号时在正文前加 `[Shot 1]`；`[Shot 1] At 00:00.000` 的时间戳会被移除；后续 `[Shot 2]` 必须写 `At MM:SS.mmm`，切点严格递增、必须小于 `duration`（秒）且 ≤15s。
- 结构化 `shots`：第一镜不带时间戳；后续镜必须给 `at_seconds`（> 上一拍、< duration），代码格式化为 `[Shot N] At MM:SS.mmm, ...`。
- `From X to Ys:` 等非官方拍点标题会被删除（`strip_unofficial_beat_headings`）。
- 风格词：按 `aesthetic` 选 `2D-animated, cinematic` / `3D CG, cinematic` / `watercolor, cinematic` / `claymation, cinematic` / `vintage film, cinematic` / `Live-action, cinematic`；正文已有风格词时不重复注入。
- 对齐句（首行，字段之前）：
  - I2VA：`For the target video, at 0.00 seconds into the target video, <Picture 1> (from [Shot 1]) is fully referenced.`
  - FL2VA：`How the reference pictures align with the target video — Picture 1 (from Shot 1) aligns with the 0.00-second mark of the target video; Picture 2 (from Shot N) aligns with the <end>-second mark of the target video.`
  - L2VA：`How the reference pictures align with the target video — <Picture 1> (from [Shot N]) aligns with the <end>-second mark of the target video.`
- 首帧语义：`I2VA`（以及 `FL2VA` 的 `<Picture 1>`）里被对齐句指定为首帧的那张图，在身份块里写「actual first frame at 0.00 seconds; continue from its pose...」，不再写 "not the first frame"；`I2VA`/`FL2VA` 中若 `<Picture 1>` 仍带 "not the first frame" 会得到 validation warning。`FL2VA` 的 `<Picture 2>` 与 `L2VA` 的 `<Picture 1>` 按尾帧措辞。
- `overall_soundscape` 缺失或空时使用中性默认声景；`non_diegetic_music` 缺失/空/`none`/`no music`/纯中文 → `N/A`。

### 5.2 台词与中文

- 中文只允许留在 `<d>[Chinese] 原词</d>` 内；其他位置的中文字符与中文标点会被清除（`【…】` 等画内文字也不留在提示词里，改走后期/图承载）。
- `dialogue` 是**可信台词列表**：
  - 传 `dialogue`（含 `{text, speaker?, voiceover?, shot?}`）时：旧 `<d>` 若与可信列表完全一致且所需 `(S#)` 已存在则保留并清洗；否则清空旧 `<d>`（连同旧 `(S#) says:`/`Says:` 前缀与 quiet 句，故 patch 幂等不增长），按可信列表重写为 `(S#) says: <d>…</d>`（画外音 `says in an off-screen voiceover`），多人时附「同一时间只有一人说话、其他人嘴唇闭合不出声」。
  - **说话人绑定规则**：`speaker` 先按人物参考的原始名/英文名匹配已有 `(S#)`；只有一个人物参考时绑定该人物；其余无法匹配的说话人（如 T2VA 无人物参考、或人物参考之外的额外说话人）按首次出现顺序分配稳定的合成 `(S#)`（在已有 S 号之后继续编号，并在有人物参考时发 warning）；`speaker` 缺省时绑定第一个在场人物（无人物参考则 `(S1)`）。任何情况下都**不会**生成空的 `Says:` 行。
  - 传 `dialogue: []` 时：删除所有 `<d>` 并清理无对白提示语。
  - 不传 `dialogue`（`null`）时：保留现有 `<d>` 并清洗（去掉场记、表演提示、占位词「无/没有/none」；补语言标签）。
- 台词清洗：去掉 `人物名：` 前缀、括号表演提示（哭腔/低声等）、`<d>` 内嵌套标签；「无台词/无/none」与镜头描述句不会进 `<d>`；可信台词原文若泄漏在 `<d>` 外会被删除。
- `patch` 未传 `dialogue` 时保留旧台词并清洗；传入后同样按可信列表规则重写。
- 中文正文：`description` / `shots.text` 在 `<d>` 之外出现任何中文字符 → 编译直接报 422 `body_not_english`（不静默删字）；`patch` 既有提示词时若 `<d>` 外有中文，会剥离并在 `warnings` 明确提示 `CJK text outside <d> tags was stripped; ...`，同时清理删字留下的重复/悬空标点（如 `alley, 她很悲伤, neon` → `alley, neon`）。

### 5.3 编译 vs 修补

- 请求带 `prompt`：走修补（`patch_h3_prompt`）；带 `description` 或 `shots`：走编译（`compile_h3_prompt`）；两者同时给会报 `ambiguous_input`（422）。
- 修补会按目标模式重新组装字段；若旧稿是六段而显式要求三段（或反之），会抽取正文/声音/配乐并重排字段，同时在 `warnings` 记录 `prompt format was converted from … to …`。
- 修补传 `references` 时重新生成 `subject_definitions` / `summary` / `retention_analysis`（六段）或身份块（三段）；不传时保留旧定义/身份块。

## 6. 校验规则（与 `check_h3_prompt.py` / `lint_h3_risks.py` 对齐）

`validate_h3_prompt(prompt, mode=None, duration=None, dialogue=None, images=None, audios=None, videos=None, files=None)` 返回 `H3Validation(mode, issues, warnings)`：

| 类别 | 规则 |
| --- | --- |
| 模式/字段 | 三段/六段字段互斥、缺字段、字段为空、六段顺序、`summary` 前缀合法且不重复、`retention_analysis` 不出现 `(S#)` |
| 标签 | 六段 `subject_definitions` 必须定义标签；正文引用的标签必须已定义；保留关系标记合法（视觉/音频两套）；`<Picture N>` 连续性与 ≤ 上传数/9 上限 |
| 镜头 | 必须有 `[Shot 1]`；`[Shot 1]` 不带时间戳；后续镜缺 `At MM:SS.mmm`、非严格递增、≥duration、>15s、序号不连续、间隔过短 |
| 文本 | 出现 `From X to Ys:`；`[Shot 1]` 外的中文；`This shot is.` 残句；`<d>` 缺语言标签/为空/占位词/场记；`<d>` 缺 `(S#)` 说话人绑定；空说话人行（`Says:`/`(S#) says:` 后无 `<d>`）；首帧 `<Picture 1>` 被写成 "not the first frame"（warning） |
| 台词 | 传入 `dialogue` 时 `<d>` 必须与可信台词逐句逐序一致 |
| 声音 | 缺 `overall_soundscape` / `non_diegetic_music`；音乐字段为空或与「无音乐」冲突 |
| 素材/长度 | 提示词去空白字符 >7000 报错、>6000 告警；`<Picture N>`/`<Audio N>`/`<Video N>`/混合文件上限；one-take 与 `[Shot N]` 并存告警；空洞套话词告警 |

`scan_h3_risks(text)` 返回与 `lint_h3_risks.py` 同分级的 A（做不到）/ B（要改）/ C（提醒）关键词命中（可读文字、名人品牌、大姿态转换、群演同时动作、手部精细活、镜面/内外穿行、复杂运镜、慢动作、血腥武器、一镜到底、首帧+参考混用、空洞词），并带中英文否定语境过滤（「无字幕」「不要出现字幕」「禁止出现招牌」「No readable signage」不误报；跨逗号/句号不误抑制后句的肯定命中）。

### 与外部校验脚本的已验证兼容

本机用 `h3-storyboard-prompt/scripts/check_h3_prompt.py` 交叉核对本模块生成的 R2VA 样例（4 张参考图）、I2VA 样例（1 张首帧图）与 T2VA 带对白样例均 `FAIL=0`（T2VA 的 `--duration 5` 仅触发脚本对 tela 本地 17k+5 帧数的既有 WARN；示例为独立编写的测试样例；脚本对 `--duration 12.25` 的「4–15 整数秒」检查属于 MiniMax 平台口径，Tela 本地 `12.25s = 294 帧` 不受该检查约束）。

## 7. REST 示例

```http
POST /api/v1/prompts/compile
Authorization: Bearer <read scope token>
Content-Type: application/json

{
  "mode": "R2VA",
  "duration": 12.25,
  "aesthetic": "2D 动画",
  "references": [
    {"kind": "character", "name": "Mia"},
    {"kind": "prop", "name": "Lantern"},
    {"kind": "scene", "name": "Harbor", "lighting": "soft dusk light"}
  ],
  "description": "Mia runs toward the pier with the lantern.",
  "dialogue": [{"text": "我们走吧。", "speaker": "Mia"}]
}
```

响应：`{ok, mode, prompt, sections, issues, warnings, metadata}`。语义错误（缺正文、缺参考、英文正文为空、未知模式等）回 422 `invalid_input`，`details.reason` 为编译错误码（如 `missing_description` / `missing_references` / `body_not_english`）。

`POST /api/v1/prompts/validate` 返回 `{ok, mode, issues, warnings, needs_rebuild, risks}`（`include_risks=false` 可关掉风险扫描）。

## 8. CLI 示例

```bash
cd backend
python -m app.prompts.h3_compile compile --input spec.json --json
python -m app.prompts.h3_compile compile --input spec.json --out prompt.txt
python -m app.prompts.h3_compile validate --prompt-file prompt.txt --mode R2VA --images 4
python -m app.prompts.h3_compile validate --prompt-file prompt.txt --json
python -m app.prompts.h3_compile risks storyboard.md --json --strict
```

退出码：`0` 通过；`1` 校验失败（`risks --strict` 有 A 级命中）；`2` 输入/用法错误。

## 9. 限制与未接线项

- 不做中文导演稿 → 英文镜头正文的机器翻译/映射：`description`/`shots.text` 必须是英文（台词可中文放 `<d>`）；中文-only 正文会报 `body_not_english`。需要中文输入时由上游 LLM/人工产出英文正文后再编译。
- 不改变现有 Q0 gate、`production.prompt_writer`、`pipeline.windowing` 的默认行为；如需在生成前兜底，可在调用这些模块后额外调用 `compile_or_patch`（文档给出入口，接线留给后续 PR）。
- 不调用任何模型/GPU；本模块是纯函数，测试全部离线。
- 未增加 MCP 工具映射（当前仅 REST/CLI/Python）。
