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
import { api } from '../../lib/api';
import type {
  BackendAudioPolicy,
  EpisodeSummaryOut,
} from '../../lib/backendTypes';
import { AUDIO_POLICY_META, EPISODE_STAGE_LABELS } from '../../lib/mock';
import { parseCommaList, parseLines, truncateText } from '../../lib/format';
import type { PageProps } from '../../lib/nav';
import { setSelectedEpisodeId, setSelectedSeriesId, getSelectedSeriesId } from '../../lib/selection';
import { useAction, useLiveResource } from '../../lib/useLive';
import { NoticeBar, useNotice } from '../../lib/useNotice';

const POLICIES: BackendAudioPolicy[] = ['native', 'native_music_off', 'external_dub'];

export function LiveSeriesPage({ onNavigate }: PageProps) {
  const [selectedId, setSelectedId] = useState<string | null>(() => getSelectedSeriesId());
  const [showCreate, setShowCreate] = useState(false);
  const [showEpisodeForm, setShowEpisodeForm] = useState(false);
  const [policyDraft, setPolicyDraft] = useState<BackendAudioPolicy | null>(null);
  const [notice, pushNotice] = useNotice();

  const [seriesName, setSeriesName] = useState('');
  const [seriesIdInput, setSeriesIdInput] = useState('');
  const [aspect, setAspect] = useState<'16:9' | '9:16'>('16:9');
  const [frameCount, setFrameCount] = useState('294');
  const [fps, setFps] = useState('24');
  const [newAudioPolicy, setNewAudioPolicy] = useState<BackendAudioPolicy>('native');
  const [styleLora, setStyleLora] = useState('');
  const [ruleSetVersion, setRuleSetVersion] = useState('2026-11');
  const [characters, setCharacters] = useState('ollie, pinch, stella');

  const [epTitle, setEpTitle] = useState('');
  const [epNumber, setEpNumber] = useState('');
  const [epTargets, setEpTargets] = useState('');
  const [epPriority, setEpPriority] = useState('0');

  const listRes = useLiveResource(() => api.listSeries(), []);
  const selectedSeries = listRes.data?.find((series) => series.id === selectedId) ?? null;

  useEffect(() => {
    if (!listRes.data || listRes.data.length === 0) return;
    if (!selectedId || !listRes.data.some((series) => series.id === selectedId)) {
      const first = listRes.data[0].id;
      setSelectedId(first);
      setSelectedSeriesId(first);
    }
  }, [listRes.data, selectedId]);

  useEffect(() => {
    setPolicyDraft(null);
  }, [selectedId, selectedSeries?.version]);

  const episodesRes = useLiveResource(
    () => (selectedId ? api.listEpisodes(selectedId) : Promise.resolve([])),
    [selectedId],
    Boolean(selectedId),
  );

  const policyAction = useAction();
  const createAction = useAction();
  const episodeAction = useAction();

  const selectSeries = (id: string) => {
    setSelectedId(id);
    setSelectedSeriesId(id);
    setPolicyDraft(null);
  };

  const currentPolicy: BackendAudioPolicy = policyDraft ?? selectedSeries?.audio_policy ?? 'native';
  const policyDirty = Boolean(selectedSeries && policyDraft && policyDraft !== selectedSeries.audio_policy);

  const savePolicy = async () => {
    if (!selectedSeries || !policyDraft) return;
    const updated = await policyAction.run(() =>
      api.updateAudioPolicy(selectedSeries.id, {
        expected_version: selectedSeries.version,
        audio_policy: policyDraft,
      }),
    );
    if (updated) {
      pushNotice(`已儲存 ${updated.id} 的 audio_policy = ${updated.audio_policy}（version v${updated.version}）`);
      setPolicyDraft(null);
      listRes.reload();
    }
  };

  const createSeries = async () => {
    if (!seriesName.trim()) {
      pushNotice('請輸入系列名稱');
      return;
    }
    const body = {
      id: seriesIdInput.trim() || null,
      name: seriesName.trim(),
      aspect,
      frame_count: Number(frameCount) || 294,
      fps: Number(fps) || 24,
      audio_policy: newAudioPolicy,
      style_lora: styleLora.trim() || null,
      rule_set_version: ruleSetVersion.trim() || '2026-11',
      characters: parseCommaList(characters),
    };
    const created = await createAction.run(() => api.createSeries(body));
    if (created) {
      pushNotice(`已建立系列 ${created.id}（name=${created.name ?? '—'}）`);
      setSelectedId(created.id);
      setSelectedSeriesId(created.id);
      setShowCreate(false);
      setSeriesName('');
      setSeriesIdInput('');
      setStyleLora('');
      listRes.reload();
    }
  };

  const createEpisode = async () => {
    if (!selectedId) return;
    const body = {
      title: epTitle.trim() || null,
      number: epNumber.trim() ? Number(epNumber) : null,
      target_sentences: parseLines(epTargets),
      priority: Number(epPriority) || 0,
    };
    const created = await episodeAction.run(() => api.createEpisode(selectedId, body));
    if (created) {
      pushNotice(`已建立集數 ${created.id}（${created.title ?? '未命名'}）`);
      setSelectedEpisodeId(created.id);
      setEpTitle('');
      setEpNumber('');
      setEpTargets('');
      setEpPriority('0');
      setShowEpisodeForm(false);
      episodesRes.reload();
      listRes.reload();
    }
  };

  const episodeColumns: Column<EpisodeSummaryOut>[] = [
    {
      key: 'ep',
      header: '集數',
      render: (ep) => (
        <div>
          <div className="cell-strong">
            <span className="mono">{ep.id}</span> {ep.title ?? '（未命名）'}
          </div>
          <div className="cell-sub">
            number {ep.number ?? '—'} · 建立於 {ep.created_at ?? '—'}
          </div>
        </div>
      ),
    },
    {
      key: 'status',
      header: '狀態',
      render: (ep) => <StateBadge state={ep.status ?? 'pending'} label={ep.status ?? '未設定'} />,
    },
    {
      key: 'script',
      header: '劇本版本',
      render: (ep) => <span className="mono">v{ep.current_script_version}</span>,
    },
    {
      key: 'targets',
      header: '目標句',
      render: (ep) =>
        ep.target_sentences.length === 0 ? (
          <span className="muted">—</span>
        ) : (
          <div className="inline-tags">
            {ep.target_sentences.slice(0, 3).map((target) => (
              <Badge key={target} tone="neutral">
                {truncateText(target, 26)}
              </Badge>
            ))}
          </div>
        ),
    },
    { key: 'priority', header: '優先級', align: 'center', render: (ep) => <span className="mono">{ep.priority}</span> },
    {
      key: 'ops',
      header: '',
      align: 'right',
      render: (ep) => (
        <div className="inline-btns">
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => {
              setSelectedSeriesId(ep.series_id);
              setSelectedEpisodeId(ep.id);
              onNavigate('script');
            }}
          >
            劇本分鏡 →
          </button>
          <button
            type="button"
            className="btn btn-sm btn-primary"
            onClick={() => {
              setSelectedSeriesId(ep.series_id);
              setSelectedEpisodeId(ep.id);
              onNavigate('episode');
            }}
          >
            集數詳情 →
          </button>
        </div>
      ),
    },
  ];

  return (
    <div className="page">
      <PageHeader
        index={2}
        title="系列（Live）"
        subtitle="GET／POST /series、GET／POST /series/{id}/episodes、PUT /series/{id}/audio-policy；所有寫入帶 expected_version 與 Idempotency-Key。"
        actions={
          <>
            <button type="button" className="btn" onClick={listRes.reload} disabled={listRes.loading}>
              {listRes.loading ? '重新整理中…' : '重新整理'}
            </button>
            <button type="button" className="btn btn-primary" onClick={() => setShowCreate((value) => !value)}>
              {showCreate ? '收合表單' : '＋ 新建系列'}
            </button>
          </>
        }
      />
      <NoticeBar notice={notice} />

      {showCreate && (
        <Panel
          title="新建系列（POST /series）"
          subtitle="id 可留空由後端產生；aspect／frame_count／fps／audio_policy 對齊後端 SeriesCreate。"
        >
          <div className="live-form-grid">
            <label className="live-form-field">
              <span>名稱（必填）</span>
              <input className="input" value={seriesName} onChange={(e) => setSeriesName(e.target.value)} placeholder="Ollie 兒童英語系列" />
            </label>
            <label className="live-form-field">
              <span>系列 id（選填）</span>
              <input className="input" value={seriesIdInput} onChange={(e) => setSeriesIdInput(e.target.value)} placeholder="ollie" />
            </label>
            <label className="live-form-field">
              <span>畫幅</span>
              <select className="input" value={aspect} onChange={(e) => setAspect(e.target.value as '16:9' | '9:16')}>
                <option value="16:9">16:9</option>
                <option value="9:16">9:16</option>
              </select>
            </label>
            <label className="live-form-field">
              <span>frame_count</span>
              <input className="input" type="number" value={frameCount} onChange={(e) => setFrameCount(e.target.value)} />
            </label>
            <label className="live-form-field">
              <span>fps</span>
              <input className="input" type="number" step="0.01" value={fps} onChange={(e) => setFps(e.target.value)} />
            </label>
            <label className="live-form-field">
              <span>audio_policy</span>
              <select className="input" value={newAudioPolicy} onChange={(e) => setNewAudioPolicy(e.target.value as BackendAudioPolicy)}>
                {POLICIES.map((policy) => (
                  <option key={policy} value={policy}>
                    {policy}
                  </option>
                ))}
              </select>
            </label>
            <label className="live-form-field">
              <span>style_lora</span>
              <input className="input" value={styleLora} onChange={(e) => setStyleLora(e.target.value)} placeholder="3dsrx" />
            </label>
            <label className="live-form-field">
              <span>rule_set_version</span>
              <input className="input" value={ruleSetVersion} onChange={(e) => setRuleSetVersion(e.target.value)} />
            </label>
            <label className="live-form-field live-form-wide">
              <span>characters（逗號分隔）</span>
              <input className="input" value={characters} onChange={(e) => setCharacters(e.target.value)} />
            </label>
          </div>
          <ActionRow>
            <button type="button" className="btn btn-primary" disabled={createAction.pending} onClick={createSeries}>
              {createAction.pending ? '建立中…' : '建立系列（POST /series）'}
            </button>
            <button type="button" className="btn" onClick={() => setShowCreate(false)}>
              取消
            </button>
          </ActionRow>
          {createAction.error && <ErrorBlock error={createAction.error} title="建立系列失敗" />}
        </Panel>
      )}

      {listRes.loading && !listRes.data && <LoadingBlock label="讀取系列清單中…" />}
      {listRes.error && <ErrorBlock error={listRes.error} onRetry={listRes.reload} title="讀取系列失敗" />}

      {listRes.data && listRes.data.length === 0 && (
        <EmptyState
          icon="▤"
          title="後端尚無系列"
          description="請建立第一個系列（POST /series）；需要 produce scope 的 token。"
          action={
            <button type="button" className="btn btn-primary" onClick={() => setShowCreate(true)}>
              ＋ 新建系列
            </button>
          }
        />
      )}

      {listRes.data && listRes.data.length > 0 && (
        <>
          <Tabs
            items={listRes.data.map((series) => ({ id: series.id, label: series.name ?? series.id }))}
            active={selectedSeries?.id ?? selectedId ?? ''}
            onChange={selectSeries}
          />

          {selectedSeries && (
            <>
              <div className="stat-grid stat-grid-4">
                <StatTile label="系列" value={selectedSeries.id} hint={selectedSeries.name ?? '—'} tone="info" icon="▤" />
                <StatTile
                  label="畫幅／解析度"
                  value={`${selectedSeries.aspect} · ${selectedSeries.width}×${selectedSeries.height}`}
                  hint={`${selectedSeries.frame_count} 幀 @ ${selectedSeries.fps}fps = ${selectedSeries.duration_seconds}s／段`}
                  tone="p0mvp"
                  icon="#"
                />
                <StatTile
                  label="audio_policy"
                  value={selectedSeries.audio_policy}
                  hint={`expected_version v${selectedSeries.version} · 儲存前請重新整理避免 409`}
                  tone={selectedSeries.audio_policy === 'native' ? 'ok' : 'warn'}
                  icon="♪"
                />
                <StatTile
                  label="集數"
                  value={episodesRes.data ? episodesRes.data.length : '…'}
                  hint={`規則集 ${selectedSeries.rule_set_version} · 角色 ${selectedSeries.characters.join('、') || '—'}`}
                  tone="ok"
                  icon="≡"
                />
              </div>

              <div className="grid-2 grid-aside">
                <Panel
                  title={selectedSeries.name ?? selectedSeries.id}
                  subtitle={`系列 id：${selectedSeries.id} · version v${selectedSeries.version}`}
                  actions={
                    <Badge tone={selectedSeries.aspect === '16:9' ? 'info' : 'p1'}>
                      {selectedSeries.aspect} · {selectedSeries.width}×{selectedSeries.height}
                    </Badge>
                  }
                >
                  <div className="kv-grid">
                    <div className="kv">
                      <span className="kv-key">幀數／fps</span>
                      <span className="kv-val mono">
                        {selectedSeries.frame_count} 幀 @ {selectedSeries.fps}fps = {selectedSeries.duration_seconds}s
                      </span>
                    </div>
                    <div className="kv">
                      <span className="kv-key">風格 LoRA</span>
                      <span className="kv-val">{selectedSeries.style_lora ?? '—'}</span>
                    </div>
                    <div className="kv">
                      <span className="kv-key">規則集</span>
                      <span className="kv-val mono">{selectedSeries.rule_set_version}</span>
                    </div>
                    <div className="kv">
                      <span className="kv-key">sampling preset / segments</span>
                      <span className="kv-val mono">
                        {selectedSeries.sampling_preset} · {selectedSeries.segment_count}
                      </span>
                    </div>
                    <div className="kv">
                      <span className="kv-key">角色</span>
                      <span className="kv-val">{selectedSeries.characters.join('、') || '—'}</span>
                    </div>
                    <div className="kv">
                      <span className="kv-key">更新時間</span>
                      <span className="kv-val mono">{selectedSeries.updated_at ?? '—'}</span>
                    </div>
                  </div>

                  <div className="list-divider" />
                  <h3 className="section-title">audio_policy（PUT /series/{selectedSeries.id}/audio-policy）</h3>
                  <div className="policy-grid">
                    {POLICIES.map((policy) => {
                      const meta = AUDIO_POLICY_META[policy];
                      const checked = currentPolicy === policy;
                      return (
                        <button
                          type="button"
                          key={policy}
                          className={`policy-card ${checked ? 'is-active' : ''}`}
                          onClick={() => setPolicyDraft(policy)}
                          aria-pressed={checked}
                        >
                          <div className="policy-head">
                            <span className="radio" aria-hidden="true">{checked ? '●' : '○'}</span>
                            <span className="mono policy-name">{meta.label}</span>
                            <Badge tone={policy === 'native' ? 'ok' : policy === 'external_dub' ? 'info' : 'warn'}>{meta.badge}</Badge>
                          </div>
                          <div className="policy-desc">{meta.description}</div>
                          <div className="policy-detail">{meta.detail}</div>
                        </button>
                      );
                    })}
                  </div>
                  <ActionRow>
                    <button
                      type="button"
                      className="btn btn-primary"
                      disabled={!policyDirty || policyAction.pending}
                      onClick={savePolicy}
                    >
                      {policyAction.pending ? '儲存中…' : '儲存音訊政策'}
                    </button>
                    <button type="button" className="btn" onClick={() => setPolicyDraft(null)} disabled={!policyDraft}>
                      還原為已儲存值（{selectedSeries.audio_policy}）
                    </button>
                    <button type="button" className="btn" onClick={listRes.reload} disabled={listRes.loading}>
                      重新載入系列
                    </button>
                  </ActionRow>
                  {policyDirty && (
                    <InfoNote tone="warn">
                      尚未儲存：目前選 {policyDraft}，已儲存值為 {selectedSeries.audio_policy}。送出時帶 expected_version=
                      {selectedSeries.version}；若版本已被其他操作更新會回 409 stale_version。
                    </InfoNote>
                  )}
                  {policyAction.error && <ErrorBlock error={policyAction.error} title="儲存音訊政策失敗" />}
                </Panel>

                <Panel title="10 階段圖例與說明" subtitle="10 階段進度條由劇本／生成／審核流程推進；live 模式只顯示後端既有欄位。">
                  <div className="stage-legend">
                    {EPISODE_STAGE_LABELS.map((label, i) => (
                      <div className="stage-legend-item" key={label}>
                        <span className="legend-index">{i + 1}</span>
                        <span>{label}</span>
                        {i === 0 && <Badge tone="neutral">立項</Badge>}
                        {i === 2 && <Badge tone="p0mvp">Q0</Badge>}
                        {i === 5 && <Badge tone="info">Q1 + Q1a</Badge>}
                        {i === 6 && <Badge tone="shadow">Q2 · VLM 影子</Badge>}
                        {i === 9 && <Badge tone="warn">Q3</Badge>}
                      </div>
                    ))}
                  </div>
                  <div className="list-divider" />
                  <BackendPendingNote>
                    集數 10 階段進度（每階段 done/active/blocked）與磁碟用量：後端 EpisodeSummary 目前只回 status／current_script_version，尚無逐階段狀態端點。
                  </BackendPendingNote>
                </Panel>
              </div>

              <Panel
                title={`${selectedSeries.name ?? selectedSeries.id} · 集數清單（GET /series/${selectedSeries.id}/episodes）`}
                subtitle="點擊開啟劇本分鏡或集數詳情；新集數以 POST 建立後記得設定目前集數。"
                padded={false}
                actions={
                  <>
                    <button type="button" className="btn btn-sm" onClick={episodesRes.reload} disabled={episodesRes.loading}>
                      {episodesRes.loading ? '載入中…' : '重新整理集數'}
                    </button>
                    <button type="button" className="btn btn-sm btn-primary" onClick={() => setShowEpisodeForm((value) => !value)}>
                      {showEpisodeForm ? '收合表單' : '＋ 新增集數'}
                    </button>
                  </>
                }
              >
                {showEpisodeForm && (
                  <div className="live-form-inline">
                    <div className="live-form-grid">
                      <label className="live-form-field">
                        <span>集數 title</span>
                        <input className="input" value={epTitle} onChange={(e) => setEpTitle(e.target.value)} placeholder="Colors All Around" />
                      </label>
                      <label className="live-form-field">
                        <span>number（選填）</span>
                        <input className="input" type="number" value={epNumber} onChange={(e) => setEpNumber(e.target.value)} placeholder="7" />
                      </label>
                      <label className="live-form-field">
                        <span>priority</span>
                        <input className="input" type="number" value={epPriority} onChange={(e) => setEpPriority(e.target.value)} />
                      </label>
                      <label className="live-form-field live-form-wide">
                        <span>target_sentences（每行一句）</span>
                        <textarea
                          className="editor-area mono"
                          rows={4}
                          value={epTargets}
                          onChange={(e) => setEpTargets(e.target.value)}
                          placeholder={'What color is it?\nIt\'s yellow!'}
                        />
                      </label>
                    </div>
                    <ActionRow>
                      <button type="button" className="btn btn-primary" disabled={episodeAction.pending} onClick={createEpisode}>
                        {episodeAction.pending ? '建立中…' : '新增集數（POST）'}
                      </button>
                      <button type="button" className="btn" onClick={() => setShowEpisodeForm(false)}>
                        取消
                      </button>
                    </ActionRow>
                    {episodeAction.error && <ErrorBlock error={episodeAction.error} title="新增集數失敗" />}
                  </div>
                )}

                {episodesRes.error && (
                  <div className="panel-body">
                    <ErrorBlock error={episodesRes.error} onRetry={episodesRes.reload} title="讀取集數失敗" />
                  </div>
                )}
                {episodesRes.loading && !episodesRes.data && (
                  <div className="panel-body">
                    <LoadingBlock label="讀取集數中…" />
                  </div>
                )}
                {episodesRes.data && episodesRes.data.length === 0 && !showEpisodeForm && (
                  <EmptyState
                    icon="◇"
                    title="此系列尚無集數"
                    description="建立集數後即可在劇本分鏡頁寫入／生成劇本。"
                    action={
                      <button type="button" className="btn btn-primary" onClick={() => setShowEpisodeForm(true)}>
                        ＋ 新增集數
                      </button>
                    }
                  />
                )}
                {episodesRes.data && episodesRes.data.length > 0 && (
                  <Table columns={episodeColumns} rows={episodesRes.data} rowKey={(ep) => ep.id} />
                )}
                <div className="panel-foot-note">
                  新增系列／集數若缺少 scope 會回 403；缺少必填欄位或格式錯誤回 422；id 重複或版本不符回 409。
                </div>
              </Panel>
            </>
          )}
        </>
      )}

      {listRes.data && listRes.data.length > 0 && !selectedSeries && (
        <InfoNote tone="warn">
          選擇的系列 {selectedId ?? '（未選擇）'} 不在目前清單中；請重新選擇上方分頁。
        </InfoNote>
      )}
    </div>
  );
}
