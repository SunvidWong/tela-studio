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
import { Details, EpisodeSelect, FakeAdapterBadge, JsonBlock, Kv } from '../../components/LiveHelpers';
import { api } from '../../lib/api';
import type {
  AudioAssetOut,
  AudioDeliveryGateOut,
  AudioGenerationOut,
  MusicGenerateBody,
  MusicSelectOut,
} from '../../lib/backendTypes';
import { formatTimestamp, prettyJson, truncateText } from '../../lib/format';
import type { PageProps } from '../../lib/nav';
import { getSelectedEpisodeId, setSelectedEpisodeId } from '../../lib/selection';
import { pickEpisodeId, useEpisodeOptions } from '../../lib/useEpisodes';
import { useAction, useLiveResource } from '../../lib/useLive';
import { NoticeBar, useNotice } from '../../lib/useNotice';

type TabId = 'music' | 'sfx' | 'library' | 'tracks';

const LICENSE_OPTIONS = ['', 'unverified', 'verified', 'pending', 'rejected'];
const TRACK_TYPE_OPTIONS = ['', 'music', 'sfx', 'voice', 'dubbing', 'lipsync'];

function isFakeGeneration(generation: AudioGenerationOut): boolean {
  const label = `${generation.provider ?? ''} ${generation.model ?? ''}`.toLowerCase();
  const metadata = generation.asset?.metadata ?? {};
  return label.includes('fake') || metadata.placeholder === true || metadata.local === true;
}

