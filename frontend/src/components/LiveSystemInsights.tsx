import { useState } from 'react';
import {
  Badge,
  InfoNote,
  Panel,
  Progress,
  StatTile,
  Table,
  type Column,
} from './ui';
import { ErrorBlock, LoadingBlock } from './LiveStates';
import { Kv } from './LiveHelpers';
import { api } from '../lib/api';
import type {
  CScanHistoryEntry,
  GpuHistoryGpuSummary,
  GpuHistoryOut,
  GpuHistorySample,
  OpenApiGroupOut,
  OpenApiSummaryOut,
  SystemStatusJobEntry,
  SystemStatusOut,
} from '../lib/backendTypes';
import { formatBytes, formatTimestamp, prettyJson, truncateText } from '../lib/format';
import { useLiveResource } from '../lib/useLive';

function loadingOrError(
  state: { loading: boolean; error: Error | null; data: unknown },
  retry: () => void,
  title: string,
  label: string,
) {
  if (state.loading && !state.data) return <LoadingBlock label={label} />;
  if (state.error) return <ErrorBlock error={state.error} onRetry={retry} title={title} />;
  return null;
}

function DiffSummary({ entry }: { entry: CScanHistoryEntry }) {
  const diff = entry.diff;
  if (!diff) return <span className="muted">—</span>;
  const delta = typeof diff.findings_delta === 'number' ? diff.findings_delta : null;
  const newCount = Array.isArray(diff.new_findings) ? diff.new_findings.length : null;
  const resolved = Array.isArray(diff.resolved_findings) ? diff.resolved_findings.length : null;
  return (
    <div className="cell-sub mono small">
      <div>
        delta {delta === null ? '—' : delta > 0 ? `+${delta}` : delta}
        {newCount !== null ? ` · new ${newCount}` : ''}
        {resolved !== null ? ` · resolved ${resolved}` : ''}
      </div>
      {diff.paths_omitted && <div className="muted">paths_omitted</div>}
      {diff.complete === false && <div className="text-warn">diff incomplete</div>}
    </div>
  );
}

