import { useEffect, useMemo, useRef, useState } from 'react';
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
import { api } from '../../lib/api';
import type {
  ComfyVideoJobBody,
  ComfyVideoJobOut,
  ComfyVideoOutputOut,
  ComfyVideoStatusOut,
} from '../../lib/backendTypes';
import { formatTimestamp, truncateText } from '../../lib/format';
import type { PageProps } from '../../lib/nav';
import { useAction, useLiveResource } from '../../lib/useLive';
import { NoticeBar, useNotice } from '../../lib/useNotice';

const MAX_POLLS = 4000;
const POLL_INTERVAL_MS = 1500;
const SEED_MAX = 4294967295;
const UPLOAD_MAX_BYTES = 25 * 1024 * 1024;

function isTerminalStatus(status: string): boolean {
  return status === 'completed' || status === 'failed' || status === 'cancelled';
}

function num(value: string, fallback: number): number {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : fallback;
}

function clampInt(value: string, fallback: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, Math.trunc(num(value, fallback))));
}

function readFileAsDataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result ?? ''));
    reader.onerror = () => reject(new Error('讀取檔案失敗（FileReader error）'));
    reader.readAsDataURL(file);
  });
}

function useAssetUrl(assetId: string | null) {
  const [state, setState] = useState<{ url: string | null; loading: boolean; error: Error | null }>({
    url: null,
    loading: Boolean(assetId),
    error: null,
  });
  useEffect(() => {
    if (!assetId) {
      setState({ url: null, loading: false, error: null });
      return;
    }
    let cancelled = false;
    let objectUrl: string | null = null;
    setState({ url: null, loading: true, error: null });
    api
      .fetchLibraryAssetBlob(assetId, 'content')
      .then((result) => {
        if (cancelled) return;
        objectUrl = URL.createObjectURL(result.blob);
        setState({ url: objectUrl, loading: false, error: null });
      })
      .catch((error: unknown) => {
        if (cancelled) return;
        setState({
          url: null,
          loading: false,
          error: error instanceof Error ? error : new Error(String(error)),
        });
      });
    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [assetId]);
  return state;
}

function VideoOutputPanel({ output }: { output: ComfyVideoOutputOut }) {
  const { url, loading, error } = useAssetUrl(output.asset_id);
  const thumb = useAssetUrl(output.thumbnail_asset_id ?? null);
  const [playError, setPlayError] = useState(false);

  useEffect(() => {
    setPlayError(false);
  }, [output.asset_id]);

  return (
    <div className="result-box" data-testid="comfy-video-output">
      <div className="inline-tags">
        <Badge tone="ok">成片 mp4</Badge>
        <span className="mono small">{output.filename}</span>
        <Badge tone="neutral">
          {output.width ?? '—'}×{output.height ?? '—'}
        </Badge>
        <Badge tone="neutral">{output.fps != null ? `${output.fps} fps` : 'fps —'}</Badge>
        <Badge tone="neutral">{output.frame_count != null ? `${output.frame_count} 幀` : '幀數 —'}</Badge>
        <Badge tone={output.has_audio ? 'ok' : 'neutral'}>{output.has_audio ? '音軌（h264+aac）' : '無音軌'}</Badge>
      </div>
      {loading && <LoadingBlock label="讀取成片…" />}
      {error && <ErrorBlock error={error} title="成片讀取失敗" />}
      {url && (
        <>
          {!playError && (
            <video
              className="face-swap-video"
              data-testid="comfy-video-player"
              src={url}
              controls
              preload="metadata"
              onError={() => setPlayError(true)}
            />
          )}
          {playError && (
            <InfoNote tone="warn">
              瀏覽器無法解碼或預覽此視頻（可能是 mock 內容或格式問題）；請下載成片後查看。
            </InfoNote>
          )}
          <ActionRow>
            <a className="btn btn-primary" data-testid="comfy-video-download" href={url} download={output.filename}>
              下載 mp4（{output.filename}）
            </a>
            <span className="cell-sub">
              {(output.size_bytes / 1024 / 1024).toFixed(2)} MB · sha256{' '}
              <span className="mono small">{output.sha256.slice(0, 12)}…</span>
            </span>
          </ActionRow>
        </>
      )}
      {thumb.url && (
        <div style={{ marginTop: 8 }}>
          <div className="cell-sub">縮圖（library_asset）</div>
          <img
            data-testid="comfy-video-thumb"
            src={thumb.url}
            alt="視頻縮圖"
            style={{ maxWidth: 320, borderRadius: 8, display: 'block' }}
          />
        </div>
      )}
      <div className="kv-grid kv-single">
        <Kv k="asset id" v={output.asset_id} mono />
        <Kv k="mp4 path" v={output.mp4_path ?? output.path} mono />
        <Kv k="thumbnail path" v={output.thumbnail_path ?? '—'} mono />
        <Kv k="content type" v={output.content_type} mono />
        <Kv k="duration" v={output.duration_ms != null ? `${(output.duration_ms / 1000).toFixed(2)}s` : '—'} mono />
        <Kv k="comfy output" v={`${output.subfolder ?? ''}/${output.comfy_filename ?? output.filename}`} mono />
        <Kv k="sha256" v={<span className="mono small">{output.sha256}</span>} />
      </div>
    </div>
  );
}

function defaultStepValue(status: ComfyVideoStatusOut | null, key: string, fallback: number): number {
  const defaults = (status?.defaults ?? {}) as Record<string, unknown>;
  return num(String(defaults[key] ?? fallback), fallback);
}

export function LiveComfyVideoPage({ onNavigate }: PageProps) {
  const [notice, pushNotice] = useNotice();
  const createAction = useAction();
  const cancelAction = useAction();
  const uploadAction = useAction();

  const statusRes = useLiveResource(() => api.getComfyVideoStatus(), []);
  const templatesRes = useLiveResource(() => api.listComfyVideoTemplates(), []);
  const assetsRes = useLiveResource(() => api.listLibraryAssets({ kind: 'image', limit: 50 }), []);
  const historyRes = useLiveResource(() => api.listComfyVideoHistory({ limit: 20 }), []);

  const status: ComfyVideoStatusOut | null = statusRes.data;
  const imageAssets = assetsRes.data?.items ?? [];
  const template = templatesRes.data?.templates[0] ?? null;
  const resolutions = useMemo(
    () =>
      status?.resolutions && status.resolutions.length > 0
        ? status.resolutions
        : [
            { id: 'landscape_16_9', label: '1920×1088 (16:9)', width: 1920, height: 1088 },
            { id: 'portrait_9_16', label: '1088×1920 (9:16)', width: 1088, height: 1920 },
            { id: 'square_1_1', label: '1088×1088 (1:1)', width: 1088, height: 1088 },
          ],
    [status?.resolutions],
  );

  /* ── 表單狀態 ─────────────────────────────────────── */
  const [imageAssetId, setImageAssetId] = useState('');
  const [promptMode, setPromptMode] = useState<'same' | 'segments'>('same');
  const [prompt, setPrompt] = useState('');
  const [segmentPrompts, setSegmentPrompts] = useState<string[]>(['', '']);
  const [segmentCount, setSegmentCount] = useState('2');
  const [resolutionId, setResolutionId] = useState('landscape_16_9');
  const [customWidth, setCustomWidth] = useState('1920');
  const [customHeight, setCustomHeight] = useState('1088');
  const [seed, setSeed] = useState('');
  const [steps, setSteps] = useState('8');
  const [unetName, setUnetName] = useState('');
  const [secondPass, setSecondPass] = useState(true);
  const [secondPassHighSteps, setSecondPassHighSteps] = useState('2');
  const [filenamePrefix, setFilenamePrefix] = useState('video/SingularityV3');

  useEffect(() => {
    if (!imageAssetId && imageAssets.length > 0) {
      setImageAssetId(imageAssets[0].id);
    }
  }, [imageAssetId, imageAssets]);

  const segmentCountNumber = clampInt(segmentCount, 2, 1, 8);
  const isCustomResolution = resolutionId === 'custom';
  const selectedResolution = resolutions.find((item) => item.id === resolutionId) ?? null;
  const effectiveWidth = isCustomResolution ? clampInt(customWidth, 1920, 64, 4096) : selectedResolution?.width ?? 1920;
  const effectiveHeight = isCustomResolution ? clampInt(customHeight, 1088, 64, 4096) : selectedResolution?.height ?? 1088;
  const unetOptions = status?.resources?.models?.unets ?? [];
  const effectiveUnet = unetName || String((status?.defaults ?? {}).unet_name ?? unetOptions[0] ?? '');

  /* ── 上傳輸入圖 ───────────────────────────────────── */
  const uploadImageFile = async (file: File | null) => {
    if (!file) return;
    if (file.size > UPLOAD_MAX_BYTES) {
      pushNotice(`檔案過大（${(file.size / 1024 / 1024).toFixed(1)} MB），超過 /library/uploads 預設 25 MB 上限`);
      return;
    }
    const dataUrl = await readFileAsDataUrl(file);
    const result = await uploadAction.run(() =>
      api.uploadLibraryAsset({
        filename: file.name,
        content_type: file.type || 'image/png',
        data_base64: dataUrl,
        tags: ['comfyui-video-ref'],
      }),
    );
    if (result) {
      setImageAssetId(result.id);
      pushNotice(`已上傳參考圖：${result.filename}（${result.id}）`);
      assetsRes.reload();
    }
  };

  /* ── 任務與輪詢 ───────────────────────────────────── */
  const [job, setJob] = useState<ComfyVideoJobOut | null>(null);
  const [pollError, setPollError] = useState<Error | null>(null);
  const [pollTick, setPollTick] = useState(0);
  const pollCountRef = useRef(0);
  const running = Boolean(job && !isTerminalStatus(job.status));

  useEffect(() => {
    if (!job || isTerminalStatus(job.status)) return;
    let cancelled = false;
    const timer = window.setTimeout(() => {
      api
        .getComfyVideoJob(job.id)
        .then((next) => {
          if (cancelled) return;
          pollCountRef.current += 1;
          setPollError(null);
          setJob(next);
          if (next.status === 'completed') {
            pushNotice(`視頻生成完成：${next.id}（${next.width}×${next.height}）`);
            historyRes.reload();
          } else if (next.status === 'failed') {
            pushNotice(`視頻生成失敗：${next.error?.message ?? next.error?.code ?? 'unknown'}`);
            historyRes.reload();
          } else if (next.status === 'cancelled') {
            pushNotice(`視頻任務已取消：${next.id}`);
            historyRes.reload();
          }
        })
        .catch((error: unknown) => {
          if (cancelled) return;
          setPollError(error instanceof Error ? error : new Error(String(error)));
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

  const submit = async () => {
    if (!imageAssetId) {
      pushNotice('請先選擇或上傳參考圖（TimelineDirector 輸入圖）');
      return;
    }
    const samePrompt = prompt.trim();
    const perSegment = Array.from({ length: segmentCountNumber }, (_, index) => (segmentPrompts[index] ?? '').trim());
    if (promptMode === 'same' && !samePrompt) {
      pushNotice('請輸入提示詞');
      return;
    }
    if (promptMode === 'segments' && perSegment.some((item) => !item)) {
      pushNotice(`每一段都需要提示詞（共 ${segmentCountNumber} 段）`);
      return;
    }
    const numericSeed = seed.trim() === '' ? null : clampInt(seed, 424242, 0, SEED_MAX);
    const body: ComfyVideoJobBody = {
      template: status?.template ?? 'singularityv3',
      prompt: promptMode === 'same' ? samePrompt : null,
      segment_prompts: promptMode === 'segments' ? perSegment : null,
      seed: numericSeed,
      input_image: imageAssetId,
      resolution: isCustomResolution ? null : resolutionId,
      width: isCustomResolution ? effectiveWidth : null,
      height: isCustomResolution ? effectiveHeight : null,
      segment_count: segmentCountNumber,
      unet_name: effectiveUnet || null,
      steps: clampInt(steps, defaultStepValue(status, 'steps', 8), 1, 100),
      second_pass: secondPass,
      second_pass_high_steps: clampInt(
        secondPassHighSteps,
        defaultStepValue(status, 'second_pass_high_steps', 2),
        1,
        20,
      ),
      filename_prefix: filenamePrefix.trim() || null,
    };
    pollCountRef.current = 0;
    setPollError(null);
    const result = await createAction.run(() => api.createComfyVideoJob(body));
    if (result) {
      setJob(result);
      pushNotice(`已提交 ComfyUI 視頻任務：${result.id}（${result.status}）`);
      historyRes.reload();
    }
  };

  const cancelJob = async () => {
    if (!job) return;
    const result = await cancelAction.run(() => api.cancelComfyVideoJob(job.id));
    if (result) {
      setJob(result);
      setPollError(null);
      if (result.status === 'cancelled') {
        pushNotice(`已取消視頻任務：${result.id}`);
      } else {
        pushNotice(`已送出取消請求（等待 ComfyUI 確認，GPU lease 保留）：${result.id}`);
      }
      historyRes.reload();
    }
  };

  const refreshAll = () => {
    statusRes.reload();
    templatesRes.reload();
    assetsRes.reload();
    historyRes.reload();
  };

  const nodes = status?.resources?.nodes ?? {};
  const nodeKeys = Object.keys(nodes);
  const nodesPresent = nodeKeys.filter((key) => nodes[key]).length;
  const modelChecks = Object.entries(status?.resources?.models?.defaults ?? {});
  const modelsOk = modelChecks.filter(([, entry]) => entry.available).length;
  const missingNodes = status?.resources?.missing_nodes ?? [];
  const missingModels = status?.resources?.models?.missing_defaults ?? [];
  const gpu = status?.gpu;
  const progress = job?.progress;
  const progressPercent = progress?.percent ?? (job?.status === 'completed' ? 100 : 0);
  const progressTone = job?.status === 'failed' ? 'danger' : job?.status === 'completed' ? 'ok' : 'info';
  const canSubmit = Boolean(imageAssetId) && !running && !createAction.pending;

  const historyColumns: Column<ComfyVideoJobOut>[] = [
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
      key: 'params',
      header: '模型 / seed / 段數',
      render: (item) => (
        <div>
          <div className="mono small">{truncateText(String(item.model ?? '—'), 34)}</div>
          <div className="cell-sub">
            seed {item.seed ?? '隨機'} · {item.segments} 段 · {item.width}×{item.height} ·{' '}
            {item.second_pass ? `SelfLift ${item.second_pass_high_steps ?? 2} 步` : '無 SelfLift'}
          </div>
        </div>
      ),
    },
    {
      key: 'output',
      header: 'mp4 路徑 / 縮圖',
      render: (item) => (
        <div>
          <div className="mono small">{truncateText(item.output?.mp4_path ?? item.output?.path ?? '—', 40)}</div>
          <div className="cell-sub">
            {item.output?.thumbnail_url ? '縮圖：有' : '縮圖：—'} ·{' '}
            {item.duration_ms != null ? `${(item.duration_ms / 1000).toFixed(1)}s` : '—'}
          </div>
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
            pollCountRef.current = 0;
          }}
        >
          載入
        </button>
      ),
    },
  ];

  return (
    <div className="page">
      <PageHeader
        index={18}
        title={api.mode === 'live' ? 'ComfyUI 視頻（Live）' : 'ComfyUI 視頻'}
        subtitle="本地 ComfyUI SingularityV3（MiniMax H3 TimelineDirector）：9 節點工作流，TimelinePlanner 2 段 [0–192]/[187–396]、參考圖、SelfLift 2 步；提交時申請 GPU lease，完成落 mp4＋縮圖＋params。"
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
        title="ComfyUI 與 SingularityV3 節點／模型狀態"
        subtitle="GET /api/v1/comfyui-video/status（/system_stats 顯存＋/object_info 節點與模型檢查；status 探測不佔 GPU）"
        actions={
          <button type="button" className="btn btn-sm" onClick={statusRes.reload} disabled={statusRes.loading}>
            {statusRes.loading ? '檢查中…' : '重新整理狀態'}
          </button>
        }
      >
        {statusRes.loading && !status && <LoadingBlock label="檢查 ComfyUI 與節點中…" />}
        {statusRes.error && <ErrorBlock error={statusRes.error} onRetry={statusRes.reload} title="視頻狀態讀取失敗" />}
        {status && (
          <>
            <div className="inline-tags">
              <Badge tone={status.available ? 'ok' : 'danger'} dot>
                {status.available ? 'ComfyUI 可用' : 'ComfyUI 不可用'}
              </Badge>
              <span className="mono small">{status.base_url}</span>
              <span className="cell-sub">
                {status.server?.comfyui_version ? `版本 ${String(status.server.comfyui_version)}` : '版本未知'}
                {status.latency_ms != null ? ` · ${status.latency_ms} ms` : ''}
              </span>
              <Badge tone="neutral">
                GPU {gpu?.free_vram_mb != null ? `${gpu.free_vram_mb} MB 可用` : '顯存未回報'}
              </Badge>
              <Badge tone="neutral">僅提交時用 GPU（lease）</Badge>
            </div>
            {status.error && (
              <InfoNote tone="danger">
                {status.error.code}：{status.error.message}
              </InfoNote>
            )}
            {status.warnings.map((warning, index) => (
              <InfoNote key={index} tone="warn">
                {warning.code}：{warning.message}
              </InfoNote>
            ))}
            <div className="stat-grid stat-grid-4">
              <StatTile
                label="ComfyUI"
                value={status.available ? '可用' : '不可用'}
                hint={status.error ? String(status.error.code) : '127.0.0.1:8188（TELA_COMFYUI_BASE_URL）'}
                tone={status.available ? 'ok' : 'danger'}
                icon="◈"
              />
              <StatTile
                label="9 節點（8 類）"
                value={`${nodesPresent}/${nodeKeys.length}`}
                hint="TimelinePlanner／FiniteSegmentSampler／SaveVideo"
                tone={nodeKeys.length > 0 && nodesPresent === nodeKeys.length ? 'ok' : 'warn'}
                icon="▣"
              />
              <StatTile
                label="預設模型"
                value={`${modelsOk}/${modelChecks.length}`}
                hint={
                  missingModels.length > 0
                    ? `缺：${missingModels.map((item) => item.key).join('、')}`
                    : 'Sulphur3 V3＋Qwen3-VL＋video/audio VAE＋SelfLift upscaler'
                }
                tone={modelChecks.length > 0 && modelsOk === modelChecks.length ? 'ok' : 'warn'}
                icon="✦"
              />
              <StatTile
                label="GPU 顯存"
                value={
                  gpu?.free_vram_mb != null && gpu?.total_vram_mb != null
                    ? `${gpu.free_vram_mb} / ${gpu.total_vram_mb} MB`
                    : '未回報'
                }
                hint={gpu?.name ? String(gpu.name) : '可用顯存低於門檻會回 409 gpu_busy'}
                tone={gpu?.free_vram_mb != null && gpu.free_vram_mb > 66092 ? 'ok' : 'warn'}
                icon="◉"
              />
            </div>
            <Details summary="節點／模型／模板參數／起停策略細節">
              <div className="kv-grid">
                <Kv k="缺少節點" v={missingNodes.length ? missingNodes.join('、') : '無'} />
                <Kv k="缺少模型" v={missingModels.length ? missingModels.map((item) => String(item.name ?? item.key)).join('、') : '無'} />
                <Kv k="可用 UNET" v={unetOptions.join('、') || '—'} />
                <Kv
                  k="lease 策略"
                  v={`submit_only · ${String((status.lease_policy ?? {}).vram_mb ?? '—')} MB · TTL ${String((status.lease_policy ?? {}).lease_ttl_sec ?? '—')}s`}
                />
                <Kv k="ComfyUI 起停" v="Tela 不自動起停；只在提交時用 GPU，完成／失敗／取消即釋放 lease" />
              </div>
              {template && template.notes.length > 0 && (
                <div className="face-swap-warnings">
                  {template.notes.map((note, index) => (
                    <InfoNote key={index} tone="info">
                      {note}
                    </InfoNote>
                  ))}
                </div>
              )}
              {template && (
                <Details summary={`工作流節點（${template.node_count} 節點）`}>
                  <JsonBlock value={template.nodes} />
                </Details>
              )}
            </Details>
          </>
        )}
      </Panel>

      <div className="grid-2 grid-editor">
        <Panel
          title="SingularityV3 視頻參數"
          subtitle="POST /api/v1/comfyui-video/jobs（Idempotency-Key；提交前檢查 GPU lease 與可用顯存，回傳 job id）"
        >
          <div className="live-form-grid">
            <label className="live-form-field" htmlFor="comfy-video-image-asset">
              <span>參考圖（library_asset，TimelineDirector 輸入圖）</span>
              <select
                id="comfy-video-image-asset"
                className="input"
                value={imageAssetId}
                onChange={(e) => setImageAssetId(e.target.value)}
              >
                <option value="">（尚未選擇）</option>
                {imageAssets.map((asset) => (
                  <option key={asset.id} value={asset.id}>
                    {asset.filename}（{asset.id}）
                  </option>
                ))}
              </select>
            </label>
            <label className="live-form-field" htmlFor="comfy-video-image-upload">
              <span>或上傳本地參考圖（≤25 MB）</span>
              <input
                id="comfy-video-image-upload"
                className="input"
                type="file"
                accept="image/png,image/jpeg,image/webp"
                disabled={uploadAction.pending}
                onChange={(e) => {
                  const file = e.target.files?.[0] ?? null;
                  void uploadImageFile(file);
                  e.target.value = '';
                }}
              />
            </label>
          </div>
          {uploadAction.pending && <LoadingBlock label="上傳參考圖中…" />}
          {uploadAction.error && <ErrorBlock error={uploadAction.error} title="參考圖上傳失敗" />}

          <div className="live-form-grid">
            <label className="live-form-field" htmlFor="comfy-video-prompt-mode">
              <span>提示詞模式</span>
              <select
                id="comfy-video-prompt-mode"
                className="input"
                value={promptMode}
                onChange={(e) => setPromptMode(e.target.value === 'segments' ? 'segments' : 'same')}
              >
                <option value="same">同一提示詞套用所有段</option>
                <option value="segments">各段獨立提示詞（TimelinePlanner segment prompts）</option>
              </select>
            </label>
            <label className="live-form-field" htmlFor="comfy-video-segment-count">
              <span>段數（TimelinePlanner 段數；預設 2 → [0–192]/[187–396]）</span>
              <input
                id="comfy-video-segment-count"
                className="input"
                type="number"
                min={1}
                max={8}
                value={segmentCount}
                onChange={(e) => setSegmentCount(e.target.value)}
              />
            </label>
          </div>

          {promptMode === 'same' ? (
            <div className="live-form-grid live-form-single">
              <label className="live-form-field live-form-wide" htmlFor="comfy-video-prompt">
                <span>提示詞（H3 prompt；會套用到每一段）</span>
                <textarea
                  id="comfy-video-prompt"
                  className="editor-area"
                  rows={5}
                  value={prompt}
                  onChange={(e) => setPrompt(e.target.value)}
                  placeholder="描述畫面、角色、動作、鏡頭、聲音…"
                />
              </label>
            </div>
          ) : (
            <div className="live-form-grid live-form-single">
              {Array.from({ length: segmentCountNumber }, (_, index) => (
                <label
                  key={index}
                  className="live-form-field live-form-wide"
                  htmlFor={`comfy-video-segment-prompt-${index}`}
                >
                  <span>第 {index + 1} 段提示詞</span>
                  <textarea
                    id={`comfy-video-segment-prompt-${index}`}
                    className="editor-area"
                    rows={4}
                    value={segmentPrompts[index] ?? ''}
                    onChange={(e) => {
                      const next = Array.from({ length: Math.max(segmentPrompts.length, segmentCountNumber) }, (__, i) =>
                        i === index ? e.target.value : segmentPrompts[i] ?? '',
                      );
                      setSegmentPrompts(next);
                    }}
                    placeholder={`第 ${index + 1} 段 H3 提示詞`}
                  />
                </label>
              ))}
            </div>
          )}

          <div className="live-form-grid live-form-4">
            <label className="live-form-field" htmlFor="comfy-video-resolution">
              <span>解析度</span>
              <select
                id="comfy-video-resolution"
                className="input"
                value={resolutionId}
                onChange={(e) => setResolutionId(e.target.value)}
              >
                {resolutions.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.label}
                  </option>
                ))}
                <option value="custom">自訂寬高（custom）</option>
              </select>
            </label>
            <label className="live-form-field" htmlFor="comfy-video-width">
              <span>自訂寬度（px）</span>
              <input
                id="comfy-video-width"
                className="input"
                type="number"
                min={64}
                max={4096}
                step={16}
                value={customWidth}
                disabled={!isCustomResolution}
                onChange={(e) => setCustomWidth(e.target.value)}
              />
            </label>
            <label className="live-form-field" htmlFor="comfy-video-height">
              <span>自訂高度（px）</span>
              <input
                id="comfy-video-height"
                className="input"
                type="number"
                min={64}
                max={4096}
                step={16}
                value={customHeight}
                disabled={!isCustomResolution}
                onChange={(e) => setCustomHeight(e.target.value)}
              />
            </label>
            <div className="live-form-field">
              <span>目前有效尺寸</span>
              <div className="result-box image-effective-size">
                <strong className="mono">
                  {effectiveWidth} × {effectiveHeight}
                </strong>
                <span className="cell-sub">{isCustomResolution ? '自訂寬高（會對齊 16 倍數）' : selectedResolution?.label ?? resolutionId}</span>
              </div>
            </div>
          </div>

          <div className="live-form-grid live-form-4">
            <label className="live-form-field" htmlFor="comfy-video-unet">
              <span>UNET 模型（SingularityV3）</span>
              <select
                id="comfy-video-unet"
                className="input"
                value={effectiveUnet}
                onChange={(e) => setUnetName(e.target.value)}
              >
                {effectiveUnet && !unetOptions.includes(effectiveUnet) && (
                  <option value={effectiveUnet}>{effectiveUnet}（預設）</option>
                )}
                {unetOptions.map((name) => (
                  <option key={name} value={name}>
                    {name}
                  </option>
                ))}
              </select>
            </label>
            <label className="live-form-field" htmlFor="comfy-video-seed">
              <span>Seed（0–4294967295；留空＝隨機）</span>
              <input
                id="comfy-video-seed"
                className="input"
                type="number"
                min={0}
                max={SEED_MAX}
                value={seed}
                placeholder="隨機"
                onChange={(e) => setSeed(e.target.value)}
              />
            </label>
            <label className="live-form-field" htmlFor="comfy-video-steps">
              <span>Steps（BasicScheduler）</span>
              <input
                id="comfy-video-steps"
                className="input"
                type="number"
                min={1}
                max={100}
                value={steps}
                onChange={(e) => setSteps(e.target.value)}
              />
            </label>
            <label className="live-form-field" htmlFor="comfy-video-high-steps">
              <span>SelfLift 第 2 步數（secondPassHighSteps）</span>
              <input
                id="comfy-video-high-steps"
                className="input"
                type="number"
                min={1}
                max={20}
                value={secondPassHighSteps}
                onChange={(e) => setSecondPassHighSteps(e.target.value)}
              />
            </label>
          </div>

          <div className="live-form-grid">
            <div className="live-form-field">
              <span>SelfLift 二次高解析度採樣</span>
              <label className="field-check image-check">
                <input
                  id="comfy-video-second-pass"
                  type="checkbox"
                  checked={secondPass}
                  onChange={(e) => setSecondPass(e.target.checked)}
                />
                secondPass=true（bf16 latent upscaler）
              </label>
            </div>
            <label className="live-form-field" htmlFor="comfy-video-filename-prefix">
              <span>SaveVideo filename_prefix</span>
              <input
                id="comfy-video-filename-prefix"
                className="input"
                type="text"
                value={filenamePrefix}
                onChange={(e) => setFilenamePrefix(e.target.value)}
              />
            </label>
          </div>

          <ActionRow>
            <button type="button" className="btn btn-primary" disabled={!canSubmit} onClick={() => void submit()}>
              {createAction.pending ? '提交中…' : '生成視頻（申請 GPU lease）'}
            </button>
            <span className="cell-sub">
              提交時申請 {String((status?.lease_policy ?? {}).vram_mb ?? 66092)} MB GPU lease；完成／失敗／取消自動釋放。
            </span>
          </ActionRow>
          {createAction.error && <ErrorBlock error={createAction.error} title="提交視頻任務失敗" />}
        </Panel>

        <Panel
          title="生成結果與進度"
          subtitle="GET /api/v1/comfyui-video/jobs/{id}（ComfyUI /history + /progress + /queue；完成下載 mp4 並生成縮圖）"
        >
          {!job ? (
            <EmptyState icon="▷" title="尚未提交視頻任務" description="選擇參考圖與提示詞後送出；30 分鐘內可取消，完成後顯示成片與縮圖。" />
          ) : (
            <>
              <div className="inline-tags">
                <Badge tone="neutral">{job.id}</Badge>
                <StateBadge state={job.status} />
                <Badge tone="neutral">seed {job.seed ?? '隨機'}</Badge>
                <Badge tone="neutral">
                  {job.width}×{job.height}
                </Badge>
                <Badge tone="neutral">{job.segments} 段</Badge>
                <Badge tone="neutral">
                  {job.second_pass ? `SelfLift ${job.second_pass_high_steps ?? 2} 步` : '無 SelfLift'}
                </Badge>
                {job.gpu_lease_id && <Badge tone="neutral">lease {job.gpu_lease_id}</Badge>}
              </div>
              <Progress
                value={progressPercent}
                tone={progressTone}
                label={`${progress?.stage ?? job.status}${
                  progress?.percent != null ? ` · ${progress.percent}%` : ''
                }${progress?.elapsed_ms != null ? ` · ${(progress.elapsed_ms / 1000).toFixed(1)}s` : ''}`}
              />
              <div className="kv-grid kv-single">
                <Kv k="comfy prompt" v={job.comfy_prompt_id ?? '—'} mono />
                <Kv k="model" v={job.model ?? '—'} />
                <Kv
                  k="queue / progress"
                  v={`${progress?.queue_state ?? '—'}${
                    progress?.position != null ? ` #${progress.position}` : ''
                  }${progress?.value != null && progress?.max != null ? ` · ${progress.value}/${progress.max}` : ''}${
                    progress?.node ? ` · node ${progress.node}` : ''
                  }`}
                />
                <Kv k="duration" v={job.duration_ms != null ? `${(job.duration_ms / 1000).toFixed(1)}s` : '—'} mono />
              </div>
              {progress?.message && <div className="field-hint">{progress.message}</div>}
              {job.error && (
                <InfoNote tone="danger">
                  {job.error.code}：{job.error.message}
                </InfoNote>
              )}
              {pollError && (
                <InfoNote tone="warn">
                  輪詢暫時失敗（會自動重試）：{pollError.message}
                </InfoNote>
              )}
              {running && (
                <ActionRow>
                  <button
                    type="button"
                    className="btn"
                    disabled={cancelAction.pending}
                    onClick={() => void cancelJob()}
                  >
                    {cancelAction.pending ? '取消中…' : '取消生成（/interrupt）'}
                  </button>
                  {cancelAction.error && <span className="cell-sub">{cancelAction.error.message}</span>}
                </ActionRow>
              )}
              {job.output && <VideoOutputPanel output={job.output} />}
              <Details summary="请求參數／Timeline 段與提示詞">
                <div className="kv-grid">
                  <Kv
                    k="段範圍"
                    v={(job.segment_ranges ?? []).map((seg) => `[${seg.start_frame}–${seg.end_frame}]`).join(' / ') || '—'}
                  />
                  <Kv k="input image" v={job.input_image_asset_id ?? job.input_image_name ?? '—'} mono />
                  <Kv k="first prompt" v={truncateText(job.prompts?.[0] ?? job.prompt ?? '—', 90)} />
                </div>
                <JsonBlock value={job.params} />
              </Details>
            </>
          )}
        </Panel>
      </div>

      <Panel
        title="ComfyUI 視頻歷史"
        subtitle="GET /api/v1/comfyui-video/history（最近 20 筆；mp4 相對路徑／縮圖／params）"
        actions={
          <button type="button" className="btn btn-sm" onClick={historyRes.reload} disabled={historyRes.loading}>
            {historyRes.loading ? '載入中…' : '重新整理歷史'}
          </button>
        }
      >
        {historyRes.loading && !historyRes.data && <LoadingBlock label="載入歷史…" />}
        {historyRes.error && <ErrorBlock error={historyRes.error} onRetry={historyRes.reload} title="視頻歷史讀取失敗" />}
        <Table
          columns={historyColumns}
          rows={historyRes.data?.jobs ?? []}
          rowKey={(item) => item.id}
          emptyText="目前沒有 ComfyUI 視頻紀錄"
        />
      </Panel>
    </div>
  );
}
