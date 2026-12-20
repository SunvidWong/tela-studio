"""Human-readable diagnosis catalog for tela engine errors and symptoms.

Design goals
------------
* Pure data: every :class:`TelaIssue` is a self-authored entry mapping an
  observable engine symptom (stderr tail, HTTP error body, process exit log) to
  a stable machine code, a category, a Chinese explanation and actionable fix
  hints.
* Facts only: the entries encode factual knowledge about the tela 0.5.20/0.5.25
  engine surface (parameter names, hard constraints, error wording, Windows
  error codes). All wording in this module was written from scratch for this
  repository.
* Safe fallback: unknown text keeps the original English message verbatim so
  operators can search/paste it; we never invent a diagnosis for an error we do
  not recognise.

Public surface
--------------
``explain(text) -> TelaExplanation``
    Match one error text against the ordered catalog (most specific first).
``explain_tail(text, lines=8) -> TelaExplanation``
    Pick the meaningful error line out of an engine log tail (skips progress /
    perf noise) and explain it.
``error_detail(text) -> dict``
    JSON-friendly dict used by the adapter, job API and HTTP routes.
``catalog() / lookup(code)``
    Inspect the catalog (used by the error lookup API and tests).
"""
from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "CATALOG",
    "CATEGORIES",
    "TelaExplanation",
    "TelaIssue",
    "catalog",
    "error_detail",
    "explain",
    "explain_tail",
    "lookup",
]

_FLAGS = re.IGNORECASE | re.DOTALL
_MAX_ORIGINAL = 4000

CATEGORIES: dict[str, str] = {
    "memory": "显存与系统内存",
    "model": "模型权重 / LoRA / 量化格式",
    "request": "尺寸、帧数与时长约束",
    "params": "参数组合与互斥",
    "paths": "路径、预设与 Windows 系统错误",
    "runtime": "引擎进程、HTTP 状态与超时取消",
    "media": "媒体转码与输出",
    "unknown": "未归类",
}


def _vram_formatter(match: re.Match[str], text: str) -> str:
    detail = "显存不足（CUDA out of memory 一类）。引擎申请不到下一块显存，本轮生成中断。"
    m = re.search(r"([\d.]+)\s*/\s*([\d.]+)\s*GiB", text)
    if m:
        detail += f" 错误文本显示空闲 {m.group(1)} GiB / 总量 {m.group(2)} GiB。"
    return detail


def _trim_checkpoint_formatter(match: re.Match[str], text: str) -> str:
    detail = (
        "该 checkpoint 是只保留部分主 blocks 的 trim（裁剪块）模型，"
        "而 tela 0.5.20 serve 按 50-block H3 加载（查找 blocks.0..49）；"
        "后面的 block 找不到时会在加载阶段报缺张量并可能一直卡在 loading。"
    )
    missing = re.search(r"no tensor blocks\.(\d+)", text, re.IGNORECASE)
    if missing is None:
        # Match "blocks.42" but not a range spelling such as "blocks.0..41".
        missing = re.search(r"blocks\.(\d+)\b(?!\.\.)", text, re.IGNORECASE)
    if missing is not None:
        detail += f" 错误文本指向缺少 blocks.{missing.group(1)}。"
    blocks = re.search(r"(\d+)\s*个主\s*blocks", text, re.IGNORECASE)
    if blocks is None:
        blocks = re.search(r"(\d+)\s*-\s*block\s*trim", text, re.IGNORECASE)
    if blocks is not None:
        detail += f" 检测到该模型只有 {blocks.group(1)} 个主 blocks。"
    return detail


@dataclass(frozen=True)
class TelaIssue:
    """One catalog entry: symptom pattern -> code + Chinese explanation + hints."""

    code: str
    category: str
    pattern: str
    title: str
    detail: str
    hints: tuple[str, ...]
    retryable: bool | None = None
    formatter: Callable[[re.Match[str], str], str] | None = field(default=None, compare=False, repr=False)
    veto_pattern: str | None = field(default=None, compare=False, repr=False, kw_only=True)
    _compiled: re.Pattern[str] = field(init=False, compare=False, repr=False, default=None)  # type: ignore[assignment]
    _veto: re.Pattern[str] | None = field(init=False, compare=False, repr=False, default=None)

    def __post_init__(self) -> None:
        object.__setattr__(self, "_compiled", re.compile(self.pattern, _FLAGS))
        if self.veto_pattern:
            object.__setattr__(self, "_veto", re.compile(self.veto_pattern, _FLAGS))

    def match(self, text: str) -> re.Match[str] | None:
        match = self._compiled.search(text)
        if match is None:
            return None
        if self._veto is not None and self._veto.search(text):
            return None
        return match

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "category": self.category,
            "title": self.title,
            "detail": self.detail,
            "hints": list(self.hints),
            "pattern": self.pattern,
            "retryable": self.retryable,
        }


@dataclass(frozen=True)
class TelaExplanation:
    """Result of :func:`explain` — structured and JSON-friendly."""

    code: str
    category: str
    title: str
    detail: str
    hints: tuple[str, ...]
    original: str
    known: bool
    retryable: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "category": self.category,
            "category_label": CATEGORIES.get(self.category, self.category),
            "title": self.title,
            "detail": self.detail,
            "hints": list(self.hints),
            "original": self.original,
            "known": self.known,
            "retryable": self.retryable,
        }


def _trim(text: str) -> str:
    stripped = text.strip()
    if len(stripped) > _MAX_ORIGINAL:
        return stripped[: _MAX_ORIGINAL - 3] + "..."
    return stripped