export function LiveSystemStatusPanel({
  compact = false,
}: {
  compact?: boolean;
}) {
  const resource = useLiveResource<SystemStatusOut>(
    () => api.systemStatus({ recent_limit: 5 }),
    [],
  );
  const data = resource.data;
  const failureColumns: Column<SystemStatusJobEntry>[] = [
    {
      key: 'job',
      header: 'job',
      render: (job) => (
        <div>
          <div className="cell-strong mono">{job.id ?? '—'}</div>
          <div className="cell-sub">
            {job.type ?? '—'} · {job.target ?? '—'}
          </div>
        </div>
      ),
    },
    {
      key: 'status',
      header: 'status',
      render: (job) => <Badge tone={job.status === 'failed' ? 'danger' : 'warn'}>{job.status ?? 'unknown'}</Badge>,
    },
    {
      key: 'error',
      header: 'error',
      render: (job) => <span className="cell-sub">{truncateText(job.error, 80)}</span>,
    },
    {
      key: 'finished',
      header: 'finished',
      render: (job) => <span className="mono small">{formatTimestamp(job.finished_at)}</span>,
    },
  ];
  return (
    <Panel
      title="系統狀態總覽（GET /system/status；唯讀彙總）"
      subtitle="服務／磁碟／GPU＋歷史／C: 掃描＋告警歷史／備份／任務佇列（recent_renders、recent_failures，依 token 系列範圍）。"
      actions={
        <button type="button" className="btn btn-sm" onClick={resource.reload} disabled={resource.loading}>
          {resource.loading ? '載入中…' : '重新整理'}
        </button>
      }
      padded={compact ? true : false}
    >
      {loadingOrError(resource, resource.reload, '讀取系統狀態失敗', '讀取系統狀態中…')}
      {!data && !resource.loading && !resource.error && <InfoNote tone="warn">系統狀態 unknown。</InfoNote>}
      {data && (
        <>
          {compact && (
            <div className="stat-grid stat-grid-4">
              <StatTile
                label="服務狀態"
                value={data.status}
                hint={`service ${data.service.status} · read_only=${String(data.read_only)}`}
                tone={data.status === 'ok' ? 'ok' : 'warn'}
                icon="◈"
              />
              <StatTile
                label="磁碟 free"
                value={formatBytes(data.disk.free_bytes)}
                hint={`used ${data.disk.percent_used}% · low_space=${String(data.disk.low_space)}`}
                tone={data.disk.low_space ? 'danger' : 'ok'}
                icon="▤"
              />
              <StatTile
                label="GPU 歷史樣本"
                value={data.gpu_history.status}
                hint={`count ${data.gpu_history.count}/${data.gpu_history.total} · ${data.gpu_history.window_hours}h`}
                tone={data.gpu_history.status === 'available' ? 'info' : 'warn'}
                icon="◉"
              />
              <StatTile
                label="C: 掃描告警"
                value={data.c_scan_history.alert_entries}
                hint={`c_scan ${data.c_scan.status} · history ${data.c_scan_history.status}`}
                tone={data.c_scan_history.alert_entries > 0 ? 'warn' : 'muted'}
                icon="⛨"
              />
            </div>
          )}
          <div className={compact ? 'panel-body' : 'panel-body'}>
            <div className="inline-tags">
              <Badge tone={data.status === 'ok' ? 'ok' : 'warn'} dot>
                status：{data.status}
              </Badge>
              <Badge tone="neutral">read_only：{String(data.read_only)}</Badge>
              <Badge tone="neutral">backups：{data.backups.status}（{data.backups.count}）</Badge>
              <span className="cell-sub mono">checked_at {formatTimestamp(data.checked_at)}</span>
            </div>
            <div className="kv-grid">
              <Kv k="service" v={data.service.status} mono />
              <Kv
                k="disk"
                v={`${data.disk.path} · ${formatBytes(data.disk.free_bytes)} free · ${data.disk.percent_used}%`}
                mono
                tone={data.disk.low_space ? 'danger' : 'ok'}
              />
              <Kv
                k="gpu"
                v={
                  data.gpu.status === 'available'
                    ? `${data.gpu.count} 卡 · 第一卡 ${data.gpu.gpus[0]?.utilization_percent ?? '—'}% · ${data.gpu.gpus[0]?.temperature_c ?? '—'}°C`
                    : `status ${data.gpu.status}${data.gpu.reason ? ` · ${data.gpu.reason}` : ''}`
                }
                mono
              />
              <Kv
                k="gpu_history"
                v={`${data.gpu_history.status} · samples ${data.gpu_history.count} · window ${data.gpu_history.window_hours}h`}
                mono
              />
              <Kv
                k="c_scan"
                v={`${data.c_scan.status} · scan_executed=${String(data.c_scan.scan_executed)} · allowlist ${data.c_scan.allowlist_count}`}
                mono
              />
              <Kv
                k="c_scan_history"
                v={`${data.c_scan_history.status} · count ${data.c_scan_history.count}/${data.c_scan_history.total} · alerts ${data.c_scan_history.alert_entries}`}
                mono
              />
              <Kv
                k="backups"
                v={`${data.backups.status} · count ${data.backups.count} · latest ${data.backups.latest?.name ?? '—'}`}
                mono
              />
              <Kv
                k="jobs"
                v={`total ${data.jobs.total} · active ${data.jobs.active} · ${Object.entries(data.jobs.by_status)
                  .map(([status, count]) => `${status}=${count}`)
                  .join(' / ') || '—'}`}
                mono
              />
            </div>
          </div>
          {!compact && (
            <div className="grid-2">
              <div className="stack">
                <div className="section-title">最近 render 任務（recent_renders）</div>
                {data.jobs.recent_renders.length === 0 ? (
                  <div className="cell-sub">目前沒有 render 任務。</div>
                ) : (
                  <Table
                    columns={[
                      { key: 'id', header: 'job', render: (job) => <span className="mono small">{job.id ?? '—'}</span> },
                      { key: 'target', header: 'target', render: (job) => <span>{job.target ?? '—'}</span> },
                      { key: 'status', header: 'status', render: (job) => <Badge tone={job.status === 'succeeded' ? 'ok' : job.status === 'failed' ? 'danger' : 'neutral'}>{job.status ?? '—'}</Badge> },
                      { key: 'created', header: 'created', render: (job) => <span className="mono small">{formatTimestamp(job.created_at)}</span> },
                    ]}
                    rows={data.jobs.recent_renders}
                    rowKey={(job, index) => job.id ?? `render-${index}`}
                    dense
                  />
                )}
              </div>
              <div className="stack">
                <div className="section-title">最近失敗／取消／parked（recent_failures）</div>
                {data.jobs.recent_failures.length === 0 ? (
                  <div className="cell-sub">目前沒有失敗或 parked 任務。</div>
                ) : (
                  <Table
                    columns={failureColumns}
                    rows={data.jobs.recent_failures}
                    rowKey={(job, index) => job.id ?? `failure-${index}`}
                    dense
                  />
                )}
              </div>
            </div>
          )}
          {!compact && (
            <div className="panel-foot-note">
              一次彙總 service／disk／gpu／gpu_history／c_scan／c_scan_history／backups／jobs；收集順序先完成非 DB 快照再開 SQLite 取 jobs。GPU probe 可能 spawn nvidia-smi 並節流寫入歷史（文件化副作用）。
            </div>
          )}
        </>
      )}
    </Panel>
  );
}

