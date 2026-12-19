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
import type { JobRecord } from '../../lib/backendTypes';
import { formatTimestamp, prettyJson, truncateText } from '../../lib/format';
import type { PageProps } from '../../lib/nav';
import { useAction, useAutoRefresh, useLiveResource } from '../../lib/useLive';
import { NoticeBar, useNotice } from '../../lib/useNotice';

type Filter = 'all' | 'running' | 'queued' | 'done' | 'parked' | 'failed' | 'cancelled';

function filterKey(status: string): Exclude<Filter, 'all'> | 'other' {
  switch (status) {
    case 'running':
    case 'queued':
    case 'parked':
    case 'failed':
    case 'cancelled':
      return status;
    case 'succeeded':
    case 'done':
      return 'done';
    default:
      return 'other';
  }
}

function displayState(status: string): string {
  return status === 'succeeded' ? 'done' : status;
}

export function LiveJobsPage(_props: PageProps) {
  const [filter, setFilter] = useState<Filter>('all');
  const [selectedJobId, setSelectedJobId] = useState<string | null>(null);
  const [priorityInput, setPriorityInput] = useState('');
  const [autoRefresh, setAutoRefresh] = useState(false);
  const [showFreeForm, setShowFreeForm] = useState(false);
  const [freePrompt, setFreePrompt] = useState('');
  const [freeType, setFreeType] = useState<'video' | 'first_frame'>('video');
  const [freeEngine, setFreeEngine] = useState('');
  const [freePriority, setFreePriority] = useState('0');
  const [notice, pushNotice] = useNotice();

  const listRes = useLiveResource(() => api.listJobs(), []);
  const detailRes = useLiveResource(
    () => (selectedJobId ? api.getJob(selectedJobId) : Promise.resolve(null)),
    [selectedJobId],
    Boolean(selectedJobId),
  );
  const enginesRes = useLiveResource(() => api.listEngines(), []);

  const cancelAction = useAction();
  const patchAction = useAction();
  const freeAction = useAction();

  useEffect(() => {
    if (detailRes.data) setPriorityInput(String(detailRes.data.priority));
  }, [detailRes.data]);

  useEffect(() => {
    if (enginesRes.data && !freeEngine) {
      const enabled = enginesRes.data.find((item) => item.enabled);
      if (enabled) setFreeEngine(enabled.id);
    }
  }, [enginesRes.data, freeEngine]);

  useAutoRefresh(
    () => {
      listRes.reload();
      if (selectedJobId) detailRes.reload();
    },
    5000,
    autoRefresh,
  );

  const jobs = listRes.data ?? [];
  const counts: Record<Filter, number> = {
    all: jobs.length,
    running: jobs.filter((job) => job.status === 'running').length,
    queued: jobs.filter((job) => job.status === 'queued').length,
    done: jobs.filter((job) => job.status === 'succeeded' || job.status === 'done').length,
    parked: jobs.filter((job) => job.status === 'parked').length,
    failed: jobs.filter((job) => job.status === 'failed').length,
    cancelled: jobs.filter((job) => job.status === 'cancelled').length,
  };
  const visible = filter === 'all' ? jobs : jobs.filter((job) => filterKey(String(job.status)) === filter);
  const parkedJob = jobs.find((job) => job.status === 'parked');

  const cancelJob = async (job: JobRecord) => {
    const result = await cancelAction.run(() => api.cancelJob(job.id, job.version));
    if (result) {
      pushNotice(`已取消 ${job.id}（狀態 ${result.status}${result.cancel_requested ? '，cancel_requested=true' : ''}）`);
      setSelectedJobId(job.id);
      listRes.reload();
      detailRes.reload();
    }
  };

  const bumpJob = async (job: JobRecord) => {
    const nextPriority = Math.max(10, (job.priority ?? 0) + 10);
    const result = await patchAction.run(() =>
      api.patchJob(job.id, { priority: nextPriority, expected_version: job.version }),
    );
    if (result) {
      pushNotice(`已調整 ${job.id} 優先級 → ${result.priority}（PATCH /jobs/${job.id}，version v${result.version}）`);
      listRes.reload();
      if (selectedJobId === job.id) detailRes.reload();
    }
  };

  const applyPriority = async () => {
    const detail = detailRes.data;
    if (!detail) return;
    const value = Number(priorityInput);
    if (!Number.isFinite(value)) {
      pushNotice('優先級需為數字');
      return;
    }
    const result = await patchAction.run(() =>
      api.patchJob(detail.id, { priority: value, expected_version: detail.version }),
    );
    if (result) {
      pushNotice(`已更新 ${detail.id} 優先級為 ${result.priority}`);
      listRes.reload();
      detailRes.reload();
    }
  };

  const submitFreeRender = async () => {
    if (!freePrompt.trim()) {
      pushNotice('自由生成需要 prompt');
      return;
    }
    const result = await freeAction.run(() =>
      api.freeRender({
        prompt: freePrompt.trim(),
        type: freeType,
        ...(freeEngine ? { engine: freeEngine } : {}),
        priority: Number(freePriority) || 0,
      }),
    );
    if (result) {
      pushNotice(`202 Accepted：已建立自由生成 job ${result.job_id}／render ${result.render_id}`);
      setShowFreeForm(false);
      setFreePrompt('');
      setSelectedJobId(result.job_id);
      listRes.reload();
    }
  };

  const columns: Column<JobRecord>[] = [
    {
      key: 'job',
      header: 'job / 目標',
      render: (job) => (
        <div>
          <div className="cell-strong mono">{job.id}</div>
          <div className="cell-sub">
            {job.kind ?? job.type} · {job.target ?? '—'} · {job.engine ?? '—'}
          </div>
          <div className="cell-sub mono">
            render {job.render_id ?? '—'} v{job.render_version ?? '—'} · {job.render_type ?? '—'}
          </div>
        </div>
      ),
    },
    {
      key: 'status',
      header: '狀態',
      render: (job) => (
        <div>
          <StateBadge state={displayState(String(job.status))} />
          {(job.attempts ?? 0) > 0 && (
            <div className="cell-sub">
              attempts {job.attempts ?? 0}/{job.max_attempts ?? '—'}
            </div>
          )}
          {job.render_stale && <Badge tone="muted">render stale</Badge>}
        </div>
      ),
    },
    {
      key: 'priority',
      header: '優先級',
      align: 'center',
      render: (job) => <span className="mono">{job.priority}</span>,
    },
    {
      key: 'gpu',
      header: 'gpu / version',
      render: (job) => (
        <span className="mono small">
          {job.gpu ? `${job.gpu.mode} · ${job.gpu.vram_mb ?? '—'} MB` : '—'}
          <div className="cell-sub">v{job.version ?? 1}</div>
        </span>
      ),
    },
    { key: 'created', header: '建立時間', render: (job) => <span className="mono small">{formatTimestamp(job.created_at)}</span> },
    {
      key: 'ops',
      header: '操作',
      align: 'right',
      render: (job) => (
        <div className="inline-btns">
          <button
            type="button"
            className="btn btn-sm"
            onClick={(event) => {
              event.stopPropagation();
              setSelectedJobId(job.id);
            }}
          >
            詳情
          </button>
          {(job.status === 'queued' || job.status === 'running') && (
            <>
              <button
                type="button"
                className="btn btn-sm"
                disabled={patchAction.pending}
                onClick={(event) => {
                  event.stopPropagation();
                  bumpJob(job);
                }}
              >
                插隊 +10
              </button>
              <button
                type="button"
                className="btn btn-sm btn-danger"
                disabled={cancelAction.pending}
                onClick={(event) => {
                  event.stopPropagation();
                  cancelJob(job);
                }}
              >
                取消
              </button>
            </>
          )}
          {job.status === 'parked' && (
            <button
              type="button"
              className="btn btn-sm btn-danger"
              disabled={cancelAction.pending}
              onClick={(event) => {
                event.stopPropagation();
                cancelJob(job);
              }}
            >
              取消
            </button>
          )}
          {(job.status === 'failed' || job.status === 'cancelled') && <span className="muted small">重試待後端</span>}
          {job.status === 'succeeded' && <span className="muted">—</span>}
        </div>
      ),
    },
  ];

  const detail = detailRes.data;

  return (
    <div className="page">
      <PageHeader
        index={6}
        title="生成任務（Live）"
        subtitle="GET /jobs、GET /jobs/{id}、POST /jobs/{id}/cancel（expected_version）、PATCH /jobs/{id}（priority）、POST /renders（自由生成）。"
        actions={
          <>
            <button type="button" className="btn" onClick={listRes.reload} disabled={listRes.loading}>
              {listRes.loading ? '重新載入中…' : '重新整理'}
            </button>
            <button
              type="button"
              className={`btn ${autoRefresh ? 'btn-primary' : ''}`}
              onClick={() => setAutoRefresh((value) => !value)}
            >
              {autoRefresh ? '自動更新：開（5s）' : '自動更新：關'}
            </button>
            <button type="button" className="btn btn-primary" onClick={() => setShowFreeForm((value) => !value)}>
              {showFreeForm ? '收合自由生成' : '＋ 自由生成（POST /renders）'}
            </button>
          </>
        }
      />
      <NoticeBar notice={notice} />

      {showFreeForm && (
        <Panel
          title="自由生成（POST /renders）"
          subtitle="單次自由生成，回 202（job_id／render_id／gpu 准入結果）；422／409（engine_disabled／gpu_busy）會顯示錯誤。"
        >
          <div className="live-form-grid">
            <label className="live-form-field live-form-wide">
              <span>prompt（必填）</span>
              <textarea className="editor-area mono" rows={4} value={freePrompt} onChange={(e) => setFreePrompt(e.target.value)} />
            </label>
            <label className="live-form-field">
              <span>type</span>
              <select className="input" value={freeType} onChange={(e) => setFreeType(e.target.value as 'video' | 'first_frame')}>
                <option value="video">video</option>
                <option value="first_frame">first_frame</option>
              </select>
            </label>
            <label className="live-form-field">
              <span>engine</span>
              <select className="input" value={freeEngine} onChange={(e) => setFreeEngine(e.target.value)}>
                <option value="">（後端預設）</option>
                {(enginesRes.data ?? []).map((engine) => (
                  <option key={engine.id} value={engine.id} disabled={!engine.enabled}>
                    {engine.id}（{engine.enabled ? engine.probe_status : '停用'}）
                  </option>
                ))}
              </select>
            </label>
            <label className="live-form-field">
              <span>priority</span>
              <input className="input" type="number" value={freePriority} onChange={(e) => setFreePriority(e.target.value)} />
            </label>
          </div>
          <ActionRow>
            <button type="button" className="btn btn-primary" onClick={submitFreeRender} disabled={freeAction.pending}>
              {freeAction.pending ? '送出中…' : '提交自由生成（202）'}
            </button>
            <button type="button" className="btn" onClick={() => setShowFreeForm(false)}>
              取消
            </button>
          </ActionRow>
          {freeAction.error && <ErrorBlock error={freeAction.error} title="自由生成失敗" />}
        </Panel>
      )}

      <div className="stat-grid stat-grid-5">
        <StatTile label="執行中" value={counts.running} hint="status=running" tone="info" icon="▶" />
        <StatTile label="排隊中" value={counts.queued} hint="status=queued；可插隊或取消" tone="warn" icon="≡" />
        <StatTile label="已完成" value={counts.done} hint="status=succeeded（映射 done）" tone="ok" icon="✓" />
        <StatTile label="擱置 parked" value={counts.parked} hint="失敗重試後 parked；待後端提供重試／解除端點" tone={counts.parked > 0 ? 'danger' : 'ok'} icon="⏸" />
        <StatTile label="已取消／失敗" value={`${counts.cancelled}／${counts.failed}`} hint="終止狀態不可再取消" tone="neutral" icon="✕" />
      </div>

      <Tabs
        items={[
          { id: 'all', label: '全部', count: counts.all },
          { id: 'running', label: '執行中', count: counts.running },
          { id: 'queued', label: '排隊中', count: counts.queued },
          { id: 'done', label: '已完成', count: counts.done },
          { id: 'parked', label: '擱置 parked', count: counts.parked },
          { id: 'failed', label: '失敗', count: counts.failed },
          { id: 'cancelled', label: '已取消', count: counts.cancelled },
        ]}
        active={filter}
        onChange={(id) => setFilter(id as Filter)}
      />

      {listRes.error && <ErrorBlock error={listRes.error} onRetry={listRes.reload} title="讀取任務列表失敗" />}
      {listRes.loading && !listRes.data && <LoadingBlock label="讀取任務列表中…" />}
      {cancelAction.error && <ErrorBlock error={cancelAction.error} title="取消任務失敗" />}
      {patchAction.error && <ErrorBlock error={patchAction.error} title="調整優先級失敗" />}

      <Panel
        title="任務列表（GET /jobs）"
        subtitle="點選列可查看 GET /jobs/{id} 詳情與事件；取消帶 expected_version，版本不符回 409 stale_version。"
        padded={false}
      >
        {listRes.data && visible.length === 0 ? (
          <EmptyState icon="◇" title="這個篩選條件沒有任務" description="切換上方分頁查看其他狀態，或按「自由生成」提交新任務。" />
        ) : (
          listRes.data && (
            <Table
              columns={columns}
              rows={visible}
              rowKey={(job) => job.id}
              dense
              activeRowKey={selectedJobId ?? undefined}
              onRowClick={(job) => setSelectedJobId(job.id)}
            />
          )
        )}
      </Panel>

      {selectedJobId && (
        <Panel
          title={`任務詳情（GET /jobs/${selectedJobId}）`}
          subtitle="含 gen_job 狀態、render 摘要、gpu lease 宣告與事件流。"
          actions={
            <button type="button" className="btn btn-sm" onClick={detailRes.reload} disabled={detailRes.loading}>
              重新載入
            </button>
          }
        >
          {detailRes.loading && !detail && <LoadingBlock label="讀取任務詳情…" />}
          {detailRes.error && <ErrorBlock error={detailRes.error} onRetry={detailRes.reload} title="讀取任務詳情失敗" />}
          {detail && (
            <>
              <div className="kv-grid">
                <div className="kv">
                  <span className="kv-key">狀態 / 優先級</span>
                  <span className="kv-val">
                    <StateBadge state={displayState(String(detail.status))} /> · priority {detail.priority} · v{detail.version ?? 1}
                  </span>
                </div>
                <div className="kv">
                  <span className="kv-key">attempts / redo</span>
                  <span className="kv-val mono">
                    {detail.attempts ?? 0}/{detail.max_attempts ?? '—'} · is_redo={String(detail.is_redo ?? false)} · failures {detail.consecutive_failures ?? 0}
                  </span>
                </div>
                <div className="kv">
                  <span className="kv-key">render</span>
                  <span className="kv-val mono">
                    {detail.render_id ?? '—'} · {detail.render_type ?? '—'} · status {detail.render_status ?? '—'} · stale {String(detail.render_stale ?? false)}
                  </span>
                </div>
                <div className="kv">
                  <span className="kv-key">gpu</span>
                  <span className="kv-val mono">
                    {detail.gpu ? `${detail.gpu.mode} · ${detail.gpu.vram_mb ?? '—'} MB · preemptible=${String(detail.gpu.preemptible)}` : '—'}
                  </span>
                </div>
                <div className="kv">
                  <span className="kv-key">時間</span>
                  <span className="kv-val mono small">
                    created {formatTimestamp(detail.created_at)} · started {formatTimestamp(detail.started_at)} · finished {formatTimestamp(detail.finished_at)}
                  </span>
                </div>
                <div className="kv">
                  <span className="kv-key">last_error</span>
                  <span className="kv-val small">{detail.last_error ?? detail.error ?? '—'}</span>
                </div>
              </div>
              <ActionRow>
                <input
                  className="input live-inline-input"
                  type="number"
                  value={priorityInput}
                  onChange={(e) => setPriorityInput(e.target.value)}
                  aria-label="priority"
                />
                <button type="button" className="btn" onClick={applyPriority} disabled={patchAction.pending}>
                  設定優先級（PATCH）
                </button>
                {(detail.status === 'queued' || detail.status === 'running' || detail.status === 'parked') && (
                  <button type="button" className="btn btn-danger" onClick={() => cancelJob(detail)} disabled={cancelAction.pending}>
                    取消任務（POST cancel）
                  </button>
                )}
                {(detail.status === 'failed' || detail.status === 'cancelled') && (
                  <Badge tone="muted">後端未提供 retry／unpark 端點（後端待接）</Badge>
                )}
              </ActionRow>
              {detail.error && <InfoNote tone="danger">錯誤：{detail.error}</InfoNote>}
              {detail.render && (
                <>
                  <h3 className="section-title">render 摘要</h3>
                  <pre className="code-block">{prettyJson(detail.render)}</pre>
                </>
              )}
              {detail.result && (
                <>
                  <h3 className="section-title">result</h3>
                  <pre className="code-block">{prettyJson(detail.result)}</pre>
                </>
              )}
              <h3 className="section-title">事件（{detail.events?.length ?? 0}）</h3>
              {detail.events && detail.events.length > 0 ? (
                <table className="table table-dense">
                  <thead>
                    <tr>
                      <th>cursor</th>
                      <th>type</th>
                      <th>created_at</th>
                      <th>payload</th>
                    </tr>
                  </thead>
                  <tbody>
                    {detail.events.map((event) => (
                      <tr key={`${event.cursor}-${event.type}`}>
                        <td className="mono">{event.cursor}</td>
                        <td className="mono small">{event.type}</td>
                        <td className="mono small">{event.created_at ?? '—'}</td>
                        <td className="mono small">{truncateText(JSON.stringify(event.payload), 160)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              ) : (
                <EmptyState icon="◇" title="沒有事件紀錄" />
              )}
            </>
          )}
        </Panel>
      )}

      <div className="grid-2">
        <Panel title="parked 待裁決（唯讀）" subtitle="後端目前無重試／解除 parked 端點；可取消或建立新 render／retake。">
          {parkedJob ? (
            <>
              <div className="parked-box">
                <div className="cell-strong">
                  {parkedJob.id} · {parkedJob.target ?? '—'} · {parkedJob.engine ?? '—'}
                </div>
                <div className="text-danger">{parkedJob.last_error ?? parkedJob.error ?? '—'}</div>
                <div className="cell-sub mono">
                  attempts {parkedJob.attempts ?? 0}/{parkedJob.max_attempts ?? '—'} · v{parkedJob.version ?? 1} · gpu {parkedJob.gpu?.mode ?? '—'}
                </div>
              </div>
              <ActionRow>
                <button type="button" className="btn btn-sm" onClick={() => setSelectedJobId(parkedJob.id)}>
                  查看詳情
                </button>
                <button type="button" className="btn btn-sm btn-danger" onClick={() => cancelJob(parkedJob)} disabled={cancelAction.pending}>
                  取消 parked 任務
                </button>
              </ActionRow>
            </>
          ) : (
            <EmptyState icon="✓" title="目前沒有 parked 任務" description="連續失敗 3 次才會進 parked。" />
          )}
        </Panel>

        <Panel title="排程與重試（後端待接）" subtitle="此 integration branch 只提供任務查詢／取消／優先級與 render 提交。">
          <div className="stack">
            <BackendPendingNote>任務重試（POST /jobs/:id/retry）、重排 parked、孤兒檔對帳、排程暫停／恢復端點尚未提供。</BackendPendingNote>
            <InfoNote tone="info">
              取消會帶 expected_version；若任務剛被 worker 推進版本會回 409 stale_version，重新載入列表後再試即可。
            </InfoNote>
            <ActionRow>
              <button type="button" className="btn btn-sm" onClick={() => setFilter('all')}>
                回到全部任務
              </button>
            </ActionRow>
          </div>
        </Panel>
      </div>
    </div>
  );
}
