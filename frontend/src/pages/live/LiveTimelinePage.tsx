import { useEffect, useState } from 'react';
import {
  ActionRow,
  Badge,
  EmptyState,
  InfoNote,
  PageHeader,
  Panel,
  StateBadge,
  StatTile,
  Table,
  type Column,
} from '../../components/ui';
import { BackendPendingNote, ErrorBlock, LoadingBlock } from '../../components/LiveStates';
import { Details, EpisodeSelect, JsonBlock, Kv } from '../../components/LiveHelpers';
import { ClipPlayer } from '../../components/ClipPlayer';
import { ApiError, api, artifactContentUrl } from '../../lib/api';
import type {
  ArtifactOut,
  AssembleOut,
  BackendTrackType,
  ClipEditOut,
  CutOut,
  DeliverOut,
  DialogueCheckOut,
  ImpactOut,
  ResolveExportOut,
  SubtitlesOut,
  TrackRefOut,
} from '../../lib/backendTypes';
import { formatTimestamp, parseLines, prettyJson, truncateText } from '../../lib/format';
import type { PageProps } from '../../lib/nav';
import { getSelectedEpisodeId, setSelectedEpisodeId } from '../../lib/selection';
import { pickEpisodeId, useEpisodeOptions } from '../../lib/useEpisodes';
import { useAction, useLiveResource, usePrincipal } from '../../lib/useLive';
import { NoticeBar, useNotice } from '../../lib/useNotice';

const TRACK_TYPES: BackendTrackType[] = ['native', 'dialogue', 'music', 'sfx'];

function clipFrames(edit: ClipEditOut | undefined, fallback: number): number {
  const total = edit?.total_frames ?? fallback;
  return Math.max(1, total - (edit?.trim_head_frames ?? 0) - (edit?.trim_tail_frames ?? 0));
}

function trackInput(track: TrackRefOut) {
  return {
    type: track.type,
    asset_id: track.asset_id,
    version: track.version,
    ...(track.path ? { path: track.path } : {}),
    ...(track.meta && Object.keys(track.meta).length > 0 ? { meta: track.meta } : {}),
  };
}