export function LiveGpuHistoryPanel() {
  const [hours, setHours] = useState('24');
  const [limit, setLimit] = useState('50');
  const [gpuIndex, setGpuIndex] = useState('');
  const resource = useLiveResource<GpuHistoryOut>(
    () =>
      api.systemGpuHistory({
        hours: Number(hours),
        limit: Number(limit),
        gpu_index: gpuIndex.trim() === '' ? undefined : Number(gpuIndex),
      }),
    [hours, limit, gpuIndex],
  );
  const data = resource.data;
  const summaryColumns: Column<GpuHistoryGpuSummary>[] = [
    {
      key: 'gpu',
      header: 'GPU',
      render: (item) => (
        <div>
          <div className="cell-strong mono">#{item.index} {item.name ?? '—'}</div>
          <div className="cell-sub">samples {item.samples}</div>
        </div>
      ),
    },
    {
      key: 'util',
      header: '利用率 avg / min / max / last',
      render: (item) => (
        <span className="mono small">
          {item.utilization_percent.avg ?? '—'} / {item.utilization_percent.min ?? '—'} / {item.utilization_percent.max ?? '—'} / {item.utilization_percent.last ?? '—'}%
        </span>
      ),
    },
    {
      key: 'mem',
      header: '顯存 used avg / max / last (MB)',
      render: (item) => (
        <span className="mono small">
          {item.memory_used_mb.avg ?? '—'} / {item.memory_used_mb.max ?? '—'} / {item.memory_used_mb.last ?? '—'}
        </span>
      ),
    },
    {
      key: 'temp',
      header: '溫度 min / max / last',
      render: (item) => (
        <span className="mono small">
          {item.temperature_c.min ?? '—'} / {item.temperature_c.max ?? '—'} / {item.temperature_c.last ?? '—'}°C
        </span>
      ),
    },
  ];
  const sampleColumns: Column<GpuHistorySample>[] = [
    { key: 'ts', header: 'ts', render: (sample) => <span className="mono small">{formatTimestamp(sample.ts)}</span> },
    {
      key: 'gpus',
      header: 'gpus',
      render: (sample) => (
        <div className="cell-sub mono small">
          {sample.gpus.map((gpu) => `#${gpu.index} ${gpu.utilization_percent ?? '—'}% / ${gpu.memory_used_mb ?? '—'}MB / ${gpu.temperature_c ?? '—'}°C`).join(' · ') || '—'}
        </div>
      ),
    },
    {
      key: 'processes',
      header: 'processes',
      render: (sample) => (
        <div className="cell-sub mono small">
          {sample.processes.map((proc) => `${proc.process_name ?? '?'}(${proc.pid ?? '?'}) ${proc.used_memory_mb ?? '—'}MB`).join(' · ') || '—'}
        </div>
      ),
    },
  ];
  const latest = data?.latest ?? null;
  const maxUtil = latest ? Math.max(1, ...latest.gpus.map((gpu) => gpu.utilization_percent ?? 0)) : 1;
  return (
    <Panel
      title="GPU 指標歷史（GET /system/gpu/history；唯讀）"
      subtitle="logs/gpu-metrics-history.jsonl 時間序列＋每卡 avg/min/max/last 與 per-process 摘要；hours 0.05–720、limit 1–5000、gpu_index 0–64。"
      actions={
        <button type="button" className="btn btn-sm" onClick={resource.reload} disabled={resource.loading}>
          {resource.loading ? '載入中…' : '重新整理'}
        </button>
      }
      padded={false}
    >
      {loadingOrError(resource, resource.reload, '讀取 GPU 歷史失敗', '讀取 GPU 歷史中…')}
      <div className="panel-body">
        <div className="live-form-grid live-form-3">
          <label className="live-form-field">
            <span>hours（0.05–720）</span>
            <input className="input mono" value={hours} onChange={(event) => setHours(event.target.value)} />
          </label>
          <label className="live-form-field">
            <span>limit（1–5000）</span>
            <input className="input mono" value={limit} onChange={(event) => setLimit(event.target.value)} />
          </label>
          <label className="live-form-field">
            <span>gpu_index（選填）</span>
            <input className="input mono" value={gpuIndex} onChange={(event) => setGpuIndex(event.target.value)} placeholder="0" />
          </label>
        </div>
        {!data && !resource.loading && !resource.error && <InfoNote tone="warn">GPU 歷史 unknown。</InfoNote>}
        {data && (
          <>
            <div className="inline-tags">
              <Badge tone={data.status === 'available' ? 'ok' : 'warn'} dot>
                status：{data.status}
              </Badge>
              <Badge tone="neutral">count {data.count} / total {data.total} / stored {data.stored}</Badge>
              <Badge tone="neutral">window {data.window_hours}h · retention {data.retention_hours}h</Badge>
              <Badge tone="neutral">max_samples {data.max_samples}</Badge>
              <span className="cell-sub mono">checked_at {formatTimestamp(data.checked_at)}</span>
            </div>
            {data.status === 'empty' && (
              <InfoNote tone="warn">
                歷史檔為空或不存在（status=empty）：後端不會為 GET 建立目錄；可由成功 `/system/gpu` probe 或 `TELA_GPU_HISTORY_INTERVAL_SEC` 背景取樣累積。
              </InfoNote>
            )}
            {latest && (
              <div className="result-box">
                <div className="cell-strong">最新樣本利用率小圖（{formatTimestamp(latest.ts)}；max {maxUtil}%）</div>
                <div className="stack">
                  {latest.gpus.map((gpu) => (
                    <Progress
                      key={`bar-${gpu.index}`}
                      value={Math.round(((gpu.utilization_percent ?? 0) / maxUtil) * 100)}
                      tone={(gpu.utilization_percent ?? 0) >= 90 ? 'danger' : (gpu.utilization_percent ?? 0) >= 75 ? 'warn' : 'info'}
                      label={`#${gpu.index} ${gpu.name ?? ''} · ${gpu.utilization_percent ?? '—'}%`}
                    />
                  ))}
                </div>
              </div>
            )}
          </>
        )}
      </div>
      {data && data.summary.gpus.length > 0 && (
        <>
          <div className="panel-body">
            <div className="section-title">每卡摘要（summary.gpus）</div>
          </div>
          <Table columns={summaryColumns} rows={data.summary.gpus} rowKey={(gpu) => String(gpu.index)} dense />
        </>
      )}
      {data && data.summary.processes.length > 0 && (
        <div className="panel-body">
          <div className="section-title">per-process 摘要（summary.processes）</div>
          <div className="kv-grid">
            {data.summary.processes.slice(0, 8).map((proc) => (
              <Kv
                key={`${proc.pid}-${proc.process_name}`}
                k={`${proc.process_name ?? '?'} (pid ${proc.pid ?? '?'})`}
                v={`samples ${proc.samples} · last ${proc.last_used_memory_mb ?? '—'} MB · max ${proc.max_used_memory_mb ?? '—'} MB`}
                mono
              />
            ))}
          </div>
        </div>
      )}
      {data && data.samples.length > 0 && (
        <>
          <div className="panel-body">
            <div className="section-title">最近樣本（最多顯示最新 10 筆；共 {data.count} 筆）</div>
          </div>
          <Table columns={sampleColumns} rows={data.samples.slice(-10)} rowKey={(sample) => String(sample.epoch)} dense />
        </>
      )}
      <div className="panel-foot-note">
        歷史只落 JSONL（無 DB、單程序寫入假設）；成功 probe 受 `TELA_GPU_HISTORY_MIN_INTERVAL_SEC` 節流且 2 MiB 位元組上限壓縮；status=empty 不偽造資料。
      </div>
    </Panel>
  );
}

