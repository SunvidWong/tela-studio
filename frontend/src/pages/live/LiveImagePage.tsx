import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ActionRow,
  Badge,
  EmptyState,
  InfoNote,
  PageHeader,
  Panel,
  Progress,
  StateBadge,
  StatTile,
  Table,
  type Column,
} from '../../components/ui';
import { ErrorBlock, LoadingBlock } from '../../components/LiveStates';
import { Details, JsonBlock, Kv } from '../../components/LiveHelpers';
import { api, describeApiError } from '../../lib/api';
import type {
  ImageArtifactOut,
  ImageGenerateBody,
  ImageJobOut,
  ImagePresetOut,
} from '../../lib/backendTypes';
import { formatTimestamp, truncateText } from '../../lib/format';
import type { PageProps } from '../../lib/nav';
import { useAction, useLiveResource } from '../../lib/useLive';
import { NoticeBar, useNotice } from '../../lib/useNotice';

const DEFAULT_PRESET_ID = 'krea2-white-marble-t2i';
const MAX_POLLS = 1200;
const POLL_INTERVAL_MS = 900;
const SEED_MAX = 4_294_967_295; // 2**32 - 1 (SeedVR2VideoUpscaler seed input max)

function isTerminalStatus(status: string): boolean {
  return status === 'completed' || status === 'failed' || status === 'cancelled';
}
const DEFAULT_PROMPT = '一位亚洲女性，雨夜修表铺门口，暖黄灯光，电影感人像，高清细节';

function num(value: string, fallback: number): number {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : fallback;
}

function OptionSelect({
  id,
  label,
  value,
  onChange,
  options,
  fallback,
  disabled = false,
}: {
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
  options: string[];
  fallback: string;
  disabled?: boolean;
}) {
  const list = [...options];
  if (value && !list.includes(value)) list.unshift(value);
  if (list.length === 0) list.push(fallback);
  return (
    <label className="live-form-field" htmlFor={id}>
      <span>{label}</span>
      <select id={id} className="input" value={value} onChange={(e) => onChange(e.target.value)} disabled={disabled}>
        {list.map((item) => (
          <option key={item} value={item}>
            {item}
          </option>
        ))}
      </select>
    </label>
  );
}