# Ordered catalog. The first matching entry wins, so specific patterns must
# stay above the generic ones that would also match them.
CATALOG: tuple[TelaIssue, ...] = (
    # ------------------------------------------------------------------
    # memory
    # ------------------------------------------------------------------
    TelaIssue(
        code="vram_oom",
        category="memory",
        pattern=(
            r"cuda out of memory|out of memory error|outofmemoryerror|cudaerrormemoryallocation|"
            r"not enough gpu memory|insufficient (?:vram|gpu memory)|ran out of (?:vram|gpu memory)|\boom\b"
        ),
        title="显存不足",
        detail="显存不足（CUDA out of memory 一类）。引擎申请不到下一块显存，本轮生成中断。",
        hints=(
            "降低输出尺寸、帧数，或先开分窗口再重试。",
            "确认同一张卡上没有其它占显存的程序；一次只跑一条生成。",
            "检查 tela 启动时是否给了显存上限/余量，别让 Windows 把权重挤到共享内存。",
        ),
        retryable=True,
        formatter=_vram_formatter,
    ),
    TelaIssue(
        code="winerror_1455",
        category="memory",
        pattern=(
            r"(?:winerror|win32 error|\[error)\s*1455\b|error 1455\b|the paging file is too small"
        ),
        title="Windows 页面文件太小",
        detail="Windows 虚拟内存（页面文件）不够，进程分配内存失败。",
        hints=(
            "调大系统页面文件，或挪到剩余空间更大的盘。",
            "关掉其它吃内存的程序后再启动引擎。",
        ),
    ),
    TelaIssue(
        code="winerror_8",
        category="memory",
        pattern=r"(?:winerror|win32 error|\[error)\s*8\b|not enough memory resources",
        title="系统内存资源不足",
        detail="Windows 报告内存资源不足，常见于页面文件太小或物理内存被占满。",
        hints=(
            "释放系统内存后重试，必要时扩大页面文件。",
            "降低并行任务数，一次只让一个引擎实例加载模型。",
        ),
    ),
    TelaIssue(
        code="system_ram_oom",
        category="memory",
        pattern=(
            r"paging file is too small|not enough (?:system )?memory|memoryerror|bad_alloc|"
            r"virtual memory (?:is )?exhausted|cannot allocate memory"
        ),
        title="系统内存不足",
        detail="系统内存或虚拟内存耗尽（不一定是显存问题）。",
        hints=(
            "关掉占内存较多的进程，确认页面文件空间充足。",
            "减少同时加载的模型/进程数量。",
        ),
        retryable=True,
    ),
    TelaIssue(
        code="memory_allocation_failed",
        category="memory",
        pattern=(
            r"memory allocation failed|failed to allocate (?:[\d.]+\s*(?:gib|gb|mib|mb)|(?:host|device)?\s*memory)|"
            r"cannot allocate [\d.]+\s*(?:gib|gb|mib|mb)"
        ),
        title="内存分配失败",
        detail="引擎或显卡驱动报告内存分配失败；显存不足、碎片化或系统内存吃紧都可能触发。",
        hints=(
            "降低输出尺寸或帧数，长片先改用分窗口生成。",
            "确认同一张卡没有其它占显存的程序；检查系统内存与页面文件是否充足，必要时重启引擎。",
        ),
        retryable=True,
    ),
    TelaIssue(
        code="scratch_overflow",
        category="memory",
        pattern=r"scratch (?:buffer )?overflow|scratch_overflow",
        title="scratch 缓冲区溢出",
        detail="推理过程中 scratch 缓冲区不足或超限，通常与本次请求的分辨率、帧数或显存余量有关。",
        hints=(
            "降低分辨率或帧数后重试，长片改用分窗口生成。",
            "确认启动时给了合理的显存上限/余量，避免权重被挤到共享内存。",
        ),
        retryable=True,
    ),
    # ------------------------------------------------------------------
    # model / weights / lora / quantization
    # ------------------------------------------------------------------
    TelaIssue(
        code="shape_mismatch_text_encoder",
        category="model",
        pattern=(
            r"(?:text[_ -]?encoder|qwen)[\s\S]{0,200}?(?:shape mismatch|size mismatch|dimension mismatch|"
            r"unexpected shape|mat1 and mat2)"
            r"|(?:shape mismatch|size mismatch)[\s\S]{0,200}?text[_ -]?encoder"
        ),
        title="文本编码器形状不匹配",
        detail="文本编码器（text encoder）权重与主模型的隐藏维度对不上，加载失败。",
        hints=(
            "核对 preset 指定的文本编码器是否与当前主模型同版本、同量化方案。",
            "换文本编码器时用独立缓存目录，避免复用旧的编码器转换缓存。",
        ),
        retryable=False,
    ),
    TelaIssue(
        code="shape_mismatch_vae",
        category="model",
        pattern=(
            r"\bvae\b[\s\S]{0,200}?(?:shape mismatch|size mismatch|channel mismatch|unexpected shape)"
            r"|(?:shape mismatch|size mismatch)[\s\S]{0,200}?\bvae\b"
        ),
        title="VAE 形状不匹配",
        detail="VAE 权重与当前模型/模式不匹配（例如把 2D 图像 VAE 用在 3D 视频路径上）。",
        hints=(
            "确认 preset 里的 VAE 与输出模式（视频/图像）匹配。",
            "对照 tela doctor 的模型列表检查 VAE 文件是否放对目录。",
        ),
        retryable=False,
    ),
    TelaIssue(
        code="shape_mismatch_checkpoint",
        category="model",
        pattern=(
            r"shape mismatch|size mismatch for|error\(s\) in loading state_dict|cannot load weights|"
            r"weights? (?:do not|does not) match|unexpected shape for|"
            r"has shape\s*[\[(][\s\S]{0,120}?expected"
        ),
        title="模型权重形状不匹配",
        detail="加载权重时形状对不上，多见于 checkpoint 版本/量化格式与 preset 不一致，或文件被替换过。",
        hints=(
            "确认 preset 里的 checkpoint 与磁盘文件一致，不要混用 int8 / int4 / NVFP4 等不同量化版本。",
            "用 tela doctor --json 核对模型清单，必要时换回配套的 checkpoint/VAE。",
        ),
        retryable=False,
    ),
    TelaIssue(
        code="trim_checkpoint_unsupported",
        category="model",
        pattern=(
            r"no tensor blocks\.\d+"
            r"|trim[-_ ]?(?:checkpoint|block)"
            r"|blocks\.0\.\.\d+[\s\S]{0,160}?(?:50[- ]?block|blocks\.0\.\.49)"
        ),
        veto_pattern=r"\blora\b",
        title="主 block 张量缺失（常见：trim checkpoint 与 tela 0.5.20 不兼容）",
        detail=(
            "缺少主 diffusion block 张量，常见于只保留部分主 blocks 的 trim checkpoint"
            "（例如 FastH3 的 42-block trim 模型），也可能是主块不完整的损坏 checkpoint；"
            "而 tela 0.5.20 serve 按 50-block H3 加载（查找 blocks.0..49）；"
            "缺少 blocks.42 一类张量时会在加载阶段失败，并且可能一直卡在 loading。"
        ),
        hints=(
            "改用 50-block 的 tela 布局 checkpoint：minimax_h3_fl2va_pruned_int8_convrot.safetensors"
            "（FL2VA）或 minimax_h3_ref2va_pruned_int8_convrot.safetensors（Ref2VA），"
            "并搭配 config/tela-presets/ 里对应的 preset。",
            "不要用 fastvideo_fasth3_trim_8step_int8_convrot.safetensors 启动 tela 0.5.20 serve；"
            "trim 模型需要支持 42-block 的引擎/加载方式（例如原 ComfyUI FastH3 配置），"
            "当前 0.5.20 没有 trim/block-count 参数。",
            "启动前可跑 `python -m app.engine.tela_preflight --preset <preset.txt> --models <models/h3>` 检查；"
            "后端 serve 启动前也会自动预检并快速失败，不再挂在 loading。",
        ),
        retryable=False,
        formatter=_trim_checkpoint_formatter,
    ),
    TelaIssue(
        code="missing_tensor",
        category="model",
        pattern=(
            r"no tensor|missing key\(s\) in state_dict|unexpected key\(s\) in state_dict|"
            r"key[\s\S]{0,80}?not found in (?:the )?checkpoint|cannot find tensor|tensor not found"
        ),
        title="权重文件缺张量",
        detail="权重文件里找不到预期张量或键名对不上；未剪枝的原始模型最容易出现这种问题。",
        hints=(
            "优先使用剪枝（pruned）版本、并与引擎版本匹配的权重文件。",
            "不要手工改权重文件名来骗过 preset；换回官方命名一致的 checkpoint。",
        ),
        retryable=False,
    ),
    TelaIssue(
        code="lora_not_found",
        category="model",
        pattern=(
            r"lora(?:\s+file)?\s+not found|no such lora|missing lora|"
            r"cannot find (?:the )?lora\b|lora[\s\S]{0,40}?(?:path|file)\s+not found"
        ),
        title="LoRA 文件找不到",
        detail="启动参数或请求里的 LoRA 路径/名称在磁盘上找不到。",
        hints=(
            "确认 LoRA 文件存在；0.5.18 起 LoRA 按路径识别，优先传绝对路径。",
            "核对 --lora 的 name:strength[:fold|branch|ref] 格式与文件名大小写。",
        ),
        retryable=False,
    ),
    TelaIssue(
        code="lora_incompatible",
        category="model",
        pattern=(
            r"lora[\s\S]{0,160}?(?:incompatible|rank|dimension|shape|mismatch|unknown layer|"
            r"not supported|unsupported|cannot be applied|failed to (?:load|apply))"
            r"|(?:cannot|failed to) (?:load|apply) lora"
        ),
        title="LoRA 与底模不兼容",
        detail="LoRA 的秩/层名与当前主模型对不上，或者加载路径/模式不被接受。",
        hints=(
            "确认 LoRA 是针对当前 checkpoint 训练/发布的版本。",
            "0.5.18 起 LoRA 参数按路径识别，传绝对路径并保留 name:strength[:fold|branch|ref] 形式。",
            "先去掉可疑 LoRA 单跑一遍，再逐个加回定位。",
        ),
        retryable=False,
    ),
    TelaIssue(
        code="quant_requires_blackwell",
        category="model",
        pattern=(
            r"(?:nvfp4a8|nvfp4|w4a8|int4)[\s\S]{0,200}?(?:blackwell|rtx\s*50\d*|sm_?120|"
            r"compute capability[\s:]*12|not supported|unsupported)"
            r"|(?:blackwell|rtx\s*50\d*)[\s\S]{0,200}?(?:nvfp4a8|nvfp4|int4|w4a8)"
        ),
        title="量化格式超出显卡能力",
        detail="int4 / NVFP4 一类量化权重只适用于 Blackwell（RTX 50 系）等较新的架构。",
        hints=(
            "改用当前显卡支持的量化版本（例如 int8 / w4a8，以实际引擎为准）。",
            "或者换一张支持该量化格式的显卡再加载这份权重。",
        ),
        retryable=False,
    ),
    TelaIssue(
        code="tokenizer_missing",
        category="model",
        pattern=(
            r"tokenizer[\s\S]{0,120}?(?:not found|missing|does not exist|no such file|failed to load)"
            r"|(?:missing|cannot find)[\s\S]{0,80}?tokenizer"
        ),
        title="分词器文件缺失",
        detail="文本编码器需要的分词器目录/文件找不到，模型加载中断。",
        hints=(
            "检查 text encoder 目录是否配套了 tokenizer 文件，且未被清理脚本误删。",
            "确认 --models / TELA_MODELS 指向正确的模型根目录。",
        ),
        retryable=False,
    ),
    TelaIssue(
        code="text_encoder_missing",
        category="model",
        pattern=r"text[_ -]?encoder[\s\S]{0,120}?(?:not found|missing|does not exist|no such file)",
        title="文本编码器文件缺失",
        detail="文本编码器权重文件找不到，无法开始加载。",
        hints=(
            "核对 preset 里的 text encoder 文件名与磁盘一致。",
            "Windows 上先加载环境脚本（env.ps1）确认 TELA_MODELS / TELA_CACHE 指向正确目录。",
        ),
        retryable=False,
    ),
    TelaIssue(
        code="checkpoint_not_found",
        category="model",
        pattern=(
            r"checkpoint[\s\S]{0,120}?(?:not found|does not exist|no such file|missing|cannot open)"
        ),
        title="checkpoint 文件不存在",
        detail="preset 指向的 checkpoint 在当前模型目录里找不到。",
        hints=(
            "用 tela doctor --json 看模型清单，确认 preset 里的文件名与磁盘完全一致。",
            "内置 default preset 期待的 v1.3 文件本机没有时，改用工作台的 P: preset 路径，不要自己改名或伪造文件。",
        ),
        retryable=False,
    ),
    TelaIssue(
        code="preset_not_found",
        category="model",
        pattern=r"preset[\s\S]{0,120}?(?:not found|does not exist|no such file|cannot open|failed to load)",
        title="preset 文件不存在或读不了",
        detail="启动参数里的 --preset 指向的文件不存在、不是 UTF-8 可读文本或格式不对。",
        hints=(
            "检查 --preset 的完整路径与扩展名，尽量使用纯英文路径避免编码问题。",
            "确认文件未被占用、编码为 UTF-8。",
        ),
        retryable=False,
    ),
    TelaIssue(
        code="doctor_missing_components",
        category="model",
        pattern=r"missing_components|missing components|models missing",
        title="doctor 报告缺模型组件",
        detail="tela doctor 认为模型目录缺少必需组件（checkpoint / text encoder / VAE）。",
        hints=(
            "先加载工作台环境脚本，让 TELA_MODELS 指向 P: 的模型目录，再跑 tela doctor --json。",
            "缺什么补什么，保持文件名与 preset 一致；doctor 退出码为 1 时 stdout 仍有完整 JSON。",
        ),
        retryable=False,
    ),
    # ------------------------------------------------------------------
    # frames / size / duration constraints
    # ------------------------------------------------------------------
    TelaIssue(
        code="extend_frames_invalid",
        category="request",
        pattern=r"extend[\s\S]{0,160}?(?:frame|tail)|--extend[\s\S]{0,160}?(?:frame|tail)",
        title="续写尾帧数不合法",
        detail="带音频续写时，续写截取的尾帧数必须满足 39 + 51k，其它值会被拒绝。",
        hints=(
            "把续写尾帧数改成 39、90、141……（39 + 51k）这类合法值。",
            "不带音频的续写场景按引擎允许的范围处理，并复核成片衔接。",
        ),
        retryable=False,
    ),
    TelaIssue(
        code="frames_not_17k_plus_5",
        category="request",
        pattern=(
            r"frames?[\s\S]{0,120}?(?:17\s*k\s*\+\s*5|17\s*n\s*\+\s*5|multiple of 17|must be .{0,12}17|"
            r"invalid frame count|not a valid frame)"
            r"|(?:17\s*k\s*\+\s*5|17\s*n\s*\+\s*5)[\s\S]{0,120}?(?:frames?|invalid|not)"
        ),
        title="帧数不符合 17k+5",
        detail="tela 只接受 17k+5 的帧数（22、39、56……14404，24 fps）；别的值会被引擎拒绝。",
        hints=(
            "把目标时长按 24 fps 换算后向上取到最近的 17k+5 档位。",
            "多出来的尾巴在成片阶段裁掉；太长时按窗口规划拆成多段，窗口和重叠同样要是 17n+5。",
        ),
        retryable=False,
    ),
    TelaIssue(
        code="size_not_multiple_of_32",
        category="request",
        pattern=(
            r"(?:width|height|size|resolution|dimensions?|w\s*/\s*h)[\s\S]{0,120}?"
            r"(?:multiple of 32|divisible by 32|must be .{0,20}32)"
            r"|(?:multiple of 32|divisible by 32)"
        ),
        title="宽高不是 32 的倍数",
        detail="tela 要求输出宽和高分别是 32 的倍数。",
        hints=(
            "把宽高各自向最近的合法值取整，例如 1248x704、1280x704。",
            "取整后再检查是否落在 256–4096 的允许范围内。",
        ),
        retryable=False,
    ),
    TelaIssue(
        code="size_out_of_range",
        category="request",
        pattern=(
            r"(?:width|height|size|resolution)[\s\S]{0,120}?(?:out of range|between 256 and 4096|"
            r"too (?:large|small)|exceeds? (?:max|maximum|minimum))"
        ),
        title="尺寸超出允许范围",
        detail="输出宽高超出引擎允许的区间（常见是 256–4096）。",
        hints=(
            "把宽高调整到 256–4096 之间并保持 32 的倍数。",
            "先用较低分辨率验证流程，再提高尺寸。",
        ),
        retryable=False,
    ),
    TelaIssue(
        code="fps_invalid",
        category="request",
        pattern=(
            r"fps[\s\S]{0,100}?(?:unsupported|must be|invalid|not supported)"
            r"|(?:unsupported|invalid|bad) fps\b"
        ),
        title="帧率不合法",
        detail="引擎只支持约定的帧率（当前工作流固定 24 fps）。",
        hints=(
            "把 fps 固定为 24，时长按 帧数/24 换算。",
            "需要不同播放节奏时在后期交付阶段处理，不要改引擎 fps。",
        ),
        retryable=False,
    ),
    TelaIssue(
        code="duration_too_long",
        category="request",
        pattern=(
            r"duration[\s\S]{0,120}?(?:exceed|too long|maximum|max .{0,12}seconds?|not supported)"
            r"|single clip[\s\S]{0,80}?(?:too long|exceed)"
        ),
        title="单次时长超过建议上限",
        detail="请求的时长超出单次生成能稳定覆盖的范围（模型/显存相关）。",
        hints=(
            "按显存档位估算单次可达帧数，超出的部分改用分窗口生成后合并。",
            "先缩短时长验证提示词与参数，再规划长片。",
        ),
        retryable=False,
    ),
    # ------------------------------------------------------------------
    # parameter combinations
    # ------------------------------------------------------------------
    TelaIssue(
        code="windowed_cfg_conflict",
        category="params",
        pattern=(
            r"(?:window(?:ed)?|multi[\s_-]?diffusion)[\s\S]{0,160}?(?:cfg|guidance|"
            r"incompatible|not supported|not compatible)"
            r"|(?:cfg|guidance)[\s\S]{0,160}?(?:window(?:ed)?|multi[\s_-]?diffusion)"
        ),
        title="分窗口模式与 CFG/引导参数冲突",
        detail="分窗口（windowed）模式对 CFG、guidance/SLG 与提速选项有硬限制，不能直接沿用单窗口的参数。",
        hints=(
            "分窗口时把 CFG 固定为 1，并去掉负向提示词与 guidance/SLG。",
            "Spectral / LiteCa 等提速开关通常也与分窗口互斥，先关掉它们。",
        ),
        retryable=False,
    ),
    TelaIssue(
        code="guidance_requires_cfg",
        category="params",
        pattern=(
            r"(?:guidance|slg)[\s\S]{0,120}?(?:requires?|only .{0,20}when|needs? .{0,20})\s*cfg[\s\S]{0,20}?>\s*1"
            r"|cfg\s*(?:<=|≤|<)\s*1[\s\S]{0,120}?(?:guidance|slg)"
        ),
        title="guidance/SLG 需要 CFG 大于 1",
        detail="guidance 或 SLG 只在 CFG > 1 时生效；CFG ≤ 1 时打开它们会被拒绝。",
        hints=(
            "提高 CFG（例如 1.5）后再开 guidance/SLG。",
            "如果必须 CFG=1（含分窗口），把 guidance 和 SLG 选项去掉。",
        ),
        retryable=False,
    ),
    TelaIssue(
        code="upscaler_conflict",
        category="params",
        pattern=(
            r"(?:latent[\s_-]?upscal\w*|second[\s_-]?pass)[\s\S]{0,160}?(?:pixel|像素)[\s\S]{0,120}?(?:upscal|超分)"
            r"|upscal\w*[\s\S]{0,120}?(?:mutually exclusive|cannot be (?:used|combined)|incompatible|"
            r"cannot run (?:together|in the same))"
        ),
        title="潜空间二采与像素超分不能同趟跑",
        detail="latent 二采与像素空间超分互斥，不能在同一个任务里同时开启。",
        hints=(
            "本次只做潜空间二采，结束后再单独排队一条像素超分任务。",
            "分窗口生成的场景要在合并之后再做超分。",
        ),
        retryable=False,
    ),
    TelaIssue(
        code="speed_option_conflict",
        category="params",
        pattern=(
            r"(?:spectral|liteca|step[\s_-]?cache)[\s\S]{0,160}?(?:incompatible|not supported|"
            r"unsupported|only supports?|requires? .{0,20}sampler|sampler)"
            r"|sampler[\s\S]{0,120}?(?:not supported by|incompatible with)[\s\S]{0,80}?(?:spectral|liteca)"
        ),
        title="提速选项与当前采样器/模式不兼容",
        detail="Spectral 与 LiteCa 步数缓存各自只接受部分采样器，并且与分窗口、续写、只配音、guidance/SLG、局部重绘、ControlNet、二采、低步数等模式互斥。",
        hints=(
            "关掉 Spectral / LiteCa 后重试，确认基础流程能出片。",
            "换用白名单内的采样器（如 euler / dpmpp_2m / res_multistep / piflow / lcm）。",
            "步数过低时不要开启步数缓存类提速。",
        ),
        retryable=False,
    ),
    TelaIssue(
        code="controlnet_conflict",
        category="params",
        pattern=r"controlnet[\s\S]{0,160}?(?:incompatible|not supported|cannot be combined|mutually exclusive)",
        title="ControlNet 与当前模式冲突",
        detail="ControlNet 不能和局部重绘、分窗口或部分提速选项一起使用。",
        hints=(
            "拆成两条任务：一条带 ControlNet 出底片，另一条再做局部重绘/其它后期。",
            "需要分窗口时先关掉 ControlNet。",
        ),
        retryable=False,
    ),
    TelaIssue(
        code="dub_requires_video",
        category="params",
        pattern=r"(?:--)?dub[\s\S]{0,120}?requires? (?:a )?video",
        title="只配音缺少参考视频",
        detail="dub（只配音）选项必须同时给出参考视频文件，让画面码流从原片复制。",
        hints=(
            "检查 dub 参数是否指向存在的视频文件，并使用绝对路径。",
            "不传视频时不要开启只配音模式。",
        ),
        retryable=False,
    ),
    TelaIssue(
        code="payload_schema_mismatch",
        category="params",
        pattern=(
            r"(?:'sampling'|sampling)[\s\S]{0,80}?must be a scalar"
            r"|(?:'lora'|lora)[\s\S]{0,80}?must be strings"
            r"|unsupported lora mode"
            r"|'n'[\s\S]{0,60}?must be 1|only supports n=1"
            r"|does not support stream"
        ),
        title="请求体字段格式与引擎版本不符",
        detail="提交给 tela 的 JSON 结构不符合当前版本：sampling 要平铺为顶层标量字段，lora 要传字符串数组（name:strength[:mode]），图像接口只支持 n=1 且不支持 stream。",
        hints=(
            "用适配层的 build_video_payload / build_image_payload 生成请求体，不要手拼。",
            "lora 写成 \"<路径或名称>:<强度>[:fold|branch|ref]\" 的字符串。",
        ),
        retryable=False,
    ),
    # ------------------------------------------------------------------
    # paths / Windows system errors
    # ------------------------------------------------------------------
    TelaIssue(
        code="windows_non_ascii_path_1113",
        category="paths",
        pattern=(
            r"error 1113|no mapping for the unicode|unicodeencodeerror|"
            r"'?gbk'? codec can't encode|'?charmap'? codec can't encode|'?cp\d+' codec can't encode"
        ),
        title="非 ASCII 路径 / 系统代码页问题",
        detail="Windows 本地代码页打不开含中文（或其它非 ASCII 字符）的路径或文件名，常见于模型、素材、缓存、TEMP 目录或工作台所在目录。",
        hints=(
            "把模型目录、缓存目录、TEMP/TMP、预设与素材路径换到纯英文路径后重试。",
            "在系统区域设置里启用 UTF-8 支持，并确认系统版本足够新。",
            "启动参数里避免出现非英文字符。",
        ),
        retryable=False,
    ),
    TelaIssue(
        code="port_conflict_or_reserved",
        category="paths",
        pattern=(
            r"(?:winerror|win32 error|\[error)\s*(?:10013|10048)\b|only one usage of each socket address|"
            r"address already in use|permissionerror[\s\S]{0,40}?bind|failed to bind"
        ),
        title="端口被占用或被系统保留",
        detail="要监听的端口已被其它进程占用，或落在 Windows 保留/排除端口区间里，绑定失败。",
        hints=(
            "让启动器自动换下一个空闲端口，并更新客户端 base_url。",
            "停掉占端口的旧 tela 实例；必要时用 netsh 查看 excludedportrange。",
        ),
    ),
    TelaIssue(
        code="winerror_32",
        category="paths",
        pattern=r"(?:winerror|win32 error|\[error)\s*32\b|being used by another process|sharing violation",
        title="文件被其它进程占用",
        detail="Windows 报告共享冲突：文件正被别的进程读写（常见是旧 tela 未退干净，或成片被播放器/转码器占用）。",
        hints=(
            "先停掉占用文件的进程（旧 tela、播放器、同步盘）后重试。",
            "确认上一轮任务没有残留进程，再启动新任务。",
        ),
    ),
    TelaIssue(
        code="winerror_5",
        category="paths",
        pattern=r"(?:winerror|win32 error|\[error)\s*5\b|access is denied|permission denied|拒绝访问",
        title="权限不足",
        detail="当前账号对文件/目录没有读写权限，或目录 ACL 限制了访问。",
        hints=(
            "用有权限的账号运行，或调整该目录 ACL。",
            "确认没有把项目文件放到受保护的系统盘路径。",
        ),
        retryable=False,
    ),
    TelaIssue(
        code="winerror_112",
        category="paths",
        pattern=(
            r"(?:winerror|win32 error|\[error)\s*112\b|disk is full|not enough space on the disk|"
            r"no space left on device"
        ),
        title="磁盘空间不足",
        detail="目标盘剩余空间不足，写入失败。",
        hints=(
            "清理临时目录、缓存、遗留分片与旧输出后重试。",
            "把缓存或输出目录切到剩余空间更大的盘。",
        ),
    ),
    TelaIssue(
        code="winerror_2",
        category="paths",
        pattern=r"(?:winerror|win32 error|\[error)\s*2\b|system cannot find the file specified",
        title="找不到指定文件",
        detail="文件路径不存在；常见是模型/预设/可执行文件被移动或环境变量没指对。",
        hints=(
            "用绝对路径核对文件是否存在；Windows 上先加载 env.ps1 的 TELA_* 变量。",
            "确认没有在启动参数里引用 C: 上的旧路径。",
        ),
        retryable=False,
    ),
    TelaIssue(
        code="winerror_3",
        category="paths",
        pattern=r"(?:winerror|win32 error|\[error)\s*3\b|system cannot find the path specified",
        title="找不到指定路径",
        detail="目录不存在或盘符未挂载。",
        hints=(
            "确认盘符（如 P:）已挂载、目录存在且拼写正确。",
            "检查 preset / 模型根目录 / 输出目录是否都在可用盘上。",
        ),
        retryable=False,
    ),
    TelaIssue(
        code="path_not_found",
        category="paths",
        pattern=(
            r"no such file or directory|filenotfounderror|cannot find the path specified|"
            r"file does not exist|path does not exist"
        ),
        title="路径不存在",
        detail="引擎要读写的某个文件或目录不存在。",
        hints=(
            "核对报错里的完整路径、盘符大小写和目录层级。",
            "确认相关文件没有被部署/清理脚本挪走，并用绝对路径重试。",
        ),
        retryable=False,
    ),
    # ------------------------------------------------------------------
    # runtime / HTTP / process lifecycle
    # ------------------------------------------------------------------
    TelaIssue(
        code="cancel_conflict_409",
        category="runtime",
        pattern=r"cannot delete a video job while in_progress|\b409\b[\s\S]{0,120}?(?:delete|cancel|conflict)",
        title="正在运行的视频任务不能直接删除",
        detail="DELETE /v1/videos/{id} 在任务仍处于 in_progress 时可能返回 409 冲突。",
        hints=(
            "先投递取消并等待任务收敛；不要只靠杀进程，杀进程会把已加载的模型一起卸载。",
            "若引擎明确拒绝删除，再考虑重启服务作为最后手段，并记录原因。",
        ),
    ),
    TelaIssue(
        code="render_cancelled",
        category="runtime",
        pattern=r"\bcancelled\b|\bcanceled\b|cancel requested|cancelled locally",
        title="任务已取消",
        detail="任务是被取消而结束的，不属于引擎故障；本地取消也不代表引擎内的任务已经停止。",
        hints=(
            "确认是用户取消、超时取消还是清理流程触发。",
            "需要停掉引擎内任务时走 DELETE /v1/videos/{id}，并确认返回 deleted=true。",
        ),
        retryable=False,
    ),
    TelaIssue(
        code="no_weights_loaded",
        category="runtime",
        pattern=r"the engine has no weights loaded|no weights loaded|weights not loaded|model not loaded",
        title="引擎尚未加载权重",
        detail="引擎进程还在，但模型权重尚未加载完成或加载失败；也可能是启动时没有给出可用的 preset/checkpoint。",
        hints=(
            "检查 GET /health 是否 ready=true，并查看启动日志里的加载错误。",
            "确认 --preset 或 --checkpoint 指向的模型文件存在且与引擎版本匹配。",
        ),
        retryable=True,
    ),
    TelaIssue(
        code="engine_loading",
        category="runtime",
        pattern=(
            r"service unavailable|(?:http|status|code|error)[\s_:=\-]{0,3}\(?\s*503\b|"
            r"still loading|\bnot ready\b|ready=false|status=loading|model is loading|engine is loading"
        ),
        title="引擎仍在加载权重",
        detail="tela 正在加载模型（首轮常见数十秒到几分钟），此时返回 503 或 ready=false 是正常状态。",
        hints=(
            "等 GET /health 返回 ready=true 后再提交任务；加载最长可以等 900 秒。",
            "不要因为 503 就反复重启引擎，重复加载只会更慢。",
        ),
        retryable=True,
    ),
    TelaIssue(
        code="engine_unreachable",
        category="runtime",
        pattern=(
            r"connection refused|connecterror|connection error|failed to connect|unreachable|"
            r"actively refused|拒绝连接|connect call failed"
        ),
        title="连不上 tela 引擎",
        detail="客户端连不上引擎端口：引擎没启动、端口不对或端口回退后客户端没跟上。",
        hints=(
            "先确认 tela serve 已启动且 /health 就绪，再核对 base_url 与监听端口一致。",
            "如果启动时端口被占用发生了回退，把客户端配置更新成实际端口。",
        ),
        retryable=True,
    ),
    TelaIssue(
        code="engine_auth",
        category="runtime",
        pattern=(
            r"(?:http|status|code|error)[\s_:=\-]{0,3}\(?\s*(?:401|403)\b|"
            r"\b(?:401|403)\s+(?:unauthorized|forbidden)\b|unauthorized|invalid api key|"
            r"authentication (?:failed|required)"
        ),
        title="引擎鉴权失败",
        detail="引擎要求 API key，而客户端没带或带的 key 不一致。",
        hints=(
            "核对 TELA_API_KEY / --api-key / --api-key-file 的取值与请求头格式。",
            "不要打印或记录 key 原文；确认客户端与引擎用的是同一份配置。",
        ),
        retryable=False,
    ),
    TelaIssue(
        code="engine_route_not_found",
        category="runtime",
        pattern=(
            r"(?:http|status|code|error)[\s_:=\-]{0,3}\(?\s*404\b|\b404\s+(?:not found|no route)\b|"
            r"\bno route\b|unknown endpoint|(?:^|\n)\s*model not found\b|"
            r"\bmodel not found:\s*\S+"
        ),
        title="引擎接口或模型不存在",
        detail="请求的路径/模型名在引擎上不存在，或该版本没有这个端点。",
        hints=(
            "确认 base_url 带不带 /v1 前缀，以及调用的端点是否为 0.5.2x 支持的路由。",
            "核对模型别名（默认 tela）与引擎版本。",
        ),
        retryable=False,
    ),
    TelaIssue(
        code="engine_bad_response",
        category="runtime",
        pattern=(
            r"returned no json|no json object|response has no (?:job|output|data)|artifact content is empty|"
            r"bad_response|unexpected status"
        ),
        title="引擎返回结构不符合预期",
        detail="引擎的响应缺少预期字段（job id、output 路径或 JSON 对象），可能是版本差异或半截响应。",
        hints=(
            "记录引擎版本与完整响应原文，先确认是不是 0.5.2x 的接口。",
            "重试一次；若仍返回异常，检查是否被打断或端口指向了别的服务。",
        ),
        retryable=True,
    ),
    TelaIssue(
        code="engine_process_exit",
        category="runtime",
        pattern=(
            r"(?<!ffmpeg )process exited|(?<!ffmpeg )exited with (?:code|status)|"
            r"(?<!ffmpeg )exit code [1-9]\d*|returncode[=: ]+[1-9]"
        ),
        title="引擎进程提前退出",
        detail="tela serve 在就绪前或运行中退出，日志尾部通常还有更具体的原因。",
        hints=(
            "看日志最后几行：常见是 checkpoint 不存在、显存不足、驱动过旧或端口被占。",
            "用日志尾部再过一遍报错目录；确认 preset 与模型路径正确后再启动。",
        ),
    ),
    TelaIssue(
        code="cuda_driver_too_old",
        category="runtime",
        pattern=(
            r"cuda driver version is insufficient|cudaerrorinsufficientdriver|driver too old|"
            r"requires? (?:a )?newer (?:nvidia )?driver|unsupported driver"
        ),
        title="显卡驱动版本过旧",
        detail="当前 NVIDIA 驱动版本低于这份 tela/CUDA 运行时要求。",
        hints=(
            "升级 NVIDIA 驱动后重试，并记录驱动版本。",
            "或者换用与现有驱动匹配的 CUDA 运行时变体（例如 cu128 / cu134）。",
        ),
        retryable=False,
    ),
    TelaIssue(
        code="cuda_no_device",
        category="runtime",
        pattern=r"no cuda-capable device|cudaerrornodevice|gpu not found|no (?:gpu|device) available",
        title="找不到可用 GPU",
        detail="进程看不到可用的 CUDA 设备，或选卡环境变量把可见设备屏蔽了。",
        hints=(
            "检查 nvidia-smi、驱动状态与显卡是否被其它进程独占。",
            "核对 CUDA_VISIBLE_DEVICES / CUDA_DEVICE_ORDER 是否指向了正确的卡。",
        ),
    ),
    # ------------------------------------------------------------------
    # media / output
    # ------------------------------------------------------------------
    TelaIssue(
        code="ffmpeg_failed",
        category="media",
        pattern=(
            r"ffmpeg[\s\S]{0,120}?(?:exit|failed|error|not found|exited)"
            r"|unknown encoder|no such filter|libx264|h264_nvenc|nvenc[\s\S]{0,80}?not available|"
            r"subtitle_burn_in_unsupported|ffprobe[\s\S]{0,80}?(?:not found|failed)"
        ),
        title="ffmpeg/ffprobe 处理失败",
        detail="转码、裁剪、合并或探测环节失败；可能是找不到 ffmpeg、缺少编码器/滤镜，或输入文件异常。",
        hints=(
            "检查 TELA_FFMPEG / TELA_FFPROBE 或 PATH 指向的 ffmpeg 是否可用。",
            "没有 nvenc 时让编码器自动回退到软件编码；没有 libass 时字幕只能以 sidecar 形式交付。",
            "确认输入成片完整、磁盘空间足够。",
        ),
    ),
    # ------------------------------------------------------------------
    # generic timeout (kept late: many specific errors also mention timeout)
    # ------------------------------------------------------------------
    TelaIssue(
        code="timeout",
        category="runtime",
        pattern=r"timed out|timeout(?: after| waiting| exceeded|\b)|deadline exceeded",
        title="等待超时",
        detail="等待引擎响应/生成/就绪超时；可能是加载或采样确实很慢、显存被挤到共享内存，或者进程卡住。",
        hints=(
            "先看 /health 与引擎日志：确认是加载阶段还是采样阶段卡住。",
            "检查显存是否被其它程序挤占、是否触发了共享内存回退。",
            "长片按窗口拆分；必要时在配置里调大对应超时，并保留日志尾部。",
        ),
        retryable=True,
    ),
)