export function LiveMusicSfxPage({ onNavigate }: PageProps) {
  const episodeState = useEpisodeOptions();
  const [episodeId, setEpisodeId] = useState<string | null>(() => getSelectedEpisodeId());
  const [notice, pushNotice] = useNotice();
  const action = useAction();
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
    setSelection(null);
  };

  const [tab, setTab] = useState<TabId>('music');

  /* ── 生成表單（music／sfx 共用） ───────────────────────── */
  const [prompt, setPrompt] = useState('playful ukulele and glockenspiel, storybook, warm');
  const [style, setStyle] = useState('light acoustic ukulele, glockenspiel, storybook, warm');
  const [lyrics, setLyrics] = useState('');
  const [bpm, setBpm] = useState('92');
  const [duration, setDuration] = useState('12.25');
  const [instrumental, setInstrumental] = useState(true);
  const [title, setTitle] = useState('');
  const [provider, setProvider] = useState('');
  const [language, setLanguage] = useState('en');
  const [generations, setGenerations] = useState<AudioGenerationOut[]>([]);
  const [currentGeneration, setCurrentGeneration] = useState<AudioGenerationOut | null>(null);
  const [lookupId, setLookupId] = useState('');

  /* ── 列表篩選 ─────────────────────────────────────────── */
  const [trackType, setTrackType] = useState('');
  const [trackLicense, setTrackLicense] = useState('');
  const [trackEpisodeOnly, setTrackEpisodeOnly] = useState(true);
  const [libraryLicense, setLibraryLicense] = useState('');

  const tracksRes = useLiveResource(
    () =>
      api.listAudioTracks({
        type: trackType || undefined,
        episode: trackEpisodeOnly && episodeId ? episodeId : undefined,
        license_status: trackLicense || undefined,
      }),
    [trackType, trackLicense, trackEpisodeOnly, episodeId],
  );

  const libraryRes = useLiveResource(
    () =>
      api.listMusicLibrary({
        episode: episodeId ?? undefined,
        license_status: libraryLicense || undefined,
      }),
    [episodeId, libraryLicense],
  );

  const gateRes = useLiveResource(
    () =>
      episodeId
        ? api.getAudioDeliveryGate({ episode_id: episodeId, informative: true })
        : Promise.resolve(null),
    [episodeId],
    Boolean(episodeId),
  );

  const [selection, setSelection] = useState<MusicSelectOut | null>(null);

  const busy = action.pending;

  /* ── 動作 ─────────────────────────────────────────────── */

  const generate = async (kind: 'music' | 'sfx') => {
    const body: MusicGenerateBody = {
      prompt: prompt.trim(),
      style: style.trim() || null,
      lyrics: lyrics.trim() || null,
      bpm: bpm.trim() ? Number(bpm) : null,
      duration_sec: Number(duration) || (kind === 'sfx' ? 2 : 12.25),
      instrumental,
      provider: provider.trim() || null,
      language: language.trim() || null,
      episode_id: episodeId,
      title: title.trim() || null,
    };
    const result = await action.run(() =>
      kind === 'music' ? api.generateMusic(body) : api.generateSfx(body),
    );
    if (result) {
      setCurrentGeneration(result);
      setGenerations((list) => [result, ...list].slice(0, 12));
      setLastOp(`POST /audio/${kind}:generate → ${result.id}（${result.status}）`);
      pushNotice(
        `已生成 ${result.kind} ${result.id}：asset ${result.asset_id ?? '—'}（license_status ${result.license_status ?? 'unverified'}；deliverable=${String(result.deliverable)}）`,
      );
      tracksRes.reload();
      libraryRes.reload();
      gateRes.reload();
    }
  };

  const lookupGeneration = async () => {
    const id = lookupId.trim();
    if (!id) {
      pushNotice('請輸入 generation id');
      return;
    }
    const result = await action.run(() => api.getAudioGeneration(id));
    if (result) {
      setCurrentGeneration(result);
      setLastOp(`GET /audio/generations/${result.id} → ${result.status}`);
      pushNotice(`已載入 generation ${result.id}（${result.status}）`);
    }
  };

  const selectMusic = async (asset: AudioAssetOut, trackTypeValue: 'music' | 'sfx') => {
    if (!episodeId) {
      pushNotice('請先選擇集數再選用素材（POST /episodes/{ep}/music:select）');
      return;
    }
    const result = await action.run(() =>
      api.selectEpisodeMusic(episodeId, { asset_id: asset.id, track_type: trackTypeValue }),
    );
    if (result) {
      setSelection(result);
      setLastOp(`POST /episodes/${episodeId}/music:select → cut ${result.cut_id} v${result.cut_version}`);
      pushNotice(
        `已選用 ${asset.id} 套入 cut ${result.cut_id} v${result.cut_version}（license_status ${result.license_status}；deliverable=${String(result.deliverable)}）`,
      );
      gateRes.reload();
      tracksRes.reload();
    }
  };

  const checkGateStrict = async () => {
    if (!episodeId) return;
    const result = await action.run(() =>
      api.getAudioDeliveryGate({ episode_id: episodeId, informative: false }),
    );
    if (result) {
      setLastOp(`GET /audio/delivery-gate?episode_id=${episodeId}（informative=false）→ ok=${String(result.ok)}`);
      pushNotice(`交付 gate 通過（${result.checked} 個資產）`);
    }
  };

  /* ── 欄位 ─────────────────────────────────────────────── */

  const assetColumns = (allowSelect: boolean): Column<AudioAssetOut>[] => [
    {
      key: 'asset',
      header: 'asset / prompt',
      render: (asset) => (
        <div>
          <div className="cell-strong mono">{asset.id}</div>
          <div className="cell-sub">{truncateText(asset.prompt ?? '（無 prompt）', 64)}</div>
        </div>
      ),
    },
    { key: 'type', header: 'type', render: (asset) => <Badge tone={asset.type === 'music' ? 'p0launch' : asset.type === 'sfx' ? 'p1' : 'neutral'}>{asset.type}</Badge> },
    {
      key: 'meta',
      header: '長度／provider',
      render: (asset) => (
        <div>
          <div className="mono small">{asset.duration_sec !== null ? `${asset.duration_sec}s` : '—'}</div>
          <div className="cell-sub">
            {asset.provider ?? '—'} · {asset.model ?? '—'}
          </div>
        </div>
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
    {
      key: 'at',
      header: '版本／建立',
      render: (asset) => (
        <div className="cell-sub mono small">
          v{asset.version} · ep {asset.episode_id ?? '—'}
          <br />
          {formatTimestamp(asset.created_at)}
        </div>
      ),
    },
    {
      key: 'op',
      header: '',
      align: 'right',
      render: (asset) =>
        allowSelect && (asset.type === 'music' || asset.type === 'sfx') ? (
          <div className="inline-btns">
            <button
              type="button"
              className="btn btn-sm btn-primary"
              disabled={busy || !episodeId}
              onClick={() => selectMusic(asset, asset.type as 'music' | 'sfx')}
            >
              選用
            </button>
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => pushNotice(`asset id：${asset.id}（sha256 ${truncateText(asset.sha256, 16)}）`)}
            >
              複製 id
            </button>
          </div>
        ) : (
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => pushNotice(`asset id：${asset.id}（license ${asset.license_status}；deliverable=${String(asset.deliverable)}）`)}
          >
            檢視
          </button>
        ),
    },
  ];

  const current = currentGeneration;
  const gate: AudioDeliveryGateOut | null = gateRes.data;

  return (
    <div className="page">
      <PageHeader
        index={9}
        title="音樂與音效（Live）"
        priorities={['P0-上線']}
        subtitle="POST /audio/music:generate、POST /audio/sfx:generate、GET /audio/generations/{id}、GET /audio/tracks、GET /library/music、POST /episodes/{ep}/music:select、GET /audio/delivery-gate。"
        actions={
          <>
            <button type="button" className="btn" onClick={() => onNavigate('timeline')}>
              前往剪輯時間線 →
            </button>
            <button type="button" className="btn" onClick={() => onNavigate('voice')}>
              配音與聲音 →
            </button>
          </>
        }
      />
      <NoticeBar notice={notice} />

      <Panel
        title="集數與後端狀態"
        subtitle="生成可留空 episode_id（不綁集數）；選用音軌與交付 gate 需要集數。"
        actions={
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => {
              tracksRes.reload();
              libraryRes.reload();
              gateRes.reload();
            }}
          >
            重新整理列表
          </button>
        }
      >
        <EpisodeSelect
          options={episodeState.options}
          value={episodeId}
          onChange={selectEpisode}
          loading={episodeState.loading}
          onReload={episodeState.reload}
          allowEmpty
          emptyLabel="（不指定集數）"
        />
        {episodeState.error && <ErrorBlock error={episodeState.error} onRetry={episodeState.reload} title="讀取集數失敗" />}
        {lastOp && <InfoNote tone="ok">上一個操作：{lastOp}</InfoNote>}
        {action.error && <ErrorBlock error={action.error} title="操作失敗" />}
        {busy && <LoadingBlock label="後端處理中…" />}
      </Panel>

      <div className="stat-grid stat-grid-4">
        <StatTile
          label="本次候選"
          value={generations.length}
          hint={current ? `最近：${current.id}（${current.kind}/${current.status}）` : '尚未生成'}
          tone={generations.length > 0 ? 'info' : 'neutral'}
          icon="♪"
        />
        <StatTile
          label="音樂庫"
          value={libraryRes.data ? libraryRes.data.length : '…'}
          hint="GET /library/music（music only；含 license_status）"
          tone="ok"
          icon="▤"
          onClick={() => setTab('library')}
        />
        <StatTile
          label="音軌"
          value={tracksRes.data ? tracksRes.data.length : '…'}
          hint="GET /audio/tracks（music／sfx／voice／dubbing）"
          tone="info"
          icon="#"
          onClick={() => setTab('tracks')}
        />
        <StatTile
          label="交付 gate"
          value={gate ? (gate.ok ? '通過' : `阻擋 ${gate.blocked.length}`) : '…'}
          hint={gate ? `checked ${gate.checked} · allowed ${gate.allowed.length}` : '需選擇集數'}
          tone={gate ? (gate.ok ? 'ok' : 'warn') : 'neutral'}
          icon="◈"
          onClick={() => gateRes.reload()}
        />
      </div>

      <Tabs
        items={[
          { id: 'music', label: '音樂生成', count: generations.filter((item) => item.kind === 'music').length },
          { id: 'sfx', label: '音效／環境音', count: generations.filter((item) => item.kind === 'sfx').length },
          { id: 'library', label: '音樂庫', count: libraryRes.data?.length ?? 0 },
          { id: 'tracks', label: '音軌 / audio tracks', count: tracksRes.data?.length ?? 0 },
        ]}
        active={tab}
        onChange={(id) => {
          const next = id as TabId;
          if (next === 'sfx' && duration === '12.25') setDuration('2');
          if (next === 'music' && duration === '2') setDuration('12.25');
          setTab(next);
        }}
      />

      {(tab === 'music' || tab === 'sfx') && (
        <>
          <div className="grid-2 grid-aside">
            <Panel
              title={tab === 'sfx' ? '音效／環境音生成（POST /audio/sfx:generate）' : '配樂生成（POST /audio/music:generate）'}
              subtitle="後端目前以 deterministic fake adapter 實作（provider= fake-ace-step / fake-sfx-step），回傳 placeholder audio 與完整 metadata；真實 ACE-Step 1.5 佇列列 P0-上線待接。"
            >
              <div className="live-form-grid">
                <label className="live-form-field live-form-wide">
                  <span>prompt（必填）</span>
                  <input className="input" value={prompt} onChange={(event) => setPrompt(event.target.value)} placeholder="playful ukulele and glockenspiel, storybook, warm" />
                </label>
                <label className="live-form-field live-form-wide">
                  <span>style（選填）</span>
                  <input className="input" value={style} onChange={(event) => setStyle(event.target.value)} />
                </label>
                <label className="live-form-field">
                  <span>bpm（20..300，選填）</span>
                  <input className="input" type="number" min={20} max={300} value={bpm} onChange={(event) => setBpm(event.target.value)} />
                </label>
                <label className="live-form-field">
                  <span>duration_sec（{tab === 'sfx' ? '預設 2，≤120' : '預設 12.25，≤600'}）</span>
                  <input className="input" type="number" step="0.25" value={duration} onChange={(event) => setDuration(event.target.value)} />
                </label>
                <label className="live-form-field">
                  <span>title（選填）</span>
                  <input className="input" value={title} onChange={(event) => setTitle(event.target.value)} />
                </label>
                <label className="live-form-field">
                  <span>language（選填）</span>
                  <input className="input" value={language} onChange={(event) => setLanguage(event.target.value)} placeholder="en" />
                </label>
                <label className="live-form-field">
                  <span>provider hint（選填）</span>
                  <input className="input" value={provider} onChange={(event) => setProvider(event.target.value)} placeholder="留空 = fake adapter" />
                </label>
                <label className="live-form-field field-check">
                  <input type="checkbox" checked={instrumental} onChange={(event) => setInstrumental(event.target.checked)} />
                  <span>instrumental（純音樂，無人聲）</span>
                </label>
                <label className="live-form-field live-form-wide">
                  <span>lyrics（選填；instrumental=false 時使用）</span>
                  <textarea className="editor-area" rows={3} value={lyrics} onChange={(event) => setLyrics(event.target.value)} placeholder="[Verse] Colors all around, yellow, blue and red..." />
                </label>
              </div>
              <ActionRow>
                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={busy || prompt.trim().length === 0}
                  onClick={() => generate(tab)}
                >
                  {busy ? '生成中…' : tab === 'sfx' ? '生成音效（POST /audio/sfx:generate）' : '生成配樂（POST /audio/music:generate）'}
                </button>
                <button
                  type="button"
                  className="btn"
                  onClick={() => {
                    setPrompt('gentle jingle for kids show intro, glockenspiel, bright');
                    setStyle('bright jingle, glockenspiel, 8s intro');
                    setBpm('104');
                    setDuration('8');
                    setTitle('Colors Jingle');
                    setTab('music');
                  }}
                >
                  套用片頭 jingle 範例
                </button>
              </ActionRow>
              <InfoNote tone="info">
                送出帶 Idempotency-Key（client 自動產生）；fake adapter 同步回 201，狀態直接 succeeded；真實 adapter 會先回 queued／started，再用 GET /audio/generations/{'{id}'} 查詢。
              </InfoNote>
            </Panel>

            <Panel title="查詢 generation（GET /audio/generations/{id}）" subtitle="貼上 generation id 可重新查詢狀態、asset、license_status 與 delivery_reasons。">
              <div className="live-form-grid">
                <label className="live-form-field live-form-wide">
                  <span>generation id</span>
                  <input className="input mono" value={lookupId} onChange={(event) => setLookupId(event.target.value)} placeholder="musicgen_… / sfxgen_…" />
                </label>
              </div>
              <ActionRow>
                <button type="button" className="btn" disabled={busy} onClick={lookupGeneration}>
                  {busy ? '查詢中…' : '查詢 generation'}
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={!generations[0]}
                  onClick={() => setLookupId(generations[0]?.id ?? '')}
                >
                  帶入最近一筆
                </button>
              </ActionRow>
              {current && (
                <div className="result-box">
                  <div className="inline-tags">
                    <Badge tone={current.status === 'succeeded' ? 'ok' : current.status === 'failed' ? 'danger' : 'info'}>{current.status}</Badge>
                    <Badge tone={current.kind === 'sfx' ? 'p1' : 'p0launch'}>{current.kind}</Badge>
                    <StateBadge state={current.license_status ?? 'unverified'} />
                    <FakeAdapterBadge
                      name={current.provider}
                      version={current.model}
                      note="依後端回傳 provider／model 與 asset.metadata 判斷是否為 fake adapter"
                    />
                    {isFakeGeneration(current) && <Badge tone="warn">asset metadata.placeholder=true</Badge>}
                  </div>
                  <div className="kv-grid">
                    <Kv k="generation" v={current.id} mono />
                    <Kv k="asset_id" v={current.asset_id ?? '—'} mono />
                    <Kv k="provider / model" v={`${current.provider ?? '—'} · ${current.model ?? '—'} · ${current.model_snapshot ?? '—'}`} mono />
                    <Kv k="request_id" v={current.request_id ?? '—'} mono />
                    <Kv k="route" v={current.route ?? '—'} mono />
                    <Kv k="deliverable" v={`${String(current.deliverable)}（${current.delivery_reasons.join('、') || '無阻擋'}）`} tone={current.deliverable ? 'ok' : 'warn'} />
                    <Kv k="error" v={current.error ?? '—'} tone={current.error ? 'danger' : undefined} />
                    <Kv k="created / finished" v={`${formatTimestamp(current.created_at)} → ${formatTimestamp(current.finished_at)}`} mono />
                  </div>
                  {current.asset && (
                    <>
                      <div className="kv-grid">
                        <Kv k="asset" v={`${current.asset.id} v${current.asset.version} · ${current.asset.duration_sec ?? '—'}s`} mono />
                        <Kv k="lufs / true peak" v={`${current.asset.lufs ?? '—'} LUFS · ${current.asset.true_peak_db ?? '—'} dBTP`} mono />
                        <Kv k="path" v={current.asset.path ?? '—'} mono />
                        <Kv k="sha256" v={truncateText(current.asset.sha256, 24)} mono />
                      </div>
                      <div className="cell-sub">
                        asset.metadata：{prettyJson(current.asset.metadata)}
                      </div>
                    </>
                  )}
                  <Details summary="generation request／result JSON">
                    <JsonBlock value={{ request: current.request, result: current.result }} />
                  </Details>
                </div>
              )}
            </Panel>
          </div>

          <Panel
            title="交付 gate 與 license 提示（GET /audio/delivery-gate）"
            subtitle="license_status 預設 unverified；未確認授權不可進入 delivered；voice 同意撤銷也會阻擋。"
            actions={
              <div className="inline-tags">
                <button type="button" className="btn btn-sm" onClick={gateRes.reload} disabled={gateRes.loading || !episodeId}>
                  {gateRes.loading ? '檢查中…' : '重新檢查 gate'}
                </button>
                <button type="button" className="btn btn-sm" onClick={checkGateStrict} disabled={busy || !episodeId}>
                  非 informative 檢查（409）
                </button>
              </div>
            }
          >
            {!episodeId && <InfoNote tone="warn">請先在上方選擇集數，才能查詢該集數的音訊交付 gate。</InfoNote>}
            {gateRes.error && <ErrorBlock error={gateRes.error} onRetry={gateRes.reload} title="讀取交付 gate 失敗" />}
            {gate && (
              <div className="result-box">
                <div className="inline-tags">
                  <Badge tone={gate.ok ? 'ok' : 'warn'}>{gate.ok ? 'gate 通過' : `gate 阻擋 ${gate.blocked.length}`}</Badge>
                  <Badge tone="neutral">checked {gate.checked}</Badge>
                  <Badge tone={gate.allowed.length > 0 ? 'ok' : 'neutral'}>allowed {gate.allowed.length}</Badge>
                </div>
                {gate.blocked.length > 0 && (
                  <table className="table table-dense">
                    <thead>
                      <tr>
                        <th>asset_id</th>
                        <th>reasons</th>
                      </tr>
                    </thead>
                    <tbody>
                      {gate.blocked.map((item, index) => (
                        <tr key={`${item.asset_id ?? 'none'}-${index}`}>
                          <td className="mono small">{item.asset_id ?? '（cut／episode）'}</td>
                          <td>
                            {item.reasons.map((reason) => (
                              <Badge key={reason} tone="danger">
                                {reason}
                              </Badge>
                            ))}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
                <Details summary="gate 原始 JSON">
                  <JsonBlock value={gate} />
                </Details>
              </div>
            )}
            <InfoNote tone="info">
              POST /episodes/{'{ep}'}/music:select 會把 asset 寫入最新 draft cut 的 tracks（或從 frozen cut 建立新 draft），回傳 license_status／deliverable／warnings；deliver 時 audio_license gate 會再次檢查。
            </InfoNote>
          </Panel>
        </>
      )}

      {tab === 'library' && (
        <Panel
          title="音樂庫（GET /library/music）"
          subtitle="music 類型音訊資產：來源、模型、版本、license_status、deliverable；可用 episode／license_status 篩選。"
          padded={false}
          actions={
            <div className="inline-tags">
              <label className="live-form-field">
                <span>license_status</span>
                <select className="input live-inline-input" value={libraryLicense} onChange={(event) => setLibraryLicense(event.target.value)}>
                  {LICENSE_OPTIONS.map((value) => (
                    <option key={value || 'all'} value={value}>
                      {value || '全部'}
                    </option>
                  ))}
                </select>
              </label>
              <button type="button" className="btn btn-sm" onClick={libraryRes.reload} disabled={libraryRes.loading}>
                {libraryRes.loading ? '載入中…' : '重新整理'}
              </button>
            </div>
          }
        >
          {libraryRes.loading && !libraryRes.data && (
            <div className="panel-body">
              <LoadingBlock label="讀取音樂庫中…" />
            </div>
          )}
          {libraryRes.error && (
            <div className="panel-body">
              <ErrorBlock error={libraryRes.error} onRetry={libraryRes.reload} title="讀取音樂庫失敗" />
            </div>
          )}
          {libraryRes.data && libraryRes.data.length === 0 && (
            <EmptyState icon="♪" title="音樂庫目前沒有 music 資產" description="先用音樂生成表單產生候選（POST /audio/music:generate），fake adapter 會寫入一筆 asset。" />
          )}
          {libraryRes.data && libraryRes.data.length > 0 && (
            <Table columns={assetColumns(true)} rows={libraryRes.data} rowKey={(asset) => asset.id} dense />
          )}
          <div className="panel-foot-note">
            目前後端沒有「把 license_status 改成 verified」的端點：此頁只顯示狀態與 delivery_reasons；授權確認需由後端／資料庫流程處理。
          </div>
        </Panel>
      )}

      {tab === 'tracks' && (
        <Panel
          title="音軌／音訊資產（GET /audio/tracks）"
          subtitle="可用 type、episode、license_status 篩選；包含 music／sfx／voice／dubbing／lipsync。"
          padded={false}
          actions={
            <div className="inline-tags">
              <label className="live-form-field">
                <span>type</span>
                <select className="input live-inline-input" value={trackType} onChange={(event) => setTrackType(event.target.value)}>
                  {TRACK_TYPE_OPTIONS.map((value) => (
                    <option key={value || 'all'} value={value}>
                      {value || '全部'}
                    </option>
                  ))}
                </select>
              </label>
              <label className="live-form-field">
                <span>license_status</span>
                <select className="input live-inline-input" value={trackLicense} onChange={(event) => setTrackLicense(event.target.value)}>
                  {LICENSE_OPTIONS.map((value) => (
                    <option key={value || 'all'} value={value}>
                      {value || '全部'}
                    </option>
                  ))}
                </select>
              </label>
              <label className="live-form-field field-check">
                <input type="checkbox" checked={trackEpisodeOnly} onChange={(event) => setTrackEpisodeOnly(event.target.checked)} />
                <span>只顯示目前集數</span>
              </label>
              <button type="button" className="btn btn-sm" onClick={tracksRes.reload} disabled={tracksRes.loading}>
                {tracksRes.loading ? '載入中…' : '重新整理'}
              </button>
            </div>
          }
        >
          {tracksRes.loading && !tracksRes.data && (
            <div className="panel-body">
              <LoadingBlock label="讀取音軌中…" />
            </div>
          )}
          {tracksRes.error && (
            <div className="panel-body">
              <ErrorBlock error={tracksRes.error} onRetry={tracksRes.reload} title="讀取音軌失敗" />
            </div>
          )}
          {tracksRes.data && tracksRes.data.length === 0 && (
            <EmptyState icon="♪" title="沒有符合條件的音軌" description="調整篩選條件，或先生成配樂／音效。" />
          )}
          {tracksRes.data && tracksRes.data.length > 0 && (
            <Table columns={assetColumns(true)} rows={tracksRes.data} rowKey={(asset) => asset.id} dense />
          )}
          <div className="panel-foot-note">
            選用成功後會回傳 cut_id／cut_version／tracks／warnings；tracks 變更會使已凍結 cut 標 stale，需重新 approve 與交付。
          </div>
        </Panel>
      )}

      {selection && (
        <Panel title="選用結果（POST /episodes/{ep}/music:select）" subtitle="已把 asset 寫入 episode cut 的 tracks；license／deliverable 狀態如下。">
          <div className="result-box">
            <div className="inline-tags">
              <Badge tone="ok">selection {selection.id}</Badge>
              <Badge tone="neutral">
                cut {selection.cut_id} v{selection.cut_version}（{selection.cut_status}）
              </Badge>
              <StateBadge state={selection.license_status} />
              <Badge tone={selection.deliverable ? 'ok' : 'warn'}>{selection.deliverable ? '可交付' : '不可交付'}</Badge>
            </div>
            <div className="kv-grid">
              <Kv k="episode／asset" v={`${selection.episode_id} · ${selection.asset_id}（${selection.track_type}）`} mono />
              <Kv k="warnings" v={selection.warnings.join('；') || '無'} tone={selection.warnings.length > 0 ? 'warn' : 'ok'} />
              <Kv k="delivery_reasons" v={selection.delivery_reasons.join('、') || '—'} />
              <Kv k="tracks" v={selection.tracks.map((track) => `${track.type}:${track.asset_id}@v${track.version}`).join(' / ') || '—'} mono />
            </div>
            <ActionRow>
              <button type="button" className="btn btn-sm" onClick={() => onNavigate('timeline')}>
                前往剪輯時間線檢視 tracks →
              </button>
              <button type="button" className="btn btn-sm" onClick={() => setSelection(null)}>
                關閉
              </button>
            </ActionRow>
          </div>
        </Panel>
      )}

      <Panel title="已知限制與後端待接" subtitle="下列能力後端目前沒有端點，或仍是 fake adapter；UI 明確標示。">
        <div className="stack">
          <BackendPendingNote>
            真實 ACE-Step 1.5 佇列與音訊檔：目前 audio_api 預設注入 deterministic fake adapters（fake-ace-step／fake-sfx-step），回傳 placeholder JSON 與完整 metadata；切換為真實 provider 只需後端替換 app.state.audio_adapters。
          </BackendPendingNote>
          <BackendPendingNote>
            license_status 確認（verified）端點、音樂庫標籤編輯與音檔上傳端點目前未提供；status 只由後端寫入（例如 voice 同意撤銷會把相關 asset 標 stale）。
          </BackendPendingNote>
          <BackendPendingNote>
            loop／fade、多候選（同一次生成 2–4 首）與試聽播放器：後端目前一次生成回一個 asset，無候選集合或音訊串流端點；本頁只顯示 placeholder 與 metadata。
          </BackendPendingNote>
        </div>
        <ActionRow>
          <button type="button" className="btn btn-sm" onClick={() => onNavigate('voice')}>
            配音與聲音（delivery gate／dialogue-strategy）→
          </button>
          <button type="button" className="btn btn-sm" onClick={() => onNavigate('assets')}>
            資產庫（音樂庫／artifacts）→
          </button>
        </ActionRow>
      </Panel>
    </div>
  );
}
