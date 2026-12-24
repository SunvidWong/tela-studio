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
  Tabs,
  type Column,
} from '../../components/ui';
import { ErrorBlock, LoadingBlock } from '../../components/LiveStates';
import { EpisodeSelect, JsonBlock, Kv } from '../../components/LiveHelpers';
import { AssetPreview } from '../../components/AssetPreview';
import { api, artifactContentUrl } from '../../lib/api';
import type { ArtifactOut, AssetOut, AudioAssetOut, TrainingSkillOut, VoiceOut } from '../../lib/backendTypes';
import { assetDisplayName, assetTypeLabel } from '../../lib/assetMedia';
import { formatTimestamp, truncateText } from '../../lib/format';
import type { PageProps } from '../../lib/nav';
import { getSelectedEpisodeId, setSelectedEpisodeId } from '../../lib/selection';
import { pickEpisodeId, useEpisodeOptions } from '../../lib/useEpisodes';
import { useAction, useLiveResource, usePrincipal } from '../../lib/useLive';
import { NoticeBar, useNotice } from '../../lib/useNotice';
import { CharactersPanel, LibraryAssetsPanel, ModelsRegistryPanel, ScenesPanel } from './LibraryPanels';

type TabId = 'assets' | 'characters' | 'scenes' | 'models' | 'library' | 'artifacts' | 'music' | 'skills' | 'voices';