export function LiveCScanHistoryPanel() {
  const [limit, setLimit] = useState('20');
  const [includeFindings, setIncludeFindings] = useState(false);
  const [alertsOnly, setAlertsOnly] = useState(false);
  const resource = useLiveResource(
    () =>
      api.systemCScanHistory({
        limit: Number(limit),
        include_findings: includeFindings,
        alerts_only: alertsOnly,
      }),
    [limit, includeFindings, alertsOnly],
  );
  const data = resource.data;
  const columns: Column<CScanHistoryEntry>[] = [
    {
      key: 'run',
      header: 'run',
      render: (entry) => (
        <div>
          <div className="cell-strong mono">{entry.run_id}</div>
          <div className="cell-sub">
            {formatTimestamp(entry.scanned_at)} · {entry.mode ?? '—'}
          </div>
        </div>
      ),
    },
    {
      key: 'status',
      header: 'status / outcome',
      render: (entry) => (
        <div className="inline-tags">
          <Badge tone={entry.status === 'completed' ? 'ok' : entry.status === 'failed' || entry.status === 'timeout' ? 'danger' : 'warn'} dot>
            {entry.status ?? 'unknown'}
          </Badge>
          {entry.outcome && <Badge tone="neutral">{entry.outcome}</Badge>}
          {entry.alert && <Badge tone="warn">alert</Badge>}
        </div>
      ),
    },
    {
      key: 'verdict',
      header: 'verdict',
      render: (entry) => (
        <div>
          <div className="cell-strong mono">{entry.verdict ?? '—'}</div>
          <div className="cell-sub">{truncateText(entry.verdict_line, 50)}</div>
        </div>
      ),
    },
    {
      key: 'findings',
      header: 'findings',
      render: (entry) => <span className="mono">{entry.findings_count ?? '—'}</span>,
    },
    {
      key: 'diff',
      header: 'diff',
      render: (entry) => <DiffSummary entry={entry} />,
    },
    {
      key: 'alerts',
      header: 'alerts',
      render: (entry) => (
        <div className="cell-sub">
          {(entry.alerts ?? []).length === 0
            ? '—'
            : (entry.alerts ?? []).map((alert) => (
                <div key={`${entry.run_id}-${alert.code}`}>
                  <Badge tone={alert.severity === 'error' ? 'danger' : alert.severity === 'warning' ? 'warn' : 'neutral'}>
                    {alert.severity}
                  </Badge>{' '}
                  <span className="mono small">{alert.code}</span>
                  {alert.message ? ` — ${truncateText(alert.message, 50)}` : ''}
                </div>
              ))}
        </div>
      ),
    },
  ];
  return (
    <Panel
      title="C: 掃描歷史與告警（GET /system/c-scan/history；唯讀）"
      subtitle="logs/c-scan-history.jsonl：歷史、與上次 diff、告警評估（findings_threshold_exceeded／new_findings／scan_failed／scan_timeout／findings_count_missing／scan_errors）；路徑預設不回應。"
      actions={
        <button type="button" className="btn btn-sm" onClick={resource.reload} disabled={resource.loading}>
          {resource.loading ? '載入中…' : '重新整理'}
        </button>
      }
      padded={false}
    >
      {loadingOrError(resource, resource.reload, '讀取 C: 掃描歷史失敗', '讀取 C: 掃描歷史中…')}
      <div className="panel-body">
        <div className="live-form-grid live-form-3">
          <label className="live-form-field">
            <span>limit（1–100）</span>
            <input className="input mono" value={limit} onChange={(event) => setLimit(event.target.value)} />
          </label>
          <label className="inline-tags">
            <input type="checkbox" checked={includeFindings} onChange={(event) => setIncludeFindings(event.target.checked)} />
            <span className="small">include_findings（顯示路徑明細）</span>
          </label>
          <label className="inline-tags">
            <input type="checkbox" checked={alertsOnly} onChange={(event) => setAlertsOnly(event.target.checked)} />
            <span className="small">alerts_only（只看 warning／error）</span>
          </label>
        </div>
        {!data && !resource.loading && !resource.error && <InfoNote tone="warn">C: 掃描歷史 unknown。</InfoNote>}
        {data && (
          <>
            <div className="inline-tags">
              <Badge tone={data.status === 'available' ? 'ok' : 'warn'} dot>
                status：{data.status}
              </Badge>
              <Badge tone="neutral">count {data.count} / total {data.total}</Badge>
              <Badge tone={data.alert_entries > 0 ? 'warn' : 'neutral'}>alert_entries {data.alert_entries}</Badge>
              <Badge tone="neutral">paths_included：{String(data.paths_included ?? false)}</Badge>
              <span className="cell-sub mono">
                thresholds：findings ≥ {data.thresholds.findings_threshold} · alert_on_new={String(data.thresholds.alert_on_new_findings)}
              </span>
            </div>
            {data.status === 'empty' && (
              <InfoNote tone="warn">
                尚無掃描歷史（logs/c-scan-history.jsonl 不存在或為空）：admin 可執行 POST /system/c-scan:run 後回來查看；UI 不偽造掃描結果。
              </InfoNote>
            )}
            {data.latest_alerts.length > 0 && (
              <InfoNote tone="warn">
                最新告警：{data.latest_alerts.map((alert) => `${alert.code}(${alert.severity})`).join('、')}
              </InfoNote>
            )}
            {data.latest_diff && (
              <div className="result-box">
                <div className="cell-strong">最新 diff</div>
                <div className="cell-sub mono small">
                  delta {String(data.latest_diff.findings_delta ?? '—')} · new{' '}
                  {Array.isArray(data.latest_diff.new_findings) ? data.latest_diff.new_findings.length : '—'} · resolved{' '}
                  {Array.isArray(data.latest_diff.resolved_findings) ? data.latest_diff.resolved_findings.length : '—'}
                  {data.latest_diff.paths_omitted ? ' · paths_omitted' : ''}
                </div>
                {data.latest_diff.complete === false && (
                  <div className="cell-sub text-warn">diff 不完整（findings 清單被截斷）</div>
                )}
              </div>
            )}
            {data.latest && (
              <details className="result-box">
                <summary className="cell-strong" style={{ cursor: 'pointer' }}>
                  最新紀錄 JSON（{data.latest.run_id}）
                </summary>
                <pre className="code-block" style={{ maxHeight: 220, overflow: 'auto' }}>
                  {prettyJson(data.latest)}
                </pre>
              </details>
            )}
          </>
        )}
      </div>
      {data && data.entries.length > 0 && (
        <Table columns={columns} rows={data.entries} rowKey={(entry) => entry.run_id} dense />
      )}
      <div className="panel-foot-note">
        include_findings=false（預設）時 findings／diff 路徑清單／alert sample 會省略並標 paths_omitted／sample_omitted；僅 warning／error 告警才發 `ops.c_scan.alert` 事件。
      </div>
    </Panel>
  );
}