export function LiveTimelinePage({ onNavigate }: PageProps) {
  const episodeState = useEpisodeOptions();
  const [episodeId, setEpisodeId] = useState<string | null>(() => getSelectedEpisodeId());
  const [notice, pushNotice] = useNotice();
  const action = useAction();
  const artifactDeleteAction = useAction();
  const principalState = usePrincipal();
  const isAdmin = principalState.isAdmin;
  const canDeleteArtifact = principalState.hasScope('produce');
  const [lastOp, setLastOp] = useState<string | null>(null);

  useEffect(() => {
    if (episodeState.options.length === 0) return;
    const next = pickEpisodeId(episodeState.options, episodeId);
    if (next && next !== episodeId) {
      setEpisodeId(next);
      setSelectedEpisodeId(next);
    }
  }, [episodeState.options, episodeId]);

  const selectEpisode = (value: string | null) => {
    setEpisodeId(value);
    setSelectedEpisodeId(value);
    setSelectedCutId(null);
    setSelectedClipIndex(0);
    setImpact(null);
    setAssembleResult(null);
    setSubtitlesResult(null);
    setDialogueResult(null);
    setDeliverResult(null);
    setExportResult(null);
    setArtifactPreview(null);
    setArtifactMeta(null);
    setConfirmDeleteArtifactId(null);
  };

  const cutsRes = useLiveResource(
    () => (episodeId ? api.listCuts(episodeId) : Promise.resolve(null)),
    [episodeId],
    Boolean(episodeId),
  );
  const tracksRes = useLiveResource(
    () => (episodeId ? api.getEpisodeTracks(episodeId) : Promise.resolve(null)),
    [episodeId],
    Boolean(episodeId),
  );
  const auditRes = useLiveResource(
    () => (episodeId ? api.getEpisodeAuditReport(episodeId) : Promise.resolve(null)),
    [episodeId],
    Boolean(episodeId),
  );

  const [selectedCutId, setSelectedCutId] = useState<string | null>(null);
  const [selectedClipIndex, setSelectedClipIndex] = useState(0);

  useEffect(() => {
    const data = cutsRes.data;
    if (!data) return;
    if (selectedCutId && data.cuts.some((cut) => cut.id === selectedCutId)) return;
    setSelectedCutId(data.latest_cut_id ?? data.latest_frozen_id ?? data.cuts[data.cuts.length - 1]?.id ?? null);
  }, [cutsRes.data, selectedCutId]);

  const selectedCut: CutOut | null = cutsRes.data?.cuts.find((cut) => cut.id === selectedCutId) ?? null;
  const selectedClip = selectedCut?.render_ids[selectedClipIndex] ?? null;
  const episode = episodeState.options.find((option) => option.id === episodeId) ?? null;

  /* ── 新建 cut 表單 ─────────────────────────────────────── */
  const [showCreateCut, setShowCreateCut] = useState(false);
  const [newCutRenderIds, setNewCutRenderIds] = useState('');
  const [newCutNote, setNewCutNote] = useState('');

  useEffect(() => {
    if (selectedCut) setNewCutRenderIds(selectedCut.render_ids.join('\n'));
  }, [selectedCut?.id]);

  /* ── 片段編輯草稿 ─────────────────────────────────────── */
  const [clipDraft, setClipDraft] = useState({
    trimHead: '0',
    trimTail: '0',
    fadeIn: '0',
    fadeOut: '0',
    volumeDb: '0',
    totalFrames: '',
  });

  useEffect(() => {
    if (!selectedCut || !selectedClip) return;
    const edit = selectedCut.timeline?.clips?.[selectedClip];
    setClipDraft({
      trimHead: String(edit?.trim_head_frames ?? 0),
      trimTail: String(edit?.trim_tail_frames ?? 0),
      fadeIn: String(edit?.fade_in_frames ?? 0),
      fadeOut: String(edit?.fade_out_frames ?? 0),
      volumeDb: String(edit?.volume_db ?? 0),
      totalFrames: edit?.total_frames !== undefined && edit?.total_frames !== null ? String(edit.total_frames) : '',
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedCut?.id, selectedCut?.version, selectedClipIndex, selectedClip]);

  const [approveNote, setApproveNote] = useState('');
  const [deliverNote, setDeliverNote] = useState('');

  /* ── 音軌表單 ─────────────────────────────────────────── */
  const [newTrackType, setNewTrackType] = useState<BackendTrackType>('music');
  const [newTrackAsset, setNewTrackAsset] = useState('');
  const [newTrackVersion, setNewTrackVersion] = useState('1');

  /* ── 變更影響預覽表單 ─────────────────────────────────── */
  const [impactChangeType, setImpactChangeType] = useState<'render' | 'first_frame' | 'track'>('render');
  const [impactTarget, setImpactTarget] = useState('');
  const [impactTrackType, setImpactTrackType] = useState<BackendTrackType>('music');
  const [impactAssetId, setImpactAssetId] = useState('');
  const [impact, setImpact] = useState<ImpactOut | null>(null);

  /* ── 後期／交付選項與結果 ─────────────────────────────── */
  const [assembleExecute, setAssembleExecute] = useState(false);
  const [assembleResult, setAssembleResult] = useState<AssembleOut | null>(null);
  const [subtitleOrientation, setSubtitleOrientation] = useState<'landscape' | 'portrait'>('landscape');
  const [subtitleSnap, setSubtitleSnap] = useState(false);
  const [subtitlesResult, setSubtitlesResult] = useState<SubtitlesOut | null>(null);
  const [dialogueRecord, setDialogueRecord] = useState(true);
  const [dialogueResult, setDialogueResult] = useState<DialogueCheckOut | null>(null);
  const [deliverResult, setDeliverResult] = useState<DeliverOut | null>(null);
  const [exportFormat, setExportFormat] = useState<'fcpxml' | 'edl'>('fcpxml');
  const [exportForce, setExportForce] = useState(false);
  const [exportResult, setExportResult] = useState<ResolveExportOut | null>(null);

  /* ── artifacts ────────────────────────────────────────── */
  const [artifactKind, setArtifactKind] = useState('');
  const artifactsRes = useLiveResource(
    () => (episodeId ? api.listArtifacts(episodeId, artifactKind.trim() || undefined) : Promise.resolve(null)),
    [episodeId, artifactKind],
    Boolean(episodeId),
  );
  const [artifactPreview, setArtifactPreview] = useState<{ id: string; text: string } | null>(null);
  const [artifactMeta, setArtifactMeta] = useState<ArtifactOut | null>(null);
  const [confirmDeleteArtifactId, setConfirmDeleteArtifactId] = useState<string | null>(null);

  const busy = action.pending;

  /* ── 動作 ─────────────────────────────────────────────── */

  const createCut = async () => {
    if (!episodeId) return;
    const renderIds = parseLines(newCutRenderIds);
    const created = await action.run(() =>
      api.createCut(episodeId, { render_ids: renderIds, note: newCutNote.trim() || null }),
    );
    if (created) {
      setLastOp(`POST /episodes/${episodeId}/cuts → ${created.id} v${created.version}`);
      pushNotice(`已建立 cut ${created.id}（v${created.version}，${created.render_ids.length} 片段；舊版保留）`);
      setSelectedCutId(created.id);
      setSelectedClipIndex(0);
      cutsRes.reload();
    }
  };

  const saveClipEdit = async () => {
    if (!selectedCut || !selectedClip) return;
    const clip = {
      render_id: selectedClip,
      trim_head_frames: Math.max(0, Math.round(Number(clipDraft.trimHead) || 0)),
      trim_tail_frames: Math.max(0, Math.round(Number(clipDraft.trimTail) || 0)),
      fade_in_frames: Math.max(0, Math.round(Number(clipDraft.fadeIn) || 0)),
      fade_out_frames: Math.max(0, Math.round(Number(clipDraft.fadeOut) || 0)),
      volume_db: Number(clipDraft.volumeDb) || 0,
      ...(clipDraft.totalFrames.trim() ? { total_frames: Math.max(1, Math.round(Number(clipDraft.totalFrames) || 1)) } : {}),
    };
    const updated = await action.run(() =>
      api.patchCut(selectedCut.id, { expected_version: selectedCut.version, clips: [clip] }),
    );
    if (updated) {
      setLastOp(`PATCH /cuts/${updated.id} → v${updated.version}`);
      pushNotice(`已儲存片段 ${selectedClip} 的 trim／fade（cut v${updated.version}；舊版保留）`);
      cutsRes.reload();
    }
  };

  const moveClip = async (dir: -1 | 1) => {
    if (!selectedCut || !selectedClip) return;
    const targetIndex = selectedClipIndex + dir;
    if (targetIndex < 0 || targetIndex >= selectedCut.render_ids.length) return;
    const next = [...selectedCut.render_ids];
    [next[selectedClipIndex], next[targetIndex]] = [next[targetIndex], next[selectedClipIndex]];
    const updated = await action.run(() =>
      api.patchCut(selectedCut.id, { expected_version: selectedCut.version, render_ids: next }),
    );
    if (updated) {
      setSelectedClipIndex(targetIndex);
      setLastOp(`PATCH /cuts/${updated.id} render_ids（排序）→ v${updated.version}`);
      pushNotice(`已${dir < 0 ? '上移' : '下移'} ${selectedClip}（新 cut 版本 v${updated.version}；已凍結 cut 需重新 approve）`);
      cutsRes.reload();
    }
  };

  const approveCut = async () => {
    if (!selectedCut) return;
    const approved = await action.run(() =>
      api.approveCut(selectedCut.id, {
        expected_version: selectedCut.version,
        note: approveNote.trim() || null,
      }),
    );
    if (approved) {
      setLastOp(`POST /cuts/${approved.id}/approve → ${approved.status} v${approved.version}`);
      pushNotice(`已凍結選片集 ${approved.id}（v${approved.version}，approved_by ${approved.approved_by ?? '—'}）`);
      setApproveNote('');
      cutsRes.reload();
      tracksRes.reload();
      auditRes.reload();
    }
  };

  const runImpact = async () => {
    if (!selectedCut) return;
    const body =
      impactChangeType === 'track'
        ? {
            change_type: 'track' as const,
            track_type: impactTrackType,
            asset_id: impactAssetId.trim() || null,
          }
        : {
            change_type: impactChangeType,
            id: impactTarget.trim() || null,
            render_id: impactTarget.trim() || null,
          };
    const result = await action.run(() => api.impactCut(selectedCut.id, body));
    if (result) {
      setImpact(result);
      setLastOp(`POST /cuts/${result.cut_id}/impact（${result.change_type}）→ dry_run`);
      pushNotice(`變更影響預覽完成（乾跑）：${result.summary.clips} 片段／${result.summary.audio} 音軌／${result.summary.subtitles} 字幕受影響`);
    }
  };

  const addTrack = async () => {
    if (!episodeId || !tracksRes.data) return;
    const current = tracksRes.data;
    const next = [
      ...current.tracks.filter((track) => track.type !== newTrackType).map(trackInput),
      { type: newTrackType, asset_id: newTrackAsset.trim(), version: newTrackVersion.trim() || 1 },
    ];
    const updated = await action.run(() =>
      api.patchEpisodeTracks(episodeId, { expected_version: current.version, tracks: next }),
    );
    if (updated) {
      setLastOp(`PATCH /episodes/${episodeId}/tracks → v${updated.version}`);
      pushNotice(
        `已更新 tracks（v${updated.version}）；stale cuts ${updated.stale_cuts?.length ?? 0}、updated drafts ${updated.updated_drafts?.length ?? 0}`,
      );
      setNewTrackAsset('');
      tracksRes.reload();
      cutsRes.reload();
    }
  };

  const removeTrack = async (type: BackendTrackType) => {
    if (!episodeId || !tracksRes.data) return;
    const current = tracksRes.data;
    const next = current.tracks.filter((track) => track.type !== type).map(trackInput);
    const updated = await action.run(() =>
      api.patchEpisodeTracks(episodeId, { expected_version: current.version, tracks: next }),
    );
    if (updated) {
      setLastOp(`PATCH /episodes/${episodeId}/tracks（移除 ${type}）→ v${updated.version}`);
      pushNotice(
        `已移除 ${type} 音軌（tracks v${updated.version}）；${updated.stale_cuts?.length ?? 0} 個已凍結 cut 可能被標 stale`,
      );
      tracksRes.reload();
      cutsRes.reload();
    }
  };

  const runAssemble = async () => {
    if (!episodeId) return;
    const result = await action.run(() =>
      api.assembleEpisode(episodeId, { cut_id: selectedCut?.id ?? null, execute: assembleExecute }),
    );
    if (result) {
      setAssembleResult(result);
      setLastOp(`POST /episodes/${episodeId}/assemble → job ${result.job_id}（${result.status}）`);
      pushNotice(
        `assemble 已建立 job ${result.job_id}（${result.status}；execute=${String(result.executed)}；placeholder=${String(result.output.placeholder)}）`,
      );
      artifactsRes.reload();
    }
  };

  const runSubtitles = async () => {
    if (!episodeId) return;
    const result = await action.run(() =>
      api.generateSubtitles(episodeId, {
        cut_id: selectedCut?.id ?? null,
        retime: true,
        language: 'en',
        orientation: subtitleOrientation,
        snap_to_frame: subtitleSnap,
      }),
    );
    if (result) {
      setSubtitlesResult(result);
      setLastOp(`POST /episodes/${episodeId}/subtitles → v${result.version}（${result.count} cues）`);
      pushNotice(`已產生字幕 v${result.version}：${result.count} 句（SRT/ASS artifacts 已寫入）`);
      artifactsRes.reload();
    }
  };

  const runDialogueCheck = async () => {
    if (!episodeId) return;
    const result = await action.run(() =>
      api.dialogueCheck(episodeId, {
        cut_id: selectedCut?.id ?? null,
        retime: true,
        language: 'en',
        record: dialogueRecord,
      }),
    );
    if (result) {
      setDialogueResult(result);
      setLastOp(`POST /episodes/${episodeId}/dialogue-check → ${result.verdict}（flags ${result.flags.length}）`);
      pushNotice(
        `台詞核對完成：${result.passed ? 'clean' : 'flagged'}（不自動判退；flags ${result.flags.length}）`,
      );
      artifactsRes.reload();
    }
  };

  const runDeliver = async () => {
    if (!episodeId) return;
    const result = await action.run(() =>
      api.deliverEpisode(episodeId, {
        cut_id: selectedCut?.id ?? null,
        note: deliverNote.trim() || null,
      }),
    );
    if (result) {
      setDeliverResult(result);
      setLastOp(`POST /episodes/${episodeId}/deliver → ${result.delivery_id} v${result.version}`);
      pushNotice(
        `已交付 ${result.delivery_id}（v${result.version}；manifest／audit／checksums 已寫入；placeholder MP4 需 assemble/ffmpeg）`,
      );
      setDeliverNote('');
      artifactsRes.reload();
      cutsRes.reload();
    }
  };

  const runResolveExport = async () => {
    if (!episodeId) return;
    const result = await action.run(() =>
      api.resolveExport(episodeId, exportFormat, { force: exportForce }),
    );
    if (result) {
      setExportResult(result);
      setLastOp(
        `GET /episodes/${episodeId}/resolve-export?format=${result.format} → v${result.version}（cached=${String(result.cached)}）`,
      );
      pushNotice(
        `Resolve 精修包 ${result.format.toUpperCase()} v${result.version}：validation ${result.validation.passed ? 'passed' : 'FAILED'}，missing media ${result.relink.missing}`,
      );
      artifactsRes.reload();
    }
  };

  const previewArtifact = async (artifact: ArtifactOut) => {
    if (!episodeId) return;
    const binary = /\.(mp4|mov|wav|m4a|webm)$/i.test(artifact.path ?? '') || ['deliverable_full_subs', 'deliverable_full_nosubs'].includes(artifact.kind);
    if (binary) {
      pushNotice(`artifact ${artifact.id} 為影片／音訊（${artifact.kind}）：內容端點回傳二進位檔，UI 不做 blob 下載，請以帶 token 的 URL 取得`);
      return;
    }
    const result = await action.run(() => api.getArtifactContent(episodeId, artifact.id));
    if (result !== undefined) {
      setArtifactPreview({ id: artifact.id, text: String(result).slice(0, 6000) });
      setLastOp(`GET artifact content ${artifact.id}（${artifact.kind}）`);
    }
  };

  const loadArtifactMeta = async (artifact: ArtifactOut) => {
    if (!episodeId) return;
    const result = await action.run(() => api.getArtifact(episodeId, artifact.id));
    if (result) {
      setArtifactMeta(result);
      setLastOp(`GET /episodes/${episodeId}/artifacts/${artifact.id}`);
    }
  };

  const deleteArtifact = async (
    artifact: ArtifactOut,
    options: { cascade?: boolean; force?: boolean } = {},
  ) => {
    const result = await artifactDeleteAction.run(() => api.deleteArtifact(artifact.id, options));
    if (result) {
      pushNotice(
        `已刪除 artifact ${result.id}（reclaimed ${result.reclaimed_bytes} B；file_deleted=${String(result.file_deleted)}；already_deleted=${String(result.already_deleted)}；cascade ${result.cascaded.length} 筆${result.forced ? '；forced' : ''}）`,
      );
      setConfirmDeleteArtifactId(null);
      if (artifactPreview?.id === result.id) setArtifactPreview(null);
      if (artifactMeta?.id === result.id) setArtifactMeta(null);
      artifactsRes.reload();
    }
  };

  /* ── 表格欄位 ─────────────────────────────────────────── */

  const cutColumns: Column<CutOut>[] = [
    {
      key: 'cut',
      header: 'cut / 版本',
      render: (cut) => (
        <div>
          <div className="cell-strong mono">{cut.id}</div>
          <div className="cell-sub">
            v{cut.version} · {cut.approved_by ? `approved_by ${cut.approved_by}` : '未核准'} · {cut.render_ids.length} 片段
          </div>
        </div>
      ),
    },
    {
      key: 'status',
      header: '狀態',
      render: (cut) => (
        <div className="inline-tags">
          <Badge tone={cut.status === 'frozen' ? 'ok' : 'warn'}>{cut.status}</Badge>
          {cut.stale && <Badge tone="danger">stale：{cut.stale_reason ?? '—'}</Badge>}
        </div>
      ),
    },
    {
      key: 'tracks',
      header: 'tracks',
      render: (cut) => (
        <span className="mono small">
          {cut.tracks.length > 0 ? cut.tracks.map((track) => `${track.type}:${track.asset_id}@v${track.version}`).join(' / ') : '—'}
        </span>
      ),
    },
    {
      key: 'times',
      header: '時間',
      render: (cut) => (
        <div className="cell-sub">
          建立 {formatTimestamp(cut.created_at)}
          <br />
          核准 {formatTimestamp(cut.approved_at)}
        </div>
      ),
    },
    {
      key: 'op',
      header: '',
      align: 'right',
      render: (cut) => (
        <button
          type="button"
          className={`btn btn-sm ${cut.id === selectedCutId ? 'btn-primary' : ''}`}
          onClick={() => {
            setSelectedCutId(cut.id);
            setSelectedClipIndex(0);
            setImpact(null);
          }}
        >
          {cut.id === selectedCutId ? '已選取' : '選取'}
        </button>
      ),
    },
  ];

  const trackColumns: Column<TrackRefOut>[] = [
    {
      key: 'type',
      header: 'lane',
      render: (track) => <Badge tone={track.type === 'music' ? 'p0launch' : track.type === 'sfx' ? 'p1' : 'neutral'}>{track.type}</Badge>,
    },
    { key: 'asset', header: 'asset_id', render: (track) => <span className="mono small">{track.asset_id}</span> },
    { key: 'version', header: 'version', align: 'center', render: (track) => <span className="mono">v{track.version}</span> },
    {
      key: 'meta',
      header: 'meta',
      render: (track) => <span className="cell-sub mono small">{truncateText(track.meta ? prettyJson(track.meta) : '—', 60)}</span>,
    },
    {
      key: 'op',
      header: '',
      align: 'right',
      render: (track) => (
        <button type="button" className="btn btn-sm btn-danger" disabled={busy} onClick={() => removeTrack(track.type)}>
          移除
        </button>
      ),
    },
  ];

  const artifactColumns: Column<ArtifactOut>[] = [
    {
      key: 'kind',
      header: 'kind / 版本',
      render: (artifact) => (
        <div>
          <div className="cell-strong mono">{artifact.kind}</div>
          <div className="cell-sub">
            v{artifact.version} · {artifact.cut_id ?? '—'} @ {artifact.cut_version ?? '—'}
          </div>
        </div>
      ),
    },
    { key: 'id', header: 'artifact id', render: (artifact) => <span className="mono small">{artifact.id}</span> },
    {
      key: 'hash',
      header: 'sha256 / size',
      render: (artifact) => (
        <div className="cell-sub mono small">
          {artifact.sha256 ? truncateText(artifact.sha256, 18) : '—'}
          <br />
          {artifact.size_bytes !== null ? `${artifact.size_bytes} B` : '—'}
        </div>
      ),
    },
    { key: 'at', header: '建立時間', render: (artifact) => <span className="mono small">{formatTimestamp(artifact.created_at)}</span> },
    {
      key: 'op',
      header: '',
      align: 'right',
      render: (artifact) => (
        <div className="inline-btns">
          <button type="button" className="btn btn-sm" disabled={busy} onClick={() => previewArtifact(artifact)}>
            看內容
          </button>
          <button type="button" className="btn btn-sm" disabled={busy} onClick={() => loadArtifactMeta(artifact)}>
            metadata
          </button>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => pushNotice(`內容 URL：${artifact.url ?? artifactContentUrl(episodeId ?? '', artifact.id)}（需帶 Authorization: Bearer）`)}
          >
            URL
          </button>
          {canDeleteArtifact &&
            (confirmDeleteArtifactId === artifact.id ? (
              <>
                <button
                  type="button"
                  className="btn btn-sm btn-danger"
                  disabled={artifactDeleteAction.pending}
                  onClick={() => void deleteArtifact(artifact)}
                >
                  確認刪除
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={artifactDeleteAction.pending}
                  onClick={() => void deleteArtifact(artifact, { cascade: true })}
                >
                  cascade 刪除
                </button>
                {isAdmin && (
                  <button
                    type="button"
                    className="btn btn-sm"
                    disabled={artifactDeleteAction.pending}
                    onClick={() => void deleteArtifact(artifact, { force: true })}
                  >
                    force 刪除（admin）
                  </button>
                )}
                <button type="button" className="btn btn-sm" onClick={() => setConfirmDeleteArtifactId(null)}>
                  取消
                </button>
              </>
            ) : (
              <button
                type="button"
                className="btn btn-sm"
                disabled={artifactDeleteAction.pending}
                onClick={() => setConfirmDeleteArtifactId(artifact.id)}
              >
                刪除
              </button>
            ))}
        </div>
      ),
    },
  ];

  const fallbackFrames = 294;
  const clips = selectedCut
    ? selectedCut.render_ids.map((renderId) => ({
        renderId,
        edit: selectedCut.timeline?.clips?.[renderId],
      }))
    : [];
  const totalFrames = clips.reduce((sum, clip) => sum + clipFrames(clip.edit, fallbackFrames), 0);

  return (
    <div className="page">
      <PageHeader
        index={8}
        title="剪輯時間線（Live）"
        priorities={['P0-MVP']}
        subtitle="GET/POST /episodes/{ep}/cuts、PATCH /cuts/{id}、POST /cuts/{id}/approve|impact、GET/PATCH /episodes/{ep}/tracks、assemble／subtitles／dialogue-check／deliver、resolve-export、artifacts、audit-report。"
        actions={
          <>
            <button type="button" className="btn" onClick={() => onNavigate('episode')}>
              回集數詳情 →
            </button>
            <button type="button" className="btn" onClick={() => onNavigate('review')}>
              前往 Q3 審核 →
            </button>
          </>
        }
      />
      <NoticeBar notice={notice} />

      <Panel
        title="集數與資料載入"
        subtitle="選片集、tracks、audit-report 與 artifacts 皆以實際後端路由載入；無資料時顯示空狀態，不偽造資料。"
        actions={
          <div className="inline-tags">
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => {
                cutsRes.reload();
                tracksRes.reload();
                auditRes.reload();
                artifactsRes.reload();
              }}
              disabled={cutsRes.loading || tracksRes.loading || artifactsRes.loading}
            >
              重新整理全部
            </button>
          </div>
        }
      >
        <EpisodeSelect
          options={episodeState.options}
          value={episodeId}
          onChange={selectEpisode}
          loading={episodeState.loading}
          onReload={episodeState.reload}
        />
        {episodeState.error && (
          <ErrorBlock error={episodeState.error} onRetry={episodeState.reload} title="讀取系列／集數失敗" />
        )}
        {episodeState.loading && episodeState.options.length === 0 && <LoadingBlock label="讀取集數清單中…" />}
        {!episodeState.loading && episodeState.options.length === 0 && !episodeState.error && (
          <EmptyState
            icon="▬"
            title="後端尚無集數"
            description="請先在「系列」頁建立系列與集數（POST /series、POST /series/{id}/episodes）。"
            action={
              <button type="button" className="btn btn-primary" onClick={() => onNavigate('series')}>
                前往系列頁
              </button>
            }
          />
        )}
      </Panel>

      {episodeId && (
        <>
          <div className="stat-grid stat-grid-5">
            <StatTile
              label="目前集數"
              value={episodeId}
              hint={episode ? `${episode.series_id} · script v${episode.current_script_version} · ${episode.status ?? '—'}` : '—'}
              tone="info"
              icon="▦"
            />
            <StatTile
              label="cuts"
              value={cutsRes.data ? cutsRes.data.count : '…'}
              hint={cutsRes.data ? `latest ${cutsRes.data.latest_cut_id ?? '—'} · frozen ${cutsRes.data.latest_frozen_id ?? '—'}` : '載入中'}
              tone="info"
              icon="▬"
            />
            <StatTile
              label="選取 cut"
              value={selectedCut ? `v${selectedCut.version}` : '—'}
              hint={selectedCut ? `${selectedCut.status}${selectedCut.stale ? ' · stale' : ''} · ${selectedCut.render_ids.length} 片段` : '尚未選取'}
              tone={selectedCut?.status === 'frozen' && !selectedCut.stale ? 'ok' : selectedCut ? 'warn' : 'neutral'}
              icon="#"
            />
            <StatTile
              label="tracks"
              value={tracksRes.data ? `${tracksRes.data.tracks.length} lanes` : '…'}
              hint={tracksRes.data ? `audio_policy ${tracksRes.data.audio_policy} · v${tracksRes.data.version} · source ${tracksRes.data.source}` : '載入中'}
              tone={tracksRes.data?.audio_policy === 'native' ? 'ok' : 'warn'}
              icon="♪"
            />
            <StatTile
              label="Q3／交付"
              value={auditRes.data ? (auditRes.data.q3.approved ? 'Q3 通過' : 'Q3 未通過') : '…'}
              hint={auditRes.data ? `delivery_blocked=${String(auditRes.data.q3.delivery_blocked)} · 待審 ${auditRes.data.pending_review_ids.length}` : '載入中'}
              tone={auditRes.data?.q3.approved ? 'ok' : 'warn'}
              icon="✓"
            />
          </div>

          {lastOp && <InfoNote tone="ok">上一個操作：{lastOp}</InfoNote>}
          {action.error && <ErrorBlock error={action.error} title="操作失敗" />}
          {action.pending && <LoadingBlock label="後端處理中…" />}

          <Panel
            title={`選片集（GET /episodes/${episodeId}/cuts）`}
            subtitle="選片集以有序 render_id 清單為唯一輸入；核准（approve）後凍結；tracks 變更會使已凍結 cut 標 stale → 409。"
            padded={false}
            actions={
              <>
                <button type="button" className="btn btn-sm" onClick={cutsRes.reload} disabled={cutsRes.loading}>
                  {cutsRes.loading ? '載入中…' : '重新整理 cuts'}
                </button>
                <button type="button" className="btn btn-sm btn-primary" onClick={() => setShowCreateCut((value) => !value)}>
                  {showCreateCut ? '收合表單' : '＋ 新建 cut'}
                </button>
              </>
            }
          >
            {showCreateCut && (
              <div className="live-form-inline">
                <div className="live-form-grid">
                  <label className="live-form-field live-form-wide">
                    <span>render_ids（每行一個；可先從既有 cut 帶入或貼上 render id）</span>
                    <textarea
                      className="editor-area mono"
                      rows={4}
                      value={newCutRenderIds}
                      onChange={(event) => setNewCutRenderIds(event.target.value)}
                      placeholder={'r_ep07_01\nr_ep07_02\nr_ep07_03'}
                    />
                  </label>
                  <label className="live-form-field">
                    <span>note（選填）</span>
                    <input className="input" value={newCutNote} onChange={(event) => setNewCutNote(event.target.value)} />
                  </label>
                </div>
                <ActionRow>
                  <button type="button" className="btn btn-primary" disabled={busy} onClick={createCut}>
                    {busy ? '建立中…' : '建立 cut（POST）'}
                  </button>
                  <button type="button" className="btn" onClick={() => setShowCreateCut(false)}>
                    取消
                  </button>
                </ActionRow>
                <InfoNote tone="info">
                  POST 會沿用目前 episode tracks（或帶 tracks）；不帶 tracks 時使用 GET /tracks 的 working lanes。
                </InfoNote>
              </div>
            )}

            {cutsRes.loading && !cutsRes.data && (
              <div className="panel-body">
                <LoadingBlock label="讀取 cuts 中…" />
              </div>
            )}
            {cutsRes.error && (
              <div className="panel-body">
                <ErrorBlock error={cutsRes.error} onRetry={cutsRes.reload} title="讀取 cuts 失敗" />
              </div>
            )}
            {cutsRes.data && cutsRes.data.cuts.length === 0 && (
              <EmptyState
                icon="▬"
                title="此集數尚無選片集"
                description="建立第一個 cut（POST /episodes/{ep}/cuts）並帶入 render_ids。"
                action={
                  <button type="button" className="btn btn-primary" onClick={() => setShowCreateCut(true)}>
                    ＋ 新建 cut
                  </button>
                }
              />
            )}
            {cutsRes.data && cutsRes.data.cuts.length > 0 && (
              <Table
                columns={cutColumns}
                rows={cutsRes.data.cuts}
                rowKey={(cut) => cut.id}
                activeRowKey={selectedCut?.id}
                dense
              />
            )}
            <div className="panel-foot-note">
              approve 與 PATCH 都帶 expected_version；版本不符回 409 stale_version，已凍結再 PATCH／approve 回 409 cut_frozen。
            </div>
          </Panel>

          {selectedCut && (
            <>
              <Panel
                title={`時間線 · ${selectedCut.id} v${selectedCut.version}（${selectedCut.status}${selectedCut.stale ? ' · stale' : ''}）`}
                subtitle="片段以 render_ids 順序呈現；trim／fade／音量為 cut.timeline.clips[render_id] 真實內容。"
                actions={
                  <div className="inline-tags">
                    <Badge tone={selectedCut.status === 'frozen' ? 'ok' : 'warn'}>{selectedCut.status}</Badge>
                    <Badge tone="neutral">{clips.length} 片段 · {totalFrames} 幀 · {(totalFrames / 24).toFixed(2)}s</Badge>
                    {selectedCut.stale && <Badge tone="danger">stale：{selectedCut.stale_reason ?? '—'}</Badge>}
                  </div>
                }
              >
                <div className="timeline-scroll">
                  <div className="timeline-row">
                    {clips.length === 0 && <EmptyState icon="▬" title="cut 沒有 render_ids" description="以 PATCH /cuts/{id} 補上 render_ids。" />}
                    {clips.map((clip, index) => {
                      const frames = clipFrames(clip.edit, fallbackFrames);
                      const active = index === selectedClipIndex;
                      return (
                        <button
                          type="button"
                          key={clip.renderId}
                          className={`timeline-clip ${active ? 'is-active' : ''}`}
                          style={{ flexGrow: frames }}
                          onClick={() => setSelectedClipIndex(index)}
                          aria-pressed={active}
                          title={`${clip.renderId} · ${frames} 幀`}
                        >
                          <div className="timeline-clip-thumb" style={{ background: 'linear-gradient(135deg, #2a3b55, #1a2233)' }}>
                            <span className="clip-order">#{index + 1}</span>
                            {(clip.edit?.trim_head_frames ?? 0) > 0 && (
                              <span className="clip-trim clip-trim-in">◀ {clip.edit?.trim_head_frames}f</span>
                            )}
                            {(clip.edit?.trim_tail_frames ?? 0) > 0 && (
                              <span className="clip-trim clip-trim-out">{clip.edit?.trim_tail_frames}f ▶</span>
                            )}
                          </div>
                          <div className="timeline-clip-meta">
                            <span className="mono cell-strong">{clip.renderId}</span>
                            <span className="cell-sub mono">
                              {frames} 幀 · {(frames / 24).toFixed(2)}s
                            </span>
                            {((clip.edit?.fade_in_frames ?? 0) > 0 || (clip.edit?.fade_out_frames ?? 0) > 0) && (
                              <span className="cell-sub mono">
                                fade {clip.edit?.fade_in_frames ?? 0}／{clip.edit?.fade_out_frames ?? 0}f
                              </span>
                            )}
                          </div>
                        </button>
                      );
                    })}
                  </div>
                </div>
                <div className="list-divider" />
                <ClipPlayer
                  renderId={selectedClip}
                  edit={selectedClip ? selectedCut.timeline?.clips?.[selectedClip] : undefined}
                  fallbackFrames={fallbackFrames}
                />

                <div className="lane-board">
                  {selectedCut.tracks.length === 0 && (
                    <div className="cell-sub">此 cut 沒有 tracks（audio_policy 可能為 native／尚無配樂）；可到下方 episode tracks 加入。</div>
                  )}
                  {selectedCut.tracks.map((track) => (
                    <div className="lane" key={`${track.type}:${track.asset_id}`}>
                      <div className="lane-head">
                        <Badge tone={track.type === 'music' ? 'p0launch' : track.type === 'sfx' ? 'p1' : 'neutral'}>{track.type}</Badge>
                        <span className="mono small">
                          {track.asset_id} · v{track.version}
                        </span>
                        <span className="cell-sub">{track.path ? truncateText(track.path, 46) : '—'}</span>
                      </div>
                      <div className="lane-blocks">
                        {clips.map((clip) => (
                          <div
                            key={clip.renderId}
                            className={`lane-block lane-block-${track.type}`}
                            style={{ flexGrow: clipFrames(clip.edit, fallbackFrames) }}
                            title={`${clip.renderId} · ${track.type} ${track.asset_id} v${track.version}`}
                          >
                            <span className="lane-block-label">{track.type}</span>
                          </div>
                        ))}
                      </div>
                    </div>
                  ))}
                </div>
                <div className="panel-foot-note">
                  裁剪／排序／tracks 變更都會改變 cut 版本；已凍結的 cut 需重新 approve，舊版仍保留。Q3 成片審核請在「審核中心」以 subject_type=cut 提交。
                </div>
              </Panel>

              <div className="grid-2 grid-aside">
                <Panel
                  title={`片段屬性 · ${selectedClip ?? '（未選取）'}`}
                  subtitle="編輯 trim／fade／volume 後以 PATCH /cuts/{id} 儲存（帶 expected_version）。"
                  actions={<Badge tone="info">片段 #{selectedClipIndex + 1}／{selectedCut.render_ids.length}</Badge>}
                >
                  {!selectedClip ? (
                    <EmptyState icon="▬" title="尚未選取片段" description="在時間線上點選片段。" />
                  ) : (
                    <>
                      <div className="live-form-grid live-form-4">
                        <label className="live-form-field">
                          <span>trim_head_frames</span>
                          <input
                            className="input"
                            type="number"
                            min={0}
                            value={clipDraft.trimHead}
                            onChange={(event) => setClipDraft((draft) => ({ ...draft, trimHead: event.target.value }))}
                          />
                        </label>
                        <label className="live-form-field">
                          <span>trim_tail_frames</span>
                          <input
                            className="input"
                            type="number"
                            min={0}
                            value={clipDraft.trimTail}
                            onChange={(event) => setClipDraft((draft) => ({ ...draft, trimTail: event.target.value }))}
                          />
                        </label>
                        <label className="live-form-field">
                          <span>fade_in_frames</span>
                          <input
                            className="input"
                            type="number"
                            min={0}
                            value={clipDraft.fadeIn}
                            onChange={(event) => setClipDraft((draft) => ({ ...draft, fadeIn: event.target.value }))}
                          />
                        </label>
                        <label className="live-form-field">
                          <span>fade_out_frames</span>
                          <input
                            className="input"
                            type="number"
                            min={0}
                            value={clipDraft.fadeOut}
                            onChange={(event) => setClipDraft((draft) => ({ ...draft, fadeOut: event.target.value }))}
                          />
                        </label>
                        <label className="live-form-field">
                          <span>volume_db（-60..24）</span>
                          <input
                            className="input"
                            type="number"
                            step="0.5"
                            value={clipDraft.volumeDb}
                            onChange={(event) => setClipDraft((draft) => ({ ...draft, volumeDb: event.target.value }))}
                          />
                        </label>
                        <label className="live-form-field">
                          <span>total_frames（選填，預設 294）</span>
                          <input
                            className="input"
                            type="number"
                            min={1}
                            placeholder="294"
                            value={clipDraft.totalFrames}
                            onChange={(event) => setClipDraft((draft) => ({ ...draft, totalFrames: event.target.value }))}
                          />
                        </label>
                      </div>
                      <ActionRow>
                        <button type="button" className="btn btn-primary" disabled={busy} onClick={saveClipEdit}>
                          {busy ? '儲存中…' : '儲存片段（PATCH /cuts/{id}）'}
                        </button>
                        <button type="button" className="btn btn-sm" disabled={busy || selectedClipIndex === 0} onClick={() => moveClip(-1)}>
                          ↑ 上移
                        </button>
                        <button
                          type="button"
                          className="btn btn-sm"
                          disabled={busy || selectedClipIndex >= selectedCut.render_ids.length - 1}
                          onClick={() => moveClip(1)}
                        >
                          ↓ 下移
                        </button>
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={() => {
                            setImpactTarget(selectedClip);
                            setImpactChangeType('render');
                            pushNotice(`已把影響預覽目標設為 ${selectedClip}`);
                          }}
                        >
                          設為影響預覽目標
                        </button>
                      </ActionRow>
                      <InfoNote tone="warn">
                        已凍結（frozen）的 cut 不可 PATCH（409 cut_frozen）：請新建 cut 或先建立新版本再重新 approve。
                      </InfoNote>
                    </>
                  )}

                  <div className="list-divider" />
                  <h3 className="section-title">核准／凍結（POST /cuts/{'{id}'}/approve）</h3>
                  <div className="live-form-grid">
                    <label className="live-form-field live-form-wide">
                      <span>approve note（選填）</span>
                      <input className="input" value={approveNote} onChange={(event) => setApproveNote(event.target.value)} />
                    </label>
                  </div>
                  <ActionRow>
                    <button
                      type="button"
                      className="btn btn-primary"
                      disabled={busy || selectedCut.status === 'frozen'}
                      onClick={approveCut}
                    >
                      {busy ? '處理中…' : selectedCut.status === 'frozen' ? '已凍結（409 cut_frozen）' : '核准並凍結選片集'}
                    </button>
                    <button type="button" className="btn" onClick={cutsRes.reload} disabled={cutsRes.loading}>
                      重新載入 cuts（取得最新 expected_version）
                    </button>
                  </ActionRow>
                </Panel>

                <Panel
                  title={`Episode tracks（GET/PATCH /episodes/${episodeId}/tracks）`}
                  subtitle="tracks[]＝native／dialogue／music／sfx，各帶 asset_id＋version；變更會標 stale／409 與影響預覽。"
                  padded={false}
                  actions={
                    <button type="button" className="btn btn-sm" onClick={tracksRes.reload} disabled={tracksRes.loading}>
                      {tracksRes.loading ? '載入中…' : '重新整理 tracks'}
                    </button>
                  }
                >
                  {tracksRes.loading && !tracksRes.data && (
                    <div className="panel-body">
                      <LoadingBlock label="讀取 tracks 中…" />
                    </div>
                  )}
                  {tracksRes.error && (
                    <div className="panel-body">
                      <ErrorBlock error={tracksRes.error} onRetry={tracksRes.reload} title="讀取 tracks 失敗" />
                    </div>
                  )}
                  {tracksRes.data && (
                    <>
                      <div className="panel-body">
                        <div className="kv-grid">
                          <Kv k="audio_policy" v={tracksRes.data.audio_policy} mono />
                          <Kv k="version" v={`v${tracksRes.data.version}`} mono />
                          <Kv k="source" v={tracksRes.data.source} mono />
                          <Kv k="updated_by" v={tracksRes.data.updated_by ?? '—'} />
                          <Kv k="updated_at" v={formatTimestamp(tracksRes.data.updated_at)} mono />
                          <Kv k="tracks_fingerprint" v={truncateText(tracksRes.data.tracks_fingerprint, 26)} mono />
                        </div>
                      </div>
                      {tracksRes.data.tracks.length === 0 ? (
                        <EmptyState icon="♪" title="此集數尚無 tracks" description="用下方表單加入 music／sfx／native／dialogue lane。" />
                      ) : (
                        <Table columns={trackColumns} rows={tracksRes.data.tracks} rowKey={(track) => `${track.type}:${track.asset_id}`} dense />
                      )}
                      <div className="live-form-inline">
                        <div className="live-form-grid live-form-4">
                          <label className="live-form-field">
                            <span>type</span>
                            <select
                              className="input"
                              value={newTrackType}
                              onChange={(event) => setNewTrackType(event.target.value as BackendTrackType)}
                            >
                              {TRACK_TYPES.map((type) => (
                                <option key={type} value={type}>
                                  {type}
                                </option>
                              ))}
                            </select>
                          </label>
                          <label className="live-form-field">
                            <span>asset_id</span>
                            <input
                              className="input"
                              value={newTrackAsset}
                              onChange={(event) => setNewTrackAsset(event.target.value)}
                              placeholder="music_colors_v2"
                            />
                          </label>
                          <label className="live-form-field">
                            <span>version</span>
                            <input
                              className="input"
                              value={newTrackVersion}
                              onChange={(event) => setNewTrackVersion(event.target.value)}
                              placeholder="1"
                            />
                          </label>
                        </div>
                        <ActionRow>
                          <button
                            type="button"
                            className="btn btn-primary"
                            disabled={busy || newTrackAsset.trim().length === 0}
                            onClick={addTrack}
                          >
                            {busy ? '送出中…' : '設定 lane（PATCH tracks）'}
                          </button>
                          <button type="button" className="btn" onClick={() => onNavigate('music')}>
                            去音樂頁選用素材 →
                          </button>
                        </ActionRow>
                        <InfoNote tone="info">
                          PATCH 會自動更新 draft cuts 的 tracks；已凍結 cut 若 tracks 不同會標 stale（stale_cuts），需重新 approve 才能交付。
                        </InfoNote>
                      </div>
                    </>
                  )}
                </Panel>
              </div>

              <Panel
                title="變更影響預覽（POST /cuts/{id}/impact；乾跑，不執行）"
                subtitle="換片段／首幀／音軌前列出受影響的影片、字幕、混音與成片；確認後只重跑必要步驟。"
              >
                <div className="live-form-grid live-form-4">
                  <label className="live-form-field">
                    <span>change_type</span>
                    <select
                      className="input"
                      value={impactChangeType}
                      onChange={(event) => setImpactChangeType(event.target.value as 'render' | 'first_frame' | 'track')}
                    >
                      <option value="render">render</option>
                      <option value="first_frame">first_frame</option>
                      <option value="track">track</option>
                    </select>
                  </label>
                  {impactChangeType === 'track' ? (
                    <>
                      <label className="live-form-field">
                        <span>track_type</span>
                        <select
                          className="input"
                          value={impactTrackType}
                          onChange={(event) => setImpactTrackType(event.target.value as BackendTrackType)}
                        >
                          {TRACK_TYPES.map((type) => (
                            <option key={type} value={type}>
                              {type}
                            </option>
                          ))}
                        </select>
                      </label>
                      <label className="live-form-field">
                        <span>asset_id（applied/original asset id）</span>
                        <input
                          className="input"
                          value={impactAssetId}
                          onChange={(event) => setImpactAssetId(event.target.value)}
                          placeholder="music_colors_v2"
                        />
                      </label>
                    </>
                  ) : (
                    <label className="live-form-field">
                      <span>{impactChangeType === 'first_frame' ? 'first_frame / shot / render id' : 'render_id'}</span>
                      <input
                        className="input"
                        value={impactTarget}
                        onChange={(event) => setImpactTarget(event.target.value)}
                        placeholder={selectedClip ?? 'r_ep07_01'}
                      />
                    </label>
                  )}
                </div>
                <ActionRow>
                  <button type="button" className="btn btn-primary" disabled={busy} onClick={runImpact}>
                    {busy ? '計算中…' : '預覽變更影響'}
                  </button>
                  <button
                    type="button"
                    className="btn"
                    disabled={!selectedClip}
                    onClick={() => {
                      setImpactChangeType('render');
                      setImpactTarget(selectedClip ?? '');
                    }}
                  >
                    帶入選取片段
                  </button>
                  <button type="button" className="btn" onClick={() => { setImpact(null); action.clearError(); }}>
                    清除結果
                  </button>
                </ActionRow>
                {impact && (
                  <div className="result-box">
                    <div className="inline-tags">
                      <Badge tone={impact.assemble.required ? 'warn' : 'ok'}>
                        assemble {impact.assemble.required ? 'required' : 'not required'}
                      </Badge>
                      <Badge tone={impact.final.required ? 'warn' : 'ok'}>
                        final {impact.final.required ? 'required' : 'not required'}
                      </Badge>
                      <Badge tone={impact.requires_new_cut_version ? 'danger' : 'neutral'}>
                        requires_new_cut_version={String(impact.requires_new_cut_version)}
                      </Badge>
                      <Badge tone="neutral">dry_run={String(impact.dry_run)}</Badge>
                    </div>
                    <div className="kv-grid">
                      <Kv k="cut" v={`${impact.cut_id} v${impact.cut_version}（${impact.cut_status}）`} mono />
                      <Kv k="affected" v={`clips ${impact.summary.clips} · audio ${impact.summary.audio} · subtitles ${impact.summary.subtitles}`} />
                      <Kv k="reason" v={impact.assemble.reason ?? impact.final.reason ?? '—'} />
                    </div>
                    {impact.clips.length > 0 && (
                      <ul className="plain-list">
                        {impact.clips.map((clip) => (
                          <li key={clip.render_id}>
                            <span className="mono">{clip.render_id}</span>（index {clip.index}）→ {clip.action}
                          </li>
                        ))}
                      </ul>
                    )}
                    {impact.audio.length > 0 && (
                      <ul className="plain-list">
                        {impact.audio.map((track) => (
                          <li key={`${track.track_type}:${track.asset_id}`}>
                            <span className="mono">
                              {track.track_type}:{track.asset_id}@v{track.version}
                            </span>{' '}
                            → {track.action}
                          </li>
                        ))}
                      </ul>
                    )}
                    <Details summary="完整 impact JSON">
                      <JsonBlock value={impact} />
                    </Details>
                  </div>
                )}
              </Panel>

              <Panel
                title="後期與交付（assemble／subtitles／dialogue-check／deliver／resolve-export）"
                subtitle="所有寫入帶 Idempotency-Key；deliver 與 assemble 需已凍結 cut；錯誤（409／422／403）以 ErrorBlock 呈現。"
              >
                <h3 className="section-title">1. 拼接 assemble（POST /episodes/{'{ep}'}/assemble）</h3>
                <div className="live-form-grid live-form-4">
                  <label className="live-form-field field-check">
                    <input type="checkbox" checked={assembleExecute} onChange={(event) => setAssembleExecute(event.target.checked)} />
                    <span>execute（實際跑 ffmpeg；未勾只建立 plan placeholder）</span>
                  </label>
                  <div className="live-form-field">
                    <span>cut_id</span>
                    <span className="mono small">{selectedCut.id} v{selectedCut.version}</span>
                  </div>
                </div>
                <ActionRow>
                  <button type="button" className="btn btn-primary" disabled={busy || selectedCut.status !== 'frozen' || selectedCut.stale} onClick={runAssemble}>
                    {busy ? '送出中…' : '送出 assemble'}
                  </button>
                  {selectedCut.status !== 'frozen' && <Badge tone="warn">需先 approve 凍結 cut</Badge>}
                  {selectedCut.stale && <Badge tone="danger">cut 已 stale（tracks_changed）</Badge>}
                </ActionRow>
                {assembleResult && (
                  <div className="result-box">
                    <div className="inline-tags">
                      <Badge tone={assembleResult.executed ? 'ok' : 'warn'}>status {assembleResult.status}</Badge>
                      <Badge tone="neutral">job {assembleResult.job_id}</Badge>
                      <Badge tone="neutral">executed={String(assembleResult.executed)}</Badge>
                      <Badge tone={assembleResult.output.placeholder ? 'warn' : 'ok'}>placeholder={String(assembleResult.output.placeholder)}</Badge>
                    </div>
                    <div className="kv-grid">
                      <Kv k="cut" v={`${assembleResult.cut_id} v${assembleResult.cut_version}`} mono />
                      <Kv k="audio_policy" v={assembleResult.audio_policy} mono />
                      <Kv k="required_tracks" v={assembleResult.required_tracks.join('、') || '—'} />
                      <Kv k="output" v={assembleResult.output.path} mono />
                      <Kv k="artifact" v={`${assembleResult.artifact.kind} v${assembleResult.artifact.version}（${truncateText(assembleResult.artifact.sha256, 16)}）`} mono />
                      <Kv k="warnings" v={assembleResult.warnings.length > 0 ? assembleResult.warnings.join('；') : '—'} />
                    </div>
                    <pre className="code-block">{assembleResult.artifact.url}</pre>
                    <Details summary="assemble plan JSON（commands／warnings）">
                      <JsonBlock value={assembleResult.plan} />
                    </Details>
                  </div>
                )}

                <div className="list-divider" />
                <h3 className="section-title">2. 字幕（POST /episodes/{'{ep}'}/subtitles）與台詞核對（POST /episodes/{'{ep}'}/dialogue-check）</h3>
                <div className="live-form-grid live-form-4">
                  <label className="live-form-field">
                    <span>orientation</span>
                    <select
                      className="input"
                      value={subtitleOrientation}
                      onChange={(event) => setSubtitleOrientation(event.target.value as 'landscape' | 'portrait')}
                    >
                      <option value="landscape">landscape（16:9）</option>
                      <option value="portrait">portrait（9:16）</option>
                    </select>
                  </label>
                  <label className="live-form-field field-check">
                    <input type="checkbox" checked={subtitleSnap} onChange={(event) => setSubtitleSnap(event.target.checked)} />
                    <span>snap_to_frame</span>
                  </label>
                  <label className="live-form-field field-check">
                    <input type="checkbox" checked={dialogueRecord} onChange={(event) => setDialogueRecord(event.target.checked)} />
                    <span>dialogue-check record（寫入 artifact）</span>
                  </label>
                </div>
                <ActionRow>
                  <button type="button" className="btn btn-primary" disabled={busy} onClick={runSubtitles}>
                    {busy ? '處理中…' : '產生字幕（retime=true）'}
                  </button>
                  <button type="button" className="btn btn-primary" disabled={busy} onClick={runDialogueCheck}>
                    {busy ? '處理中…' : '執行台詞核對'}
                  </button>
                </ActionRow>
                {subtitlesResult && (
                  <div className="result-box">
                    <div className="inline-tags">
                      <Badge tone="ok">字幕 v{subtitlesResult.version}</Badge>
                      <Badge tone="neutral">{subtitlesResult.count} cues · {subtitlesResult.language}</Badge>
                      <Badge tone="neutral">total {subtitlesResult.total_duration_sec}s</Badge>
                      {subtitlesResult.warnings.length > 0 && <Badge tone="warn">warnings {subtitlesResult.warnings.length}</Badge>}
                    </div>
                    <div className="kv-grid">
                      <Kv k="cut" v={`${subtitlesResult.cut_id ?? '—'} v${subtitlesResult.cut_version}`} mono />
                      <Kv k="SRT" v={`${subtitlesResult.srt.artifact_id} v${subtitlesResult.srt.version}`} mono />
                      <Kv k="ASS" v={`${subtitlesResult.ass.artifact_id} v${subtitlesResult.ass.version}`} mono />
                      <Kv k="whisper" v={prettyJson(subtitlesResult.whisper)} mono />
                    </div>
                    <table className="table table-dense">
                      <thead>
                        <tr>
                          <th>#</th>
                          <th>start → end</th>
                          <th>text</th>
                          <th>segment</th>
                        </tr>
                      </thead>
                      <tbody>
                        {subtitlesResult.cues.slice(0, 12).map((cue) => (
                          <tr key={cue.index}>
                            <td className="mono">{cue.index}</td>
                            <td className="mono small">
                              {cue.start_sec.toFixed(2)}s → {cue.end_sec.toFixed(2)}s
                            </td>
                            <td>{cue.text}</td>
                            <td className="mono small">{cue.segment_id ?? '—'}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                    {subtitlesResult.cues.length > 12 && (
                      <div className="cell-sub">僅顯示前 12 句；完整 cue 請看後端 ARTIFACT（srt/ass）。</div>
                    )}
                  </div>
                )}
                {dialogueResult && (
                  <div className="result-box">
                    <div className="inline-tags">
                      <Badge tone={dialogueResult.passed ? 'ok' : 'warn'}>verdict {dialogueResult.verdict}</Badge>
                      <Badge tone="neutral">flags {dialogueResult.flags.length}</Badge>
                      <Badge tone="neutral">auto_reject={String(dialogueResult.auto_reject)}</Badge>
                    </div>
                    <div className="cell-sub">{dialogueResult.note}</div>
                    <div className="kv-grid">
                      <Kv k="summary" v={prettyJson(dialogueResult.summary)} mono />
                      <Kv k="whisper" v={prettyJson(dialogueResult.whisper)} mono />
                      <Kv k="artifact" v={dialogueResult.artifact ? `${dialogueResult.artifact.artifact_id} v${dialogueResult.artifact.version}` : '未記錄（record=false）'} mono />
                    </div>
                    {dialogueResult.flags.length > 0 && (
                      <table className="table table-dense">
                        <thead>
                          <tr>
                            <th>type</th>
                            <th>script_index</th>
                            <th>message</th>
                            <th>suggested_clip</th>
                          </tr>
                        </thead>
                        <tbody>
                          {dialogueResult.flags.map((flag, index) => (
                            <tr key={`${flag.type}-${index}`}>
                              <td>
                                <StateBadge state="warn" label={flag.type} />
                              </td>
                              <td className="mono">{flag.script_index ?? '—'}</td>
                              <td className="small">{flag.message ?? '—'}</td>
                              <td className="mono small">
                                {flag.suggested_clip
                                  ? `${flag.suggested_clip.start_sec.toFixed(2)}–${flag.suggested_clip.end_sec.toFixed(2)}s`
                                  : '—'}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    )}
                  </div>
                )}

                <div className="list-divider" />
                <h3 className="section-title">3. 交付 deliver（POST /episodes/{'{ep}'}/deliver）</h3>
                <div className="live-form-grid">
                  <label className="live-form-field">
                    <span>deliver note（選填）</span>
                    <input className="input" value={deliverNote} onChange={(event) => setDeliverNote(event.target.value)} />
                  </label>
                </div>
                <ActionRow>
                  <button type="button" className="btn btn-primary" disabled={busy} onClick={runDeliver}>
                    {busy ? '處理中…' : '交付（deliver）'}
                  </button>
                  <span className="cell-sub">交付 gate：cut_frozen、tracks_fresh、q3_review、audio_license（未通過回 409 delivery_gate_failed）。</span>
                </ActionRow>
                {deliverResult && (
                  <div className="result-box">
                    <div className="inline-tags">
                      <Badge tone="ok">{deliverResult.delivery_id} v{deliverResult.version}</Badge>
                      <Badge tone={deliverResult.idempotent_replay ? 'warn' : 'neutral'}>{deliverResult.idempotent_replay ? 'idempotent_replay' : 'new delivery'}</Badge>
                      <Badge tone="neutral">audio_policy {deliverResult.audio_policy}</Badge>
                    </div>
                    <div className="inline-tags">
                      {deliverResult.gates.map((gate) => (
                        <Badge key={gate.gate} tone={gate.passed ? 'ok' : 'danger'}>
                          {gate.gate}：{gate.passed ? 'passed' : 'FAILED'}
                        </Badge>
                      ))}
                    </div>
                    <table className="table table-dense">
                      <thead>
                        <tr>
                          <th>deliverable</th>
                          <th>relative</th>
                          <th>sha256</th>
                          <th>placeholder</th>
                          <th>url</th>
                        </tr>
                      </thead>
                      <tbody>
                        {[deliverResult.deliverables.full_subs, deliverResult.deliverables.full_nosubs, deliverResult.deliverables.srt, deliverResult.deliverables.ass, deliverResult.deliverables.audit_report, deliverResult.deliverables.manifest, deliverResult.deliverables.checksums].map((file) => (
                          <tr key={file.relative}>
                            <td className="mono small">{file.relative}</td>
                            <td className="mono small">{truncateText(file.sha256 ?? '—', 18)}</td>
                            <td>{file.placeholder ? <Badge tone="warn">placeholder</Badge> : <Badge tone="neutral">file</Badge>}</td>
                            <td className="mono small">{file.url ?? '—'}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                    <div className="cell-sub">
                      stems {deliverResult.deliverables.stems.length} 筆（placeholder metadata）；checksum files {Object.keys(deliverResult.checksums.files).length} 筆；audit_report 含 delivery 區塊。
                    </div>
                    <Details summary="manifest JSON（交付清單）">
                      <JsonBlock value={deliverResult.manifest} />
                    </Details>
                    <Details summary="delivery audit_report JSON">
                      <JsonBlock value={deliverResult.audit_report} />
                    </Details>
                  </div>
                )}
                {action.error instanceof ApiError && action.error.code === 'delivery_gate_failed' && (
                  <InfoNote tone="danger">
                    交付 gate 未通過：請檢查上方 ErrorBlock 的 gates／reasons，修正後再試（例如先 approve cut、補齊 Q3 或確認音訊授權）。
                  </InfoNote>
                )}

                <div className="list-divider" />
                <h3 className="section-title">4. Resolve 精修包（GET /episodes/{'{ep}'}/resolve-export）</h3>
                <div className="live-form-grid live-form-4">
                  <label className="live-form-field">
                    <span>format</span>
                    <select
                      className="input"
                      value={exportFormat}
                      onChange={(event) => setExportFormat(event.target.value as 'fcpxml' | 'edl')}
                    >
                      <option value="fcpxml">fcpxml</option>
                      <option value="edl">edl</option>
                    </select>
                  </label>
                  <label className="live-form-field field-check">
                    <input type="checkbox" checked={exportForce} onChange={(event) => setExportForce(event.target.checked)} />
                    <span>force（忽略快取重新匯出）</span>
                  </label>
                </div>
                <ActionRow>
                  <button type="button" className="btn btn-primary" disabled={busy} onClick={runResolveExport}>
                    {busy ? '匯出中…' : `匯出 ${exportFormat.toUpperCase()}`}
                  </button>
                  <span className="cell-sub">需 frozen 且非 stale 的 cut；否則 409 cut_not_frozen／stale_tracks。</span>
                </ActionRow>
                {exportResult && (
                  <div className="result-box">
                    <div className="inline-tags">
                      <Badge tone="ok">
                        {exportResult.format.toUpperCase()} v{exportResult.version}
                      </Badge>
                      <Badge tone={exportResult.cached ? 'neutral' : 'info'}>{exportResult.cached ? 'cached' : '新匯出'}</Badge>
                      <Badge tone={exportResult.validation.passed ? 'ok' : 'danger'}>
                        validation {exportResult.validation.passed ? 'passed' : 'FAILED'}
                      </Badge>
                      <Badge tone={exportResult.relink.missing > 0 ? 'warn' : 'ok'}>missing media {exportResult.relink.missing}</Badge>
                      <Badge tone="neutral">resolve_bridge {exportResult.resolve_bridge.status}</Badge>
                    </div>
                    <div className="kv-grid">
                      <Kv k="cut" v={`${exportResult.cut_id} v${exportResult.cut_version}`} mono />
                      <Kv k="path" v={exportResult.path} mono />
                      <Kv k="url" v={exportResult.url} mono />
                      <Kv k="sha256" v={exportResult.sha256} mono />
                      <Kv k="timeline" v={`${exportResult.timeline.total_frames} 幀 @ ${exportResult.timeline.fps}fps = ${exportResult.timeline.total_duration_sec}s`} mono />
                      <Kv k="note" v={exportResult.resolve_bridge.note} />
                    </div>
                    {exportResult.validation.checks.length > 0 && (
                      <ul className="plain-list">
                        {exportResult.validation.checks.map((check) => (
                          <li key={check.name}>
                            {check.passed ? '✓' : '✕'} <span className="mono">{check.name}</span>
                            {check.detail !== undefined && check.detail !== null ? `：${truncateText(prettyJson(check.detail), 80)}` : ''}
                          </li>
                        ))}
                      </ul>
                    )}
                    <Details summary="FCPXML／EDL 內容（readback）">
                      <pre className="code-block" style={{ maxHeight: 260, overflow: 'auto', whiteSpace: 'pre-wrap' }}>
                        {exportResult.content.slice(0, 5000)}
                      </pre>
                    </Details>
                    <Details summary={`relink media（${exportResult.relink.media.length} 筆）與 checksum manifest`}>
                      <JsonBlock value={{ relink: exportResult.relink, checksums: exportResult.checksum_manifest }} />
                    </Details>
                  </div>
                )}
              </Panel>

              <Panel
                title={`Artifacts（GET /episodes/${episodeId}/artifacts）`}
                subtitle="列出 srt／ass／fcpxml／edl／assembled／audit_report／delivery_* 等 artifact；內容端點回傳原始檔案（需 Bearer token）。"
                padded={false}
                actions={
                  <div className="inline-tags">
                    <label className="live-form-field">
                      <span>kind 篩選</span>
                      <input
                        className="input live-inline-input"
                        value={artifactKind}
                        onChange={(event) => setArtifactKind(event.target.value)}
                        placeholder="例如 srt / fcpxml / audit_report"
                      />
                    </label>
                    <button type="button" className="btn btn-sm" onClick={artifactsRes.reload} disabled={artifactsRes.loading}>
                      {artifactsRes.loading ? '載入中…' : '重新整理 artifacts'}
                    </button>
                  </div>
                }
              >
                {artifactsRes.loading && !artifactsRes.data && (
                  <div className="panel-body">
                    <LoadingBlock label="讀取 artifacts 中…" />
                  </div>
                )}
                {artifactDeleteAction.error && (
                  <div className="panel-body">
                    <ErrorBlock error={artifactDeleteAction.error} title="刪除 artifact 失敗" />
                  </div>
                )}
                {principalState.permissionUnknown && (
                  <div className="panel-body">
                    <InfoNote tone="warn">
                      無法讀取 GET /system/principal（HTTP 403）：權限未知；刪除按鈕依「可能具備 produce／admin」顯示，實際由後端 scope 強制（force 仍僅 admin）。
                    </InfoNote>
                  </div>
                )}
                {!canDeleteArtifact && principalState.principal && (
                  <div className="panel-body">
                    <InfoNote tone="info">
                      刪除（DELETE /artifacts/&#123;id&#125;）需要 produce 或 admin scope（cascade 同；force 僅 admin）；目前 token 未具備，按鈕隱藏（後端仍會 403 兜底）。
                    </InfoNote>
                  </div>
                )}
                {artifactsRes.error && (
                  <div className="panel-body">
                    <ErrorBlock error={artifactsRes.error} onRetry={artifactsRes.reload} title="讀取 artifacts 失敗" />
                  </div>
                )}
                {artifactsRes.data && artifactsRes.data.artifacts.length === 0 && (
                  <EmptyState icon="❖" title="尚無 artifacts" description="執行 assemble／subtitles／dialogue-check／deliver／resolve-export 後會產生 artifacts。" />
                )}
                {artifactsRes.data && artifactsRes.data.artifacts.length > 0 && (
                  <Table columns={artifactColumns} rows={artifactsRes.data.artifacts} rowKey={(artifact) => artifact.id} dense />
                )}
                <div className="panel-body">
                  {artifactPreview && (
                    <div className="result-box">
                      <div className="inline-tags">
                        <Badge tone="info">artifact 內容預覽</Badge>
                        <span className="mono small">{artifactPreview.id}</span>
                        <button type="button" className="btn btn-sm" onClick={() => setArtifactPreview(null)}>
                          關閉
                        </button>
                      </div>
                      <pre className="code-block" style={{ maxHeight: 260, overflow: 'auto', whiteSpace: 'pre-wrap' }}>
                        {artifactPreview.text}
                      </pre>
                    </div>
                  )}
                  {artifactMeta && (
                    <div className="result-box">
                      <div className="inline-tags">
                        <Badge tone="info">artifact metadata</Badge>
                        <span className="mono small">{artifactMeta.id}</span>
                        <button type="button" className="btn btn-sm" onClick={() => setArtifactMeta(null)}>
                          關閉
                        </button>
                      </div>
                      <JsonBlock value={artifactMeta} />
                    </div>
                  )}
                </div>
                <div className="panel-foot-note">
                  內容端點：GET /episodes/{'{ep}'}/artifacts/{'{artifact_id}'}/content（FileResponse；影片／音檔不回傳預覽文字，請以帶 token 的連結下載）。刪除（DELETE /artifacts/{'{id}'}）需 produce／admin（cascade 同；force 僅 admin）；被 receipt／webhook outbox／review evidence／其他 active artifact／進行中工作參照時回 409 artifact_in_use（列出 references／active_jobs），admin 可用 cascade／force（active job 一律阻擋）。
                </div>
              </Panel>

              <Panel
                title={`單集審計報告（GET /episodes/${episodeId}/audit-report）`}
                subtitle="此路由由 Reviews 模組擁有（reviews/audit.py 聚合）；delivery 的交付版 audit_report 由 POST /deliver 回傳並存成 artifact（kind=audit_report）。"
                actions={
                  <button type="button" className="btn btn-sm" onClick={auditRes.reload} disabled={auditRes.loading}>
                    {auditRes.loading ? '載入中…' : '重新整理審計'}
                  </button>
                }
              >
                {auditRes.loading && !auditRes.data && <LoadingBlock label="讀取審計報告中…" />}
                {auditRes.error && <ErrorBlock error={auditRes.error} onRetry={auditRes.reload} title="讀取審計報告失敗" />}
                {auditRes.data && (
                  <>
                    <div className="kv-grid">
                      <Kv k="total_reviews" v={auditRes.data.total_reviews} mono />
                      <Kv k="pending_review_ids" v={auditRes.data.pending_review_ids.join('、') || '—'} mono />
                      <Kv k="episode_status" v={auditRes.data.episode_status ?? '—'} />
                      <Kv k="q3.latest_cut" v={`${auditRes.data.q3.latest_cut_id ?? '—'} v${auditRes.data.q3.latest_cut_version ?? '—'}`} mono />
                      <Kv k="q3.approved" v={String(auditRes.data.q3.approved)} tone={auditRes.data.q3.approved ? 'ok' : 'warn'} />
                      <Kv k="q3.delivery_blocked" v={String(auditRes.data.q3.delivery_blocked)} tone={auditRes.data.q3.delivery_blocked ? 'warn' : 'ok'} />
                      <Kv k="cuts" v={`${auditRes.data.cuts.length} 個（版本 ${auditRes.data.cuts.map((cut) => `v${cut.version}:${cut.status}`).join('、') || '—'}）`} />
                      <Kv k="generated_at" v={auditRes.data.generated_at} mono />
                    </div>
                    <Details summary="審計報告 JSON（reviews 聚合）">
                      <JsonBlock value={auditRes.data} />
                    </Details>
                  </>
                )}
              </Panel>

              <Panel title="已知限制與後端待接" subtitle="下列能力後端目前沒有端點，UI 不偽造資料。">
                <div className="stack">
                  <BackendPendingNote>
                    音樂／音效 license_status 確認（改成 verified）目前沒有 REST 端點：GET /audio/tracks 與 GET /audio/delivery-gate 只讀；未確認授權（unverified）會阻擋 deliver（audio_license gate）。
                  </BackendPendingNote>
                  <BackendPendingNote>
                    片段播放器已支援以 render_id 取得 {''}
                    <span className="mono">GET /assets/{'{render_id}'}/content</span>{' '}
                    並在 trim 時間窗內播放；但 render 縮圖／檔名等中繼資料仍請到「集數詳情」查看（GET
                    /shots/{'{id}'}/renders、GET /renders/{'{id}'}）。
                  </BackendPendingNote>
                  <BackendPendingNote>
                    Q3 成片審核判定在「審核中心」以 subject_type=cut、subject_id=cut_id、expected_version=cut.version 提交（POST /reviews/{'{id}'}/verdict）；deliver 的 q3_review gate 只認最新 cut 版本。
                  </BackendPendingNote>
                </div>
                <ActionRow>
                  <button type="button" className="btn btn-sm" onClick={() => onNavigate('music')}>
                    音樂與音效 →
                  </button>
                  <button type="button" className="btn btn-sm" onClick={() => onNavigate('voice')}>
                    配音與聲音 →
                  </button>
                  <button type="button" className="btn btn-sm" onClick={() => onNavigate('assets')}>
                    資產庫（artifacts）→
                  </button>
                </ActionRow>
              </Panel>
            </>
          )}

          {!selectedCut && cutsRes.data && cutsRes.data.cuts.length > 0 && (
            <InfoNote tone="warn">尚未選取 cut；請在上方選片集表格點「選取」。</InfoNote>
          )}
        </>
      )}
    </div>
  );
}