export function LiveAssetsPage({ onNavigate }: PageProps) {
  const episodeState = useEpisodeOptions();
  const [episodeId, setEpisodeId] = useState<string | null>(() => getSelectedEpisodeId());
  const [notice, pushNotice] = useNotice();
  const action = useAction();
  const artifactDeleteAction = useAction();
  const principalState = usePrincipal();
  const isAdmin = principalState.isAdmin;
  const canDeleteArtifact = principalState.hasScope('produce');
  const [lastOp, setLastOp] = useState<string | null>(null);
  const [tab, setTab] = useState<TabId>('assets');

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
  };

  const busy = action.pending;

  const [assetKindDraft, setAssetKindDraft] = useState('');
  const [assetKind, setAssetKind] = useState('');
  const [assetLimit, setAssetLimit] = useState(24);
  const [assetOffset, setAssetOffset] = useState(0);
  const assetsRes = useLiveResource(
    () =>
      api.listAssets({
        limit: assetLimit,
        offset: assetOffset,
        kind: assetKind.trim() || undefined,
      }),
    [assetLimit, assetOffset, assetKind],
  );
  const [selectedAsset, setSelectedAsset] = useState<AssetOut | null>(null);
  const [assetDetail, setAssetDetail] = useState<AssetOut | null>(null);

  const [artifactKind, setArtifactKind] = useState('');
  const artifactsRes = useLiveResource(
    () => (episodeId ? api.listArtifacts(episodeId, artifactKind.trim() || undefined) : Promise.resolve(null)),
    [episodeId, artifactKind],
    Boolean(episodeId),
  );
  const musicRes = useLiveResource(() => api.listMusicLibrary(), []);
  const skillsRes = useLiveResource(() => api.listTrainingSkills(), []);
  const voicesRes = useLiveResource(() => api.listVoices(), []);

  const [artifactPreview, setArtifactPreview] = useState<{ id: string; text: string } | null>(null);
  const [artifactMeta, setArtifactMeta] = useState<ArtifactOut | null>(null);
  const [confirmDeleteArtifactId, setConfirmDeleteArtifactId] = useState<string | null>(null);

  const previewArtifact = async (artifact: ArtifactOut) => {
    if (!episodeId) return;
    const binary = /\.(mp4|mov|wav|m4a|webm)$/i.test(artifact.path ?? '') || ['deliverable_full_subs', 'deliverable_full_nosubs'].includes(artifact.kind);
    if (binary) {
      pushNotice(`artifact ${artifact.id} 為影片／音訊（${artifact.kind}）：內容端點回傳二進位檔，UI 不做 blob 下載`);
      return;
    }
    const result = await action.run(() => api.getArtifactContent(episodeId, artifact.id));
    if (result !== undefined) {
      setArtifactPreview({ id: artifact.id, text: String(result).slice(0, 5000) });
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

  const openAsset = async (asset: AssetOut) => {
    setSelectedAsset(asset);
    setAssetDetail(null);
    const result = await action.run(() => api.getAsset(asset.id));
    if (result) {
      setSelectedAsset(result);
      setAssetDetail(result);
      setLastOp(`GET /assets/${asset.id}`);
    }
  };

  const closeAsset = () => {
    setSelectedAsset(null);
    setAssetDetail(null);
  };

  const assetColumns: Column<AssetOut>[] = [
    {
      key: 'asset',
      header: 'ID / kind / type',
      render: (asset) => (
        <div>
          <div className="cell-strong">{assetDisplayName(asset)}</div>
          <div className="cell-sub mono">
            {asset.id} · {assetTypeLabel(asset)}
          </div>
        </div>
      ),
    },
    {
      key: 'source',
      header: '來源／模型',
      render: (asset) => (
        <div className="cell-sub small">
          <div>{[asset.provider, asset.model].filter(Boolean).join(' · ') || '—'}</div>
          <div className="mono">{asset.created_by ?? '—'}</div>
        </div>
      ),
    },
    {
      key: 'scope',
      header: 'series / episode',
      render: (asset) => (
        <span className="mono small">
          {[asset.series_id, asset.episode_id ?? asset.shot_id].filter(Boolean).join(' / ') || '—'}
        </span>
      ),
    },
    {
      key: 'meta',
      header: 'metadata',
      render: (asset) => {
        const entries = Object.entries(asset.metadata ?? {});
        return (
          <div className="cell-sub small">
            <div>{entries.length > 0 ? truncateText(JSON.stringify(asset.metadata ?? {}), 64) : '—'}</div>
            {asset.license_status && <div>license: {asset.license_status}</div>}
          </div>
        );
      },
    },
    {
      key: 'created',
      header: 'created_at',
      render: (asset) => <span className="mono small">{formatTimestamp(asset.created_at)}</span>,
    },
    {
      key: 'op',
      header: '',
      align: 'right',
      render: (asset) => (
        <button
          type="button"
          className={`btn btn-sm ${selectedAsset?.id === asset.id ? 'btn-primary' : ''}`}
          onClick={(event) => {
            event.stopPropagation();
            void openAsset(asset);
          }}
          disabled={busy}
        >
          {selectedAsset?.id === asset.id ? '已選取' : '詳情／預覽'}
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
            v{artifact.version} · cut {artifact.cut_id ?? '—'} @ v{artifact.cut_version ?? '—'}
          </div>
        </div>
      ),
    },
    { key: 'id', header: 'id', render: (artifact) => <span className="mono small">{artifact.id}</span> },
    {
      key: 'meta',
      header: 'sha256 / size',
      render: (artifact) => (
        <div className="cell-sub mono small">
          {artifact.sha256 ? truncateText(artifact.sha256, 16) : '—'}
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
            onClick={() => pushNotice(`內容 URL：${artifact.url ?? artifactContentUrl(episodeId ?? '', artifact.id)}（需帶 Bearer token）`)}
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

  const musicColumns: Column<AudioAssetOut>[] = [
    {
      key: 'asset',
      header: '曲目／prompt',
      render: (asset) => (
        <div>
          <div className="cell-strong mono">{asset.id}</div>
          <div className="cell-sub">{truncateText(asset.prompt ?? '—', 60)}</div>
        </div>
      ),
    },
    { key: 'type', header: 'type', render: (asset) => <Badge tone="p0launch">{asset.type}</Badge> },
    {
      key: 'provider',
      header: '來源／模型',
      render: (asset) => (
        <span className="cell-sub mono small">
          {asset.provider ?? '—'} · {asset.model ?? '—'} · v{asset.version}
        </span>
      ),
    },
    {
      key: 'license',
      header: 'license_status',
      render: (asset) => (
        <div>
          <StateBadge state={asset.license_status} />
          <div className="cell-sub">{asset.deliverable ? '可交付' : asset.delivery_reasons.join('、') || '不可交付'}</div>
        </div>
      ),
    },
    { key: 'at', header: '建立', render: (asset) => <span className="mono small">{formatTimestamp(asset.created_at)}</span> },
  ];

  const skillColumns: Column<TrainingSkillOut>[] = [
    {
      key: 'skill',
      header: 'Skill / semver',
      render: (skill) => (
        <div>
          <div className="cell-strong">{skill.name}</div>
          <div className="cell-sub mono">
            {skill.id} · v{skill.semver} · {skill.kind}
          </div>
        </div>
      ),
    },
    { key: 'trigger', header: 'trigger_word', render: (skill) => <Badge tone={skill.trigger_word_conflict ? 'danger' : 'ok'}>{skill.trigger_word}</Badge> },
    { key: 'status', header: '狀態', render: (skill) => <StateBadge state={skill.status} /> },
    { key: 'baked', header: 'baked', render: (skill) => (skill.baked ? <Badge tone="ok">已烘焙 {skill.baked.quant}</Badge> : <span className="muted">—</span>) },
    { key: 'model', header: 'model_sha256', render: (skill) => <span className="mono small">{skill.model_sha256 ? truncateText(skill.model_sha256, 14) : '—'}</span> },
  ];

  const voiceColumns: Column<VoiceOut>[] = [
    {
      key: 'voice',
      header: '聲音卡',
      render: (voice) => (
        <div>
          <div className="cell-strong">{voice.name}</div>
          <div className="cell-sub mono">
            {voice.id} · {voice.role ?? '—'} · {voice.language}
          </div>
        </div>
      ),
    },
    { key: 'status', header: '狀態', render: (voice) => <StateBadge state={voice.status ?? 'draft'} /> },
    {
      key: 'consent',
      header: '同意',
      render: (voice) => (
        <div className="inline-tags">
          <Badge tone={voice.consent_valid.dubbing.valid ? 'ok' : 'danger'}>dubbing {voice.consent_valid.dubbing.valid ? 'valid' : 'invalid'}</Badge>
          <Badge tone={voice.consent_valid.clone.valid ? 'ok' : 'warn'}>clone {voice.consent_valid.clone.valid ? 'valid' : 'invalid'}</Badge>
        </div>
      ),
    },
    { key: 'expires', header: '到期／撤銷', render: (voice) => <span className="mono small">{voice.consent.expires_at ?? '—'} / {formatTimestamp(voice.consent.revoked_at)}</span> },
  ];

  const assets = assetsRes.data?.items ?? [];
  const artifacts = artifactsRes.data?.artifacts ?? [];

  return (
    <div className="page">
      <PageHeader
        index={11}
        title="資產庫（Live）"
        priorities={['P0-MVP']}
        subtitle="主要來源：GET /assets（audio_asset／delivery_artifact／render／voice_profile 聚合）、GET /assets/{id}；W4 新增角色卡／場景卡 CRUD、模型註冊（checkpoint／LoRA）、Library 上傳與資產庫（base64 上傳、blob 預覽、license 驗證、軟刪除／purge）；並保留 episode artifacts、/library/music、/training/skills、/voices。"
        actions={
          <>
            <button type="button" className="btn" onClick={() => onNavigate('training')}>
              訓練 Skill 工坊 →
            </button>
            <button type="button" className="btn" onClick={() => onNavigate('music')}>
              音樂與音效 →
            </button>
          </>
        }
      />
      <NoticeBar notice={notice} />

      <Panel
        title="集數與重新整理"
        subtitle="artifacts 依目前集數載入（GET /episodes/{ep}/artifacts）；其他資產清單不分集數。"
        actions={
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => {
              assetsRes.reload();
              artifactsRes.reload();
              musicRes.reload();
              skillsRes.reload();
              voicesRes.reload();
            }}
          >
            重新整理全部
          </button>
        }
      >
        <EpisodeSelect
          options={episodeState.options}
          value={episodeId}
          onChange={selectEpisode}
          loading={episodeState.loading}
          onReload={episodeState.reload}
        />
        {episodeState.error && <ErrorBlock error={episodeState.error} onRetry={episodeState.reload} title="讀取集數失敗" />}
        {lastOp && <InfoNote tone="ok">上一個操作：{lastOp}</InfoNote>}
      </Panel>

      <div className="stat-grid">
        <StatTile
          label="全部資產（/assets）"
          value={assetsRes.data ? assetsRes.data.total ?? assets.length : '…'}
          hint={`limit ${assetLimit} · offset ${assetOffset}${assetsRes.data?.nextOffset !== null && assetsRes.data?.nextOffset !== undefined ? ` · 下一頁 ${assetsRes.data.nextOffset}` : ''}`}
          tone="info"
          icon="❖"
          onClick={() => setTab('assets')}
        />
        <StatTile
          label="剪輯產物 artifacts"
          value={artifactsRes.data ? artifactsRes.data.count : '…'}
          hint={`集數 ${episodeId ?? '—'} · kind ${artifactKind || '全部'}`}
          tone="info"
          icon="❖"
          onClick={() => setTab('artifacts')}
        />
        <StatTile
          label="音樂庫"
          value={musicRes.data ? musicRes.data.length : '…'}
          hint="GET /library/music（music assets）"
          tone="p0launch"
          icon="♪"
          onClick={() => setTab('music')}
        />
        <StatTile
          label="訓練 Skill"
          value={skillsRes.data ? skillsRes.data.length : '…'}
          hint={`promoted ${(skillsRes.data ?? []).filter((skill) => skill.status === 'promoted').length} · baked ${(skillsRes.data ?? []).filter((skill) => skill.baked).length}`}
          tone="p1"
          icon="✦"
          onClick={() => setTab('skills')}
        />
        <StatTile
          label="聲音卡"
          value={voicesRes.data ? voicesRes.data.length : '…'}
          hint="GET /voices（含同意狀態）"
          tone="p0launch"
          icon="◍"
          onClick={() => setTab('voices')}
        />
        <StatTile
          label="角色／場景卡"
          value="Live"
          hint="GET/POST /library/characters、/library/scenes"
          tone="info"
          icon="☺"
          onClick={() => setTab('characters')}
        />
        <StatTile
          label="模型註冊／上傳"
          value="Live"
          hint="GET /library/models、POST /library/uploads、GET /library/assets"
          tone="info"
          icon="❖"
          onClick={() => setTab('library')}
        />
      </div>

      {action.error && <ErrorBlock error={action.error} title="操作失敗" />}
      {busy && <LoadingBlock label="後端處理中…" />}

      <Tabs
        items={[
          { id: 'assets', label: '全部資產（GET /assets）', count: assetsRes.data?.total ?? assets.length },
          { id: 'characters', label: '角色卡（/library/characters）' },
          { id: 'scenes', label: '場景卡（/library/scenes）' },
          { id: 'models', label: '模型註冊（checkpoint／LoRA）' },
          { id: 'library', label: 'Library 上傳與資產庫' },
          { id: 'artifacts', label: '剪輯產物 artifacts', count: artifactsRes.data?.count ?? 0 },
          { id: 'music', label: '音樂庫', count: musicRes.data?.length ?? 0 },
          { id: 'skills', label: '訓練 Skill（LoRA）', count: skillsRes.data?.length ?? 0 },
          { id: 'voices', label: '角色聲音卡', count: voicesRes.data?.length ?? 0 },
        ]}
        active={tab}
        onChange={(id) => setTab(id as TabId)}
      />

      {tab === 'assets' && (
        <>
          <Panel
            title="全部資產（GET /assets，read／admin）"
            subtitle="聚合 audio_asset／delivery_artifact／gen_render／render／voice_profile；顯示 kind／type／來源（provider·model·created_by）／metadata（去敏）／created_at。kind 可精確比對 kind／type／artifact_kind（例：audio_asset、music、render、video、first_frame、delivery_artifact、srt、voice_profile）。"
            padded={false}
            actions={
              <div className="inline-tags">
                <label className="live-form-field">
                  <span>kind／type 篩選</span>
                  <input
                    className="input live-inline-input"
                    value={assetKindDraft}
                    onChange={(event) => setAssetKindDraft(event.target.value)}
                    placeholder="audio_asset / render / music"
                    autoComplete="off"
                  />
                </label>
                <label className="live-form-field">
                  <span>每頁 limit</span>
                  <select
                    className="input live-inline-input"
                    value={assetLimit}
                    onChange={(event) => {
                      setAssetLimit(Number(event.target.value));
                      setAssetOffset(0);
                    }}
                  >
                    {[12, 24, 50, 100].map((value) => (
                      <option key={value} value={value}>
                        {value}
                      </option>
                    ))}
                  </select>
                </label>
                <button
                  type="button"
                  className="btn btn-sm btn-primary"
                  onClick={() => {
                    setAssetKind(assetKindDraft.trim());
                    setAssetOffset(0);
                  }}
                  disabled={assetsRes.loading}
                >
                  套用篩選
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => {
                    setAssetKindDraft('');
                    setAssetKind('');
                    setAssetOffset(0);
                  }}
                  disabled={assetsRes.loading}
                >
                  清除篩選
                </button>
                <button type="button" className="btn btn-sm" onClick={assetsRes.reload} disabled={assetsRes.loading}>
                  {assetsRes.loading ? '載入中…' : '重新整理'}
                </button>
              </div>
            }
          >
            {assetsRes.loading && !assetsRes.data && (
              <div className="panel-body">
                <LoadingBlock label="讀取 assets 中…" />
              </div>
            )}
            {assetsRes.error && (
              <div className="panel-body">
                <ErrorBlock error={assetsRes.error} onRetry={assetsRes.reload} title="讀取 assets 失敗" />
              </div>
            )}
            {assetsRes.data && assets.length === 0 && (
              <EmptyState
                icon="❖"
                title={assetKind ? `沒有 kind／type 為「${assetKind}」的資產` : '後端目前沒有資產'}
                description="可清除 kind 篩選、調整 offset，或到剪輯時間線／音樂／聲音頁產生內容。"
              />
            )}
            {assets.length > 0 && (
              <Table
                columns={assetColumns}
                rows={assets}
                rowKey={(asset) => asset.id}
                dense
                activeRowKey={selectedAsset?.id}
                onRowClick={(asset) => void openAsset(asset)}
              />
            )}
            <div className="panel-body">
              <ActionRow>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => setAssetOffset(Math.max(0, assetOffset - assetLimit))}
                  disabled={assetsRes.loading || assetOffset === 0}
                >
                  上一頁（offset {Math.max(0, assetOffset - assetLimit)}）
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => setAssetOffset(assetsRes.data?.nextOffset ?? assetOffset + assetLimit)}
                  disabled={
                    assetsRes.loading ||
                    assetsRes.data?.nextOffset === null ||
                    assetsRes.data?.nextOffset === undefined
                  }
                >
                  下一頁（offset {assetsRes.data?.nextOffset ?? '—'}）
                </button>
                <span className="cell-sub mono">
                  offset {assetOffset} · limit {assetLimit} · total {assetsRes.data?.total ?? '未知'}
                  {assetsRes.data && !assetsRes.data.headersAvailable
                    ? '（X-Total-Count 未 expose，總數未知；請走同源 proxy）'
                    : ''}
                </span>
              </ActionRow>
              {selectedAsset && (
                <AssetPreview asset={assetDetail ?? selectedAsset} onClose={closeAsset} />
              )}
              <InfoNote tone="info">
                縮圖與內容端點（<span className="mono">GET /assets/{'{id}'}/thumb</span>、<span className="mono">/content</span>）需要
                <span className="mono"> Authorization: Bearer</span>；UI 以 fetch 取得 Blob 後建立 <span className="mono">blob:</span> URL，
                token 不出現在 URL，切換／關閉時自動 <span className="mono">revokeObjectURL</span>；失敗時顯示 SVG placeholder。
              </InfoNote>
            </div>
          </Panel>
        </>
      )}

      {tab === 'characters' && <CharactersPanel />}

      {tab === 'scenes' && <ScenesPanel />}

      {tab === 'models' && <ModelsRegistryPanel />}

      {tab === 'library' && <LibraryAssetsPanel />}

      {tab === 'artifacts' && (
        <Panel
          title={`剪輯產物（GET /episodes/${episodeId ?? '{ep}'}/artifacts）`}
          subtitle="srt／ass／fcpxml／edl／assembled／dialogue_check／audit_report／delivery_* 等檔案；內容端點需 Bearer token。"
          padded={false}
          actions={
            <div className="inline-tags">
              <label className="live-form-field">
                <span>kind 篩選</span>
                <input
                  className="input live-inline-input"
                  value={artifactKind}
                  onChange={(event) => setArtifactKind(event.target.value)}
                  placeholder="srt / fcpxml / audit_report"
                />
              </label>
              <button type="button" className="btn btn-sm" onClick={artifactsRes.reload} disabled={artifactsRes.loading}>
                {artifactsRes.loading ? '載入中…' : '重新整理'}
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
          {artifactsRes.data && artifacts.length === 0 && (
            <EmptyState
              icon="❖"
              title="此集數尚無 artifacts"
              description="到剪輯時間線執行 assemble／subtitles／dialogue-check／deliver／resolve-export 後會產生。"
              action={
                <button type="button" className="btn btn-primary" onClick={() => onNavigate('timeline')}>
                  前往剪輯時間線 →
                </button>
              }
            />
          )}
          {artifacts.length > 0 && <Table columns={artifactColumns} rows={artifacts} rowKey={(artifact) => artifact.id} dense />}
          <div className="panel-body">
            {artifactPreview && (
              <div className="result-box">
                <div className="inline-tags">
                  <Badge tone="info">內容預覽</Badge>
                  <span className="mono small">{artifactPreview.id}</span>
                  <button type="button" className="btn btn-sm" onClick={() => setArtifactPreview(null)}>
                    關閉
                  </button>
                </div>
                <pre className="code-block" style={{ maxHeight: 280, overflow: 'auto', whiteSpace: 'pre-wrap' }}>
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
            <InfoNote tone="info">
              artifacts 由後期流程建立；刪除（DELETE /artifacts/&#123;id&#125;）需 produce／admin（cascade 同；force 僅 admin）並需二次確認，被 receipt／webhook outbox／review evidence／其他 active artifact／進行中工作參照時回 409 artifact_in_use（顯示 references／active_jobs），admin 可用 cascade／force（active job 一律阻擋）。上傳請用「Library 上傳與資產庫」分頁（POST /library/uploads）。
            </InfoNote>
          </div>
        </Panel>
      )}

      {tab === 'music' && (
        <Panel
          title="音樂庫（GET /library/music）"
          subtitle="music 類型資產（含來源、模型、版本與 license_status）；未確認授權不可進入 delivered。"
          padded={false}
          actions={
            <div className="inline-tags">
              <button type="button" className="btn btn-sm" onClick={musicRes.reload} disabled={musicRes.loading}>
                {musicRes.loading ? '載入中…' : '重新整理'}
              </button>
              <button type="button" className="btn btn-sm" onClick={() => onNavigate('music')}>
                前往音樂頁選用 →
              </button>
            </div>
          }
        >
          {musicRes.loading && !musicRes.data && (
            <div className="panel-body">
              <LoadingBlock label="讀取音樂庫中…" />
            </div>
          )}
          {musicRes.error && (
            <div className="panel-body">
              <ErrorBlock error={musicRes.error} onRetry={musicRes.reload} title="讀取音樂庫失敗" />
            </div>
          )}
          {musicRes.data && musicRes.data.length === 0 && (
            <EmptyState icon="♪" title="音樂庫目前沒有 music 資產" description="在「音樂與音效」頁生成配樂（POST /audio/music:generate）後會寫入音樂庫。" />
          )}
          {musicRes.data && musicRes.data.length > 0 && (
            <Table columns={musicColumns} rows={musicRes.data} rowKey={(asset) => asset.id} dense />
          )}
          <div className="panel-foot-note">
            也可用 GET /audio/tracks?type=music|sfx 查全部音訊資產（含 sfx／voice／dubbing），在「音樂與音效 → 音軌」分頁操作選用。
          </div>
        </Panel>
      )}

      {tab === 'skills' && (
        <Panel
          title="訓練 Skill／LoRA（GET /training/skills）"
          subtitle="promoted 的 Skill 才能被模型路由與提示詞引用；baked 為 quantize --lora 烘焙結果（fake baker 為 placeholder）。"
          padded={false}
          actions={
            <div className="inline-tags">
              <button type="button" className="btn btn-sm" onClick={skillsRes.reload} disabled={skillsRes.loading}>
                {skillsRes.loading ? '載入中…' : '重新整理'}
              </button>
              <button type="button" className="btn btn-sm" onClick={() => onNavigate('training')}>
                前往訓練 Skill 工坊 →
              </button>
            </div>
          }
        >
          {skillsRes.loading && !skillsRes.data && (
            <div className="panel-body">
              <LoadingBlock label="讀取 Skill 中…" />
            </div>
          )}
          {skillsRes.error && (
            <div className="panel-body">
              <ErrorBlock error={skillsRes.error} onRetry={skillsRes.reload} title="讀取 Skill 失敗" />
            </div>
          )}
          {skillsRes.data && skillsRes.data.length === 0 && (
            <EmptyState icon="✦" title="後端尚無訓練 Skill" description="在「訓練 Skill 工坊」建立資料集快照、訓練 job、留出集評估與 Skill 版本。" />
          )}
          {skillsRes.data && skillsRes.data.length > 0 && (
            <Table columns={skillColumns} rows={skillsRes.data} rowKey={(skill) => skill.id} dense />
          )}
          <div className="panel-foot-note">
            目前 trainer／evaluator／baker 皆為 fake adapters（fake-trainer／fake-independent-evaluator／fake-tela-quantize），詳見訓練頁的 fake adapter 徽章。
          </div>
        </Panel>
      )}

      {tab === 'voices' && (
        <Panel
          title="角色聲音卡（GET /voices）"
          subtitle="同意 hash／scope／到期／撤銷與 dubbing／clone 有效性；聲音克隆只允許已有同意紀錄的聲音卡。"
          padded={false}
          actions={
            <div className="inline-tags">
              <button type="button" className="btn btn-sm" onClick={voicesRes.reload} disabled={voicesRes.loading}>
                {voicesRes.loading ? '載入中…' : '重新整理'}
              </button>
              <button type="button" className="btn btn-sm" onClick={() => onNavigate('voice')}>
                前往配音與聲音 →
              </button>
            </div>
          }
        >
          {voicesRes.loading && !voicesRes.data && (
            <div className="panel-body">
              <LoadingBlock label="讀取聲音卡中…" />
            </div>
          )}
          {voicesRes.error && (
            <div className="panel-body">
              <ErrorBlock error={voicesRes.error} onRetry={voicesRes.reload} title="讀取聲音卡失敗" />
            </div>
          )}
          {voicesRes.data && voicesRes.data.length === 0 && (
            <EmptyState icon="◍" title="後端尚無聲音卡" description="在「配音與聲音」頁建立聲音卡或執行聲音設計。" />
          )}
          {voicesRes.data && voicesRes.data.length > 0 && (
            <Table columns={voiceColumns} rows={voicesRes.data} rowKey={(voice) => voice.id} dense />
          )}
          <div className="panel-foot-note">
            參考音檔目前只存路徑字串（D:/TelaStudio/library/voices），沒有音檔串流或上傳端點。
          </div>
        </Panel>
      )}

      <Panel title="資產總覽（後端真實資料）" subtitle="以上列表皆來自 GET /assets、GET /episodes/{ep}/artifacts、/library/music、/training/skills、/voices；快速跳轉各管理頁。">
        <div className="kv-grid">
          <Kv k="/assets 全部" v={assetsRes.data ? `${assetsRes.data.total ?? assets.length} 筆（目前頁 ${assets.length} 筆）` : '—'} mono />
          <Kv k="artifacts" v={artifactsRes.data ? `${artifactsRes.data.count} 筆（${episodeId ?? '—'}）` : '—'} mono />
          <Kv k="music library" v={musicRes.data ? `${musicRes.data.length} 筆` : '—'} mono />
          <Kv k="training skills" v={skillsRes.data ? `${skillsRes.data.length} 筆` : '—'} mono />
          <Kv k="voices" v={voicesRes.data ? `${voicesRes.data.length} 張` : '—'} mono />
          <Kv k="library 端點" v="角色卡／場景卡／模型註冊／uploads／assets／license 已接（見上方分頁）" mono />
        </div>
        <ActionRow>
          <button type="button" className="btn btn-sm" onClick={() => onNavigate('timeline')}>
            剪輯時間線（產出 artifacts）→
          </button>
          <button type="button" className="btn btn-sm" onClick={() => onNavigate('music')}>
            音樂與音效 →
          </button>
          <button type="button" className="btn btn-sm" onClick={() => onNavigate('training')}>
            訓練 Skill 工坊 →
          </button>
          <button type="button" className="btn btn-sm" onClick={() => onNavigate('voice')}>
            配音與聲音 →
          </button>
        </ActionRow>
      </Panel>
    </div>
  );
}
