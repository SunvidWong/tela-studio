import { useEffect, useRef, useState } from 'react';
import {
  ActionRow,
  Badge,
  EmptyState,
  InfoNote,
  PageHeader,
  Panel,
  StatTile,
  StateBadge,
  Table,
  Tabs,
  type Column,
} from '../../components/ui';
import { BackendPendingNote, ErrorBlock, LoadingBlock } from '../../components/LiveStates';
import { JsonBlock, Kv } from '../../components/LiveHelpers';
import { ApiConnectionPanel } from '../../components/ApiConnectionPanel';
import { AGENT_SNIPPETS } from '../../lib/agentSnippets';
import { api, describeApiError, streamTelaEvents } from '../../lib/api';
import type {
  AgentConnectionOut,
  ApiKeyCreateResult,
  ApiKeyOut,
  ApprovalOut,
  AuditEventOut,
  EventItemOut,
} from '../../lib/backendTypes';
import { parseCommaList, formatTimestamp, truncateText } from '../../lib/format';
import { EVENT_TYPES, MCP_TOOLS, SCOPE_LABELS } from '../../lib/mock';
import type { PageProps } from '../../lib/nav';
import { useAction, useApiTokenSummary, useLiveResource } from '../../lib/useLive';
import { NoticeBar, useNotice } from '../../lib/useNotice';

type TabId = 'keys' | 'connections' | 'audit' | 'approvals' | 'api';

const ALL_SCOPES = ['read', 'produce', 'review', 'models', 'train', 'voice', 'admin'] as const;

interface AuditQuery {
  type: string;
  actor: string;
  from: string;
  to: string;
  series: string;
  limit: number;
  after: number | null;
}

function scopeLabel(scope: string): string {
  return (SCOPE_LABELS as Record<string, string>)[scope] ?? scope;
}