_ISSUES_BY_CODE: dict[str, TelaIssue] = {issue.code: issue for issue in CATALOG}

# Lines that carry no diagnostic value in an engine log tail.
_NOISE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\s*$"),
    re.compile(r"^\s*\[serve\]", re.IGNORECASE),
    re.compile(r"^\s*\[tela:perf\]", re.IGNORECASE),
    re.compile(r"^\s*event=", re.IGNORECASE),
    re.compile(r"^\s*(?:progress|step|steps|tokens?|eta)\s*[=:]", re.IGNORECASE),
    re.compile(r"^\s*[-=~_]{4,}\s*$"),
)


def lookup(code: str) -> TelaIssue | None:
    return _ISSUES_BY_CODE.get(code)


def catalog() -> list[dict[str, Any]]:
    """Return the catalog as JSON-friendly dicts in matching order."""
    return [issue.as_dict() for issue in CATALOG]


def _is_noise(line: str) -> bool:
    return any(pattern.search(line) for pattern in _NOISE_PATTERNS)


def explain(text: str | None, *, exclude_codes: Iterable[str] = ()) -> TelaExplanation:
    """Explain one error text; unknown text keeps the original message."""
    raw = (text or "").strip()
    if not raw:
        return TelaExplanation(
            code="empty",
            category="unknown",
            title="没有可分析的报错文本",
            detail="传入的文本为空，无法对照报错目录。",
            hints=("把引擎 stderr、HTTP 错误正文或退出日志尾部一起传入。",),
            original="",
            known=False,
            retryable=None,
        )
    excluded = {str(code) for code in exclude_codes}
    for issue in CATALOG:
        if issue.code in excluded:
            continue
        match = issue.match(raw)
        if match is not None:
            detail = issue.formatter(match, raw) if issue.formatter is not None else issue.detail
            return TelaExplanation(
                code=issue.code,
                category=issue.category,
                title=issue.title,
                detail=detail,
                hints=issue.hints,
                original=_trim(raw),
                known=True,
                retryable=issue.retryable,
            )
    return TelaExplanation(
        code="unknown",
        category="unknown",
        title="未收录的引擎报错",
        detail="这条报错还没有进入处置目录；先保留英文原文与日志尾部，之后补进目录。",
        hints=(
            "先看引擎日志最后几行和 /health 状态，按报错关键字检索。",
            "把原文与复现步骤记下来，再加到 app/engine/tela_messages.py 的目录里。",
        ),
        original=_trim(raw),
        known=False,
        retryable=None,
    )