export function LiveOpenApiSummaryPanel() {
  const resource = useLiveResource<OpenApiSummaryOut>(() => api.systemOpenApiSummary(), []);
  const data = resource.data;
  const groupColumns: Column<OpenApiGroupOut>[] = [
    { key: 'group', header: 'group', render: (group) => <span className="cell-strong mono">{group.group}</span> },
    { key: 'paths', header: 'paths', align: 'right', render: (group) => <span className="mono">{group.paths}</span> },
    { key: 'operations', header: 'operations', align: 'right', render: (group) => <span className="mono">{group.operations}</span> },
    {
      key: 'methods',
      header: 'methods',
      render: (group) => (
        <span className="mono small">
          {Object.entries(group.methods)
            .map(([method, count]) => `${method} ${count}`)
            .join(' · ') || '—'}
        </span>
      ),
    },
  ];
  return (
    <Panel
      title="OpenAPI 摘要（GET /system/openapi-summary；唯讀）"
      subtitle="path／operation 計數、依 /api/v1/<group> 分組、tags、schema 數量、security schemes 與 schema_sha256 digest。"
      actions={
        <button type="button" className="btn btn-sm" onClick={resource.reload} disabled={resource.loading}>
          {resource.loading ? '載入中…' : '重新整理'}
        </button>
      }
      padded={false}
    >
      {loadingOrError(resource, resource.reload, '讀取 OpenAPI 摘要失敗', '讀取 OpenAPI 摘要中…')}
      {!data && !resource.loading && !resource.error && <InfoNote tone="warn">OpenAPI 摘要 unknown。</InfoNote>}
      {data && (
        <>
          <div className="panel-body">
            <div className="stat-grid stat-grid-4">
              <StatTile label="OpenAPI paths" value={data.path_count} hint={`${data.title ?? '—'} v${data.version ?? '—'} · ${data.openapi ?? '—'}`} tone="info" icon="◈" />
              <StatTile label="Operations" value={data.operation_count} hint={`method_path_count ${data.method_path_count} · deprecated ${data.deprecated_operations}`} tone="ok" icon="≡" />
              <StatTile label="Schemas" value={data.schema_count} hint={`security ${data.security_schemes.join('／') || '—'}`} tone="neutral" icon="{}" />
              <StatTile label="Schema digest" value={`${(data.schema_sha256 ?? '—').slice(0, 10)}…`} hint={`generated_at ${formatTimestamp(data.generated_at)}`} tone="p0mvp" icon="⌗" />
            </div>
            <div className="kv-grid">
              <Kv k="schema_sha256" v={data.schema_sha256 ?? '—'} mono />
              <Kv k="security_schemes" v={data.security_schemes.join(', ') || '—'} mono />
              <Kv k="groups / tags" v={`${data.groups.length} groups · ${data.tags.length} tags`} mono />
            </div>
            {data.tags.length > 0 && (
              <div className="inline-tags">
                {data.tags.slice(0, 16).map((tag) => (
                  <Badge key={tag.tag} tone="neutral">
                    {tag.tag} · {tag.operations}
                  </Badge>
                ))}
              </div>
            )}
          </div>
          <Table columns={groupColumns} rows={data.groups} rowKey={(group) => group.group} dense />
          <div className="panel-foot-note">
            摘要由後端 `app.openapi()` 即時計算（不洩漏伺服器路徑或密鑰）；descriptor 對帳用 schema_sha256。
          </div>
        </>
      )}
    </Panel>
  );
}

/** 設定頁「系統狀態」分頁與總覽頁共用：一次載入 4 個新唯讀端點。 */
export function LiveSystemInsightsSection({ compactStatus = false }: { compactStatus?: boolean }) {
  return (
    <>
      <LiveSystemStatusPanel compact={compactStatus} />
      <LiveGpuHistoryPanel />
      <LiveCScanHistoryPanel />
      <LiveOpenApiSummaryPanel />
    </>
  );
}