export function LiveAgentApiPage({ onNavigate }: PageProps) {
  const token = useApiTokenSummary();
  const [tab, setTab] = useState<TabId>('keys');
  const [notice, pushNotice] = useNotice();

  const keyAction = useAction();
  const connectionAction = useAction();
  const decisionAction = useAction();

  /* ── API keys ─────────────────────────────────────────── */
  const [statusFilter, setStatusFilter] = useState('');
  const [agentFilter, setAgentFilter] = useState('');
  const keysRes = useLiveResource(
    () =>
      api.listApiKeys({
        status: statusFilter || undefined,
        agent: agentFilter.trim() || undefined,
      }),
    [statusFilter, agentFilter],
  );
  const [nameInput, setNameInput] = useState('');
  const [agentInput, setAgentInput] = useState('');
  const [selectedScopes, setSelectedScopes] = useState<string[]>(['read']);
  const [seriesInput, setSeriesInput] = useState('');
  const [rateLimitInput, setRateLimitInput] = useState('60');
  const [dailyLimitInput, setDailyLimitInput] = useState('1000');
  const [createError, setCreateError] = useState<string | null>(null);
  const [createdKey, setCreatedKey] = useState<ApiKeyCreateResult | null>(null);
  const [confirmKey, setConfirmKey] = useState<{ id: string; action: 'revoke' | 'delete' } | null>(null);

  /* ── Agent connections / MCP ──────────────────────────── */
  const connectionsRes = useLiveResource(() => api.listAgentConnections(), []);
  const [connectionTest, setConnectionTest] = useState<string | null>(null);

  /* ── Audit events ─────────────────────────────────────── */
  const [auditDraft, setAuditDraft] = useState({
    type: '',
    actor: '',
    from: '',
    to: '',
    series: '',
    limit: '50',
  });
  const [auditQuery, setAuditQuery] = useState<AuditQuery>({
    type: '',
    actor: '',
    from: '',
    to: '',
    series: '',
    limit: 50,
    after: null,
  });
  const [selectedAuditEvent, setSelectedAuditEvent] = useState<AuditEventOut | null>(null);
  const auditRes = useLiveResource(
    () =>
      api.listAuditEvents({
        limit: auditQuery.limit,
        after: auditQuery.after ?? undefined,
        type: auditQuery.type || undefined,
        actor: auditQuery.actor || undefined,
        from: auditQuery.from || undefined,
        to: auditQuery.to || undefined,
        series: auditQuery.series || undefined,
      }),
    [
      auditQuery.type,
      auditQuery.actor,
      auditQuery.from,
      auditQuery.to,
      auditQuery.series,
      auditQuery.limit,
      auditQuery.after,
    ],
  );

  /* ── Approvals ────────────────────────────────────────── */
  const approvalsRes = useLiveResource(() => api.listApprovals(), []);
  const [approvalReason, setApprovalReason] = useState('');

  /* ── SSE ──────────────────────────────────────────────── */
  const [sseRunning, setSseRunning] = useState(false);
  const [sseEvents, setSseEvents] = useState<EventItemOut[]>([]);
  const [sseError, setSseError] = useState<Error | null>(null);
  const [sseSince, setSseSince] = useState(0);
  const sseAbortRef = useRef<AbortController | null>(null);

  useEffect(
    () => () => {
      sseAbortRef.current?.abort();
    },
    [],
  );

  const reloadAll = () => {
    keysRes.reload();
    connectionsRes.reload();
    auditRes.reload();
    approvalsRes.reload();
  };

  const copyText = async (label: string, text: string) => {
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
        pushNotice(`已複製 ${label} 到剪貼簿`);
      } else {
        pushNotice(`此環境不支援剪貼簿 API，請手動選取 ${label}`);
      }
    } catch {
      pushNotice(`複製失敗（瀏覽器權限）；請手動選取 ${label}`);
    }
  };

  const toggleScope = (scope: string) => {
    setSelectedScopes((current) =>
      current.includes(scope) ? current.filter((item) => item !== scope) : [...current, scope],
    );
  };

  const submitCreateKey = async () => {
    setCreateError(null);
    const agentName = agentInput.trim();
    if (!agentName) {
      setCreateError('請輸入 agent 名稱');
      return;
    }
    if (selectedScopes.length === 0) {
      setCreateError('請至少選擇一個 scope');
      return;
    }
    const rateLimit = Number(rateLimitInput);
    const dailyLimit = Number(dailyLimitInput);
    if (
      !rateLimitInput.trim() ||
      !Number.isInteger(rateLimit) ||
      rateLimit < 0 ||
      rateLimit > 1_000_000
    ) {
      setCreateError('rate_limit 必須是 0–1000000 的整數');
      return;
    }
    if (
      !dailyLimitInput.trim() ||
      !Number.isInteger(dailyLimit) ||
      dailyLimit < 0 ||
      dailyLimit > 10_000_000
    ) {
      setCreateError('daily_write_limit 必須是 0–10000000 的整數');
      return;
    }
    const seriesScope = parseCommaList(seriesInput);
    const result = await keyAction.run(() =>
      api.createApiKey({
        name: nameInput.trim() || null,
        agent: agentName,
        scopes: selectedScopes,
        series_scope: seriesScope.length > 0 ? seriesScope : null,
        rate_limit: rateLimit,
        daily_write_limit: dailyLimit,
      }),
    );
    if (result) {
      setCreatedKey(result);
      setNameInput('');
      setAgentInput('');
      setSelectedScopes(['read']);
      setSeriesInput('');
      setRateLimitInput('60');
      setDailyLimitInput('1000');
      keysRes.reload();
      connectionsRes.reload();
      pushNotice('已建立 API key：明文只顯示一次，請立即複製；列表只保留 prefix/hint');
    }
  };

  const confirmKeyAction = async () => {
    if (!confirmKey) return;
    const { id, action } = confirmKey;
    const result = await keyAction.run(() =>
      action === 'revoke' ? api.revokeApiKey(id) : api.deleteApiKey(id),
    );
    if (result) {
      pushNotice(
        action === 'revoke'
          ? `已撤銷 API key ${id}（狀態 revoked）`
          : `已刪除（soft revoke）API key ${id}；審計紀錄保留`,
      );
      setConfirmKey(null);
      keysRes.reload();
      connectionsRes.reload();
      auditRes.reload();
    }
  };

  const testConnection = async () => {
    setConnectionTest(null);
    const result = await connectionAction.run(async () => {
      const [health, host, connections] = await Promise.all([
        api.health(),
        api.systemHost(),
        api.listAgentConnections(),
      ]);
      return { health, host, connections };
    });
    if (result) {
      setConnectionTest(
        `GET /health → ${result.health.status}；${result.host.system}/${result.host.machine} · Python ${result.host.python}；GET /agents/connections → ${result.connections.length} 筆（不含 key）`,
      );
    }
  };

  const applyAuditQuery = () => {
    const limit = Number(auditDraft.limit);
    if (!Number.isFinite(limit) || limit < 1 || limit > 500 || !Number.isInteger(limit)) {
      pushNotice('limit 必須是 1–500 的整數');
      return;
    }
    setAuditQuery({
      type: auditDraft.type.trim(),
      actor: auditDraft.actor.trim(),
      from: auditDraft.from,
      to: auditDraft.to,
      series: auditDraft.series.trim(),
      limit,
      after: null,
    });
    setSelectedAuditEvent(null);
  };

  const resetAuditQuery = () => {
    setAuditDraft({ type: '', actor: '', from: '', to: '', series: '', limit: '50' });
    setAuditQuery({ type: '', actor: '', from: '', to: '', series: '', limit: 50, after: null });
    setSelectedAuditEvent(null);
  };

  const nextAuditPage = () => {
    const next = auditRes.data?.next_cursor;
    if (!auditRes.data?.has_more || next === null || next === undefined) return;
    setAuditQuery((current) => ({ ...current, after: next }));
    setSelectedAuditEvent(null);
  };

  const decideApproval = async (approval: ApprovalOut, decision: 'approve' | 'reject') => {
    const reason = approvalReason.trim() || null;
    const result = await decisionAction.run(() =>
      decision === 'approve'
        ? api.approveApproval(approval.id, { reason })
        : api.rejectApproval(approval.id, { reason }),
    );
    if (result) {
      pushNotice(`${approval.id} → ${result.approval.status}（POST /approvals/${approval.id}/${decision}）`);
      setApprovalReason('');
      approvalsRes.reload();
      auditRes.reload();
    }
  };

  const startSse = () => {
    sseAbortRef.current?.abort();
    const controller = new AbortController();
    sseAbortRef.current = controller;
    setSseRunning(true);
    setSseError(null);
    void streamTelaEvents({
      since: sseSince,
      signal: controller.signal,
      onEvent: (event) => {
        setSseEvents((prev) => [event, ...prev].slice(0, 50));
        if (typeof event.cursor === 'number') setSseSince(event.cursor);
      },
      onCursor: (cursor) => setSseSince(cursor),
      onError: (error) => setSseError(error),
    }).finally(() => {
      if (sseAbortRef.current === controller) setSseRunning(false);
    });
  };

  const stopSse = () => {
    sseAbortRef.current?.abort();
    sseAbortRef.current = null;
    setSseRunning(false);
  };

  const keys = keysRes.data ?? [];
  const connections = connectionsRes.data ?? [];
  const auditEvents = auditRes.data?.events ?? [];
  const approvals = approvalsRes.data ?? [];
  const pendingApprovals = approvals.filter((approval) => approval.status === 'pending');

  const keyColumns: Column<ApiKeyOut>[] = [
    {
      key: 'key',
      header: '名稱／agent／prefix',
      render: (key) => (
        <div>
          <div className="cell-strong">{key.name ?? key.agent}</div>
          <div className="cell-sub mono">
            {key.agent} · {key.key_hint ?? key.key_prefix ?? '（無 prefix）'}
          </div>
          <div className="cell-sub mono small">{key.id}</div>
        </div>
      ),
    },
    {
      key: 'scopes',
      header: 'scopes',
      render: (key) => (
        <div className="inline-tags">
          {key.scopes.map((scope) => (
            <Badge
              key={scope}
              tone={scope === 'admin' ? 'danger' : scope === 'voice' || scope === 'train' ? 'p0launch' : 'neutral'}
              title={scopeLabel(scope)}
            >
              {scope}
            </Badge>
          ))}
        </div>
      ),
    },
    {
      key: 'series',
      header: 'series_scope',
      render: (key) => (
        <span className="mono small">
          {key.series_scope === null ? '全部' : key.series_scope.join(', ') || '（空）'}
        </span>
      ),
    },
    {
      key: 'limits',
      header: 'rate / 每日寫入',
      render: (key) => (
        <span className="mono small">
          {key.rate_limit} req/min · {key.daily_write_limit} writes/day
        </span>
      ),
    },
    { key: 'status', header: '狀態', render: (key) => <StateBadge state={key.status} /> },
    {
      key: 'used',
      header: 'last_used_at / 建立',
      render: (key) => (
        <div className="cell-sub mono small">
          <div>used: {formatTimestamp(key.last_used_at)}</div>
          <div>created: {formatTimestamp(key.created_at)}</div>
          {key.revoked_at && (
            <div>
              revoked: {formatTimestamp(key.revoked_at)} by {key.revoked_by ?? '—'}
            </div>
          )}
        </div>
      ),
    },
    {
      key: 'op',
      header: '',
      align: 'right',
      render: (key) =>
        key.status === 'active' ? (
          <div className="inline-btns">
            <button
              type="button"
              className="btn btn-sm btn-danger"
              disabled={keyAction.pending}
              onClick={() => setConfirmKey({ id: key.id, action: 'revoke' })}
            >
              撤銷
            </button>
            <button
              type="button"
              className="btn btn-sm"
              disabled={keyAction.pending}
              onClick={() => setConfirmKey({ id: key.id, action: 'delete' })}
            >
              刪除
            </button>
          </div>
        ) : (
          <span className="muted">已撤銷</span>
        ),
    },
  ];

  const connectionColumns: Column<AgentConnectionOut>[] = [
    {
      key: 'agent',
      header: 'Agent',
      render: (row) => (
        <div>
          <div className="cell-strong">{row.name ?? row.agent}</div>
          <div className="cell-sub mono">
            {row.agent} · {row.key_hint ?? row.key_prefix ?? '—'}
          </div>
        </div>
      ),
    },
    {
      key: 'scopes',
      header: 'scopes',
      render: (row) => (
        <div className="inline-tags">
          {row.scopes.map((scope) => (
            <Badge key={scope} tone={scope === 'admin' ? 'danger' : 'neutral'} title={scopeLabel(scope)}>
              {scope}
            </Badge>
          ))}
        </div>
      ),
    },
    {
      key: 'series',
      header: 'series_scope',
      render: (row) => (
        <span className="mono small">
          {row.series_scope === null ? '全部' : row.series_scope.join(', ') || '（空）'}
        </span>
      ),
    },
    {
      key: 'limits',
      header: 'rate / 每日寫入',
      render: (row) => (
        <span className="mono small">
          {row.rate_limit} · {row.daily_write_limit}
        </span>
      ),
    },
    { key: 'status', header: '狀態', render: (row) => <StateBadge state={row.status} /> },
    {
      key: 'used',
      header: 'last_used_at',
      render: (row) => (
        <div className="cell-sub mono small">
          <div>{formatTimestamp(row.last_used_at)}</div>
          <div>created: {formatTimestamp(row.created_at)}</div>
        </div>
      ),
    },
  ];

  const auditColumns: Column<AuditEventOut>[] = [
    { key: 'cursor', header: 'cursor', render: (row) => <span className="mono">#{row.cursor}</span> },
    {
      key: 'type',
      header: 'type',
      render: (row) => (
        <Badge tone={row.type.startsWith('api_key') ? 'danger' : row.type.startsWith('approval') ? 'warn' : 'neutral'}>
          {row.type}
        </Badge>
      ),
    },
    {
      key: 'target',
      header: 'target',
      render: (row) => <span className="mono small">{row.target ?? '—'}</span>,
    },
    { key: 'actor', header: 'actor', render: (row) => <span className="mono small">{row.actor ?? '—'}</span> },
    { key: 'series', header: 'series', render: (row) => <span className="mono small">{row.series_id ?? '—'}</span> },
    {
      key: 'at',
      header: 'created_at',
      render: (row) => <span className="mono small">{formatTimestamp(row.created_at)}</span>,
    },
    {
      key: 'op',
      header: '',
      align: 'right',
      render: (row) => (
        <button
          type="button"
          className="btn btn-sm"
          onClick={(event) => {
            event.stopPropagation();
            setSelectedAuditEvent(row);
          }}
        >
          payload
        </button>
      ),
    },
  ];

  const approvalColumns: Column<ApprovalOut>[] = [
    { key: 'id', header: 'id', render: (row) => <span className="mono small">{row.id}</span> },
    { key: 'type', header: 'type', render: (row) => <Badge tone="warn">{row.type}</Badge> },
    { key: 'target', header: 'target', render: (row) => <span className="mono small">{row.target}</span> },
    {
      key: 'requested',
      header: 'requested_by',
      render: (row) => <span className="mono small">{row.requested_by ?? '—'}</span>,
    },
    { key: 'status', header: '狀態', render: (row) => <StateBadge state={row.status} /> },
    {
      key: 'decision',
      header: 'decided',
      render: (row) => (
        <div className="cell-sub small">
          <div>
            {row.decided_by ?? '—'} · {formatTimestamp(row.decided_at)}
          </div>
          {row.reason && <div>原因：{truncateText(row.reason, 40)}</div>}
        </div>
      ),
    },
    {
      key: 'op',
      header: '',
      align: 'right',
      render: (row) =>
        row.status === 'pending' ? (
          <div className="inline-btns">
            <button
              type="button"
              className="btn btn-sm btn-primary"
              disabled={decisionAction.pending}
              onClick={() => decideApproval(row, 'approve')}
            >
              批准
            </button>
            <button
              type="button"
              className="btn btn-sm btn-danger"
              disabled={decisionAction.pending}
              onClick={() => decideApproval(row, 'reject')}
            >
              拒絕
            </button>
          </div>
        ) : (
          <span className="muted">已處理</span>
        ),
    },
  ];

  return (
    <div className="page">
      <PageHeader
        index={13}
        title="Agent 與 API（Live）"
        subtitle="Live 接上 /api-keys、/agents/connections、/audit/events、/approvals 與既有 API 連線／SSE；MCP server 狀態與 7 工具仍為說明（無狀態查詢端點）。"
        priorities={['P0-MVP']}
        actions={
          <>
            <button type="button" className="btn" onClick={reloadAll}>
              重新整理全部
            </button>
            <button type="button" className="btn" onClick={() => setTab('api')}>
              API 連線／CORS 設定 →
            </button>
            <button type="button" className="btn btn-primary" onClick={() => setTab('keys')}>
              ＋ 建立 API key
            </button>
          </>
        }
      />
      <NoticeBar notice={notice} />
      {!token.hasToken && (
        <InfoNote tone="warn">
          尚未設定 API token：請到下方「API 與 SSE」分頁輸入 admin／agent token（只存 localStorage）；未設定時這些端點會回 401。
        </InfoNote>
      )}
      <InfoNote tone="info">
        Live 模式端點權限：<span className="mono">/api-keys</span> 與撤銷／刪除需要 <span className="mono">admin</span> scope，且 admin token 只允許從本機（127.0.0.1／::1）REST 呼叫；
        <span className="mono">/agents/connections</span>、<span className="mono">/audit/events</span> 需要 <span className="mono">read</span> 或 admin；<span className="mono">/approvals</span> approve／reject 需要 admin。
        401／403／409／422 會直接顯示錯誤碼與提示；token 永不寫入 console／log／URL。Vite dev proxy 預設把 <span className="mono">/api</span> 代理到 <span className="mono">127.0.0.1:8000</span>。
      </InfoNote>

      <div className="stat-grid stat-grid-4">
        <StatTile
          label="API keys"
          value={
            keysRes.data
              ? `${keys.filter((key) => key.status === 'active').length}/${keys.length} 有效`
              : keysRes.error
                ? '—'
                : '…'
          }
          hint={keysRes.error ? '需 admin token（且本機）；見下方錯誤' : 'GET /api-keys（admin）'}
          tone={keysRes.error ? 'warn' : 'info'}
          icon="⚿"
          onClick={() => setTab('keys')}
        />
        <StatTile
          label="Agent 連線"
          value={connectionsRes.data ? `${connections.length} 筆` : connectionsRes.error ? '—' : '…'}
          hint="GET /agents/connections（read／admin；不洩漏 key）"
          tone="info"
          icon="⇄"
          onClick={() => setTab('connections')}
        />
        <StatTile
          label="Audit 事件"
          value={auditRes.data ? `${auditRes.data.count} 筆` : auditRes.error ? '—' : '…'}
          hint={`GET /audit/events · limit ${auditRes.data?.limit ?? auditQuery.limit}${auditRes.data?.has_more ? ' · 有下一頁' : ''}`}
          tone="neutral"
          icon="☰"
          onClick={() => setTab('audit')}
        />
        <StatTile
          label="待審批"
          value={approvalsRes.data ? pendingApprovals.length : approvalsRes.error ? '—' : '…'}
          hint="GET /approvals（approve／reject 需 admin）"
          tone={pendingApprovals.length > 0 ? 'warn' : 'ok'}
          icon="⚑"
          onClick={() => setTab('approvals')}
        />
      </div>

      <Tabs
        items={[
          { id: 'keys', label: 'API keys（建立／撤銷）', count: keysRes.data?.length ?? '…' },
          { id: 'connections', label: 'Agents 與 MCP', count: connectionsRes.data?.length ?? '…' },
          { id: 'audit', label: 'Audit / 稽核事件', count: auditRes.data?.count ?? '…' },
          { id: 'approvals', label: '審批佇列', count: pendingApprovals.length },
          { id: 'api', label: 'API 與 SSE' },
        ]}
        active={tab}
        onChange={(id) => setTab(id as TabId)}
      />

      {tab === 'keys' && (
        <>
          {createdKey && (
            <Panel
              title="一次性明文 API key（只顯示這次）"
              subtitle="後端只在 POST /api-keys 回應帶明文 key/token；列表只保留 key_prefix／key_hint。關閉後不再顯示，請立即複製並保存到安全位置。"
              actions={
                <div className="inline-tags">
                  <button
                    type="button"
                    className="btn btn-sm btn-primary"
                    onClick={() => void copyText('API key', createdKey.key)}
                  >
                    複製 key
                  </button>
                  <button type="button" className="btn btn-sm" onClick={() => setCreatedKey(null)}>
                    關閉（不再顯示）
                  </button>
                </div>
              }
            >
              <InfoNote tone="warn">
                明文 key 僅存在此頁記憶體，不寫入 localStorage／console／log／URL；截圖或關閉後無法再取得，遺失只能撤銷重建。
              </InfoNote>
              <pre className="code-block" style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-all' }}>
                {createdKey.key}
              </pre>
              <div className="kv-grid">
                <Kv k="id" v={createdKey.id} mono />
                <Kv k="name / agent" v={`${createdKey.name ?? createdKey.agent} / ${createdKey.agent}`} mono />
                <Kv k="scopes" v={createdKey.scopes.join(', ')} mono />
                <Kv
                  k="series_scope"
                  v={createdKey.series_scope === null ? '全部' : createdKey.series_scope.join(', ') || '（空）'}
                  mono
                />
                <Kv k="key_hint" v={createdKey.key_hint ?? '—'} mono />
              </div>
            </Panel>
          )}

          <Panel
            title="建立 API key（POST /api-keys，admin）"
            subtitle="agent 必填；scopes 至少一個（read／produce／review／models／train／voice／admin）；series_scope 可留空（全部系列）或以逗號分隔系列 id；rate_limit／daily_write_limit 為 0 以上整數。"
          >
            <div className="live-form-grid">
              <label className="live-form-field">
                <span>名稱（選填）</span>
                <input
                  className="input"
                  value={nameInput}
                  onChange={(event) => setNameInput(event.target.value)}
                  placeholder="例：Agent A Key"
                  autoComplete="off"
                />
              </label>
              <label className="live-form-field">
                <span>agent（必填）</span>
                <input
                  className="input"
                  value={agentInput}
                  onChange={(event) => setAgentInput(event.target.value)}
                  placeholder="例：agent-a / agent-b-worker"
                  autoComplete="off"
                />
              </label>
              <label className="live-form-field">
                <span>series_scope（逗號分隔，留空＝全部）</span>
                <input
                  className="input"
                  value={seriesInput}
                  onChange={(event) => setSeriesInput(event.target.value)}
                  placeholder="ollie, short-drama"
                  autoComplete="off"
                />
              </label>
              <label className="live-form-field">
                <span>rate_limit（req/min）</span>
                <input
                  className="input"
                  type="number"
                  min={0}
                  max={1000000}
                  value={rateLimitInput}
                  onChange={(event) => setRateLimitInput(event.target.value)}
                />
              </label>
              <label className="live-form-field">
                <span>daily_write_limit（writes/day）</span>
                <input
                  className="input"
                  type="number"
                  min={0}
                  max={10000000}
                  value={dailyLimitInput}
                  onChange={(event) => setDailyLimitInput(event.target.value)}
                />
              </label>
            </div>
            <div className="live-form-field">
              <span>scopes（至少選一個）</span>
              <div className="inline-tags">
                {ALL_SCOPES.map((scope) => (
                  <label key={scope} className="inline-tags" style={{ gap: 4, cursor: 'pointer' }}>
                    <input
                      type="checkbox"
                      checked={selectedScopes.includes(scope)}
                      onChange={() => toggleScope(scope)}
                    />
                    <Badge
                      tone={scope === 'admin' ? 'danger' : scope === 'voice' || scope === 'train' ? 'p0launch' : 'neutral'}
                      title={scopeLabel(scope)}
                    >
                      {scope}
                    </Badge>
                    <span className="cell-sub">{scopeLabel(scope)}</span>
                  </label>
                ))}
              </div>
            </div>
            {createError && <InfoNote tone="danger">{createError}</InfoNote>}
            {keyAction.error && <ErrorBlock error={keyAction.error} title="API key 操作失敗" />}
            <ActionRow>
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => void submitCreateKey()}
                disabled={keyAction.pending}
              >
                {keyAction.pending ? '建立中…' : '建立 API key'}
              </button>
              <button
                type="button"
                className="btn"
                onClick={() => {
                  setNameInput('');
                  setAgentInput('');
                  setSelectedScopes(['read']);
                  setSeriesInput('');
                  setRateLimitInput('60');
                  setDailyLimitInput('1000');
                  setCreateError(null);
                }}
                disabled={keyAction.pending}
              >
                重設表單
              </button>
            </ActionRow>
            <div className="panel-foot-note">
              注意：後端刻意不把建立結果寫入 idempotency 表（避免存明文 key）；建立後列表只顯示 prefix/hint。admin token 只允許本機 REST；非本機或非 admin 會回 403。
              後端 <span className="mono">api_key.last_used_at</span> 目前是 Unix epoch 秒（REAL）而非 ISO 字串，UI 已容錯轉為在地時間（backend 限制，未改後端）。
            </div>
          </Panel>

          {confirmKey && (
            <InfoNote tone="warn">
              <strong>確認{confirmKey.action === 'revoke' ? '撤銷' : '刪除（soft revoke）'} API key？</strong>{' '}
              <span className="mono">{confirmKey.id}</span>
              {confirmKey.action === 'delete'
                ? '（DELETE /api-keys/{id} 與 revoke 相同：狀態改 revoked，保留列與審計紀錄）'
                : '（POST /api-keys/{id}/revoke；撤銷後使用該 token 的請求會回 401）'}
              <div className="inline-btns" style={{ marginTop: 6 }}>
                <button
                  type="button"
                  className="btn btn-sm btn-danger"
                  onClick={() => void confirmKeyAction()}
                  disabled={keyAction.pending}
                >
                  {keyAction.pending ? '處理中…' : '確認'}
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => setConfirmKey(null)}
                  disabled={keyAction.pending}
                >
                  取消
                </button>
              </div>
            </InfoNote>
          )}

          <Panel
            title="API keys 列表（GET /api-keys，admin）"
            subtitle="列表只顯示 key_hint／key_prefix，不顯示明文 key 或 key_hash；可用 status／agent 篩選。"
            padded={false}
            actions={
              <div className="inline-tags">
                <label className="live-form-field">
                  <span>status</span>
                  <select
                    className="input live-inline-input"
                    value={statusFilter}
                    onChange={(event) => setStatusFilter(event.target.value)}
                  >
                    <option value="">全部</option>
                    <option value="active">active</option>
                    <option value="revoked">revoked</option>
                  </select>
                </label>
                <label className="live-form-field">
                  <span>agent</span>
                  <input
                    className="input live-inline-input"
                    value={agentFilter}
                    onChange={(event) => setAgentFilter(event.target.value)}
                    placeholder="agent 名稱"
                    autoComplete="off"
                  />
                </label>
                <button type="button" className="btn btn-sm" onClick={keysRes.reload} disabled={keysRes.loading}>
                  {keysRes.loading ? '載入中…' : '套用／重新整理'}
                </button>
              </div>
            }
          >
            {keysRes.loading && !keysRes.data && (
              <div className="panel-body">
                <LoadingBlock label="讀取 API keys 中…" />
              </div>
            )}
            {keysRes.error && (
              <div className="panel-body">
                <ErrorBlock error={keysRes.error} onRetry={keysRes.reload} title="讀取 API keys 失敗" />
                {describeApiError(keysRes.error).status === 403 && (
                  <InfoNote tone="warn">
                    GET /api-keys 需要 admin scope，且 admin token 只允許本機（127.0.0.1／::1）REST。請在「API 與 SSE」分頁輸入本機產生的 admin token。
                  </InfoNote>
                )}
              </div>
            )}
            {keysRes.data && keys.length === 0 && (
              <EmptyState
                icon="⚿"
                title="目前沒有符合條件的 API key"
                description="建立第一個 API key 或調整 status／agent 篩選。"
              />
            )}
            {keys.length > 0 && <Table columns={keyColumns} rows={keys} rowKey={(key) => key.id} dense />}
            <div className="panel-foot-note">
              DELETE /api-keys/{'{id}'} 與 POST /api-keys/{'{id}'}/revoke 在後端皆為 soft revoke（標記 revoked、保留審計紀錄）。
            </div>
          </Panel>
        </>
      )}

      {tab === 'connections' && (
        <>
          <Panel
            title="Agent 連線與 token 狀態（GET /agents/connections）"
            subtitle="需要 read 或 admin scope；由 api_key 表聚合 agent／scopes／series_scope／rate limit／每日寫入／last_used_at／key hint，不回傳 key 或 key_hash。"
            padded={false}
            actions={
              <div className="inline-tags">
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={connectionsRes.reload}
                  disabled={connectionsRes.loading}
                >
                  {connectionsRes.loading ? '載入中…' : '重新整理'}
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => void testConnection()}
                  disabled={connectionAction.pending}
                >
                  {connectionAction.pending ? '測試中…' : '測試連線（/health + /system/host + connections）'}
                </button>
              </div>
            }
          >
            {connectionsRes.loading && !connectionsRes.data && (
              <div className="panel-body">
                <LoadingBlock label="讀取 agent 連線中…" />
              </div>
            )}
            {connectionsRes.error && (
              <div className="panel-body">
                <ErrorBlock error={connectionsRes.error} onRetry={connectionsRes.reload} title="讀取 agent 連線失敗" />
              </div>
            )}
            {connectionsRes.data && connections.length === 0 && (
              <EmptyState
                icon="⇄"
                title="後端尚未建立任何 agent token"
                description="在「API keys」分頁建立 token 後會出現在這裡。"
              />
            )}
            {connections.length > 0 && (
              <Table columns={connectionColumns} rows={connections} rowKey={(row) => row.id} dense />
            )}
            {connectionAction.error && (
              <div className="panel-body">
                <ErrorBlock error={connectionAction.error} title="連線測試失敗" />
              </div>
            )}
            {connectionTest && (
              <div className="panel-body">
                <InfoNote tone="ok">{connectionTest}</InfoNote>
              </div>
            )}
            <div className="panel-foot-note">
              未帶 token 回 401；token 沒有 read／admin scope 回 403。admin token 只允許本機（127.0.0.1／::1）。
            </div>
          </Panel>

          <div className="grid-2">
            <Panel
              title="MCP server：tela-studio（靜態說明）"
              subtitle="MVP 7 工具清單為文件說明；後端 FastAPI app 目前未提供 MCP server 狀態查詢端點（MCP 以獨立程序啟動）。"
              padded={false}
            >
              <Table
                columns={[
                  {
                    key: 'name',
                    header: 'MCP 工具',
                    render: (tool) => <span className="mono cell-strong">{tool.name}</span>,
                  },
                  {
                    key: 'phase',
                    header: '階段',
                    render: (tool) => <Badge tone={tool.phase === 'MVP' ? 'p0mvp' : 'p1'}>{tool.phase}</Badge>,
                  },
                  {
                    key: 'scope',
                    header: 'scope',
                    render: (tool) => <Badge tone="neutral">{tool.scope}</Badge>,
                  },
                  { key: 'desc', header: '用途', render: (tool) => <span>{tool.description}</span> },
                ]}
                rows={MCP_TOOLS}
                rowKey={(tool) => tool.name}
                dense
              />
              <div className="panel-foot-note">
                MCP／OpenAPI 狀態僅供參考；本頁已 live 的是 REST admin_api（api-keys／connections／audit／assets）與 SSE。
              </div>
            </Panel>
            <Panel title="接入設定片段" subtitle="複製後貼到各 agent 的 MCP 設定；token 使用各自的 agent token（勿用 admin）。">
              <div className="snippet-list">
                {AGENT_SNIPPETS.map((snippet) => (
                  <div className="snippet" key={snippet.id}>
                    <div className="snippet-head">
                      <span className="cell-strong">{snippet.title}</span>
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => void copyText(snippet.title, snippet.text)}
                      >
                        複製
                      </button>
                    </div>
                    <pre className="code-block">{snippet.text}</pre>
                  </div>
                ))}
              </div>
            </Panel>
          </div>
        </>
      )}

      {tab === 'audit' && (
        <>
          <Panel
            title="稽核事件查詢（GET /audit/events，read／admin）"
            subtitle="分頁：limit（1–500）＋ after cursor；type 可精確或前綴（例：api_key → api_key.created／api_key.revoked）；from／to 接受 YYYY-MM-DD 或 ISO 時間；actor／series 精確比對。回應 payload 已去敏（secret-looking key 與 token pattern redacted）。"
          >
            <div className="live-form-grid live-form-4">
              <label className="live-form-field">
                <span>type</span>
                <input
                  className="input"
                  value={auditDraft.type}
                  onChange={(event) => setAuditDraft((draft) => ({ ...draft, type: event.target.value }))}
                  placeholder="api_key / approval.requested"
                  autoComplete="off"
                />
              </label>
              <label className="live-form-field">
                <span>actor</span>
                <input
                  className="input"
                  value={auditDraft.actor}
                  onChange={(event) => setAuditDraft((draft) => ({ ...draft, actor: event.target.value }))}
                  placeholder="agent 名稱（例：admin）"
                  autoComplete="off"
                />
              </label>
              <label className="live-form-field">
                <span>from（YYYY-MM-DD 或 ISO）</span>
                <input
                  className="input"
                  value={auditDraft.from}
                  onChange={(event) => setAuditDraft((draft) => ({ ...draft, from: event.target.value }))}
                  placeholder="2026-12-19"
                  autoComplete="off"
                />
              </label>
              <label className="live-form-field">
                <span>to（YYYY-MM-DD 或 ISO）</span>
                <input
                  className="input"
                  value={auditDraft.to}
                  onChange={(event) => setAuditDraft((draft) => ({ ...draft, to: event.target.value }))}
                  placeholder="2026-12-20"
                  autoComplete="off"
                />
              </label>
              <label className="live-form-field">
                <span>series</span>
                <input
                  className="input"
                  value={auditDraft.series}
                  onChange={(event) => setAuditDraft((draft) => ({ ...draft, series: event.target.value }))}
                  placeholder="ollie"
                  autoComplete="off"
                />
              </label>
              <label className="live-form-field">
                <span>limit（1–500）</span>
                <input
                  className="input"
                  type="number"
                  min={1}
                  max={500}
                  value={auditDraft.limit}
                  onChange={(event) => setAuditDraft((draft) => ({ ...draft, limit: event.target.value }))}
                />
              </label>
            </div>
            <ActionRow>
              <button type="button" className="btn btn-primary" onClick={applyAuditQuery} disabled={auditRes.loading}>
                {auditRes.loading ? '查詢中…' : '查詢（重設 after）'}
              </button>
              <button type="button" className="btn" onClick={resetAuditQuery} disabled={auditRes.loading}>
                清除篩選
              </button>
              <button
                type="button"
                className="btn"
                onClick={nextAuditPage}
                disabled={
                  auditRes.loading ||
                  !auditRes.data?.has_more ||
                  auditRes.data?.next_cursor === null ||
                  auditRes.data?.next_cursor === undefined
                }
              >
                下一頁（after={auditRes.data?.next_cursor ?? '—'}）
              </button>
              <button
                type="button"
                className="btn"
                onClick={() => {
                  setAuditQuery((current) => ({ ...current, after: null }));
                  setSelectedAuditEvent(null);
                }}
                disabled={auditRes.loading || auditQuery.after === null}
              >
                回到第一頁
              </button>
            </ActionRow>
            {auditRes.data && (
              <div className="kv-grid">
                <Kv k="count / limit" v={`${auditRes.data.count} / ${auditRes.data.limit}`} mono />
                <Kv k="after" v={auditRes.data.after === null ? '（第一頁）' : String(auditRes.data.after)} mono />
                <Kv
                  k="cursor / next_cursor"
                  v={`${auditRes.data.cursor ?? '—'} / ${auditRes.data.next_cursor ?? '—'}`}
                  mono
                />
                <Kv k="has_more" v={auditRes.data.has_more ? 'true（可下一頁）' : 'false'} mono />
              </div>
            )}
            <div className="panel-foot-note">
              事件類型（參考）：{EVENT_TYPES.slice(0, 14).join('、')}…；audit 查詢支援 type 前綴比對，篩選空字串會被後端視為 422 invalid_input。
            </div>
          </Panel>

          <Panel
            title="事件列表（去敏）"
            subtitle="payload 由後端 scrub；actor 以紅字 pattern 去敏。點「payload」可看完整去敏內容。"
            padded={false}
            actions={
              <button type="button" className="btn btn-sm" onClick={auditRes.reload} disabled={auditRes.loading}>
                {auditRes.loading ? '載入中…' : '重新整理'}
              </button>
            }
          >
            {auditRes.loading && !auditRes.data && (
              <div className="panel-body">
                <LoadingBlock label="讀取 audit events 中…" />
              </div>
            )}
            {auditRes.error && (
              <div className="panel-body">
                <ErrorBlock error={auditRes.error} onRetry={auditRes.reload} title="讀取 audit events 失敗" />
              </div>
            )}
            {auditRes.data && auditEvents.length === 0 && (
              <EmptyState
                icon="☰"
                title="沒有符合條件的 audit 事件"
                description="調整 type／actor／from／to／series 或清除篩選；也可能此頁已是最後一頁。"
              />
            )}
            {auditEvents.length > 0 && (
              <Table
                columns={auditColumns}
                rows={auditEvents}
                rowKey={(row) => String(row.cursor)}
                dense
                activeRowKey={selectedAuditEvent ? String(selectedAuditEvent.cursor) : undefined}
                onRowClick={(row) => setSelectedAuditEvent(row)}
              />
            )}
            {selectedAuditEvent && (
              <div className="panel-body">
                <div className="result-box">
                  <div className="inline-tags" style={{ justifyContent: 'space-between' }}>
                    <span className="inline-tags">
                      <Badge tone="info">audit payload</Badge>
                      <span className="mono small">#{selectedAuditEvent.cursor}</span>
                      <Badge tone="neutral">{selectedAuditEvent.type}</Badge>
                    </span>
                    <button type="button" className="btn btn-sm" onClick={() => setSelectedAuditEvent(null)}>
                      關閉
                    </button>
                  </div>
                  <JsonBlock value={selectedAuditEvent} maxHeight={260} />
                </div>
              </div>
            )}
            <div className="panel-foot-note">
              端點回傳：{'{ events[], count, limit, cursor, next_cursor, after, has_more }'}；cursor 單調遞增，after 只能往前翻頁（無 before）。
            </div>
          </Panel>
        </>
      )}

      {tab === 'approvals' && (
        <>
          <Panel
            title="approval_request 審批佇列（GET／POST /approvals）"
            subtitle="外部 GPU 匯出、聲音克隆、訓練等高風險操作需人工審批；approve／reject 需要 admin scope 且只允許本機 REST。"
            padded={false}
            actions={
              <div className="inline-tags">
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={approvalsRes.reload}
                  disabled={approvalsRes.loading}
                >
                  {approvalsRes.loading ? '載入中…' : '重新整理'}
                </button>
                <button type="button" className="btn btn-sm" onClick={() => onNavigate('voice')}>
                  配音頁審批佇列 →
                </button>
              </div>
            }
          >
            {approvalsRes.loading && !approvalsRes.data && (
              <div className="panel-body">
                <LoadingBlock label="讀取審批佇列中…" />
              </div>
            )}
            {approvalsRes.error && (
              <div className="panel-body">
                <ErrorBlock error={approvalsRes.error} onRetry={approvalsRes.reload} title="讀取審批佇列失敗" />
              </div>
            )}
            {approvalsRes.data && approvals.length === 0 && (
              <EmptyState
                icon="⚑"
                title="目前沒有審批申請"
                description="建立 voice clone 或需要 approval 的訓練／匯出時會產生 approval_request。"
              />
            )}
            {approvals.length > 0 && (
              <>
                <div className="panel-body">
                  <label className="live-form-field">
                    <span>決定原因（選填；approve／reject 共用）</span>
                    <input
                      className="input"
                      value={approvalReason}
                      onChange={(event) => setApprovalReason(event.target.value)}
                      placeholder="例：已確認同意文件與用途"
                      autoComplete="off"
                    />
                  </label>
                </div>
                <Table columns={approvalColumns} rows={approvals} rowKey={(row) => row.id} dense />
              </>
            )}
            {decisionAction.error && (
              <div className="panel-body">
                <ErrorBlock error={decisionAction.error} title="審批操作失敗" />
              </div>
            )}
            <div className="panel-foot-note">
              409 already_decided 表示先前已判定（不可重複決定）；403 多為缺少 admin scope 或非本機呼叫。
            </div>
          </Panel>
        </>
      )}

      {tab === 'api' && (
        <>
          <ApiConnectionPanel />
          <div className="grid-2">
            <Panel
              title="REST API 與 CORS（/api/v1）"
              subtitle="core config 預設 port 8000（可用 TELA_PORT 覆寫；計劃書舊值 7860）；Vite dev proxy 預設 /api → 127.0.0.1:8000。"
            >
              <div className="kv-grid kv-single">
                <Kv
                  k="後端 port"
                  v="core Settings.port 預設 8000（TELA_PORT 覆寫）；本頁 base URL 見上方 API 連線面板"
                  mono
                />
                <Kv
                  k="Vite proxy"
                  v="/api → http://127.0.0.1:8000（可用 VITE_BACKEND_TARGET／TELA_BACKEND_URL／TELA_PORT 覆寫）；同源免 CORS"
                  mono
                />
                <Kv
                  k="CORS 允許來源"
                  v="TELA_CORS_ORIGINS（逗號分隔完整 origin）；未設定時預設 http://localhost:5173 與 http://127.0.0.1:5173；拒絕 *／null／malformed"
                  mono
                />
                <Kv
                  k="CORS headers"
                  v="allow_methods: GET/POST/PUT/PATCH/DELETE/OPTIONS；allow_headers: Authorization, Content-Type, Idempotency-Key；expose_headers: X-Request-ID"
                  mono
                />
                <Kv
                  k="已知限制"
                  v="跨來源時 X-Total-Count／X-Limit／X-Offset／X-Next-Offset 未 expose（GET /assets 分頁 header 讀不到）；請走同源 Vite proxy"
                  tone="warn"
                />
                <Kv
                  k="admin 限制"
                  v="admin scope token 只允許 127.0.0.1／::1 REST（經 Vite proxy 時後端看到 127.0.0.1）"
                  mono
                />
                <Kv k="OpenAPI" v="GET /openapi.json（後端 FastAPI 自動提供；本頁不直接發請求）" mono />
              </div>
              <h3 className="section-title">Admin API（本頁 live 端點）</h3>
              <pre className="code-block">{`GET    /api/v1/api-keys?status=&agent=          # admin（列表只回 key_prefix/key_hint）
POST   /api/v1/api-keys                         # admin；回應只此一次含明文 key/token
POST   /api/v1/api-keys/{id}/revoke             # admin；soft revoke，寫 api_key.revoked audit
DELETE /api/v1/api-keys/{id}                    # admin；同 revoke（保留審計）
GET    /api/v1/agents/connections               # read｜admin
GET    /api/v1/audit/events?limit=&after=&type=&actor=&from=&to=&series=  # read｜admin
GET    /api/v1/assets?limit=&offset=&kind=      # read｜admin；X-Total-Count / X-Next-Offset
GET    /api/v1/assets/{id}                      # read｜admin
GET    /api/v1/assets/{id}/thumb|content        # read｜admin；需 Bearer，UI 用 fetch → blob URL`}</pre>
            </Panel>
            <Panel
              title="SSE 事件（GET /events?since=<cursor>）"
              subtitle="fetch stream 帶 Bearer（EventSource 不能自訂 Authorization）；wait_for_event 上限 25 秒；可與 GET /audit/events 交叉查詢。"
            >
              <div className="kv-grid kv-single">
                <Kv k="端點" v="GET /api/v1/events?since=<cursor>&timeout=25（text/event-stream）" mono />
                <Kv k="游標" v="單調 cursor；游標過期回 410，需重查快照並以 since=0 重訂。" />
                <Kv k="Webhook" v="P1／上線版（簽章與重試）；MVP 先走 SSE 與 REST。" />
              </div>
              <ActionRow>
                <button
                  type="button"
                  className={`btn btn-sm ${sseRunning ? 'btn-danger' : 'btn-primary'}`}
                  onClick={sseRunning ? stopSse : startSse}
                >
                  {sseRunning ? '停止 SSE 訂閱' : `開始 SSE 訂閱（since=${sseSince}）`}
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => {
                    setSseSince(0);
                    setSseEvents([]);
                    setSseError(null);
                    pushNotice('已重設 SSE 游標 since=0，並清空事件列表');
                  }}
                >
                  重設游標
                </button>
              </ActionRow>
              <div className="stack">
                <InfoNote tone={sseRunning ? 'ok' : sseError ? 'danger' : 'info'}>
                  SSE：<span className="mono">GET {api.baseUrl}/events?since={sseSince}&amp;timeout=25</span>{' '}
                  {sseRunning ? '訂閱中（fetch stream，帶 Authorization Bearer）' : '未訂閱'}。
                </InfoNote>
                {sseError && <ErrorBlock error={sseError} title="SSE 連線失敗" />}
                {sseEvents.length === 0 ? (
                  <div className="cell-sub">尚未收到事件（wait_for_event ≤25 秒；有事件時 cursor 會遞增）。</div>
                ) : (
                  <ul className="action-log">
                    {sseEvents.map((event, index) => (
                      <li key={`${event.cursor}-${event.type}-${index}`}>
                        <span className="mono">#{event.cursor}</span> <Badge tone="neutral">{event.type}</Badge>{' '}
                        <span className="mono small">{event.target}</span>{' '}
                        <span className="cell-sub">{event.created_at ?? ''}</span>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            </Panel>
          </div>

          <Panel
            title="仍為說明／後端待接的區塊"
            subtitle="下列不假裝來自後端：MCP server 狀態與 7 工具清單為靜態文件；其他後端 API 缺口標示如下。"
          >
            <div className="stack">
              <BackendPendingNote>
                MCP server 狀態查詢端點（tela-studio MCP 以獨立程序啟動）與 OpenAPI 摘要 API 尚無；本頁僅提供設定片段與文件說明。
              </BackendPendingNote>
              <BackendPendingNote>
                Skill PATCH、聲音卡 PATCH、license_status 驗證（改 verified）目前無後端端點，維持在各頁的後端待接標示。
              </BackendPendingNote>
              <BackendPendingNote>
                GPU lease／C: 零寫入掃描／磁碟用量在總覽仍為模擬／待接（無查詢端點）。
              </BackendPendingNote>
            </div>
          </Panel>
        </>
      )}
    </div>
  );
}
