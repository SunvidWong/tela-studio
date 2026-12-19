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
import { BackendPendingNote, ErrorBlock, LoadingBlock } from '../../components/LiveStates';
import { EpisodeSelect, JsonBlock, Kv } from '../../components/LiveHelpers';
import { api, artifactContentUrl } from '../../lib/api';
import type { ArtifactOut, AudioAssetOut, TrainingSkillOut, VoiceOut } from '../../lib/backendTypes';
import { ASSETS } from '../../lib/mock';
import { formatTimestamp, truncateText } from '../../lib/format';
import type { PageProps } from '../../lib/nav';
import { getSelectedEpisodeId, setSelectedEpisodeId } from '../../lib/selection';
import { pickEpisodeId, useEpisodeOptions } from '../../lib/useEpisodes';
import { useAction, useLiveResource } from '../../lib/useLive';
import { NoticeBar, useNotice } from '../../lib/useNotice';

type TabId = 'artifacts' | 'music' | 'skills' | 'voices' | 'mock';

export function LiveAssetsPage({ onNavigate }: PageProps) {
  const episodeState = useEpisodeOptions();
  const [episodeId, setEpisodeId] = useState<string | null>(() => getSelectedEpisodeId());
  const [notice, pushNotice] = useNotice();
  const action = useAction();
  const [lastOp, setLastOp] = useState<string | null>(null);
  const [tab, setTab] = useState<TabId>('artifacts');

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

  const mockAssets = ASSETS.filter((asset) => asset.kind === '角色卡' || asset.kind === '場景卡' || asset.kind === '檢查點');
  const artifacts = artifactsRes.data?.artifacts ?? [];

  return (
    <div className="page">
      <PageHeader
        index={11}
        title="資產庫（Live）"
        priorities={['P0-MVP']}
        subtitle="後端可用的資產來源：episode artifacts、GET /library/music、GET /training/skills、GET /voices；角色卡／場景卡／檢查點無端點，維持 mock 並明確標示。"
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

      <div className="stat-grid stat-grid-5">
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
          label="其他資產"
          value={`${mockAssets.length}（mock）`}
          hint="角色卡／場景卡／檢查點：後端待接"
          tone="muted"
          icon="◇"
          onClick={() => setTab('mock')}
        />
      </div>

      {action.error && <ErrorBlock error={action.error} title="操作失敗" />}
      {busy && <LoadingBlock label="後端處理中…" />}

      <Tabs
        items={[
          { id: 'artifacts', label: '剪輯產物 artifacts', count: artifactsRes.data?.count ?? 0 },
          { id: 'music', label: '音樂庫', count: musicRes.data?.length ?? 0 },
          { id: 'skills', label: '訓練 Skill（LoRA）', count: skillsRes.data?.length ?? 0 },
          { id: 'voices', label: '角色聲音卡', count: voicesRes.data?.length ?? 0 },
          { id: 'mock', label: '其他（mock／後端待接）', count: mockAssets.length },
        ]}
        active={tab}
        onChange={(id) => setTab(id as TabId)}
      />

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
              後端目前沒有「上傳資產」或「刪除 artifact」端點；artifacts 由後期流程建立，刪除列 admin／P1。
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
            參考音檔目前只存路徑字串（<tela-root>/library/voices），沒有音檔串流或上傳端點。
          </div>
        </Panel>
      )}

      {tab === 'mock' && (
        <>
          <InfoNote tone="info">
            <Badge tone="muted">mock／後端待接</Badge> 以下為 mock.ts 的展示資料：後端目前沒有角色卡、場景卡、LoRA 上傳或檢查點管理端點（GET /assets 不存在）；表格不假裝來自後端。
          </InfoNote>
          <Panel title="角色卡／場景卡／檢查點（mock 展示，後端待接）" subtitle="資料來源：src/lib/mock.ts ASSETS；實際 backend 尚無 /assets 清單、上傳、編輯與烘焙端點。">
            <div className="asset-grid">
              {mockAssets.map((asset) => (
                <div className="asset-card" key={asset.id}>
                  <div className="asset-swatch" style={{ background: `linear-gradient(135deg, ${asset.swatch}, color-mix(in srgb, ${asset.swatch} 55%, #111))` }}>
                    <span className="asset-kind">{asset.kind}</span>
                    <Badge tone="muted">後端待接</Badge>
                  </div>
                  <div className="asset-body">
                    <div className="asset-head">
                      <div className="asset-name">{asset.name}</div>
                      <StateBadge state={asset.state} />
                    </div>
                    <div className="asset-desc">{asset.description}</div>
                    <div className="asset-meta mono">{asset.meta}</div>
                    <div className="inline-tags">
                      {asset.tags.map((tag) => (
                        <Badge key={tag} tone="neutral">
                          #{tag}
                        </Badge>
                      ))}
                    </div>
                  </div>
                </div>
              ))}
            </div>
            <ActionRow>
              <button type="button" className="btn btn-sm" disabled onClick={() => undefined} title="後端尚無上傳端點">
                ⬆ 上傳資產（後端待接）
              </button>
              <button type="button" className="btn btn-sm" onClick={() => pushNotice('磁碟空間／C: 守衛無查詢端點：規劃值 P: 剩 1.86 TB、C: 禁止寫入（mock）')}>
                檢查磁碟空間（mock）
              </button>
              <button type="button" className="btn btn-sm" onClick={() => onNavigate('settings')}>
                設定（路徑規劃）→
              </button>
            </ActionRow>
            <div className="kv-grid">
              <Kv k="角色卡" v={`${mockAssets.filter((asset) => asset.kind === '角色卡').length} 張（mock）`} />
              <Kv k="場景卡" v={`${mockAssets.filter((asset) => asset.kind === '場景卡').length} 張（mock）`} />
              <Kv k="檢查點" v={`${mockAssets.filter((asset) => asset.kind === '檢查點').length} 個（mock）`} />
              <Kv k="磁碟" v="D:/D:/B: 規劃值；C: 禁止寫入（後端無 /system/disk 端點）" mono />
            </div>
          </Panel>
          <Panel title="其他後端待接的資產端點" subtitle="以下端點目前不存在於 integration branch。">
            <div className="stack">
              <BackendPendingNote>GET /assets、GET /assets/{'{id}'}、GET /assets/{'{id}'}/thumb：無清單／縮圖端點；目前只有 episode artifacts 有內容端點（GET /episodes/{'{ep}'}/artifacts/{'{id}'}/content）。</BackendPendingNote>
              <BackendPendingNote>角色卡／場景卡 CRUD、參考圖上傳、角色 embedding 相似度（P1）、tela 檢查點清單與 quantize --lora 烘焙端點（目前僅 training 的 fake baker）。</BackendPendingNote>
              <BackendPendingNote>磁碟空間檢查與保留策略、C: 零寫入掃描結果：尚無查詢端點（規劃值只顯示在設定頁）。</BackendPendingNote>
            </div>
          </Panel>
        </>
      )}

      <Panel title="資產總覽（後端真實資料）" subtitle="以上列表皆來自 GET /episodes/{ep}/artifacts、/library/music、/training/skills、/voices；快速跳轉各管理頁。">
        <div className="kv-grid">
          <Kv k="artifacts" v={artifactsRes.data ? `${artifactsRes.data.count} 筆（${episodeId ?? '—'}）` : '—'} mono />
          <Kv k="music library" v={musicRes.data ? `${musicRes.data.length} 筆` : '—'} mono />
          <Kv k="training skills" v={skillsRes.data ? `${skillsRes.data.length} 筆` : '—'} mono />
          <Kv k="voices" v={voicesRes.data ? `${voicesRes.data.length} 張` : '—'} mono />
          <Kv k="mock 其他" v={`${mockAssets.length} 筆（角色卡／場景卡／檢查點）`} mono />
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
