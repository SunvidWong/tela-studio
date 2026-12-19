import { useState } from 'react';
import {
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
import { api, describeApiError } from '../../lib/api';
import type {
  AgentConnectionOut,
  ApiKeyOut,
  ApprovalOut,
  AssetListPage,
  EngineInfo,
  HealthResponse,
  HostResponse,
  JobRecord,
  ReviewRecordOut,
  RouteOut,
  UsageResponse,
} from '../../lib/backendTypes';
import { C_GUARD, GPU_LEASES, GPU_LIST } from '../../lib/mock';
import { formatMicroUsd, formatTimestamp, truncateText } from '../../lib/format';
import type { PageProps } from '../../lib/nav';
import { useAction, useApiTokenSummary, useLiveResource } from '../../lib/useLive';
import { NoticeBar, useNotice } from '../../lib/useNotice';

interface OverviewData {
  health: HealthResponse;
  host: HostResponse;
  engines: EngineInfo[];
  jobs: JobRecord[];
  reviews: ReviewRecordOut[];
  approvals: ApprovalOut[];
  routes: RouteOut[];
  usage: UsageResponse;
}

function jobState(status: string): string {
  return status === 'succeeded' ? 'done' : status;
}

function probeTone(status: string): 'ok' | 'warn' | 'neutral' {
  if (status === 'verified') return 'ok';
  if (status === 'provisional' || status === 'error') return 'warn';
  return 'neutral';
}

export function LiveOverviewPage({ onNavigate }: PageProps) {
  const token = useApiTokenSummary();
  const [notice, pushNotice] = useNotice();
  const action = useAction();
  const [lastOperation, setLastOperation] = useState<string | null>(null);

  const keysRes = useLiveResource<ApiKeyOut[]>(() => api.listApiKeys(), []);
  const connectionsRes = useLiveResource<AgentConnectionOut[]>(() => api.listAgentConnections(), []);
  const auditRes = useLiveResource(() => api.listAuditEvents({ limit: 5 }), []);
  const assetsRes = useLiveResource<AssetListPage>(() => api.listAssets({ limit: 1, offset: 0 }), []);

  const resource = useLiveResource<OverviewData>(async () => {
    const [health, host, engines, jobs, reviews, approvals, routes, usage] = await Promise.all([
      api.health(),
      api.systemHost(),
      api.listEngines(),
      api.listJobs(),
      api.getReviewQueue({ status: 'pending' }),
      api.listApprovals({ status: 'pending' }),
      api.listModelRoutes(),
      api.getUsage(),
    ]);
    return { health, host, engines, jobs, reviews, approvals, routes, usage };
  }, []);

  const data = resource.data;
  const activeJobs = data ? data.jobs.filter((job) => job.status === 'queued' || job.status === 'running') : [];
  const runningCount = activeJobs.filter((job) => job.status === 'running').length;
  const reloadAll = () => {
    resource.reload();
    keysRes.reload();
    connectionsRes.reload();
    auditRes.reload();
    assetsRes.reload();
  };

  const probeEngine = async (engineId: string) => {
    const result = await action.run(() => api.probeEngine(engineId));
    if (result) {
      setLastOperation(`probe ${engineId} → ${result.probe_status}（health ${result.health.status}）`);
      pushNotice(`已探測引擎 ${engineId}：${result.probe_status}`);
      resource.reload();
    }
  };

  const freeEngine = async (engineId: string) => {
    const result = await action.run(() => api.freeEngine(engineId));
    if (result) {
      setLastOperation(`free ${engineId} → ${result.ok ? `已釋放 ${result.freed_mb ?? 0} MB` : result.error ?? '失敗'}`);
      pushNotice(`已送出引擎 ${engineId} 顯存釋放請求`);
      resource.reload();
    }
  };

  const engineColumns: Column<EngineInfo>[] = [
    {
      key: 'id',
      header: '引擎',
      render: (e) => (
        <div>
          <div className="cell-strong mono">{e.id}</div>
          <div className="cell-sub">{e.type}</div>
        </div>
      ),
    },
    {
      key: 'enabled',
      header: '啟用',
      render: (e) => <Badge tone={e.enabled ? 'ok' : 'muted'}>{e.enabled ? '啟用' : '停用'}</Badge>,
    },
    {
      key: 'probe',
      header: 'probe 狀態',
      render: (e) => (
        <div>
          <Badge tone={probeTone(e.probe_status)}>{e.probe_status}</Badge>
          {e.provisional && <div className="cell-sub">provisional</div>}
        </div>
      ),
    },
    {
      key: 'health',
      header: '健康檢查',
      render: (e) => (
        <div>
          <StateBadge state={e.health.ok ? 'ok' : 'fail'} label={e.health.status} />
          <div className="cell-sub">
            {e.health.error ? truncateText(e.health.error, 60) : e.health.latency !== null ? `latency ${e.health.latency}s` : '—'}
          </div>
        </div>
      ),
    },
    {
      key: 'capability',
      header: 'capability',
      render: (e) =>
        e.capability ? (
          <span className="mono small">
            {Object.entries(e.capability.features ?? {})
              .slice(0, 3)
              .map(([k, v]) => `${k}=${v}`)
              .join(' · ') || '—'}
          </span>
        ) : (
          <span className="muted">—</span>
        ),
    },
    {
      key: 'note',
      header: '備註',
      render: (e) => <span className="cell-sub">{truncateText(e.note, 70)}</span>,
    },
    {
      key: 'ops',
      header: '',
      align: 'right',
      render: (e) => (
        <div className="inline-btns">
          <button
            type="button"
            className="btn btn-sm"
            disabled={!e.enabled || action.pending}
            onClick={() => probeEngine(e.id)}
          >
            能力探測
          </button>
          <button
            type="button"
            className="btn btn-sm"
            disabled={!e.enabled || action.pending}
            onClick={() => freeEngine(e.id)}
          >
            釋放顯存
          </button>
        </div>
      ),
    },
  ];

  const jobColumns: Column<JobRecord>[] = [
    {
      key: 'job',
      header: '任務',
      render: (j) => (
        <div>
          <div className="cell-strong mono">{j.id}</div>
          <div className="cell-sub">
            {j.kind ?? j.type} · {j.engine ?? '—'} · {j.target ?? '—'}
          </div>
        </div>
      ),
    },
    { key: 'status', header: '狀態', render: (j) => <StateBadge state={jobState(String(j.status))} /> },
    { key: 'priority', header: '優先級', align: 'center', render: (j) => <span className="mono">{j.priority}</span> },
    {
      key: 'attempts',
      header: 'attempts / v',
      render: (j) => (
        <span className="mono small">
          {j.attempts ?? 0}/{j.max_attempts ?? '—'} · v{j.version ?? 1}
        </span>
      ),
    },
    { key: 'created', header: '建立時間', render: (j) => <span className="mono small">{formatTimestamp(j.created_at)}</span> },
    {
      key: 'op',
      header: '',
      align: 'right',
      render: () => (
        <button type="button" className="btn btn-sm" onClick={() => onNavigate('jobs')}>
          任務頁 →
        </button>
      ),
    },
  ];

  const routeColumns: Column<RouteOut>[] = [
    {
      key: 'task',
      header: 'task',
      render: (r) => (
        <div>
          <div className="cell-strong mono">{r.task}</div>
          <div className="cell-sub">v{r.version} · {r.updated_by ?? '—'}</div>
        </div>
      ),
    },
    {
      key: 'targets',
      header: 'targets',
      render: (r) => (
        <span className="mono small">
          {r.targets.map((t) => `${t.provider}/${t.model}`).join(' → ') || '—'}
        </span>
      ),
    },
    {
      key: 'local',
      header: 'local_only',
      render: (r) => <Badge tone={r.local_only ? 'ok' : 'warn'}>{r.local_only ? '開' : '關'}</Badge>,
    },
    {
      key: 'budget',
      header: 'budget / day',
      render: (r) => <span className="mono small">{formatMicroUsd(r.budget.per_day)}</span>,
    },
  ];

  return (
    <div className="page">
      <PageHeader
        index={1}
        title="總覽（Live）"
        priorities={['P0-MVP']}
        subtitle="即時讀取後端 /health、/system/host、/engines、/jobs、/reviews/queue、/approvals、/model-routes 與 /usage。"
        actions={
          <>
            <button
              type="button"
              className="btn btn-primary"
              onClick={reloadAll}
              disabled={resource.loading || keysRes.loading || connectionsRes.loading || auditRes.loading || assetsRes.loading}
            >
              {resource.loading || keysRes.loading || auditRes.loading ? '重新整理中…' : '重新整理'}
            </button>
            <button type="button" className="btn" onClick={() => onNavigate('settings')}>
              API／Token 設定 →
            </button>
            <button type="button" className="btn" onClick={() => onNavigate('jobs')}>
              生成任務 →
            </button>
          </>
        }
      />
      <NoticeBar notice={notice} />

      {!token.hasToken && (
        <InfoNote tone="warn">
          尚未設定 API token：請到「設定」或「Agent 與 API」頁輸入 token（只存 localStorage）。
        </InfoNote>
      )}

      {resource.loading && !data && <LoadingBlock label="讀取總覽資料中…" />}
      {resource.error && (
        <ErrorBlock error={resource.error} onRetry={resource.reload} title="總覽資料讀取失敗" />
      )}
      {action.error && !resource.error && (
        <InfoNote tone="danger">
          <strong>{describeApiError(action.error).title}</strong>：{describeApiError(action.error).message}
          <div className="cell-sub">{describeApiError(action.error).hint}</div>
        </InfoNote>
      )}
      {lastOperation && <InfoNote tone="ok">上一個操作：{lastOperation}</InfoNote>}

      {data && (
        <>
          <div className="stat-grid">
            <StatTile
              label="後端健康"
              value={data.health.status}
              hint={`${data.host.system} · ${data.host.machine} · Python ${data.host.python}`}
              tone={data.health.status === 'ok' ? 'ok' : 'warn'}
              icon="◈"
            />
            <StatTile
              label="引擎"
              value={`${data.engines.filter((e) => e.enabled).length}/${data.engines.length} 啟用`}
              hint={`${data.engines.filter((e) => e.health.ok).length} 個健康 · ${data.engines.filter((e) => e.probe_status === 'provisional').length} provisional`}
              tone="info"
              icon="▶"
              onClick={() => onNavigate('models')}
            />
            <StatTile
              label="佇列"
              value={activeJobs.length}
              hint={`執行中 ${runningCount} · 排隊 ${activeJobs.length - runningCount}（總任務 ${data.jobs.length}）`}
              tone={activeJobs.length > 0 ? 'info' : 'ok'}
              icon="▶"
              onClick={() => onNavigate('jobs')}
            />
            <StatTile
              label="待審"
              value={data.reviews.length}
              hint="GET /reviews/queue?status=pending"
              tone={data.reviews.length > 0 ? 'warn' : 'ok'}
              icon="✓"
              onClick={() => onNavigate('review')}
            />
            <StatTile
              label="待審批"
              value={data.approvals.length}
              hint="GET /approvals?status=pending（voice clone／training／external export）"
              tone={data.approvals.length > 0 ? 'warn' : 'ok'}
              icon="◈"
              onClick={() => onNavigate('voice')}
            />
            <StatTile
              label="用量成本"
              value={formatMicroUsd(data.usage.totals.cost_microcredits)}
              hint={`${data.usage.count} 筆 provider_call · 預扣中 ${data.usage.totals.pending_records}`}
              tone="info"
              icon="$"
              onClick={() => onNavigate('models')}
            />
            <StatTile
              label="API keys"
              value={keysRes.data ? `${keysRes.data.filter((key) => key.status === 'active').length}/${keysRes.data.length}` : keysRes.error ? '—' : '…'}
              hint={keysRes.error ? 'GET /api-keys（admin；見 Agent 與 API 頁）' : 'GET /api-keys（admin）'}
              tone={keysRes.error ? 'warn' : 'info'}
              icon="⚿"
              onClick={() => onNavigate('agent-api')}
            />
            <StatTile
              label="Agent 連線"
              value={connectionsRes.data ? connectionsRes.data.length : connectionsRes.error ? '—' : '…'}
              hint="GET /agents/connections"
              tone="info"
              icon="⇄"
              onClick={() => onNavigate('agent-api')}
            />
            <StatTile
              label="全部資產"
              value={assetsRes.data ? assetsRes.data.total ?? assetsRes.data.items.length : assetsRes.error ? '—' : '…'}
              hint="GET /assets（audio／render／delivery／voice）"
              tone={assetsRes.error ? 'warn' : 'info'}
              icon="❖"
              onClick={() => onNavigate('assets')}
            />
            <StatTile
              label="最近 Audit"
              value={auditRes.data ? auditRes.data.count : auditRes.error ? '—' : '…'}
              hint="GET /audit/events?limit=5（read／admin）"
              tone={auditRes.error ? 'warn' : 'neutral'}
              icon="☰"
              onClick={() => onNavigate('agent-api')}
            />
          </div>

          {(keysRes.error || connectionsRes.error || auditRes.error || assetsRes.error) && (
            <InfoNote tone="warn">
              Admin／read 資料部分載入失敗（不影響上方總覽）：
              {keysRes.error && <span> /api-keys（{describeApiError(keysRes.error).title}）</span>}
              {connectionsRes.error && <span> /agents/connections（{describeApiError(connectionsRes.error).title}）</span>}
              {auditRes.error && <span> /audit/events（{describeApiError(auditRes.error).title}）</span>}
              {assetsRes.error && <span> /assets（{describeApiError(assetsRes.error).title}）</span>}
              ；詳見「Agent 與 API」與「資產庫」頁。admin-only 端點需要本機 admin token。
            </InfoNote>
          )}

          <Panel
            title="引擎健康（GET /engines）"
            subtitle="probe 呼叫 POST /engines/{id}/probe、free 呼叫 POST /engines/{id}/free；tela 尚未 M0 驗證前為 provisional。"
            padded={false}
            actions={
              <button type="button" className="btn btn-sm" onClick={resource.reload} disabled={resource.loading}>
                重新整理
              </button>
            }
          >
            {data.engines.length === 0 ? (
              <EmptyState icon="◇" title="後端沒有註冊引擎" description="請確認 GenerationRuntime 引擎註冊設定。" />
            ) : (
              <Table columns={engineColumns} rows={data.engines} rowKey={(e) => e.id} dense />
            )}
          </Panel>

          <div className="grid-2">
            <Panel
              title="佇列中的生成任務（GET /jobs）"
              subtitle="顯示 queued／running；完整任務列表、取消與優先級調整在「生成任務」頁。"
              padded={false}
              actions={
                <button type="button" className="btn btn-sm" onClick={() => onNavigate('jobs')}>
                  全部任務 →
                </button>
              }
            >
              {activeJobs.length === 0 ? (
                <EmptyState icon="✓" title="佇列目前沒有執行中或排隊任務" description="可到生成任務頁查看歷史或提交新任務。" />
              ) : (
                <Table columns={jobColumns} rows={activeJobs} rowKey={(j) => j.id} dense />
              )}
            </Panel>

            <Panel
              title="待審佇列（GET /reviews/queue）"
              subtitle="Q0 擋渲染；Q1／Q1a 不擋；Q2 為 VLM 影子預審＋人工；Q3 只擋交付。"
              actions={
                <button type="button" className="btn btn-sm btn-primary" onClick={() => onNavigate('review')}>
                  前往審核中心 →
                </button>
              }
            >
              {data.reviews.length === 0 ? (
                <EmptyState icon="✓" title="目前沒有待審項目" description="新的 review 記錄建立後會出現在這裡。" />
              ) : (
                <div className="review-mini-list">
                  {data.reviews.map((review) => (
                    <button type="button" key={review.id} className="review-mini" onClick={() => onNavigate('review')}>
                      <span className="gate-chip">{review.gate}</span>
                      <span className="review-mini-main">
                        <span className="cell-strong">
                          {review.subject_type} · {review.subject_id}
                        </span>
                        <span className="cell-sub">
                          {review.id} · expected_version {review.expected_version} · mode {review.mode}
                        </span>
                      </span>
                      <StateBadge state={review.status} />
                    </button>
                  ))}
                </div>
              )}
            </Panel>
          </div>

          <Panel
            title="待審批佇列（GET /approvals?status=pending）"
            subtitle="高風險操作（聲音克隆、外部 GPU 匯出、訓練、promote）需 approval_request；approve／reject 需 admin scope（admin token 僅本機 REST）。"
            padded={false}
            actions={
              <button type="button" className="btn btn-sm btn-primary" onClick={() => onNavigate('voice')}>
                前往審批佇列 →
              </button>
            }
          >
            {data.approvals.length === 0 ? (
              <EmptyState icon="✓" title="目前沒有待審批事項" description="建立 voice clone、訓練 job 或外部匯出時會產生 approval_request。" />
            ) : (
              <table className="table table-dense">
                <thead>
                  <tr>
                    <th>approval id</th>
                    <th>type</th>
                    <th>target</th>
                    <th>requested_by</th>
                    <th>created_at</th>
                  </tr>
                </thead>
                <tbody>
                  {data.approvals.map((approval) => (
                    <tr key={approval.id}>
                      <td className="mono small">{approval.id}</td>
                      <td>
                        <Badge tone="warn">{approval.type}</Badge>
                      </td>
                      <td className="mono small">{approval.target}</td>
                      <td className="small">{approval.requested_by ?? '—'}</td>
                      <td className="mono small">{formatTimestamp(approval.created_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            <div className="panel-foot-note">
              approve／reject 端點：POST /approvals/{'{id}'}/approve、POST /approvals/{'{id}'}/reject（admin scope）；在「配音與聲音 → 審批佇列」操作。
            </div>
          </Panel>

          <Panel
            title="模型路由摘要（GET /model-routes）"
            subtitle="完整路由設定、供應商測試與用量帳本在「模型與路由」頁。"
            padded={false}
            actions={
              <button type="button" className="btn btn-sm" onClick={() => onNavigate('models')}>
                模型與路由 →
              </button>
            }
          >
            {data.routes.length === 0 ? (
              <EmptyState icon="⇄" title="後端尚未建立 model route" description="可用 PATCH /model-routes 或 POST /model-routes/{task} 建立路由。" />
            ) : (
              <Table columns={routeColumns} rows={data.routes} rowKey={(r) => r.task} dense />
            )}
          </Panel>

          <Panel
            title="最近 Audit 事件（GET /audit/events?limit=5）"
            subtitle="去敏後的稽核事件摘要；完整篩選（type／actor／from／to／series／after cursor）在「Agent 與 API → Audit」分頁。"
            padded={false}
            actions={
              <button type="button" className="btn btn-sm" onClick={() => onNavigate('agent-api')}>
                Agent 與 API →
              </button>
            }
          >
            {auditRes.loading && !auditRes.data && (
              <div className="panel-body">
                <LoadingBlock label="讀取 audit 事件中…" />
              </div>
            )}
            {auditRes.error && (
              <div className="panel-body">
                <ErrorBlock error={auditRes.error} onRetry={auditRes.reload} title="讀取 audit 事件失敗" />
              </div>
            )}
            {auditRes.data && (auditRes.data.events ?? []).length === 0 && (
              <EmptyState icon="☰" title="目前沒有 audit 事件" description="建立 API key、審批、生成任務等寫入會寫入 event 表。" />
            )}
            {(auditRes.data?.events ?? []).length > 0 && (
              <table className="table table-dense">
                <thead>
                  <tr>
                    <th>cursor</th>
                    <th>type</th>
                    <th>target</th>
                    <th>actor</th>
                    <th>created_at</th>
                  </tr>
                </thead>
                <tbody>
                  {(auditRes.data?.events ?? []).map((event) => (
                    <tr key={event.cursor}>
                      <td className="mono small">#{event.cursor}</td>
                      <td>
                        <Badge tone="neutral">{event.type}</Badge>
                      </td>
                      <td className="mono small">{event.target ?? '—'}</td>
                      <td className="small">{event.actor ?? '—'}</td>
                      <td className="mono small">{formatTimestamp(event.created_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            <div className="panel-foot-note">
              回傳包含 count／limit／cursor／next_cursor／has_more；payload 已去敏（secret／token pattern redacted）。
            </div>
          </Panel>

          <Panel
            title="模擬／待接：GPU lease、C: 掃描與磁碟用量（無後端 API）"
            subtitle="以下為 mock.ts 展示值，明確標示「模擬／待接」；GET /system/host 目前只回 system／machine／python，尚無 GPU 欄位、gpu_lease 查詢或磁碟掃描端點。"
          >
            <div className="inline-tags">
              <Badge tone="muted">模擬／待接</Badge>
              <span className="cell-sub">不假裝來自後端；實際 GPU 狀態請看引擎 health／probe，租約與磁碟規劃見設定頁。</span>
            </div>
            <div className="kv-grid">
              <div className="kv">
                <span className="kv-key">GPU（模擬）</span>
                <span className="kv-val mono small">
                  {GPU_LIST.map((gpu) => `${gpu.name} · ${(gpu.vramUsedMiB / 1024).toFixed(1)}/${(gpu.vramTotalMiB / 1024).toFixed(1)} GiB · util ${gpu.utilPct}% · ${gpu.temperatureC}°C`).join('；')}
                </span>
              </div>
              <div className="kv">
                <span className="kv-key">gpu_lease（模擬）</span>
                <span className="kv-val mono small">
                  {GPU_LEASES.map((lease) => `${lease.owner}·${lease.jobId} ${lease.mode} ${lease.vramMb}MB ${lease.state}`).join('；')}
                </span>
              </div>
              <div className="kv">
                <span className="kv-key">C: 掃描（模擬）</span>
                <span className="kv-val mono small">
                  {C_GUARD.state} · lastScan {C_GUARD.lastScanAt} · newFiles24h {C_GUARD.newFiles24h} · {C_GUARD.jobObject}
                </span>
              </div>
              <div className="kv">
                <span className="kv-key">磁碟用量（模擬）</span>
                <span className="kv-val mono small">P: 剩 1.86 TB／2.0 TB · R: 剩 14.5 TB · B: 剩 11.2 TB · C: 禁止寫入（規劃值）</span>
              </div>
            </div>
          </Panel>

          <Panel title="仍無後端端點／後端待接" subtitle="總覽中屬於 mock 展示的區塊在 live 模式不偽造資料；已接通的頁面不再列於此。">
            <div className="stack">
              <BackendPendingNote>
                GPU 使用率／顯存、gpu_lease 租約表、C: 零寫入掃描、磁碟空間與備份狀態：後端尚無查詢端點，維持上方「模擬／待接」展示與設定頁靜態規劃。
              </BackendPendingNote>
              <BackendPendingNote>
                角色卡／場景卡／檢查點 CRUD 與上傳仍待接；<span className="mono">GET /assets</span> 已接通（audio_asset／delivery_artifact／render／voice_profile，含 thumb／content），資產數與預覽見「資產庫」頁。
              </BackendPendingNote>
              <BackendPendingNote>
                Skill PATCH、聲音卡 PATCH、license_status 驗證端點尚無；其餘 cuts／tracks／assemble／subtitles／dialogue-check／deliver／resolve-export／artifacts、音樂／音效、配音／聲音／審批、訓練 Skill、api-keys／agents／audit 端點已接通，見各 live 頁面。
              </BackendPendingNote>
            </div>
          </Panel>
        </>
      )}
    </div>
  );
}