def explain_tail(
    text: str | None,
    *,
    lines: int = 8,
    exclude_codes: Iterable[str] = (),
) -> TelaExplanation:
    """Explain the meaningful lines at the end of an engine log.

    Scans the last ``lines`` non-noise lines from the end and returns the
    first recognised issue. If no single line is recognised, the joined tail
    is matched as a whole (multi-line patterns); otherwise the unknown result
    keeps the whole tail verbatim.
    """
    excluded = tuple(str(code) for code in exclude_codes)
    raw_lines = re.split(r"[\r\n]+", text or "")
    meaningful = [line.strip() for line in raw_lines if line.strip() and not _is_noise(line)]
    limit = max(1, int(lines))
    tail = meaningful[-limit:]
    if not tail:
        return explain(text, exclude_codes=excluded)
    for line in reversed(tail):
        result = explain(line, exclude_codes=excluded)
        if result.known:
            return result
    joined = "\n".join(tail)
    result = explain(joined, exclude_codes=excluded)
    if result.known:
        return result
    return TelaExplanation(
        code="unknown",
        category="unknown",
        title=result.title,
        detail=result.detail,
        hints=result.hints,
        original=_trim(joined),
        known=False,
        retryable=None,
    )


def error_detail(
    text: str | None,
    *,
    tail: bool = False,
    lines: int = 8,
    exclude_codes: Iterable[str] = (),
) -> dict[str, Any]:
    """JSON-friendly diagnosis dict (``tail=True`` for raw log tails)."""
    result = (
        explain_tail(text, lines=lines, exclude_codes=exclude_codes)
        if tail
        else explain(text, exclude_codes=exclude_codes)
    )
    return result.to_dict()
