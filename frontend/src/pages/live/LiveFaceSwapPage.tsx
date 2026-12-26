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
import { api, describeApiError } from '../../lib/api';
import type {
  FaceSwapCompareOut,
  FaceSwapJobBody,
  FaceSwapJobOut,
  FaceSwapOutputOut,
  FaceSwapStatusOut,
} from '../../lib/backendTypes';
import { formatTimestamp, truncateText } from '../../lib/format';
import type { PageProps } from '../../lib/nav';
import { useAction, useLiveResource } from '../../lib/useLive';
import { NoticeBar, useNotice } from '../../lib/useNotice';

const MAX_POLLS = 2400;
const POLL_INTERVAL_MS = 1200;
const DEFAULT_DENOISE = { refine: '0.18', swap: '0.32' };
const UPLOAD_MAX_BYTES = 25 * 1024 * 1024;

function isTerminalStatus(status: string): boolean {
  return status === 'completed' || status === 'failed' || status === 'cancelled';
}

function num(value: string, fallback: number): number {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : fallback;
}

function modeLabel(mode: string): string {
  if (mode === 'refine') return '修臉（refine）';
  if (mode === 'swap') return '換臉（swap）';
  if (mode === 'replace') return '換人（replace）';
  return mode;
}

function parseCutsInput(text: string): { cuts: number[]; invalid: string[] } {
  const tokens = text
    .split(/[\s,，;；]+/)
    .map((token) => token.trim())
    .filter(Boolean);
  const cuts: number[] = [];
  const invalid: string[] = [];
  for (const token of tokens) {
    if (!/^\d+$/.test(token)) {
      invalid.push(token);
      continue;
    }
    const value = Number(token);
    if (!Number.isSafeInteger(value) || value <= 0) {
      invalid.push(token);
      continue;
    }
    if (!cuts.includes(value)) cuts.push(value);
  }
  cuts.sort((a, b) => a - b);
  return { cuts, invalid };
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

function OutputVideoPanel({ output }: { output: FaceSwapOutputOut }) {
  const { url, loading, error } = useAssetUrl(output.asset_id);
  const [playError, setPlayError] = useState(false);

  useEffect(() => {
    setPlayError(false);
  }, [output.asset_id]);

  return (
    <div className="result-box face-swap-output" data-testid="face-swap-output">
      <div className="inline-tags">
        <Badge tone="ok">成片</Badge>
        <span className="mono small">{output.filename}</span>
        <Badge tone="neutral">
          {output.width}×{output.height}
        </Badge>
        <Badge tone="neutral">{output.fps != null ? `${output.fps} fps` : 'fps —'}</Badge>
        <Badge tone="neutral">{output.frame_count != null ? `${output.frame_count} 幀` : '幀數 —'}</Badge>
        <Badge tone={output.has_audio ? 'ok' : 'neutral'}>{output.has_audio ? '保留原聲' : '無音軌'}</Badge>
      </div>
      {loading && <LoadingBlock label="讀取成片…" />}
      {error && <ErrorBlock error={error} title="成片讀取失敗" />}
      {url && (
        <>
          {!playError && (
            <video
              className="face-swap-video"
              data-testid="face-swap-video"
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
            <a
              className="btn btn-primary"
              data-testid="face-swap-download"
              href={url}
              download={output.filename}
            >
              下載成片（{output.filename}）
            </a>
            <span className="cell-sub">
              {(output.size_bytes / 1024 / 1024).toFixed(2)} MB · sha256 <span className="mono small">{output.sha256.slice(0, 12)}…</span>
            </span>
          </ActionRow>
        </>
      )}
      <div className="kv-grid kv-single">
        <Kv k="asset id" v={output.asset_id} mono />
        <Kv k="content type" v={output.content_type} mono />
        <Kv k="duration" v={output.duration_ms != null ? `${(output.duration_ms / 1000).toFixed(2)}s` : '—'} mono />
        <Kv k="sha256" v={<span className="mono small">{output.sha256}</span>} />
      </div>
    </div>
  );
}

function CompareFrame({ entry }: { entry: FaceSwapCompareOut }) {
  const [position, setPosition] = useState(50);
  const source = useAssetUrl(entry.source_asset_id);
  const output = useAssetUrl(entry.output_asset_id);
  return (
    <div className="face-compare-viewer">
      <div className="face-compare-stage">
        {source.loading && <LoadingBlock label="讀取原片幀…" />}
        {source.error && <ErrorBlock error={source.error} title="原片幀讀取失敗" />}
        {source.url && <img className="face-compare-img" src={source.url} alt="原片" />}
        {output.url && (
          <img
            className="face-compare-img face-compare-overlay"
            data-testid="face-compare-output"
            style={{ clipPath: `inset(0 ${100 - position}% 0 0)` }}
            src={output.url}
            alt="成片"
          />
        )}
        <span className="face-compare-tag face-compare-tag-left">原片</span>
        <span className="face-compare-tag face-compare-tag-right">成片</span>
      </div>
      <label className="face-compare-slider-label" htmlFor="face-compare-slider">
        <span>對比滑桿：成片 {position}%</span>
        <input
          id="face-compare-slider"
          data-testid="face-compare-slider"
          type="range"
          min={0}
          max={100}
          value={position}
          aria-label="原片／成片對比滑桿"
          onChange={(event) => setPosition(Number(event.target.value))}
        />
      </label>
      <div className="cell-sub mono">
        frame {entry.frame} · t={entry.t}s · {truncateText(entry.source_filename ?? entry.source_asset_id, 28)}
      </div>
    </div>
  );
}

function CompareSlider({ comparisons }: { comparisons: FaceSwapCompareOut[] }) {
  const [selected, setSelected] = useState(0);
  const index = Math.max(0, Math.min(selected, comparisons.length - 1));
  useEffect(() => {
    if (selected > comparisons.length - 1) setSelected(0);
  }, [comparisons.length, selected]);
  if (comparisons.length === 0) {
    return <EmptyState icon="◫" title="尚無對比幀" description="任務完成後會產生原片／成片對比幀。" />;
  }
  return (
    <div className="face-compare-panel" data-testid="face-compare-panel">
      <div className="inline-tags">
        {comparisons.map((entry, position) => (
          <button
            key={`${entry.frame}-${position}`}
            type="button"
            className={`btn btn-sm${position === index ? ' btn-primary' : ''}`}
            onClick={() => setSelected(position)}
          >
            幀 {entry.frame}
          </button>
        ))}
      </div>
      <CompareFrame key={comparisons[index].frame} entry={comparisons[index]} />
    </div>
  );
}

function QaPanel({ job }: { job: FaceSwapJobOut }) {
  const qa = job.qa;
  if (!qa) return null;
  const face = (qa.metrics?.face ?? null) as Record<string, unknown> | null;
  const identity = (qa.metrics?.identity_similarity ?? null) as Record<string, unknown> | null;
  return (
    <div className="result-box face-swap-qa" data-testid="face-swap-qa">
      <div className="inline-tags">
        <Badge tone={qa.verdict === 'pass' ? 'ok' : 'warn'} dot>
          QA {qa.verdict === 'pass' ? '通過' : '需覆核'}（{qa.verdict}）
        </Badge>
        <Badge tone={qa.status === 'ok' ? 'ok' : 'neutral'}>QA {qa.status}</Badge>
        {qa.face_check && (
          <Badge tone={qa.face_check.available ? 'ok' : 'warn'}>
            臉部 QA {qa.face_check.available ? '已執行' : '僅幾何（partial）'}
          </Badge>
        )}
      </div>
      <div className="kv-grid">
        <Kv k="分辨率一致" v={qa.checks?.resolution_match === true ? '是' : '否'} />
        <Kv k="幀率一致" v={qa.checks?.fps_match === true ? '是' : '否'} />
        <Kv k="幀數一致" v={qa.checks?.frame_count_match === true ? '是' : `否（差 ${String(qa.checks?.frame_count_delta ?? '?')}）`} />
        <Kv k="音軌保留" v={qa.checks?.audio_preserved === false ? '否' : '是'} />
        <Kv k="框內有變化" v={qa.checks?.inside_changed === false ? '否' : qa.checks?.inside_changed === true ? '是' : '未量測'} />
        <Kv k="框外保持" v={qa.checks?.outside_diff_ok === false ? '否（超閾值）' : qa.checks?.outside_diff_ok === true ? '是' : '未量測'} />
        <Kv k="輸出檢到人臉" v={qa.checks?.faces_detected_in_output === false ? '否' : qa.checks?.faces_detected_in_output === true ? '是' : '未量測'} />
        {face && (
          <>
            <Kv k="臉框內差異" v={face.abs_diff_inside_facebox != null ? String(face.abs_diff_inside_facebox) : '—'} mono />
            <Kv k="臉框外差異" v={face.abs_diff_outside_facebox != null ? String(face.abs_diff_outside_facebox) : '—'} mono />
          </>
        )}
        {identity && qa.identity_score != null && (
          <Kv k="身份相似度（clip_vision）" v={String(qa.identity_score)} mono />
        )}
      </div>
      {qa.warnings.length > 0 && (
        <div className="face-swap-warnings">
          {qa.warnings.map((warning, index) => (
            <InfoNote key={index} tone="warn">
              {warning}
            </InfoNote>
          ))}
        </div>
      )}
      <Details summary="完整 QA JSON（metrics／checks／face QA）">
        <JsonBlock value={qa} />
      </Details>
    </div>
  );
}

export function LiveFaceSwapPage({ onNavigate }: PageProps) {
  const [notice, pushNotice] = useNotice();
  const createAction = useAction();
  const cancelAction = useAction();
  const uploadVideoAction = useAction();
  const uploadRefAction = useAction();

  const statusRes = useLiveResource(() => api.getFaceSwapStatus(), []);
  const assetsRes = useLiveResource(() => api.listLibraryAssets({ kind: 'video', limit: 50 }), []);
  const imagesRes = useLiveResource(() => api.listLibraryAssets({ kind: 'image', limit: 50 }), []);
  const historyRes = useLiveResource(() => api.listFaceSwapHistory({ limit: 20 }), []);

  const status: FaceSwapStatusOut | null = statusRes.data;
  const videoAssets = assetsRes.data?.items ?? [];
  const imageAssets = imagesRes.data?.items ?? [];

  /* ── 表單狀態 ─────────────────────────────────────── */
  const [sourceAssetId, setSourceAssetId] = useState('');
  const [mode, setMode] = useState<'refine' | 'swap' | 'character_swap' | 'replace'>('refine');
  const [referenceAssetId, setReferenceAssetId] = useState('');
  const [autoShotSplit, setAutoShotSplit] = useState(true);
  const [cutsText, setCutsText] = useState('');
  const [denoise, setDenoise] = useState(DEFAULT_DENOISE.refine);
  const [steps, setSteps] = useState('8');
  const [seed, setSeed] = useState('42');
  const [canvas, setCanvas] = useState('512');
  const [cropFactor, setCropFactor] = useState('2.5');
  const [feather, setFeather] = useState('24');
  const [maskDilation, setMaskDilation] = useState('24');
  const [faceSelect, setFaceSelect] = useState('largest_face');
  const [faceSelectIndex, setFaceSelectIndex] = useState('0');
  const [prompt, setPrompt] = useState('');
  const [details, setDetails] = useState('');
  const [action, setAction] = useState('');
  const [autoDetails, setAutoDetails] = useState(false);
  const [consent, setConsent] = useState(false);

  const parsedCuts = useMemo(() => parseCutsInput(cutsText), [cutsText]);

  const changeMode = (next: 'refine' | 'swap' | 'character_swap' | 'replace') => {
    setMode(next);
    if (next === 'refine' || next === 'swap') {
      setDenoise(DEFAULT_DENOISE[next]);
      setSteps('8');
    } else if (next === 'character_swap') {
      setSteps('6');
    }
  };

  /* ── 上傳 ─────────────────────────────────────────── */
  const uploadVideoFile = async (file: File | null) => {
    if (!file) return;
    if (file.size > UPLOAD_MAX_BYTES) {
      pushNotice(`檔案過大（${(file.size / 1024 / 1024).toFixed(1)} MB），超過 /library/uploads 預設 25 MB 上限；請先壓縮或切段`);
      return;
    }
    const dataUrl = await readFileAsDataUrl(file);
    const result = await uploadVideoAction.run(() =>
      api.uploadLibraryAsset({
        filename: file.name,
        content_type: file.type || 'video/mp4',
        data_base64: dataUrl,
        tags: ['face-swap-source'],
      }),
    );
    if (result) {
      setSourceAssetId(result.id);
      pushNotice(`已上傳源視頻：${result.filename}（${result.id}）`);
      assetsRes.reload();
    }
  };

  const uploadReferenceFile = async (file: File | null) => {
    if (!file) return;
    if (file.size > UPLOAD_MAX_BYTES) {
      pushNotice(`檔案過大（${(file.size / 1024 / 1024).toFixed(1)} MB），超過 /library/uploads 預設 25 MB 上限`);
      return;
    }
    const dataUrl = await readFileAsDataUrl(file);
    const result = await uploadRefAction.run(() =>
      api.uploadLibraryAsset({
        filename: file.name,
        content_type: file.type || 'image/png',
        data_base64: dataUrl,
        tags: ['face-swap-reference'],
      }),
    );
    if (result) {
      setReferenceAssetId(result.id);
      pushNotice(`已上傳參考臉圖：${result.filename}（${result.id}）`);
      imagesRes.reload();
    }
  };

  /* ── 任務與輪詢 ───────────────────────────────────── */
  const [job, setJob] = useState<FaceSwapJobOut | null>(null);
  const [pollError, setPollError] = useState<Error | null>(null);
  const [pollTick, setPollTick] = useState(0);
  const pollCountRef = useRef(0);

  const running = Boolean(job && !isTerminalStatus(job.status));

  useEffect(() => {
    if (!job || isTerminalStatus(job.status)) return;
    let cancelled = false;
    const timer = window.setTimeout(() => {
      api
        .getFaceSwapJob(job.id)
        .then((next) => {
          if (cancelled) return;
          pollCountRef.current += 1;
          setPollError(null);
          setJob(next);
          if (next.status === 'completed') {
            pushNotice(`換臉完成：${next.id}（${next.shots.length} 鏡，${next.duration_ms != null ? `${(next.duration_ms / 1000).toFixed(1)}s` : '—'}）`);
            historyRes.reload();
          } else if (next.status === 'failed') {
            pushNotice(`換臉失敗：${next.error?.message ?? next.error?.code ?? 'unknown'}`);
            historyRes.reload();
          } else if (next.status === 'cancelled') {
            pushNotice(`換臉任務已取消：${next.id}`);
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

  const canSubmit =
    Boolean(sourceAssetId) &&
    !running &&
    !createAction.pending &&
    consent &&
    parsedCuts.invalid.length === 0 &&
    ((mode !== 'swap' && mode !== 'character_swap') || Boolean(referenceAssetId)) &&
    (mode !== 'character_swap' || Boolean(details.trim() || prompt.trim() || autoDetails)) &&
    mode !== 'replace';

  const submit = async () => {
    if (!sourceAssetId) {
      pushNotice('請先選擇或上傳源視頻');
      return;
    }
    if ((mode === 'swap' || mode === 'character_swap') && !referenceAssetId) {
      pushNotice(mode === 'character_swap' ? '角色替換模式需要上傳或選擇參考臉圖' : '換臉模式需要上傳或選擇參考臉圖');
      return;
    }
    if (mode === 'character_swap' && !details.trim() && !prompt.trim() && !autoDetails) {
      pushNotice('角色替換需要填目標外觀描述（details），或填 prompt／勾選 auto_details');
      return;
    }
    if (parsedCuts.invalid.length > 0) {
      pushNotice(`手動切點格式錯誤：${parsedCuts.invalid.join('、')}`);
      return;
    }
    const baseBody: FaceSwapJobBody = {
      source_video: sourceAssetId,
      mode,
      reference_image: referenceAssetId || null,
      auto_shot_split: autoShotSplit,
      cuts: !autoShotSplit && parsedCuts.cuts.length > 0 ? parsedCuts.cuts : null,
      steps: Math.max(1, Math.min(50, Math.trunc(num(steps, mode === 'character_swap' ? 6 : 8)))),
      seed: Math.max(0, Math.min(4_294_967_295, Math.trunc(num(seed, 42)))),
      consent_confirmed: consent,
      prompt: prompt.trim() ? prompt.trim() : null,
    };
    // FaceRefine-only fields are non-nullable on the backend; omit them for
    // character_swap so server defaults apply (sending null would 422).
    const body: FaceSwapJobBody =
      mode === 'character_swap'
        ? {
            ...baseBody,
            details: details.trim() ? details.trim() : null,
            action: action.trim() ? action.trim() : null,
            auto_details: autoDetails,
          }
        : {
            ...baseBody,
            denoise: num(denoise, mode === 'swap' ? 0.32 : 0.18),
            canvas: num(canvas, 512),
            crop_factor: num(cropFactor, 2.5),
            feather: Math.max(0, Math.min(256, Math.trunc(num(feather, 24)))),
            mask_dilation: Math.max(0, Math.min(256, Math.trunc(num(maskDilation, 24)))),
            face_select: faceSelect,
            face_select_index: Math.max(0, Math.min(15, Math.trunc(num(faceSelectIndex, 0)))),
          };
    pollCountRef.current = 0;
    setPollError(null);
    const result = await createAction.run(() => api.createFaceSwapJob(body));
    if (result) {
      setJob(result);
      pushNotice(`已提交換臉任務：${result.id}（${result.status}）`);
      historyRes.reload();
    }
  };

  const cancelJob = async () => {
    if (!job) return;
    const result = await cancelAction.run(() => api.cancelFaceSwapJob(job.id));
    if (result) {
      setJob(result);
      setPollError(null);
      pushNotice(`已取消換臉任務：${result.id}`);
      historyRes.reload();
    }
  };

  const refreshAll = () => {
    statusRes.reload();
    assetsRes.reload();
    imagesRes.reload();
    historyRes.reload();
  };

  /* ── 狀態衍生值 ───────────────────────────────────── */
  const nodes = status?.resources?.nodes ?? {};
  const nodeKeys = Object.keys(nodes);
  const nodesPresent = nodeKeys.filter((key) => nodes[key]).length;
  const modelDefaults = Object.entries(status?.resources?.models?.defaults ?? {});
  const modelsOk = modelDefaults.filter(([, entry]) => entry.available).length;
  const prereq = status?.prerequisites ?? {};
  const ffmpegReady = Boolean((prereq.ffmpeg as { available?: boolean } | undefined)?.available);
  const helperConfigured = Boolean((prereq.helper_python as { configured?: boolean } | undefined)?.configured);
  const missingNodes = status?.resources?.missing_nodes ?? [];
  const missingModels = status?.resources?.models?.missing_defaults ?? [];

  const progress = job?.progress;
  const progressTone = job?.status === 'failed' ? 'danger' : job?.status === 'completed' ? 'ok' : 'info';
  const progressLabel = progress
    ? `${progress.stage} · 第 ${progress.shot_index ?? 0}/${progress.shot_total ?? 0} 鏡${
        progress.current_shot ? `（${progress.current_shot}）` : ''
      } · ${progress.percent}%`
    : '';

  const shotColumns: Column<FaceSwapJobOut['shots'][number]>[] = [
    {
      key: 'shot',
      header: '鏡頭',
      render: (shot) => (
        <div>
          <div className="cell-strong mono small">{shot.name}</div>
          <div className="cell-sub">
            幀 {shot.start_frame}–{shot.end_frame}（{shot.frame_count} 幀）
          </div>
        </div>
      ),
    },
    { key: 'status', header: '狀態', render: (shot) => <StateBadge state={shot.status} /> },
    {
      key: 'face',
      header: '臉數 / 重繪',
      render: (shot) => (
        <div>
          <div className="mono small">臉 {shot.face_count != null ? shot.face_count : '—'} 張</div>
          <div className="cell-sub">
            {shot.redrawn === true
              ? '已重繪'
              : shot.redrawn === false
                ? '保留原像素（未檢到主體）'
                : '—'}
            {shot.lost_frames ? ` · 丟幀 ${shot.lost_frames}` : ''}
          </div>
        </div>
      ),
    },
    {
      key: 'params',
      header: '參數',
      render: (shot) => {
        const params = shot.params ?? {};
        return (
          <div>
            <div className="mono small">
              denoise {String(params.denoise ?? '—')} · seed {String(params.seed ?? '—')}
            </div>
            <div className="cell-sub">
              {String(params.face_select ?? '—')}#{String(params.face_select_index ?? 0)} · 參考{' '}
              {shot.ref_source === 'self' ? '本人臉 crop' : shot.ref_source === 'uploaded' ? '上傳參考圖' : '—'}
            </div>
          </div>
        );
      },
    },
    {
      key: 'duration',
      header: '耗時 / prompt',
      render: (shot) => (
        <div>
          <div className="mono small">
            {shot.duration_ms != null ? `${(shot.duration_ms / 1000).toFixed(1)}s` : '—'}
          </div>
          <div className="cell-sub mono">{truncateText(shot.comfy_prompt_id ?? '—', 20)}</div>
        </div>
      ),
    },
  ];

  const historyColumns: Column<FaceSwapJobOut>[] = [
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
      key: 'mode',
      header: '模式 / 來源',
      render: (item) => (
        <div>
          <div>{modeLabel(item.mode)}</div>
          <div className="cell-sub">{truncateText(item.source_filename ?? item.source_asset_id ?? '—', 30)}</div>
        </div>
      ),
    },
    {
      key: 'shots',
      header: '鏡頭 / 耗時',
      render: (item) => (
        <div>
          <div className="mono small">{item.shots.length} 鏡</div>
          <div className="cell-sub">
            {item.duration_ms != null ? `${(item.duration_ms / 1000).toFixed(1)}s` : '—'}
          </div>
        </div>
      ),
    },
    {
      key: 'result',
      header: '成片 / QA',
      render: (item) => (
        <div>
          <div className="mono small">{truncateText(item.output?.filename ?? '—', 44)}</div>
          <div className="cell-sub">
            QA {item.qa ? `${item.qa.verdict}（${item.qa.status}）` : '—'}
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
          載入結果
        </button>
      ),
    },
  ];

  return (
    <div className="page">
      <PageHeader
        index={17}
        title={api.mode === 'live' ? '影片換臉 / 換人（Live）' : '影片換臉 / 換人'}
        subtitle="本地 ComfyUI H3 FaceRefine：自動分鏡（PySceneDetect）→ 逐鏡裁臉／H3 img2img 重繪／羽化回貼 → 保留原聲拼接 → QA；修臉（本人）／換臉（參考臉圖），換人預留 501。"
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
        title="ComfyUI 與 H3 FaceRefine 節點狀態"
        subtitle="GET /api/v1/face-swap/status（ComfyUI /system_stats + /object_info 節點與模型檢查、本地 ffmpeg／Python 前置）"
        actions={
          <button type="button" className="btn btn-sm" onClick={statusRes.reload} disabled={statusRes.loading}>
            {statusRes.loading ? '檢查中…' : '重新整理狀態'}
          </button>
        }
      >
        {statusRes.loading && !status && <LoadingBlock label="檢查 ComfyUI 與節點中…" />}
        {statusRes.error && <ErrorBlock error={statusRes.error} onRetry={statusRes.reload} title="換臉狀態讀取失敗" />}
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
              <Badge tone={status.modes?.refine?.available ? 'ok' : 'warn'}>
                修臉 {status.modes?.refine?.available ? '可用' : '不可用'}
              </Badge>
              <Badge tone={status.modes?.swap?.available ? 'ok' : 'warn'}>
                換臉 {status.modes?.swap?.available ? '可用' : '不可用'}
              </Badge>
              {status.modes?.character_swap && (
                <Badge tone={status.modes.character_swap.available ? 'ok' : 'warn'}>
                  角色替換 {status.modes.character_swap.available ? '可用' : '不可用'}
                </Badge>
              )}
              <Badge tone="neutral">換人 即將上線（501）</Badge>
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
            {!status.modes?.refine?.available && (status.modes?.refine?.reasons ?? []).length > 0 && (
              <InfoNote tone="warn">修臉不可用：{(status.modes.refine.reasons ?? []).join('；')}</InfoNote>
            )}
            {!status.modes?.swap?.available && (status.modes.swap?.reasons ?? []).length > 0 && (
              <InfoNote tone="warn">換臉不可用：{(status.modes.swap.reasons ?? []).join('；')}</InfoNote>
            )}
            {status.modes?.character_swap && !status.modes.character_swap.available && (status.modes.character_swap.reasons ?? []).length > 0 && (
              <InfoNote tone="warn">角色替換不可用：{(status.modes.character_swap.reasons ?? []).join('；')}</InfoNote>
            )}
            <div className="stat-grid stat-grid-4">
              <StatTile
                label="ComfyUI"
                value={status.available ? '可用' : '不可用'}
                hint={status.error ? String(status.error.code) : '127.0.0.1:8188（可設 TELA_COMFYUI_BASE_URL）'}
                tone={status.available ? 'ok' : 'danger'}
                icon="◈"
              />
              <StatTile
                label="H3 FaceRefine 節點"
                value={`${nodesPresent}/${nodeKeys.length}`}
                hint="H3FaceTrackCrop／H3FaceStitch／VHS／H3 取樣鏈"
                tone={nodeKeys.length > 0 && nodesPresent === nodeKeys.length ? 'ok' : 'warn'}
                icon="▣"
              />
              <StatTile
                label="預設模型"
                value={`${modelsOk}/${modelDefaults.length}`}
                hint={
                  missingModels.length > 0
                    ? `缺：${missingModels.map((item) => item.key).join('、')}`
                    : 'ref2va UNET＋turbo LoRA＋Qwen3-VL＋VAE＋face_yolov8m'
                }
                tone={modelDefaults.length > 0 && modelsOk === modelDefaults.length ? 'ok' : 'warn'}
                icon="✦"
              />
              <StatTile
                label="本地工具"
                value={`${ffmpegReady ? 'ffmpeg' : '缺 ffmpeg'} / ${helperConfigured ? 'Python' : '未設 Python'}`}
                hint="TELA_FACE_SWAP_PYTHON 供 PySceneDetect 分鏡與臉部 QA"
                tone={ffmpegReady && helperConfigured ? 'ok' : 'warn'}
                icon="⚙"
              />
            </div>
            <Details summary="節點／模型／環境細節">
              <div className="kv-grid">
                <Kv k="缺少節點" v={missingNodes.length ? missingNodes.join('、') : '無'} />
                <Kv k="缺少模型" v={missingModels.length ? missingModels.map((item) => item.name).join('、') : '無'} />
                <Kv k="ffmpeg" v={String((prereq.ffmpeg as { path?: string } | undefined)?.path ?? '—')} mono />
                <Kv k="ffprobe" v={String((prereq.ffprobe as { path?: string } | undefined)?.path ?? '—')} mono />
                <Kv
                  k="helper Python"
                  v={
                    helperConfigured
                      ? String((prereq.helper_python as { path?: string } | undefined)?.path ?? 'configured')
                      : '未配置（TELA_FACE_SWAP_PYTHON）'
                  }
                  mono
                />
                <Kv k="換人模式" v={status.modes?.replace?.reason ?? '預留 501'} />
              </div>
            </Details>
          </>
        )}
      </Panel>

      <div className="grid-2 grid-editor">
        <Panel
          title="換臉任務設定"
          subtitle="POST /api/v1/face-swap/jobs（源視頻＝library_asset id；參考臉圖可選／換臉必填；提交後背景逐鏡串行渲染）"
        >
          <div className="live-form-grid">
            <label className="live-form-field live-form-wide" htmlFor="face-swap-source">
              <span>源視頻（library_asset id）</span>
              <select
                id="face-swap-source"
                className="input"
                value={sourceAssetId}
                onChange={(event) => setSourceAssetId(event.target.value)}
                disabled={assetsRes.loading && videoAssets.length === 0}
              >
                <option value="">{videoAssets.length === 0 ? '（尚無視頻；請先在下方上傳）' : '請選擇源視頻…'}</option>
                {sourceAssetId && !videoAssets.some((item) => item.id === sourceAssetId) && (
                  <option value={sourceAssetId}>{sourceAssetId}</option>
                )}
                {videoAssets.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.filename}（{item.id}）
                  </option>
                ))}
              </select>
            </label>
            <label className="live-form-field" htmlFor="face-swap-video-upload">
              <span>上傳本地視頻（FileReader → /library/uploads；≤25 MB）</span>
              <input
                id="face-swap-video-upload"
                className="input"
                type="file"
                accept="video/*"
                disabled={uploadVideoAction.pending}
                onChange={(event) => {
                  const file = event.target.files?.[0] ?? null;
                  void uploadVideoFile(file);
                  event.target.value = '';
                }}
              />
            </label>
          </div>
          {assetsRes.error && <ErrorBlock error={assetsRes.error} title="視頻資產清單讀取失敗" onRetry={assetsRes.reload} />}
          {uploadVideoAction.pending && <LoadingBlock label="上傳源視頻中…" />}
          {uploadVideoAction.error && <ErrorBlock error={uploadVideoAction.error} title="源視頻上傳失敗" />}

          <div className="live-form-grid">
            <label className="live-form-field" htmlFor="face-swap-mode">
              <span>模式</span>
              <select
                id="face-swap-mode"
                className="input"
                value={mode}
                onChange={(event) => changeMode(event.target.value as 'refine' | 'swap' | 'character_swap' | 'replace')}
              >
                <option value="refine">修臉（refine：保留本人身份，denoise 0.15–0.20）</option>
                <option value="swap">換臉（swap：換成參考臉身份，denoise 0.30–0.36）</option>
                <option value="character_swap">角色替換（character_swap：官方 H3 character-swap v1.1 guide-latent，17n+5 幀）</option>
                <option value="replace" disabled>
                  換人（replace：即將上線，預留 501）
                </option>
              </select>
            </label>
            <label className="live-form-field" htmlFor="face-swap-reference">
              <span>
                參考臉圖{ mode === 'swap' || mode === 'character_swap' ? '（必填）' : '（修臉選填；留空＝本人臉 crop）'}
              </span>
              <select
                id="face-swap-reference"
                className="input"
                value={referenceAssetId}
                onChange={(event) => setReferenceAssetId(event.target.value)}
                disabled={imagesRes.loading && imageAssets.length === 0}
              >
                <option value="">
                  {mode === 'swap' || mode === 'character_swap' ? '請選擇參考臉圖…' : '（不使用，取本人臉 crop）'}
                </option>
                {referenceAssetId && !imageAssets.some((item) => item.id === referenceAssetId) && (
                  <option value={referenceAssetId}>{referenceAssetId}</option>
                )}
                {imageAssets.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.filename}（{item.id}）
                  </option>
                ))}
              </select>
            </label>
            <label className="live-form-field" htmlFor="face-swap-ref-upload">
              <span>上傳參考臉圖</span>
              <input
                id="face-swap-ref-upload"
                className="input"
                type="file"
                accept="image/*"
                disabled={uploadRefAction.pending}
                onChange={(event) => {
                  const file = event.target.files?.[0] ?? null;
                  void uploadReferenceFile(file);
                  event.target.value = '';
                }}
              />
            </label>
          </div>
          {imagesRes.error && <ErrorBlock error={imagesRes.error} title="圖片資產清單讀取失敗" onRetry={imagesRes.reload} />}
          {uploadRefAction.pending && <LoadingBlock label="上傳參考臉圖中…" />}
          {uploadRefAction.error && <ErrorBlock error={uploadRefAction.error} title="參考臉圖上傳失敗" />}
          {(mode === 'swap' || mode === 'character_swap') && !referenceAssetId && (
            <InfoNote tone="warn">
              {mode === 'character_swap' ? '角色替換模式需要參考臉圖' : '換臉模式需要參考臉圖'}（可選現有 image 資產或上傳本地圖片）。
            </InfoNote>
          )}
          {mode === 'character_swap' && (
            <div className="result-box">
              <label className="live-form-field live-form-wide" htmlFor="face-swap-details">
                <span>目標外觀描述 details（官方 body_swap `{'{details}'}`：頭到腳、以性別／主體類型開頭的英文逗號列）</span>
                <textarea
                  id="face-swap-details"
                  className="input"
                  rows={3}
                  value={details}
                  onChange={(event) => setDetails(event.target.value)}
                  placeholder="young east asian man, short tousled black hair, fair skin, beige jacket over white t-shirt"
                />
              </label>
              <div className="live-form-grid live-form-single">
                <label className="live-form-field live-form-wide" htmlFor="face-swap-action">
                  <span>動作／時間線描述 action（`{'{action}'}`；留空時按 cuts／shots 自動生成 2 鏡時間線句）</span>
                  <input
                    id="face-swap-action"
                    className="input"
                    value={action}
                    onChange={(event) => setAction(event.target.value)}
                    placeholder="例：two static shots; <Subject 1> looks down, then smiles at the camera"
                  />
                </label>
              </div>
              <label className="field-check image-check" htmlFor="face-swap-auto-details">
                <input
                  id="face-swap-auto-details"
                  type="checkbox"
                  checked={autoDetails}
                  onChange={(event) => setAutoDetails(event.target.checked)}
                />
                <strong>auto_details</strong>（用官方 TextGenerateV2 由參考圖自動寫 details；需 prompt CLIP 模型與 TextGenerateV2 節點）
              </label>
              <InfoNote tone="info">
                character_swap 用 17n+5 幀對齊、預設保留源片解析度、6 步 Pika Turbo sigmas；FaceRefine 的 denoise／canvas／crop_factor 等欄位不適用（提交時忽略）。
              </InfoNote>
            </div>
          )}

          <div className="result-box">
            <label className="field-check image-check" htmlFor="face-swap-auto-split">
              <input
                id="face-swap-auto-split"
                type="checkbox"
                checked={autoShotSplit}
                onChange={(event) => setAutoShotSplit(event.target.checked)}
              />
              <strong>自動分鏡</strong>（PySceneDetect ContentDetector；無切點／單鏡也可整段）
            </label>
            <div className="live-form-grid live-form-single">
              <label className="live-form-field live-form-wide" htmlFor="face-swap-cuts">
                <span>手動切點（關閉自動分鏡時使用；逗號／空白分隔的幀號，例：64）</span>
                <input
                  id="face-swap-cuts"
                  className="input"
                  value={cutsText}
                  onChange={(event) => setCutsText(event.target.value)}
                  disabled={autoShotSplit}
                  placeholder="例：64 或 64, 128"
                />
              </label>
            </div>
            <div className="inline-tags" data-testid="face-swap-cuts-list">
              {autoShotSplit ? (
                <Badge tone="info">自動分鏡：提交後由 PySceneDetect 偵測切點</Badge>
              ) : parsedCuts.cuts.length > 0 ? (
                parsedCuts.cuts.map((cut) => (
                  <Badge key={cut} tone="ok">
                    切點 幀 {cut}
                  </Badge>
                ))
              ) : (
                <Badge tone="neutral">無手動切點：整段視為 1 鏡</Badge>
              )}
            </div>
            {parsedCuts.invalid.length > 0 && (
              <InfoNote tone="warn">無法解析的切點：{parsedCuts.invalid.join('、')}</InfoNote>
            )}
          </div>

          <div className="live-form-grid live-form-4">
            <label className="live-form-field" htmlFor="face-swap-denoise">
              <span>Denoise（基線 {mode === 'swap' ? '0.30–0.36' : '0.15–0.20'}）</span>
              <input
                id="face-swap-denoise"
                className="input"
                type="number"
                min={0.05}
                max={0.95}
                step={0.01}
                value={denoise}
                onChange={(event) => setDenoise(event.target.value)}
              />
            </label>
            <label className="live-form-field" htmlFor="face-swap-steps">
              <span>Steps</span>
              <input
                id="face-swap-steps"
                className="input"
                type="number"
                min={1}
                max={50}
                value={steps}
                onChange={(event) => setSteps(event.target.value)}
              />
            </label>
            <label className="live-form-field" htmlFor="face-swap-seed">
              <span>Seed（0–2^32−1；每鏡 +index）</span>
              <input
                id="face-swap-seed"
                className="input"
                type="number"
                min={0}
                max={4294967295}
                value={seed}
                onChange={(event) => setSeed(event.target.value)}
              />
            </label>
            <label className="live-form-field" htmlFor="face-swap-canvas">
              <span>畫布 canvas</span>
              <select id="face-swap-canvas" className="input" value={canvas} onChange={(event) => setCanvas(event.target.value)}>
                <option value="512">512×512（省顯存，實測 163s／105 幀）</option>
                <option value="768">768×768（更清晰，顯存 ×2.25）</option>
              </select>
            </label>
          </div>

          <div className="live-form-grid live-form-4">
            <label className="live-form-field" htmlFor="face-swap-crop-factor">
              <span>crop_factor（臉高倍數）</span>
              <input
                id="face-swap-crop-factor"
                className="input"
                type="number"
                min={1.2}
                max={8}
                step={0.1}
                value={cropFactor}
                onChange={(event) => setCropFactor(event.target.value)}
              />
            </label>
            <label className="live-form-field" htmlFor="face-swap-feather">
              <span>feather（羽化，源像素）</span>
              <input
                id="face-swap-feather"
                className="input"
                type="number"
                min={0}
                max={256}
                value={feather}
                onChange={(event) => setFeather(event.target.value)}
              />
            </label>
            <label className="live-form-field" htmlFor="face-swap-mask-dilation">
              <span>mask_dilation</span>
              <input
                id="face-swap-mask-dilation"
                className="input"
                type="number"
                min={0}
                max={256}
                value={maskDilation}
                onChange={(event) => setMaskDilation(event.target.value)}
              />
            </label>
            <label className="live-form-field" htmlFor="face-swap-face-select">
              <span>多臉選擇（select）</span>
              <select
                id="face-swap-face-select"
                className="input"
                value={faceSelect}
                onChange={(event) => setFaceSelect(event.target.value)}
              >
                <option value="largest_face">largest_face（最大臉）</option>
                <option value="smallest_face">smallest_face</option>
                <option value="centre_most">centre_most</option>
                <option value="left_most">left_most</option>
                <option value="right_most">right_most</option>
                <option value="top_most">top_most</option>
                <option value="bottom_most">bottom_most</option>
                <option value="detector_score">detector_score</option>
              </select>
            </label>
            <label className="live-form-field" htmlFor="face-swap-face-index">
              <span>select_index（第 N 張）</span>
              <input
                id="face-swap-face-index"
                className="input"
                type="number"
                min={0}
                max={15}
                value={faceSelectIndex}
                onChange={(event) => setFaceSelectIndex(event.target.value)}
              />
            </label>
          </div>

          <Details summary={mode === 'character_swap' ? '進階：自訂 body_swap 提示詞（留空＝由 details 生成）' : '進階：自訂提示詞（留空＝內建 FaceRefine 提示詞）'}>
            <label className="live-form-field live-form-wide" htmlFor="face-swap-prompt">
              <span>H3 提示詞（prompt）</span>
              <textarea
                id="face-swap-prompt"
                className="editor-area"
                rows={4}
                value={prompt}
                onChange={(event) => setPrompt(event.target.value)}
                placeholder={
                  mode === 'character_swap'
                    ? '留空由 details 套用官方 body_swap 模板（subject_definitions / summary / detailed_description…）'
                    : '留空使用內建 prompt（subject_definitions / detailed_description…）'
                }
              />
            </label>
          </Details>

          <div className="result-box">
            <label className="field-check image-check" htmlFor="face-swap-consent">
              <input
                id="face-swap-consent"
                type="checkbox"
                checked={consent}
                onChange={(event) => setConsent(event.target.checked)}
              />
              <strong>素材授權確認</strong>：我確認源視頻與參考臉圖為自有或已授權素材，不用於未授權真人換臉或誤導性內容。
            </label>
            <div className="field-hint">
              換人（person_replace）為預留接口（501）；SwapStudio 無 LICENSE、insightface 非商用（本頁用 clip_vision 路徑／不啟用 insightface），詳見 docs/VIDEO_FACE_SWAP.md。
            </div>
          </div>

          <ActionRow>
            <button type="button" className="btn btn-primary" onClick={submit} disabled={!canSubmit}>
              {createAction.pending ? '提交中…' : running ? '換臉任務執行中…' : '提交換臉任務'}
            </button>
            <button type="button" className="btn" onClick={refreshAll} disabled={createAction.pending || running}>
              重新整理
            </button>
            <span className="cell-sub">
              {job?.id ? `目前任務：${job.id}` : '提交後由背景單工佇列逐鏡串行呼叫 ComfyUI（可取消）'}
            </span>
          </ActionRow>
          {!consent && <div className="field-hint">請先勾選素材授權確認。</div>}
          {createAction.error && <ErrorBlock error={createAction.error} title="提交換臉任務失敗" />}
        </Panel>

        <Panel
          title="任務進度與結果"
          subtitle="GET /api/v1/face-swap/jobs/{id}（分鏡數／當前鏡／百分比／取消）；完成後顯示成片、對比滑桿、逐鏡參數與 QA"
          actions={
            job && (
              <>
                {running && (
                  <button type="button" className="btn btn-sm" onClick={cancelJob} disabled={cancelAction.pending}>
                    {cancelAction.pending ? '取消中…' : '取消任務'}
                  </button>
                )}
                <button type="button" className="btn btn-sm" onClick={() => setJob(null)}>
                  清除目前結果
                </button>
              </>
            )
          }
        >
          {!job && (
            <EmptyState
              icon="◉"
              title="尚未提交換臉任務"
              description="左側選擇源視頻、模式（修臉／換臉）、參考臉圖與參數，勾選授權確認後提交。任務每 1.2 秒輪詢進度，完成後可看對比滑桿、逐鏡結果與 QA。"
            />
          )}
          {createAction.pending && <LoadingBlock label="提交換臉任務…" />}
          {job && (
            <div data-testid="face-swap-progress">
              <div className="inline-tags">
                <StateBadge state={job.status} />
                <span className="mono small">{job.id}</span>
                <Badge tone="info">{modeLabel(job.mode)}</Badge>
                <Badge tone="neutral">來源 {job.source_filename ?? job.source_asset_id ?? '—'}</Badge>
                <Badge tone="neutral">
                  參考 {job.reference_source === 'self' ? '本人臉 crop' : job.reference_source === 'uploaded' ? '上傳參考圖' : '—'}
                </Badge>
                {job.cuts.length > 0 && <Badge tone="neutral">切點 {job.cuts.join(', ')}</Badge>}
                {job.cuts_method && <Badge tone="neutral">{job.cuts_method}</Badge>}
              </div>
              <Progress
                value={progress?.percent ?? 0}
                tone={progressTone}
                label={progressLabel}
              />
              {progress?.message && <div className="cell-sub">{progress.message}</div>}
              {progress?.current_shot && (
                <div className="cell-sub mono">
                  當前鏡頭：{progress.current_shot}
                  {progress.current_shot_range ? ` · 幀 ${progress.current_shot_range}` : ''}
                  {progress.current_shot_frames ? `（${progress.current_shot_frames} 幀）` : ''}
                </div>
              )}
              {cancelAction.error && <ErrorBlock error={cancelAction.error} title="取消任務失敗" />}
              {pollError && (
                <>
                  <ErrorBlock error={pollError} title="輪詢任務狀態失敗" />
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
                  {job.error?.code ?? 'cancelled'}：{job.error?.message ?? 'Cancelled by user'}
                </InfoNote>
              )}

              {job.shots.length > 0 && (
                <div data-testid="face-swap-shots">
                  <div className="field-hint">逐鏡結果（共 {job.shots.length} 鏡）</div>
                  <Table
                    columns={shotColumns}
                    rows={job.shots}
                    rowKey={(row) => row.name}
                    emptyText="尚未分鏡"
                    dense
                  />
                </div>
              )}

              {job.status === 'completed' && job.output && (
                <>
                  <div className="field-hint">成片（原分辨率／幀率／原聲）</div>
                  <OutputVideoPanel output={job.output} />
                  <div className="field-hint">原片 vs 成片對比</div>
                  <CompareSlider comparisons={job.comparisons} />
                  <QaPanel job={job} />
                  <Details summary="完整任務 JSON（params／shots／result）">
                    <JsonBlock value={job} maxHeight={360} />
                  </Details>
                </>
              )}
            </div>
          )}
        </Panel>
      </div>

      <Panel
        title="換臉歷史（最近結果）"
        subtitle="GET /api/v1/face-swap/history?limit=20"
        actions={
          <button type="button" className="btn btn-sm" onClick={historyRes.reload} disabled={historyRes.loading}>
            {historyRes.loading ? '載入中…' : '重新整理歷史'}
          </button>
        }
      >
        {historyRes.loading && !historyRes.data && <LoadingBlock label="載入換臉歷史…" />}
        {historyRes.error && <ErrorBlock error={historyRes.error} onRetry={historyRes.reload} title="換臉歷史讀取失敗" />}
        {historyRes.data && (
          <Table
            columns={historyColumns}
            rows={historyRes.data.jobs}
            rowKey={(row) => row.id}
            emptyText="目前沒有換臉紀錄"
          />
        )}
      </Panel>
    </div>
  );
}