function ArtifactImage({
  artifact,
  onOpen,
}: {
  artifact: ImageArtifactOut;
  onOpen: (url: string, artifact: ImageArtifactOut) => void;
}) {
  const [url, setUrl] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<Error | null>(null);

  useEffect(() => {
    let cancelled = false;
    let objectUrl: string | null = null;
    setUrl(null);
    setError(null);
    setLoading(true);
    api
      .fetchLibraryAssetBlob(artifact.asset_id, 'content')
      .then((result) => {
        if (cancelled) return;
        objectUrl = URL.createObjectURL(result.blob);
        setUrl(objectUrl);
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err : new Error(String(err)));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [artifact.asset_id]);

  return (
    <div className="image-tile" data-testid="image-artifact-tile">
      <div className="image-tile-frame">
        {loading && <LoadingBlock label="讀取圖片中…" />}
        {!loading && url && (
          <button
            type="button"
            className="image-tile-open"
            onClick={() => onOpen(url, artifact)}
            aria-label={`放大圖片 ${artifact.filename}`}
          >
            <img src={url} alt={artifact.filename} />
          </button>
        )}
        {!loading && error && <ErrorBlock error={error} title="讀取圖片失敗" />}
      </div>
      <div className="image-tile-meta">
        <div className="cell-strong mono small">{artifact.filename}</div>
        <div className="cell-sub">
          {artifact.width}×{artifact.height} · {(artifact.size_bytes / 1024).toFixed(1)} KB · {artifact.content_type}
        </div>
        <div className="inline-tags">
          <button
            type="button"
            className="btn btn-sm"
            disabled={!url}
            onClick={() => onOpen(url as string, artifact)}
          >
            放大／參數
          </button>
          {url ? (
            <a className="btn btn-sm" href={url} download={artifact.filename}>
              下載
            </a>
          ) : (
            <button type="button" className="btn btn-sm" disabled>
              下載
            </button>
          )}
        </div>
      </div>
    </div>
  );
}

function ImageLightbox({
  artifact,
  url,
  job,
  onClose,
}: {
  artifact: ImageArtifactOut;
  url: string;
  job: ImageJobOut;
  onClose: () => void;
}) {
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  return (
    <div className="image-lightbox" role="dialog" aria-modal="true" aria-label="圖片放大預覽" onClick={onClose}>
      <div className="image-lightbox-card" onClick={(event) => event.stopPropagation()}>
        <div className="image-lightbox-head">
          <div>
            <div className="cell-strong">{artifact.filename}</div>
            <div className="cell-sub mono">
              seed {job.seed} · {job.width}×{job.height} · {job.checkpoint ?? '—'}
            </div>
          </div>
          <div className="inline-tags">
            <a className="btn btn-sm btn-primary" href={url} download={artifact.filename}>
              下載 PNG
            </a>
            <button type="button" className="btn btn-sm" onClick={onClose} aria-label="關閉圖片預覽">
              關閉
            </button>
          </div>
        </div>
        <div className="image-lightbox-body">
          <div className="image-lightbox-image">
            <img src={url} alt={artifact.filename} />
          </div>
          <div className="image-lightbox-meta">
            <div className="kv-grid kv-single">
              <Kv k="seed" v={String(job.seed)} mono />
              <Kv k="尺寸" v={`${job.width}×${job.height}`} mono />
              <Kv k="steps / cfg" v={`${job.steps} / ${job.cfg}`} mono />
              <Kv k="sampler / scheduler" v={`${job.sampler} / ${job.scheduler}`} mono />
              <Kv k="模型" v={job.checkpoint ?? '—'} mono />
              <Kv k="LoRA" v={job.lora ? `${job.lora.name} (${job.lora.weight})` : '不使用'} mono />
              <Kv
                k="SeedVR2"
                v={
                  job.upscale?.enabled
                    ? `開 · 目標 ${String(job.upscale.resolution ?? '—')}（×${String(job.upscale.effective_scale ?? '—')}）`
                    : '關'
                }
              />
              <Kv k="後期" v={job.postprocess?.enabled ? '開（LayerColor + AddGrain）' : '關'} />
              <Kv k="耗時" v={job.duration_ms != null ? `${(job.duration_ms / 1000).toFixed(2)}s` : '—'} mono />
              <Kv k="ComfyUI prompt" v={job.comfy_prompt_id ?? '—'} mono />
              <Kv k="asset" v={artifact.asset_id} mono />
              <Kv k="sha256" v={<span className="mono small">{artifact.sha256}</span>} />
            </div>
            <div className="field-hint">正向提示詞</div>
            <pre className="code-block image-prompt-pre">{job.prompt}</pre>
            {job.negative_prompt && (
              <>
                <div className="field-hint">負向提示詞</div>
                <pre className="code-block image-prompt-pre">{job.negative_prompt}</pre>
              </>
            )}
            <Details summary="完整參數 JSON">
              <JsonBlock value={job.params ?? job.request ?? {}} />
            </Details>
          </div>
        </div>
      </div>
    </div>
  );
}

export function LiveImagePage({ onNavigate }: PageProps) {
  const [notice, pushNotice] = useNotice();
  const action = useAction();
  const cancelAction = useAction();
  const statusRes = useLiveResource(() => api.getComfyUIStatus(), []);
  const presetsRes = useLiveResource(() => api.listImagePresets(), []);
  const historyRes = useLiveResource(() => api.listImageHistory({ limit: 20 }), []);

  const presetList = presetsRes.data?.presets ?? [];
  const preset: ImagePresetOut | null = useMemo(
    () => presetList.find((item) => item.id === DEFAULT_PRESET_ID) ?? presetList[0] ?? null,
    [presetList],
  );
  const resources = statusRes.data?.resources;

  /* ── 表單狀態 ─────────────────────────────────────────── */
  const [presetId, setPresetId] = useState(DEFAULT_PRESET_ID);
  const [checkpoint, setCheckpoint] = useState('Krea2-turbo-White_Marble-AIO_V1_FP8.safetensors');
  const [loraName, setLoraName] = useState('');
  const [loraWeight, setLoraWeight] = useState('1');
  const [positivePrompt, setPositivePrompt] = useState(DEFAULT_PROMPT);
  const [negativePrompt, setNegativePrompt] = useState('');
  const [resolutionId, setResolutionId] = useState('portrait_9_16');
  const [customWidth, setCustomWidth] = useState('1088');
  const [customHeight, setCustomHeight] = useState('1920');
  const [randomSeed, setRandomSeed] = useState(true);
  const [seed, setSeed] = useState('123456');
  const [steps, setSteps] = useState('8');
  const [cfg, setCfg] = useState('1');
  const [sampler, setSampler] = useState('euler');
  const [scheduler, setScheduler] = useState('simple');
  const [batchSize, setBatchSize] = useState('1');
  const [upscaleEnabled, setUpscaleEnabled] = useState(false);
  const [upscaleResolution, setUpscaleResolution] = useState('2160');
  const [upscaleScale, setUpscaleScale] = useState('');
  const [upscaleDit, setUpscaleDit] = useState('seedvr2_ema_3b_fp8_e4m3fn.safetensors');
  const [upscaleVae, setUpscaleVae] = useState('ema_vae_fp16.safetensors');
  const [upscaleDevice, setUpscaleDevice] = useState('cuda:0');
  const [upscaleBlocks, setUpscaleBlocks] = useState('32');
  const [upscaleAttention, setUpscaleAttention] = useState('sdpa');
  const [upscaleColor, setUpscaleColor] = useState('lab');
  const [upscaleMegapixels, setUpscaleMegapixels] = useState('1');
  const [postEnabled, setPostEnabled] = useState(false);
  const [brightness, setBrightness] = useState('1.1');
  const [contrast, setContrast] = useState('0.95');
  const [saturation, setSaturation] = useState('1');
  const [grainPower, setGrainPower] = useState('0.2');
  const [grainScale, setGrainScale] = useState('0.2');
  const [grainSat, setGrainSat] = useState('0');
  const [sageAttention, setSageAttention] = useState('auto');
  const [filenamePrefix, setFilenamePrefix] = useState('Tela/krea2-white-marble');
  const initializedRef = useRef(false);

  const applyPreset = useCallback((next: ImagePresetOut) => {
    const defaults = next.defaults ?? {};
    setPresetId(next.id);
    setCheckpoint(defaults.checkpoint ?? '');
    setLoraName(defaults.lora_name ?? '');
    setLoraWeight(String(defaults.lora_weight ?? 1));
    setPositivePrompt(defaults.positive_prompt ?? DEFAULT_PROMPT);
    setNegativePrompt(defaults.negative_prompt ?? '');
    setResolutionId(defaults.resolution ?? next.resolutions?.[0]?.id ?? 'portrait_9_16');
    setCustomWidth(String(defaults.width ?? 1088));
    setCustomHeight(String(defaults.height ?? 1920));
    setSteps(String(defaults.steps ?? 8));
    setCfg(String(defaults.cfg ?? 1));
    setSampler(defaults.sampler ?? 'euler');
    setScheduler(defaults.scheduler ?? 'simple');
    setBatchSize(String(defaults.batch_size ?? 1));
    const up = defaults.upscale ?? {};
    setUpscaleEnabled(Boolean(up.enabled));
    setUpscaleResolution(String(up.resolution ?? 2160));
    setUpscaleScale(up.scale != null ? String(up.scale) : '');
    setUpscaleDit(up.dit_model ?? 'seedvr2_ema_3b_fp8_e4m3fn.safetensors');
    setUpscaleVae(up.vae_model ?? 'ema_vae_fp16.safetensors');
    setUpscaleDevice(up.device ?? 'cuda:0');
    setUpscaleBlocks(String(up.blocks_to_swap ?? 32));
    setUpscaleAttention(up.attention_mode ?? 'sdpa');
    setUpscaleColor(up.color_correction ?? 'lab');
    setUpscaleMegapixels(String(up.pre_scale_megapixels ?? 1));
    const post = defaults.postprocess ?? {};
    setPostEnabled(Boolean(post.enabled));
    setBrightness(String(post.brightness ?? 1.1));
    setContrast(String(post.contrast ?? 0.95));
    setSaturation(String(post.saturation ?? 1));
    setGrainPower(String(post.grain_power ?? 0.2));
    setGrainScale(String(post.grain_scale ?? 0.2));
    setGrainSat(String(post.grain_sat ?? 0));
    setSageAttention(defaults.sage_attention ?? 'auto');
    setFilenamePrefix(defaults.filename_prefix ?? 'Tela/krea2-white-marble');
  }, []);

  useEffect(() => {
    if (!preset || initializedRef.current) return;
    initializedRef.current = true;
    applyPreset(preset);
  }, [preset, applyPreset]);

  const changePreset = (nextId: string) => {
    const next = presetList.find((item) => item.id === nextId);
    if (next) applyPreset(next);
    else setPresetId(nextId);
  };

  /* ── 生成與輪詢 ───────────────────────────────────────── */
  const [job, setJob] = useState<ImageJobOut | null>(null);
  const [pollError, setPollError] = useState<Error | null>(null);
  const [pollTick, setPollTick] = useState(0);
  const pollCountRef = useRef(0);
  const [lightbox, setLightbox] = useState<{ url: string; artifact: ImageArtifactOut } | null>(null);

  const running = Boolean(job && !isTerminalStatus(job.status));

  useEffect(() => {
    if (!job || isTerminalStatus(job.status)) return;
    let cancelled = false;
    const timer = window.setTimeout(() => {
      api
        .getImageJob(job.id)
        .then((next) => {
          if (cancelled) return;
          pollCountRef.current += 1;
          setPollError(null);
          setJob(next);
          if (next.status === 'completed') {
            pushNotice(`生成完成：${next.id}（seed ${next.seed}，${next.images.length} 張，${next.duration_ms != null ? `${(next.duration_ms / 1000).toFixed(1)}s` : '—'}）`);
            historyRes.reload();
          } else if (next.status === 'failed') {
            pushNotice(`生成失敗：${next.error?.message ?? next.error?.code ?? 'unknown'}`);
            historyRes.reload();
          } else if (next.status === 'cancelled') {
            pushNotice(`生圖任務已取消：${next.id}`);
            historyRes.reload();
          }
        })
        .catch((err: unknown) => {
          if (cancelled) return;
          setPollError(err instanceof Error ? err : new Error(String(err)));
          pollCountRef.current += 1;
          if (pollCountRef.current < MAX_POLLS) setPollTick((value) => value + 1);
        });
    }, POLL_INTERVAL_MS);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [job, pollTick]);

  const resolutions = preset?.resolutions ?? [];
  const isCustomResolution = resolutionId === 'custom';
  const selectedResolution = resolutions.find((item) => item.id === resolutionId);
  const effectiveWidth = isCustomResolution ? num(customWidth, 1088) : selectedResolution?.width ?? 1088;
  const effectiveHeight = isCustomResolution ? num(customHeight, 1920) : selectedResolution?.height ?? 1920;

  const checkpointOptions = resources?.checkpoints?.length
    ? resources.checkpoints
    : preset?.checkpoint_hints ?? [];
  const loraOptions = resources?.loras ?? [];
  const samplerOptions = resources?.samplers?.length ? resources.samplers : ['euler', 'dpmpp_2m'];
  const schedulerOptions = resources?.schedulers?.length ? resources.schedulers : ['simple', 'beta'];
  const upscaleResolutionOptions = (preset?.upscale_resolutions ?? [1080, 1440, 2160, 2880, 3240, 4320]).map(String);
  const ditOptions = resources?.seedvr2_dit_models?.length
    ? resources.seedvr2_dit_models
    : ['seedvr2_ema_3b_fp8_e4m3fn.safetensors'];
  const vaeOptions = resources?.seedvr2_vae_models?.length
    ? resources.seedvr2_vae_models
    : ['ema_vae_fp16.safetensors'];
  const nodeAvailability = resources?.nodes;
  const seedvr2Available = nodeAvailability
    ? nodeAvailability.seedvr2_dit !== false &&
      nodeAvailability.seedvr2_vae !== false &&
      nodeAvailability.seedvr2_upscaler !== false
    : true;
  const postprocessAvailable = nodeAvailability
    ? nodeAvailability.layer_color !== false && nodeAvailability.layer_filter !== false
    : true;
  const sageAvailable = nodeAvailability ? nodeAvailability.sage_attention !== false : true;

  // Auto-disable a LoRA that ComfyUI's /object_info does not list instead of
  // sending an invalid value and getting a 502 from ComfyUI.
  useEffect(() => {
    if (!resources || !loraName) return;
    const loras = resources.loras ?? [];
    if (loras.length > 0 && !loras.includes(loraName)) {
      setLoraName('');
      pushNotice(`LoRA「${loraName}」不在 ComfyUI 資源清單中，已自動改為不使用 LoRA`);
    }
  }, [resources, loraName, pushNotice]);

  // Node availability guards from /object_info (frontend auto-off; backend
  // omits sage when off and only includes postprocess/upscale when enabled).
  useEffect(() => {
    if (!nodeAvailability) return;
    if (sageAvailable === false && sageAttention !== 'off') setSageAttention('off');
    if (postEnabled && !postprocessAvailable) setPostEnabled(false);
    if (upscaleEnabled && !seedvr2Available) setUpscaleEnabled(false);
  }, [nodeAvailability, sageAvailable, sageAttention, postEnabled, postprocessAvailable, upscaleEnabled, seedvr2Available]);

  const generate = async () => {
    if (!positivePrompt.trim()) {
      pushNotice('請輸入正向提示詞');
      return;
    }
    const body: ImageGenerateBody = {
      preset: presetId,
      checkpoint: checkpoint || null,
      lora_name: loraName,
      lora_weight: num(loraWeight, 1),
      prompt: positivePrompt.trim(),
      negative_prompt: negativePrompt,
      resolution: isCustomResolution ? null : resolutionId,
      width: isCustomResolution ? effectiveWidth : null,
      height: isCustomResolution ? effectiveHeight : null,
      steps: num(steps, 8),
      cfg: num(cfg, 1),
      sampler,
      scheduler,
      seed: randomSeed ? null : Math.max(0, Math.min(SEED_MAX, Math.trunc(num(seed, 0)))),
      batch_size: num(batchSize, 1),
      upscale: {
        enabled: upscaleEnabled,
        resolution: upscaleEnabled && !upscaleScale.trim() ? num(upscaleResolution, 2160) : null,
        scale: upscaleEnabled && upscaleScale.trim() ? num(upscaleScale, 2) : null,
        dit_model: upscaleDit || null,
        vae_model: upscaleVae || null,
        device: upscaleDevice || null,
        blocks_to_swap: num(upscaleBlocks, 32),
        attention_mode: upscaleAttention || null,
        color_correction: upscaleColor || null,
        pre_scale_megapixels: num(upscaleMegapixels, 1),
      },
      postprocess: {
        enabled: postEnabled,
        brightness: num(brightness, 1.1),
        contrast: num(contrast, 0.95),
        saturation: num(saturation, 1),
        grain_power: num(grainPower, 0.2),
        grain_scale: num(grainScale, 0.2),
        grain_sat: num(grainSat, 0),
      },
      sage_attention: sageAttention,
      filename_prefix: filenamePrefix.trim() || null,
    };
    pollCountRef.current = 0;
    setPollError(null);
    setLightbox(null);
    const result = await action.run(() => api.generateImage(body));
    if (result) {
      setJob(result);
      pushNotice(`已送出 ComfyUI 工作流：${result.id}（${result.status}；ComfyUI prompt ${result.comfy_prompt_id ?? '—'}）`);
      historyRes.reload();
    }
  };

  const cancelJob = async () => {
    if (!job) return;
    const result = await cancelAction.run(() => api.cancelImageJob(job.id));
    if (result) {
      setJob(result);
      setPollError(null);
      pushNotice(`已取消生圖任務：${result.id}`);
      historyRes.reload();
    }
  };

  const refreshAll = () => {
    statusRes.reload();
    presetsRes.reload();
    historyRes.reload();
  };

  const historyColumns: Column<ImageJobOut>[] = [
    {
      key: 'created',
      header: '時間 / id',
      render: (item) => (
        <div>
          <div className="cell-strong mono small">{item.id}</div>
          <div className="cell-sub">{formatTimestamp(item.created_at)}</div>
        </div>
      ),
    },
    { key: 'status', header: '狀態', render: (item) => <StateBadge state={item.status} /> },
    {
      key: 'prompt',
      header: '提示詞 / seed',
      render: (item) => (
        <div>
          <div>{truncateText(item.prompt ?? '', 60)}</div>
          <div className="cell-sub mono">
            seed {item.seed} · {item.width}×{item.height} · {item.steps} steps / cfg {item.cfg}
          </div>
        </div>
      ),
    },
    {
      key: 'params',
      header: '模型 / 放大',
      render: (item) => (
        <div>
          <div className="mono small">{truncateText(item.checkpoint ?? '—', 34)}</div>
          <div className="cell-sub">
            {item.lora ? `LoRA ${item.lora.name} @ ${item.lora.weight}` : '無 LoRA'}
            {' · '}
            {item.upscale?.enabled ? `SeedVR2 ${String(item.upscale.resolution ?? '')}` : '無放大'}
          </div>
        </div>
      ),
    },
    {
      key: 'result',
      header: '張數 / 耗時',
      render: (item) => (
        <div>
          <div className="mono small">{item.images.length} 張</div>
          <div className="cell-sub">{item.duration_ms != null ? `${(item.duration_ms / 1000).toFixed(1)}s` : '—'}</div>
        </div>
      ),
    },
    {
      key: 'op',
      header: '',
      align: 'right',
      render: (item) => (
        <button
          type="button"
          className="btn btn-sm"
          onClick={() => {
            setJob(item);
            setPollError(null);
            setLightbox(null);
            pollCountRef.current = 0;
          }}
        >
          載入結果
        </button>
      ),
    },
  ];

  const status = statusRes.data;
  const currentImages = job?.images ?? [];

  return (
    <div className="page">
      <PageHeader
        index={16}
        title={api.mode === 'live' ? '生圖（Live）' : '生圖'}
        subtitle="本地 ComfyUI 生圖：Krea2 白玉 AIO 文生圖工作流（模型、LoRA、正負提示詞、解析度、seed、steps/cfg/sampler/scheduler、batch、SeedVR2 放大、LayerColor/LayerFilter 後期）。"
        actions={
          <>
            <button type="button" className="btn" onClick={refreshAll}>
              重新檢查 ComfyUI
            </button>
            <button type="button" className="btn" onClick={() => onNavigate('assets')}>
              前往資產庫 →
            </button>
          </>
        }
      />
      <NoticeBar notice={notice} />

      <Panel
        title="ComfyUI 狀態與可用資源"
        subtitle="GET /api/v1/images/comfyui/status（/system_stats + /object_info 資源發現）"
        actions={
          <button type="button" className="btn btn-sm" onClick={statusRes.reload} disabled={statusRes.loading}>
            {statusRes.loading ? '檢查中…' : '重新整理狀態'}
          </button>
        }
      >
        {statusRes.loading && !status && <LoadingBlock label="檢查 ComfyUI 中…" />}
        {statusRes.error && <ErrorBlock error={statusRes.error} onRetry={statusRes.reload} title="ComfyUI 狀態讀取失敗" />}
        {status && (
          <>
            <div className="inline-tags">
              <Badge tone={status.available ? 'ok' : 'danger'} dot>
                {status.available ? 'ComfyUI 可用' : 'ComfyUI 不可用'}
              </Badge>
              <span className="mono small">{status.base_url}</span>
              <span className="cell-sub">
                {status.server?.comfyui_version ? `版本 ${status.server.comfyui_version}` : '版本未知'}
                {status.latency_ms != null ? ` · ${status.latency_ms} ms` : ''}
              </span>
              {status.system?.devices?.map((device, index) => (
                <Badge key={index} tone="neutral">
                  {String(device.name ?? `device ${index}`)}
                </Badge>
              ))}
            </div>
            {status.error && (
              <InfoNote tone="danger">
                {status.error.code}：{status.error.message}
              </InfoNote>
            )}
            {status.warnings.map((warning, index) => (
              <InfoNote key={index} tone="warn">
                {warning.message}
              </InfoNote>
            ))}
            <div className="stat-grid stat-grid-4">
              <StatTile label="Checkpoint" value={status.resources.checkpoints.length} hint={truncateText(status.resources.checkpoints[0] ?? '—', 32)} tone="info" icon="◈" />
              <StatTile label="LoRA" value={status.resources.loras.length} hint="LoraLoaderModelOnly 可選清單" tone="ok" icon="✦" />
              <StatTile label="Sampler / Scheduler" value={`${status.resources.samplers.length} / ${status.resources.schedulers.length}`} hint={`${status.resources.samplers.slice(0, 3).join('、') || '—'}`} tone="neutral" icon="↻" />
              <StatTile
                label="SeedVR2 / 後期節點"
                value={`${status.resources.nodes?.seedvr2_upscaler ? '有' : '無'} / ${status.resources.nodes?.layer_color && status.resources.nodes?.layer_filter ? '有' : '無'}`}
                hint="SeedVR2VideoUpscaler、LayerColor、LayerFilter"
                tone={status.resources.nodes?.seedvr2_upscaler ? 'ok' : 'warn'}
                icon="▣"
              />
            </div>
          </>
        )}
      </Panel>

      <div className="grid-2 grid-editor">
        <Panel
          title="生圖工作流微調"
          subtitle="POST /api/v1/images/generate（冪等鍵 Idempotency-Key；回傳 job id，前端輪詢 GET /images/jobs/{id}）"
        >
          <div className="live-form-grid">
            <label className="live-form-field" htmlFor="image-preset">
              <span>工作流預設</span>
              <select
                id="image-preset"
                className="input"
                value={presetId}
                onChange={(e) => changePreset(e.target.value)}
                disabled={presetList.length === 0}
              >
                {presetList.length === 0 && <option value={DEFAULT_PRESET_ID}>krea2-white-marble-t2i</option>}
                {presetList.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.name}（{item.id}）
                  </option>
                ))}
              </select>
            </label>
            <OptionSelect
              id="image-checkpoint"
              label="模型 Checkpoint"
              value={checkpoint}
              onChange={setCheckpoint}
              options={checkpointOptions}
              fallback="Krea2-turbo-White_Marble-AIO_V1_FP8.safetensors"
            />
          </div>
          {preset?.description && <div className="field-hint">{preset.description}</div>}
          {checkpointOptions.length > 0 && checkpoint && !checkpointOptions.includes(checkpoint) && (
            <InfoNote tone="warn">
              Checkpoint「{checkpoint}」不在 ComfyUI 的 /object_info 清單中（可能模型未放到 checkpoints 路徑）；請改選下列模型。
            </InfoNote>
          )}

          <div className="live-form-grid">
            <label className="live-form-field" htmlFor="image-lora">
              <span>LoRA（LoraLoaderModelOnly）</span>
              <select id="image-lora" className="input" value={loraName} onChange={(e) => setLoraName(e.target.value)}>
                <option value="">（不使用 LoRA）</option>
                {loraName && !loraOptions.includes(loraName) && <option value={loraName}>{loraName}（預設）</option>}
                {loraOptions.map((name) => (
                  <option key={name} value={name}>
                    {name}
                  </option>
                ))}
              </select>
            </label>
            <label className="live-form-field" htmlFor="image-lora-weight">
              <span>LoRA 權重：{num(loraWeight, 1).toFixed(2)}</span>
              <div className="live-inline-tags">
                <input
                  id="image-lora-weight-range"
                  type="range"
                  min="-2"
                  max="2"
                  step="0.05"
                  value={num(loraWeight, 1)}
                  onChange={(e) => setLoraWeight(e.target.value)}
                  aria-label="LoRA 權重滑桿"
                />
                <input
                  id="image-lora-weight"
                  className="input image-small-input"
                  type="number"
                  min="-10"
                  max="10"
                  step="0.05"
                  value={loraWeight}
                  onChange={(e) => setLoraWeight(e.target.value)}
                />
              </div>
            </label>
          </div>
          {loraOptions.length > 0 && loraName && !loraOptions.includes(loraName) && (
            <InfoNote tone="warn">
              LoRA「{loraName}」不在 ComfyUI 的 /object_info 清單中（尚未安裝或 extra_model_paths 未含該檔案）；請改選已安裝 LoRA 或選「不使用 LoRA」。
            </InfoNote>
          )}

          <div className="live-form-grid live-form-single">
            <label className="live-form-field live-form-wide" htmlFor="image-positive-prompt">
              <span>正向提示詞（CLIPTextEncode）</span>
              <textarea
                id="image-positive-prompt"
                className="editor-area"
                rows={4}
                value={positivePrompt}
                onChange={(e) => setPositivePrompt(e.target.value)}
                placeholder="描述畫面內容、風格、光線、構圖…"
              />
            </label>
            <label className="live-form-field live-form-wide" htmlFor="image-negative-prompt">
              <span>負向提示詞（空白 = ConditioningZeroOut）</span>
              <textarea
                id="image-negative-prompt"
                className="editor-area"
                rows={2}
                value={negativePrompt}
                onChange={(e) => setNegativePrompt(e.target.value)}
                placeholder="不想出現的元素（可留空）"
              />
            </label>
          </div>

          <div className="live-form-grid live-form-4">
            <label className="live-form-field" htmlFor="image-resolution">
              <span>尺寸／解析度檔</span>
              <select id="image-resolution" className="input" value={resolutionId} onChange={(e) => setResolutionId(e.target.value)}>
                {resolutions.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.label}
                  </option>
                ))}
                <option value="custom">自訂寬高（custom）</option>
              </select>
            </label>
            <label className="live-form-field" htmlFor="image-width">
              <span>自訂寬度（px）</span>
              <input
                id="image-width"
                className="input"
                type="number"
                min={64}
                max={4096}
                step={8}
                value={customWidth}
                onChange={(e) => setCustomWidth(e.target.value)}
                disabled={!isCustomResolution}
              />
            </label>
            <label className="live-form-field" htmlFor="image-height">
              <span>自訂高度（px）</span>
              <input
                id="image-height"
                className="input"
                type="number"
                min={64}
                max={4096}
                step={8}
                value={customHeight}
                onChange={(e) => setCustomHeight(e.target.value)}
                disabled={!isCustomResolution}
              />
            </label>
            <div className="live-form-field">
              <span>目前有效尺寸</span>
              <div className="result-box image-effective-size">
                <strong className="mono">
                  {effectiveWidth} × {effectiveHeight}
                </strong>
                <span className="cell-sub">
                  {isCustomResolution ? '自訂寬高' : selectedResolution?.label ?? resolutionId}
                </span>
              </div>
            </div>
          </div>

          <div className="live-form-grid live-form-4">
            <label className="live-form-field" htmlFor="image-random-seed">
              <span>Seed 模式（0–4294967295；2^32−1 為 SeedVR2 上限）</span>
              <div className="inline-tags">
                <label className="field-check image-check">
                  <input
                    id="image-random-seed"
                    type="checkbox"
                    checked={randomSeed}
                    onChange={(e) => setRandomSeed(e.target.checked)}
                  />
                  隨機 seed
                </label>
                <input
                  id="image-seed"
                  className="input"
                  type="number"
                  min={0}
                  max={SEED_MAX}
                  title="Seed 上限 4294967295（2^32-1，SeedVR2 seed 限制）"
                  value={seed}
                  onChange={(e) => setSeed(e.target.value)}
                  disabled={randomSeed}
                  aria-label="Seed"
                />
              </div>
            </label>
            <label className="live-form-field" htmlFor="image-steps">
              <span>Steps</span>
              <input id="image-steps" className="input" type="number" min={1} max={100} value={steps} onChange={(e) => setSteps(e.target.value)} />
            </label>
            <label className="live-form-field" htmlFor="image-cfg">
              <span>CFG</span>
              <input id="image-cfg" className="input" type="number" min={0} max={30} step="0.1" value={cfg} onChange={(e) => setCfg(e.target.value)} />
            </label>
            <label className="live-form-field" htmlFor="image-batch">
              <span>Batch</span>
              <input id="image-batch" className="input" type="number" min={1} max={8} value={batchSize} onChange={(e) => setBatchSize(e.target.value)} />
            </label>
            <OptionSelect
              id="image-sampler"
              label="Sampler"
              value={sampler}
              onChange={setSampler}
              options={samplerOptions}
              fallback="euler"
            />
            <OptionSelect
              id="image-scheduler"
              label="Scheduler"
              value={scheduler}
              onChange={setScheduler}
              options={schedulerOptions}
              fallback="simple"
            />
          </div>

          <div className="result-box">
            <label className="field-check image-check">
              <input
                id="image-upscale-enabled"
                type="checkbox"
                checked={upscaleEnabled}
                onChange={(e) => setUpscaleEnabled(e.target.checked)}
                disabled={!seedvr2Available}
              />
              <strong>SeedVR2 放大</strong>（ImageScaleToTotalPixels → SeedVR2LoadDiTModel /
              SeedVR2LoadVAEModel → SeedVR2VideoUpscaler）
            </label>
            <div className="live-form-grid live-form-4">
              <label className="live-form-field" htmlFor="image-upscale-resolution">
                <span>目標解析度（resolution）</span>
                <select
                  id="image-upscale-resolution"
                  className="input"
                  value={upscaleResolution}
                  onChange={(e) => setUpscaleResolution(e.target.value)}
                  disabled={!upscaleEnabled}
                >
                  {!upscaleResolutionOptions.includes(upscaleResolution) && (
                    <option value={upscaleResolution}>{upscaleResolution}</option>
                  )}
                  {upscaleResolutionOptions.map((value) => (
                    <option key={value} value={value}>
                      {value}
                    </option>
                  ))}
                </select>
              </label>
              <label className="live-form-field" htmlFor="image-upscale-scale">
                <span>倍率（選填，覆盖 resolution）</span>
                <input
                  id="image-upscale-scale"
                  className="input"
                  type="number"
                  min="1.1"
                  max="8"
                  step="0.1"
                  value={upscaleScale}
                  onChange={(e) => setUpscaleScale(e.target.value)}
                  placeholder="例：2"
                  disabled={!upscaleEnabled}
                />
              </label>
              <OptionSelect
                id="image-upscale-dit"
                label="SeedVR2 DiT 模型"
                value={upscaleDit}
                onChange={setUpscaleDit}
                options={ditOptions}
                fallback="seedvr2_ema_3b_fp8_e4m3fn.safetensors"
                disabled={!upscaleEnabled}
              />
              <OptionSelect
                id="image-upscale-vae"
                label="SeedVR2 VAE 模型"
                value={upscaleVae}
                onChange={setUpscaleVae}
                options={vaeOptions}
                fallback="ema_vae_fp16.safetensors"
                disabled={!upscaleEnabled}
              />
            </div>
            <Details summary="進階 SeedVR2 參數">
              <div className="live-form-grid live-form-4">
                <label className="live-form-field" htmlFor="image-upscale-device">
                  <span>device</span>
                  <input id="image-upscale-device" className="input" value={upscaleDevice} onChange={(e) => setUpscaleDevice(e.target.value)} disabled={!upscaleEnabled} />
                </label>
                <label className="live-form-field" htmlFor="image-upscale-blocks">
                  <span>blocks_to_swap</span>
                  <input id="image-upscale-blocks" className="input" type="number" min={0} max={100} value={upscaleBlocks} onChange={(e) => setUpscaleBlocks(e.target.value)} disabled={!upscaleEnabled} />
                </label>
                <label className="live-form-field" htmlFor="image-upscale-attention">
                  <span>attention_mode</span>
                  <input id="image-upscale-attention" className="input" value={upscaleAttention} onChange={(e) => setUpscaleAttention(e.target.value)} disabled={!upscaleEnabled} />
                </label>
                <label className="live-form-field" htmlFor="image-upscale-color">
                  <span>color_correction</span>
                  <input id="image-upscale-color" className="input" value={upscaleColor} onChange={(e) => setUpscaleColor(e.target.value)} disabled={!upscaleEnabled} />
                </label>
                <label className="live-form-field" htmlFor="image-upscale-megapixels">
                  <span>pre_scale_megapixels</span>
                  <input id="image-upscale-megapixels" className="input" type="number" min="0.1" max="8" step="0.1" value={upscaleMegapixels} onChange={(e) => setUpscaleMegapixels(e.target.value)} disabled={!upscaleEnabled} />
                </label>
              </div>
            </Details>
          </div>

          <div className="result-box">
            <label className="field-check image-check">
              <input
                id="image-post-enabled"
                type="checkbox"
                checked={postEnabled}
                onChange={(e) => setPostEnabled(e.target.checked)}
                disabled={!postprocessAvailable}
              />
              <strong>後期處理</strong>（LayerColor: Brightness &amp; Contrast → LayerFilter: AddGrain）
            </label>
            <div className="live-form-grid live-form-4">
              <label className="live-form-field" htmlFor="image-brightness">
                <span>brightness</span>
                <input id="image-brightness" className="input" type="number" step="0.01" value={brightness} onChange={(e) => setBrightness(e.target.value)} disabled={!postEnabled} />
              </label>
              <label className="live-form-field" htmlFor="image-contrast">
                <span>contrast</span>
                <input id="image-contrast" className="input" type="number" step="0.01" value={contrast} onChange={(e) => setContrast(e.target.value)} disabled={!postEnabled} />
              </label>
              <label className="live-form-field" htmlFor="image-saturation">
                <span>saturation</span>
                <input id="image-saturation" className="input" type="number" step="0.01" value={saturation} onChange={(e) => setSaturation(e.target.value)} disabled={!postEnabled} />
              </label>
              <label className="live-form-field" htmlFor="image-grain-power">
                <span>grain_power</span>
                <input id="image-grain-power" className="input" type="number" step="0.01" value={grainPower} onChange={(e) => setGrainPower(e.target.value)} disabled={!postEnabled} />
              </label>
              <label className="live-form-field" htmlFor="image-grain-scale">
                <span>grain_scale</span>
                <input id="image-grain-scale" className="input" type="number" step="0.01" value={grainScale} onChange={(e) => setGrainScale(e.target.value)} disabled={!postEnabled} />
              </label>
              <label className="live-form-field" htmlFor="image-grain-sat">
                <span>grain_sat</span>
                <input id="image-grain-sat" className="input" type="number" step="0.01" value={grainSat} onChange={(e) => setGrainSat(e.target.value)} disabled={!postEnabled} />
              </label>
            </div>
          </div>

          <Details summary="進階工作流參數（SageAttention / filename_prefix / denoise）">
            <div className="live-form-grid live-form-3">
              <label className="live-form-field" htmlFor="image-sage">
                <span>SageAttention</span>
                <select id="image-sage" className="input" value={sageAttention} onChange={(e) => setSageAttention(e.target.value)} disabled={!sageAvailable}>
                  <option value="auto">auto（PathchSageAttentionKJ）</option>
                  <option value="off">off（略過節點）</option>
                </select>
              </label>
              <label className="live-form-field" htmlFor="image-filename-prefix">
                <span>filename_prefix（SaveImage）</span>
                <input id="image-filename-prefix" className="input" value={filenamePrefix} onChange={(e) => setFilenamePrefix(e.target.value)} />
              </label>
            </div>
          </Details>

          <ActionRow>
            <button type="button" className="btn btn-primary" onClick={generate} disabled={action.pending || running}>
              {action.pending ? '送出中…' : running ? '生成中…' : '生成圖片'}
            </button>
            <button type="button" className="btn" onClick={refreshAll} disabled={action.pending || running}>
              重新整理資源
            </button>
            <span className="cell-sub">
              {preset ? `工作流：${preset.workflow ?? preset.id}` : '工作流預設載入中…'}
            </span>
          </ActionRow>
          {action.error && <ErrorBlock error={action.error} title="送出生成失敗" />}
        </Panel>

        <Panel
          title="生成結果與狀態"
          subtitle="POST /images/generate 回傳 job id；輪詢 GET /images/jobs/{id}，完成後圖片存入 Tela artifacts（library_asset）"
          actions={
            job && (
              <>
                {running && (
                  <button
                    type="button"
                    className="btn btn-sm"
                    onClick={cancelJob}
                    disabled={cancelAction.pending}
                  >
                    {cancelAction.pending ? '取消中…' : '取消生成'}
                  </button>
                )}
                <button type="button" className="btn btn-sm" onClick={() => setJob(null)}>
                  清除目前結果
                </button>
              </>
            )
          }
        >
          {!job && !running && (
            <EmptyState
              icon="▣"
              title="尚未生成"
              description="調整左側工作流參數後按「生成圖片」。生成中的任務每 0.9 秒自動輪詢；完成後可放大、下載與查看 seed／參數。"
            />
          )}
          {action.pending && <LoadingBlock label="提交工作流到 ComfyUI…" />}
          {job && (
            <>
              <div className="inline-tags">
                <StateBadge state={job.status} />
                <span className="mono small">{job.id}</span>
                <Badge tone="neutral">ComfyUI prompt {job.comfy_prompt_id ?? '—'}</Badge>
                <Badge tone="neutral">seed {job.seed}</Badge>
                <Badge tone="neutral">
                  {job.width}×{job.height}
                </Badge>
                <Badge tone="neutral">{job.model ?? '—'}</Badge>
                <Badge tone={job.upscale?.enabled ? 'info' : 'neutral'}>
                  SeedVR2 {job.upscale?.enabled ? `${String(job.upscale.resolution ?? '')}（×${String(job.upscale.effective_scale ?? '—')}）` : '關'}
                </Badge>
                <Badge tone={job.postprocess?.enabled ? 'info' : 'neutral'}>
                  後期 {job.postprocess?.enabled ? '開' : '關'}
                </Badge>
              </div>
              {running && (
                <Progress
                  value={job.status === 'queued' || job.status === 'submitted' ? 12 : 55}
                  tone="info"
                  label={
                    job.status === 'queued' || job.status === 'submitted'
                      ? '已提交，等待 ComfyUI 佇列…'
                      : 'ComfyUI 生成中／下載圖片…'
                  }
                />
              )}
              {cancelAction.error && <ErrorBlock error={cancelAction.error} title="取消生成失敗" />}
              {pollError && (
                <>
                  <ErrorBlock error={pollError} title="輪詢生成狀態失敗" />
                  <InfoNote tone="warn">
                    輪詢錯誤：{describeApiError(pollError).message}。可手動{' '}
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => {
                        setPollError(null);
                        pollCountRef.current = 0;
                        setPollTick((value) => value + 1);
                      }}
                    >
                      重新輪詢
                    </button>
                  </InfoNote>
                </>
              )}
              {job.status === 'failed' && job.error && (
                <InfoNote tone="danger">
                  {job.error.code}：{job.error.message}
                </InfoNote>
              )}
              {job.status === 'cancelled' && (
                <InfoNote tone="warn">
                  已取消：{job.error?.message ?? 'Cancelled by user'}
                </InfoNote>
              )}
              {job.status === 'completed' && job.images.length === 0 && (
                <InfoNote tone="warn">任務已完成但沒有圖片輸出。</InfoNote>
              )}
              {currentImages.length > 0 && (
                <>
                  <div className="field-hint">
                    結果圖（{currentImages.length} 張；耗時{' '}
                    {job.duration_ms != null ? `${(job.duration_ms / 1000).toFixed(2)}s` : '—'}；點圖放大）
                  </div>
                  <div className="image-gallery" data-testid="image-result-grid">
                    {currentImages.map((artifact) => (
                      <ArtifactImage
                        key={artifact.asset_id}
                        artifact={artifact}
                        onOpen={(url, item) => setLightbox({ url, artifact: item })}
                      />
                    ))}
                  </div>
                </>
              )}
              <Details summary="本次生成完整參數（POST body / effective params）" open={false}>
                <JsonBlock value={{ request: job.request, params: job.params, upscale: job.upscale, postprocess: job.postprocess }} />
              </Details>
              <Details summary={`Workflow API JSON（${job.workflow_node_count ?? 0} nodes）`}>
                <JsonBlock value={job.workflow_api ?? {}} />
              </Details>
            </>
          )}
        </Panel>
      </div>

      <Panel
        title="生圖歷史（最近結果）"
        subtitle="GET /api/v1/images/history（最近 20 筆，新到舊）"
        actions={
          <button type="button" className="btn btn-sm" onClick={historyRes.reload} disabled={historyRes.loading}>
            {historyRes.loading ? '載入中…' : '重新整理歷史'}
          </button>
        }
      >
        {historyRes.error && <ErrorBlock error={historyRes.error} onRetry={historyRes.reload} title="讀取生圖歷史失敗" />}
        {historyRes.loading && !historyRes.data && <LoadingBlock label="讀取生圖歷史中…" />}
        {historyRes.data && (
          <Table
            columns={historyColumns}
            rows={historyRes.data.jobs}
            rowKey={(item) => item.id}
            emptyText="目前沒有生圖紀錄；生成一次後會出現在這裡。"
            dense
          />
        )}
      </Panel>

      {lightbox && job && (
        <ImageLightbox artifact={lightbox.artifact} url={lightbox.url} job={job} onClose={() => setLightbox(null)} />
      )}
    </div>
  );
}
