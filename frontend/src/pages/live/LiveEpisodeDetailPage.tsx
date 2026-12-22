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
import { api } from '../../lib/api';
import type {
  AuditGateSummaryOut,
  PromptTaskOut,
  RenderOut,
  ReviewGate,
  ShotOut,
  VlmReviewResultOut,
} from '../../lib/backendTypes';
import { formatTimestamp, prettyJson, truncateText } from '../../lib/format';
import type { PageProps } from '../../lib/nav';
import { getSelectedEpisodeId, setSelectedEpisodeId } from '../../lib/selection';
import { useAction, useLiveResource, usePrincipal } from '../../lib/useLive';
import { NoticeBar, useNotice } from '../../lib/useNotice';

function renderState(status: string, stale: boolean): string {
  if (stale) return 'stale';
  if (status === 'succeeded') return 'done';
  return status;
}

interface GateRow extends AuditGateSummaryOut {
  gate: ReviewGate;
}

export function LiveEpisodeDetailPage({ onNavigate }: PageProps) {
  const [episodeId, setEpisodeIdState] = useState<string | null>(() => getSelectedEpisodeId());
  const [episodeInput, setEpisodeInput] = useState(() => getSelectedEpisodeId() ?? '');
  const [selectedShotId, setSelectedShotId] = useState<string | null>(null);
  const [selectedRenderId, setSelectedRenderId] = useState<string | null>(null);
  const [notice, pushNotice] = useNotice();

  const [renderType, setRenderType] = useState<'video' | 'first_frame'>('video');
  const [engine, setEngine] = useState('');
  const [promptOverride, setPromptOverride] = useState('');
  const [seed, setSeed] = useState('');
  const [priority, setPriority] = useState('0');
  const [gpuMode, setGpuMode] = useState<'shared' | 'exclusive'>('shared');
  const [vlmResult, setVlmResult] = useState<VlmReviewResultOut | null>(null);

  const episodeRes = useLiveResource(
    () => (episodeId ? api.getEpisode(episodeId) : Promise.resolve(null)),
    [episodeId],
    Boolean(episodeId),
  );
  const tasksRes = useLiveResource(
    () => (episodeId ? api.listEpisodePromptTasks(episodeId) : Promise.resolve(null)),
    [episodeId],
    Boolean(episodeId),
  );
  const auditRes = useLiveResource(
    () => (episodeId ? api.getEpisodeAuditReport(episodeId) : Promise.resolve(null)),
    [episodeId],
    Boolean(episodeId),
  );
  const enginesRes = useLiveResource(() => api.listEngines(), []);
  const rendersRes = useLiveResource(
    () => (selectedShotId ? api.listShotRenders(selectedShotId) : Promise.resolve([])),
    [selectedShotId],
    Boolean(selectedShotId),
  );
  const renderDetailRes = useLiveResource(
    () => (selectedRenderId ? api.getRender(selectedRenderId) : Promise.resolve(null)),
    [selectedRenderId],
    Boolean(selectedRenderId),
  );

  const renderAction = useAction();
  const retakeAction = useAction();
  const vlmAction = useAction();
  const renderDeleteAction = useAction();
  const principalState = usePrincipal();
  const isAdmin = principalState.isAdmin;
  const canDeleteRender = principalState.hasScope('produce');
  const [confirmDeleteRenderId, setConfirmDeleteRenderId] = useState<string | null>(null);

  const shots: ShotOut[] = episodeRes.data?.shots ?? [];

  useEffect(() => {
    if (shots.length > 0 && (!selectedShotId || !shots.some((shot) => shot.id === selectedShotId))) {
      setSelectedShotId(shots[0].id);
    }
  }, [shots, selectedShotId]);

  useEffect(() => {
    if (enginesRes.data && !engine) {
      const enabled = enginesRes.data.find((item) => item.enabled);
      if (enabled) setEngine(enabled.id);
    }
  }, [enginesRes.data, engine]);

  useEffect(() => {
    setSelectedShotId(null);
    setSelectedRenderId(null);
    setVlmResult(null);
    setPromptOverride('');
  }, [episodeId]);

  const applyEpisode = () => {
    const id = episodeInput.trim();
    if (!id) {
      pushNotice('請輸入 episode_id');
      return;
    }
    setSelectedEpisodeId(id);
    setEpisodeIdState(id);
  };

  const reloadAll = () => {
    episodeRes.reload();
    tasksRes.reload();
    auditRes.reload();
    if (selectedShotId) rendersRes.reload();
    if (selectedRenderId) renderDetailRes.reload();
  };

  const submitRender = async () => {
    if (!selectedShotId) return;
    const result = await renderAction.run(() =>
      api.renderShot(selectedShotId, {
        type: renderType,
        ...(engine ? { engine } : {}),
        ...(promptOverride.trim() ? { prompt: promptOverride.trim() } : {}),
        ...(seed.trim() ? { seed: Number(seed) } : {}),
        priority: Number(priority) || 0,
        gpu: { mode: gpuMode },
      }),
    );
    if (result) {
      pushNotice(
        `202 Accepted：job ${result.job_id}／render ${result.render_id}（${result.render_type} v${result.render_version ?? '—'}，gpu ${result.gpu.mode}${result.gpu.admitted ? '' : ' 未即時准入'}）`,
      );
      setSelectedRenderId(result.render_id);
      rendersRes.reload();
      episodeRes.reload();
    }
  };

  const submitRetake = async () => {
    if (!selectedShotId) return;
    const body: Parameters<typeof api.retakeShot>[1] = {
      ...(engine ? { engine } : {}),
      ...(promptOverride.trim() ? { prompt: promptOverride.trim() } : {}),
      ...(seed.trim() ? { seed: Number(seed) } : {}),
      priority: Number(priority) || 0,
      gpu: { mode: gpuMode },
      ...(selectedRenderId ? { base_render_id: selectedRenderId } : {}),
    };
    const result = await retakeAction.run(() => api.retakeShot(selectedShotId, body));
    if (result) {
      pushNotice(`202 Accepted：已建立重做任務 ${result.job_id}（base ${selectedRenderId ?? '最新 render'}）`);
      setSelectedRenderId(result.render_id);
      rendersRes.reload();
    }
  };

  const runVlmReview = async (renderId: string) => {
    const result = await vlmAction.run(() => api.vlmReview(renderId, {}));
    if (result) {
      setVlmResult(result);
      pushNotice(`VLM 影子預審完成：${result.provider}/${result.model}，建議 ${result.suggested_verdict ?? '—'}（shadow=${String(result.shadow)}）`);
      auditRes.reload();
    }
  };

  const deleteRender = async (
    renderId: string,
    options: { cascade?: boolean; force?: boolean } = {},
  ) => {
    const result = await renderDeleteAction.run(() => api.deleteRender(renderId, options));
    if (result) {
      pushNotice(
        `已刪除 render ${result.id}（reclaimed ${result.reclaimed_bytes} B；file_deleted=${String(result.file_deleted)}；already_deleted=${String(result.already_deleted)}${result.forced ? '；forced' : ''}；references ${result.references.length} 筆）`,
      );
      setConfirmDeleteRenderId(null);
      if (selectedRenderId === result.id) setSelectedRenderId(null);
      rendersRes.reload();
      episodeRes.reload();
    }
  };

  const selectedShot = shots.find((shot) => shot.id === selectedShotId) ?? null;
  const selectedRenderDetail = renderDetailRes.data;
  const beats = selectedShot?.storyboard?.beats ?? [];

  const renderColumns: Column<RenderOut>[] = [
    {
      key: 'id',
      header: 'render',
      render: (r) => (
        <div>
          <div className="cell-strong mono">{r.id}</div>
          <div className="cell-sub">
            {r.type} v{r.version} · job {r.job_id ?? '—'}
          </div>
        </div>
      ),
    },
    {
      key: 'status',
      header: '狀態',
      render: (r) => (
        <div>
          <StateBadge state={renderState(r.status, r.stale)} />
          {r.stale && <div className="cell-sub">{r.stale_reason ?? 'stale'}</div>}
        </div>
      ),
    },
    {
      key: 'engine',
      header: '引擎 / seed / 幀數',
      render: (r) => (
        <div className="mono small">
          {r.engine ?? '—'} · seed {r.seed ?? '—'}
          <div className="cell-sub">
            {r.frames ?? '—'} 幀 @ {r.fps ?? '—'}fps · audio {r.audio_mode ?? '—'}
          </div>
        </div>
      ),
    },
    {
      key: 'files',
      header: '輸出 / sidecar',
      render: (r) => (
        <div className="inline-tags">
          <Badge tone={r.output_exists ? 'ok' : 'muted'}>{r.output_exists ? 'output ✓' : '無 output'}</Badge>
          <Badge tone={r.sidecar_exists ? 'ok' : 'muted'}>{r.sidecar_exists ? 'sidecar ✓' : '無 sidecar'}</Badge>
        </div>
      ),
    },
    { key: 'created', header: '建立時間', render: (r) => <span className="mono small">{formatTimestamp(r.created_at)}</span> },
    {
      key: 'ops',
      header: '',
      align: 'right',
      render: (r) => (
        <div className="inline-btns">
          <button
            type="button"
            className="btn btn-sm"
            onClick={(event) => {
              event.stopPropagation();
              setSelectedRenderId(r.id);
            }}
          >
            GET 詳情
          </button>
          <button
            type="button"
            className="btn btn-sm"
            disabled={vlmAction.pending}
            onClick={(event) => {
              event.stopPropagation();
              runVlmReview(r.id);
            }}
          >
            VLM 預審
          </button>
          {canDeleteRender &&
            (confirmDeleteRenderId === r.id ? (
              <>
                <button
                  type="button"
                  className="btn btn-sm btn-danger"
                  disabled={renderDeleteAction.pending}
                  onClick={(event) => {
                    event.stopPropagation();
                    void deleteRender(r.id);
                  }}
                >
                  確認刪除
                </button>
                {isAdmin && (
                  <button
                    type="button"
                    className="btn btn-sm"
                    disabled={renderDeleteAction.pending}
                    onClick={(event) => {
                      event.stopPropagation();
                      void deleteRender(r.id, { force: true });
                    }}
                  >
                    force 刪除（admin）
                  </button>
                )}
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={(event) => {
                    event.stopPropagation();
                    setConfirmDeleteRenderId(null);
                  }}
                >
                  取消
                </button>
              </>
            ) : (
              <button
                type="button"
                className="btn btn-sm"
                disabled={renderDeleteAction.pending}
                onClick={(event) => {
                  event.stopPropagation();
                  setConfirmDeleteRenderId(r.id);
                }}
              >
                刪除
              </button>
            ))}
        </div>
      ),
    },
  ];

  const taskColumns: Column<PromptTaskOut>[] = [
    {
      key: 'id',
      header: 'task',
      render: (t) => (
        <div>
          <div className="cell-strong mono">{t.id}</div>
          <div className="cell-sub">{t.shot_id} · {t.type}</div>
        </div>
      ),
    },
    { key: 'status', header: '狀態', render: (t) => <StateBadge state={t.status === 'claimed' ? 'leased' : t.status} label={t.status} /> },
    { key: 'version', header: 'expected_version', render: (t) => <span className="mono">v{t.expected_version}</span> },
    {
      key: 'author',
      header: '作者 / 模型',
      render: (t) => (
        <div>
          <div className="small">{t.author_agent ?? t.source ?? '—'}</div>
          <div className="cell-sub">{t.model ?? '—'}</div>
        </div>
      ),
    },
    {
      key: 'prompt',
      header: 'prompt',
      render: (t) => <span className="cell-sub">{t.prompt ? truncateText(t.prompt, 60) : '（尚未提交）'}</span>,
    },
  ];

  const gateRows: GateRow[] = auditRes.data
    ? (Object.keys(auditRes.data.gates) as ReviewGate[]).map((gate) => ({ gate, ...auditRes.data!.gates[gate] }))
    : [];

  const gateColumns: Column<GateRow>[] = [
    { key: 'gate', header: 'gate', render: (row) => <Badge tone="neutral">{row.gate}</Badge> },
    { key: 'total', header: 'total', align: 'right', render: (row) => <span className="mono">{row.total}</span> },
    {
      key: 'pending',
      header: 'pending',
      align: 'right',
      render: (row) => <span className="mono">{row.by_status.pending ?? 0}</span>,
    },
    {
      key: 'decided',
      header: 'decided',
      align: 'right',
      render: (row) => <span className="mono">{row.by_status.decided ?? 0}</span>,
    },
    {
      key: 'verdicts',
      header: 'authoritative verdicts',
      render: (row) => (
        <span className="mono small">
          pass {row.verdicts.pass ?? 0} · fail {row.verdicts.fail ?? 0} · unsure {row.verdicts.unsure ?? 0}
        </span>
      ),
    },
  ];

  return (
    <div className="page">
      <PageHeader
        index={4}
        title="集數詳情（Live）"
        subtitle="GET /episodes/{ep}、GET /episodes/{ep}/prompt-tasks、GET /episodes/{ep}/audit-report；POST /shots/{id}/render、/retake、GET /shots/{id}/renders、GET /renders/{id}、POST /renders/{id}/vlm-review。"
        actions={
          <>
            <input
              className="input live-inline-input"
              value={episodeInput}
              onChange={(e) => setEpisodeInput(e.target.value)}
              placeholder="episode_id"
              aria-label="episode id"
            />
            <button type="button" className="btn" onClick={applyEpisode}>
              載入集數
            </button>
            <button type="button" className="btn" onClick={reloadAll} disabled={!episodeId}>
              重新整理
            </button>
            <button type="button" className="btn" onClick={() => onNavigate('prompts')}>
              提示詞工坊 →
            </button>
            <button type="button" className="btn" onClick={() => onNavigate('review')}>
              審核中心 →
            </button>
          </>
        }
      />
      <NoticeBar notice={notice} />

      {!episodeId && (
        <EmptyState
          icon="▦"
          title="尚未選擇集數"
          description="請在「系列」頁選擇集數，或輸入 episode_id 後載入。"
          action={
            <button type="button" className="btn btn-primary" onClick={() => onNavigate('series')}>
              前往系列頁 →
            </button>
          }
        />
      )}

      {episodeId && episodeRes.loading && !episodeRes.data && <LoadingBlock label="讀取集數詳情中…" />}
      {episodeId && episodeRes.error && (
        <ErrorBlock error={episodeRes.error} onRetry={episodeRes.reload} title="讀取集數失敗" />
      )}

      {episodeRes.data && (
        <>
          <div className="stat-grid stat-grid-5">
            <StatTile
              label="集數"
              value={episodeRes.data.id}
              hint={`${episodeRes.data.title ?? '—'} · 系列 ${episodeRes.data.series_id}`}
              tone="info"
              icon="#"
            />
            <StatTile
              label="段落（shots）"
              value={shots.length}
              hint={`目前選取 ${selectedShotId ?? '—'} · script v${episodeRes.data.current_script_version}`}
              tone="p0mvp"
              icon="▦"
            />
            <StatTile
              label="待審"
              value={auditRes.data ? auditRes.data.pending_review_ids.length : '…'}
              hint={auditRes.data ? `總審核 ${auditRes.data.total_reviews}` : 'GET audit-report'}
              tone={auditRes.data && auditRes.data.pending_review_ids.length > 0 ? 'warn' : 'ok'}
              icon="✓"
              onClick={() => onNavigate('review')}
            />
            <StatTile
              label="Q3 交付"
              value={auditRes.data ? (auditRes.data.q3.approved ? '可交付' : '阻擋') : '…'}
              hint={auditRes.data ? `delivery_blocked=${String(auditRes.data.q3.delivery_blocked)}` : '—'}
              tone={auditRes.data && auditRes.data.q3.delivery_blocked ? 'warn' : 'ok'}
              icon="⛨"
            />
            <StatTile
              label="引擎"
              value={enginesRes.data ? `${enginesRes.data.filter((e) => e.enabled).length}` : '…'}
              hint={`${shots.length} 段 · 目標句 ${episodeRes.data.target_sentences.length}`}
              tone="p0mvp"
              icon="▶"
            />
          </div>

          <div className="grid-2 grid-aside">
            <Panel
              title="分鏡 × 首幀／影片／提示詞（shots）"
              subtitle="選取段落後可提交 render／retake、查看 renders 與提示詞工單。"
              actions={
                <Badge tone="neutral">
                  status {episodeRes.data.status ?? '—'} · priority {episodeRes.data.priority}
                </Badge>
              }
            >
              {shots.length === 0 ? (
                <EmptyState icon="◇" title="此集數沒有 shots" description="請先建立集數（後端會依 segment_count 建立 skeleton shots）。" />
              ) : (
                <>
                  <div className="shot-grid">
                    {shots.map((shot) => {
                      const active = shot.id === selectedShotId;
                      return (
                        <button
                          type="button"
                          key={shot.id}
                          className={`shot-card ${active ? 'is-active' : ''}`}
                          onClick={() => {
                            setSelectedShotId(shot.id);
                            setSelectedRenderId(null);
                          }}
                          aria-pressed={active}
                        >
                          <div className="shot-body">
                            <div className="cell-strong mono">{shot.id}</div>
                            <div className="cell-sub">
                              pos {shot.position ?? '—'} · mode {shot.mode} · {shot.characters.join('、') || '—'}
                            </div>
                            <div className="shot-tags">
                              <StateBadge state={shot.status ?? 'pending'} label={shot.status ?? '未設定'} />
                              <Badge tone="neutral">{shot.storyboard?.beats.length ?? 0} 拍</Badge>
                            </div>
                          </div>
                        </button>
                      );
                    })}
                  </div>
                  <div className="panel-foot-note">
                    已選取：<span className="mono">{selectedShot?.id ?? '—'}</span>
                    {selectedShot ? `｜${selectedShot.characters.join('、') || '無角色'}` : ''}
                  </div>
                </>
              )}
            </Panel>

            <Panel
              title={`提交生成／重做（${selectedShotId ?? '未選段'}）`}
              subtitle="POST /shots/{id}/render 與 /retake 回 202；422（prompt_required／audio_path_required）、409（engine_disabled／gpu_busy）會顯示錯誤。"
            >
              <div className="live-form-grid">
                <label className="live-form-field">
                  <span>type</span>
                  <select className="input" value={renderType} onChange={(e) => setRenderType(e.target.value as 'video' | 'first_frame')}>
                    <option value="video">video（294 幀）</option>
                    <option value="first_frame">first_frame（1 幀）</option>
                  </select>
                </label>
                <label className="live-form-field">
                  <span>engine</span>
                  <select className="input" value={engine} onChange={(e) => setEngine(e.target.value)}>
                    <option value="">（後端預設）</option>
                    {(enginesRes.data ?? []).map((item) => (
                      <option key={item.id} value={item.id} disabled={!item.enabled}>
                        {item.id}（{item.enabled ? item.probe_status : '停用'}）
                      </option>
                    ))}
                  </select>
                </label>
                <label className="live-form-field">
                  <span>gpu mode</span>
                  <select className="input" value={gpuMode} onChange={(e) => setGpuMode(e.target.value as 'shared' | 'exclusive')}>
                    <option value="shared">shared</option>
                    <option value="exclusive">exclusive</option>
                  </select>
                </label>
                <label className="live-form-field">
                  <span>priority</span>
                  <input className="input" type="number" value={priority} onChange={(e) => setPriority(e.target.value)} />
                </label>
                <label className="live-form-field">
                  <span>seed（留空自動）</span>
                  <input className="input" type="number" value={seed} onChange={(e) => setSeed(e.target.value)} />
                </label>
                <label className="live-form-field live-form-wide">
                  <span>prompt override（留空使用該段最新已提交提示詞）</span>
                  <textarea className="editor-area mono" rows={4} value={promptOverride} onChange={(e) => setPromptOverride(e.target.value)} />
                </label>
              </div>
              <ActionRow>
                <button type="button" className="btn btn-primary" disabled={!selectedShotId || renderAction.pending} onClick={submitRender}>
                  {renderAction.pending ? '送出中…' : '提交生成（POST render，202）'}
                </button>
                <button type="button" className="btn" disabled={!selectedShotId || retakeAction.pending} onClick={submitRetake}>
                  {retakeAction.pending ? '送出中…' : `單段重做（retake${selectedRenderId ? ` base ${selectedRenderId}` : ''}）`}
                </button>
                <button type="button" className="btn" onClick={() => selectedShotId && rendersRes.reload()} disabled={!selectedShotId}>
                  重新整理 renders
                </button>
              </ActionRow>
              {renderAction.error && <ErrorBlock error={renderAction.error} title="提交 render 失敗" />}
              {retakeAction.error && <ErrorBlock error={retakeAction.error} title="提交 retake 失敗" />}
              <InfoNote tone="info">
                render 會把同段舊版標 stale／superseded；retake 會沿用基準 render 的 checkpoint／LoRA／sampling 並自動換 seed（若未指定）。
              </InfoNote>
            </Panel>
          </div>

          {selectedShot && beats.length > 0 && (
            <Panel title={`${selectedShot.id} 分鏡拍（skeleton／目前分鏡）`} subtitle="來自 episode shots 的 storyboard；最新版本請看劇本分鏡頁。" padded={false}>
              <table className="table table-dense">
                <thead>
                  <tr>
                    <th>拍</th>
                    <th>起訖幀</th>
                    <th>角色</th>
                    <th>動作／鏡位</th>
                    <th>英文台詞</th>
                    <th>繁中釋義</th>
                  </tr>
                </thead>
                <tbody>
                  {beats.map((beat) => (
                    <tr key={beat.order}>
                      <td className="mono">#{beat.order}</td>
                      <td className="mono">
                        {beat.start_frame} → {beat.end_frame}
                      </td>
                      <td>{beat.characters.join('、') || '—'}</td>
                      <td>{beat.action_camera_zh || '—'}</td>
                      <td className="dialogue-en">“{beat.dialogue_en || '—'}”</td>
                      <td className="muted-zh">{beat.translation_zh || '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </Panel>
          )}

          <Panel
            title={`Renders（GET /shots/${selectedShotId ?? '…'}/renders）`}
            subtitle="點選列可選取 render 作為 retake base 或查看 GET /renders/{id} 詳情。"
            padded={false}
            actions={
              <button type="button" className="btn btn-sm" onClick={rendersRes.reload} disabled={!selectedShotId || rendersRes.loading}>
                {rendersRes.loading ? '載入中…' : '重新整理'}
              </button>
            }
          >
            {rendersRes.error && (
              <div className="panel-body">
                <ErrorBlock error={rendersRes.error} onRetry={rendersRes.reload} title="讀取 renders 失敗" />
              </div>
            )}
            {renderDeleteAction.error && (
              <div className="panel-body">
                <ErrorBlock error={renderDeleteAction.error} title="刪除 render 失敗" />
              </div>
            )}
            {principalState.permissionUnknown && (
              <div className="panel-body">
                <InfoNote tone="warn">
                  無法讀取 GET /system/principal（HTTP 403）：權限未知；刪除按鈕依「可能具備 produce／admin」顯示，實際由後端 scope 強制（force／cascade 仍僅 admin）。
                </InfoNote>
              </div>
            )}
            {!canDeleteRender && principalState.principal && (
              <div className="panel-body">
                <InfoNote tone="info">
                  刪除 render（DELETE /renders/&#123;id&#125;）需要 produce 或 admin scope；force／cascade 僅 admin；目前 token 未具備，按鈕隱藏（後端仍會 403 兜底）。被 cut／review／dataset_item／delivery_artifact／進行中工作參照時會回 409 render_in_use（顯示 references／active_jobs），active job 一律阻擋（即使 admin force）。
                </InfoNote>
              </div>
            )}
            {rendersRes.loading && !rendersRes.data && (
              <div className="panel-body">
                <LoadingBlock label="讀取 renders 中…" />
              </div>
            )}
            {rendersRes.data && rendersRes.data.length === 0 && (
              <EmptyState
                icon="▶"
                title="此段尚無 render"
                description="可設定 prompt（或先由提示詞工坊提交提示詞）後按「提交生成」。"
              />
            )}
            {rendersRes.data && rendersRes.data.length > 0 && (
              <Table
                columns={renderColumns}
                rows={rendersRes.data}
                rowKey={(r) => r.id}
                dense
                activeRowKey={selectedRenderId ?? undefined}
                onRowClick={(r) => setSelectedRenderId(r.id)}
              />
            )}
          </Panel>

          {selectedRenderId && (
            <Panel
              title={`Render 詳情（GET /renders/${selectedRenderId}）`}
              subtitle="render 紀錄含 prompt、checkpoint、LoRA、sampling、sidecar 路徑與 stale 狀態。"
              actions={
                <button type="button" className="btn btn-sm" onClick={renderDetailRes.reload} disabled={renderDetailRes.loading}>
                  重新載入
                </button>
              }
            >
              {renderDetailRes.loading && !selectedRenderDetail && <LoadingBlock label="讀取 render 詳情…" />}
              {renderDetailRes.error && (
                <ErrorBlock error={renderDetailRes.error} onRetry={renderDetailRes.reload} title="讀取 render 詳情失敗" />
              )}
              {selectedRenderDetail && (
                <>
                  <div className="kv-grid">
                    <div className="kv">
                      <span className="kv-key">狀態</span>
                      <span className="kv-val">
                        <StateBadge state={renderState(selectedRenderDetail.status, selectedRenderDetail.stale)} /> · stale=
                        {String(selectedRenderDetail.stale)}
                      </span>
                    </div>
                    <div className="kv">
                      <span className="kv-key">engine / seed / frames</span>
                      <span className="kv-val mono">
                        {selectedRenderDetail.engine ?? '—'} · {selectedRenderDetail.seed ?? '—'} · {selectedRenderDetail.frames ?? '—'} 幀
                      </span>
                    </div>
                    <div className="kv">
                      <span className="kv-key">output / sidecar.exists</span>
                      <span className="kv-val mono">
                        {String(selectedRenderDetail.output_exists ?? false)} / {String(selectedRenderDetail.sidecar_exists ?? false)}
                      </span>
                    </div>
                    <div className="kv">
                      <span className="kv-key">prompt</span>
                      <span className="kv-val">{truncateText(selectedRenderDetail.prompt, 120)}</span>
                    </div>
                  </div>
                  <ActionRow>
                    <button type="button" className="btn btn-sm" onClick={() => runVlmReview(selectedRenderDetail.id)} disabled={vlmAction.pending}>
                      {vlmAction.pending ? 'VLM 預審中…' : 'POST /renders/{id}/vlm-review'}
                    </button>
                    {canDeleteRender &&
                      (confirmDeleteRenderId === selectedRenderDetail.id ? (
                        <>
                          <button
                            type="button"
                            className="btn btn-sm btn-danger"
                            disabled={renderDeleteAction.pending}
                            onClick={() => void deleteRender(selectedRenderDetail.id)}
                          >
                            確認刪除
                          </button>
                          {isAdmin && (
                            <button
                              type="button"
                              className="btn btn-sm"
                              disabled={renderDeleteAction.pending}
                              onClick={() => void deleteRender(selectedRenderDetail.id, { force: true })}
                            >
                              force 刪除（admin）
                            </button>
                          )}
                          <button type="button" className="btn btn-sm" onClick={() => setConfirmDeleteRenderId(null)}>
                            取消
                          </button>
                        </>
                      ) : (
                        <button
                          type="button"
                          className="btn btn-sm"
                          disabled={renderDeleteAction.pending}
                          onClick={() => setConfirmDeleteRenderId(selectedRenderDetail.id)}
                        >
                          刪除此 render
                        </button>
                      ))}
                  </ActionRow>
                  <pre className="code-block">{prettyJson(selectedRenderDetail)}</pre>
                </>
              )}
              {vlmAction.error && <ErrorBlock error={vlmAction.error} title="VLM 影子預審失敗" />}
              {vlmResult && (
                <div className="result-box">
                  <div className="inline-tags">
                    <Badge tone="shadow">shadow={String(vlmResult.shadow)}</Badge>
                    <Badge tone="neutral">
                      {vlmResult.provider}/{vlmResult.model}
                    </Badge>
                    <Badge tone="neutral">request {vlmResult.request_id}</Badge>
                    <Badge tone="warn">建議 {vlmResult.suggested_verdict ?? '—'}</Badge>
                    <Badge tone="info">confidence {vlmResult.confidence ?? '—'}</Badge>
                  </div>
                  {vlmResult.summary && <div className="cell-sub">{vlmResult.summary}</div>}
                  <table className="table table-dense">
                    <thead>
                      <tr>
                        <th>檢查項</th>
                        <th>verdict</th>
                        <th>原因</th>
                        <th>timecode</th>
                        <th>confidence</th>
                      </tr>
                    </thead>
                    <tbody>
                      {vlmResult.checks.map((check, index) => (
                        <tr key={`${check.name}-${index}`}>
                          <td>{check.name}</td>
                          <td>
                            <StateBadge state={check.verdict} />
                          </td>
                          <td className="small">{check.reason ?? check.reason_code ?? '—'}</td>
                          <td className="mono small">{check.timecode ?? '—'}</td>
                          <td className="mono small">{check.confidence ?? '—'}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </Panel>
          )}

          <Panel
            title={`提示詞工單（GET /episodes/${episodeId}/prompt-tasks）`}
            subtitle="領單／heartbeat／提交在提示詞工坊；此處顯示該集所有工單狀態。"
            padded={false}
            actions={
              <>
                <button type="button" className="btn btn-sm" onClick={tasksRes.reload} disabled={tasksRes.loading}>
                  重新整理
                </button>
                <button type="button" className="btn btn-sm btn-primary" onClick={() => onNavigate('prompts')}>
                  前往提示詞工坊 →
                </button>
              </>
            }
          >
            {tasksRes.error && (
              <div className="panel-body">
                <ErrorBlock error={tasksRes.error} onRetry={tasksRes.reload} title="讀取工單失敗" />
              </div>
            )}
            {tasksRes.loading && !tasksRes.data && (
              <div className="panel-body">
                <LoadingBlock label="讀取提示詞工單中…" />
              </div>
            )}
            {tasksRes.data && tasksRes.data.tasks.length === 0 && (
              <EmptyState icon="⌘" title="此集尚無提示詞工單" description="在提示詞工坊以 POST /episodes/{ep}/prompt-tasks 派發工單。" />
            )}
            {tasksRes.data && tasksRes.data.tasks.length > 0 && (
              <Table columns={taskColumns} rows={tasksRes.data.tasks} rowKey={(t) => t.id} dense />
            )}
          </Panel>

          <Panel
            title={`集數審計報告（GET /episodes/${episodeId}/audit-report）`}
            subtitle="彙整各 gate 的審核數、判定、shadow 建議與 Q3 交付阻擋狀態。"
            actions={
              <button type="button" className="btn btn-sm" onClick={auditRes.reload} disabled={auditRes.loading}>
                重新整理
              </button>
            }
          >
            {auditRes.error && <ErrorBlock error={auditRes.error} onRetry={auditRes.reload} title="讀取審計報告失敗" />}
            {auditRes.loading && !auditRes.data && <LoadingBlock label="讀取審計報告中…" />}
            {auditRes.data && (
              <>
                <div className="kv-grid">
                  <div className="kv">
                    <span className="kv-key">episode_status</span>
                    <span className="kv-val">{auditRes.data.episode_status ?? '—'}</span>
                  </div>
                  <div className="kv">
                    <span className="kv-key">total_reviews</span>
                    <span className="kv-val mono">{auditRes.data.total_reviews}</span>
                  </div>
                  <div className="kv">
                    <span className="kv-key">pending_review_ids</span>
                    <span className="kv-val mono">
                      {auditRes.data.pending_review_ids.length > 0 ? auditRes.data.pending_review_ids.join('、') : '—'}
                    </span>
                  </div>
                  <div className="kv">
                    <span className="kv-key">Q3 / delivery</span>
                    <span className="kv-val">
                      <Badge tone={auditRes.data.q3.approved ? 'ok' : 'warn'}>{auditRes.data.q3.approved ? 'approved' : '未通過'}</Badge>{' '}
                      delivery_blocked={String(auditRes.data.q3.delivery_blocked)}
                    </span>
                  </div>
                  <div className="kv">
                    <span className="kv-key">by_verdict</span>
                    <span className="kv-val mono small">
                      pass {auditRes.data.by_verdict.pass ?? 0} · fail {auditRes.data.by_verdict.fail ?? 0} · unsure {auditRes.data.by_verdict.unsure ?? 0}
                    </span>
                  </div>
                  <div className="kv">
                    <span className="kv-key">generated_at</span>
                    <span className="kv-val mono small">{auditRes.data.generated_at}</span>
                  </div>
                </div>
                <Table columns={gateColumns} rows={gateRows} rowKey={(row) => row.gate} dense />
                {auditRes.data.reviews.length > 0 && (
                  <>
                    <h3 className="section-title">Review 紀錄（{auditRes.data.reviews.length}）</h3>
                    <table className="table table-dense">
                      <thead>
                        <tr>
                          <th>id</th>
                          <th>subject</th>
                          <th>gate</th>
                          <th>status</th>
                          <th>mode</th>
                          <th>verdict</th>
                          <th>reviewer</th>
                        </tr>
                      </thead>
                      <tbody>
                        {auditRes.data.reviews.map((review) => (
                          <tr key={review.id}>
                            <td className="mono small">{review.id}</td>
                            <td className="mono small">
                              {review.subject_type} · {review.subject_id} v{review.expected_version}
                            </td>
                            <td>{review.gate}</td>
                            <td>
                              <StateBadge state={review.status} />
                            </td>
                            <td className="small">{review.mode}</td>
                            <td>{review.verdict ? <StateBadge state={review.verdict === 'pass-flagged' ? 'pass-flagged' : review.verdict} /> : '—'}</td>
                            <td className="small">{review.reviewer ?? review.agent_name ?? '—'}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </>
                )}
              </>
            )}
          </Panel>

          <Panel title="剪輯／音軌／後期（已接通 delivery 路由）" subtitle="cuts／tracks／assemble／subtitles／dialogue-check／deliver／resolve-export／artifacts 已由 delivery 路由提供，操作集中在「剪輯時間線（Live）」頁。">
            <div className="stack">
              <InfoNote tone="info">
                選片集與 tracks[]（native／dialogue／music／sfx）、變更影響預覽、assemble／subtitles／dialogue-check／deliver、Resolve 匯出與 artifacts 已接通；請到剪輯時間線頁操作（會沿用目前選取的集數 {episodeId ?? '—'}）。
              </InfoNote>
              <ActionRow>
                <button type="button" className="btn btn-primary" onClick={() => onNavigate('timeline')}>
                  前往剪輯時間線 →
                </button>
                <button type="button" className="btn" onClick={() => onNavigate('music')}>
                  音樂與音效 →
                </button>
                <button type="button" className="btn" onClick={() => onNavigate('voice')}>
                  配音與聲音 →
                </button>
              </ActionRow>
              <BackendPendingNote>首幀圖片上傳、換首幀、asset 縮圖與播放器預覽（/assets）尚未提供。</BackendPendingNote>
            </div>
          </Panel>
        </>
      )}
    </div>
  );
}
