import { useEffect, useRef, useState } from 'react';
import {
  ActionRow,
  Badge,
  InfoNote,
  PageHeader,
  Panel,
  Progress,
  StateBadge,
  StatTile,
  Table,
  Tabs,
  type Column,
} from '../components/ui';
import {
  AGENT_CONNECTIONS,
  AGENT_TOKENS,
  APPROVALS,
  EVENT_TYPES,
  MCP_TOOLS,
  SCOPE_LABELS,
} from '../lib/mock';
import type { PageProps } from '../lib/nav';
import type { AgentConnection, AgentToken, ApprovalRequest, McpTool } from '../lib/types';
import { NoticeBar, useNotice } from '../lib/useNotice';
import { api, streamTelaEvents } from '../lib/api';
import type { EventItemOut } from '../lib/backendTypes';
import { ApiConnectionPanel } from '../components/ApiConnectionPanel';
import { ErrorBlock } from '../components/LiveStates';

type TabId = 'mcp' | 'tokens' | 'approvals' | 'api';

const SNIPPETS: { id: string; title: string; text: string }[] = [
  {
    id: 'agent-a',
    title: 'Agent A（Settings → MCP servers，或 Bot 指令）',
    text: `# Agent A Settings → MCP servers 加入一次，所有 agent 共用\nagent-a bot tools add http://127.0.0.1:7860/mcp --name tela-studio\nagent-a mcp list   # 驗證`,
  },
  {
    id: 'agent-b',
    title: 'agent-b（Streamable HTTP 或 REST／OpenAPI）',
    text: `{
  "mcpServers": {
    "tela-studio": {
      "type": "http",
      "url": "http://127.0.0.1:7860/mcp",
      "headers": { "Authorization": "Bearer \${TELA_TOKEN}" }
    }
  }
}`,
  },
  {
    id: 'agent-c',
    title: 'Agent C（config.yaml → mcp_servers）',
    text: `mcp_servers:
  tela-studio:
    url: http://127.0.0.1:7860/mcp
    headers:
      Authorization: Bearer \${TELA_TOKEN}`,
  },
  {
    id: 'claude',
    title: 'Claude Code／Codex（stdio 啟動 tela-studio-mcp）',
    text: `{
  "mcpServers": {
    "tela-studio": {
      "command": "tela-studio-mcp",
      "args": ["--stdio"],
      "env": { "TELA_TOKEN": "\${TELA_TOKEN}" }
    }
  }
}`,
  },
];

export function AgentApiPage({ onNavigate }: PageProps) {
  const [tab, setTab] = useState<TabId>('mcp');
  const [tokens, setTokens] = useState<AgentToken[]>(AGENT_TOKENS.map((t) => ({ ...t })));
  const [approvals, setApprovals] = useState<ApprovalRequest[]>(APPROVALS);
  const [notice, pushNotice] = useNotice();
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

  const startSse = () => {
    if (api.mode !== 'live') {
      pushNotice('SSE 模擬：已連線 GET /events?since=evt_88210，等待事件（mock，不發真實請求）');
      return;
    }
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

  const pendingApprovals = approvals.filter((a) => a.status === 'pending');

  const copy = async (label: string, text: string) => {
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
        pushNotice(`已複製 ${label} 設定片段到剪貼簿`);
      } else {
        pushNotice(`此環境不支援剪貼簿 API，請手動選取 ${label} 片段`);
      }
    } catch {
      pushNotice(`複製失敗（瀏覽器權限）；請手動選取 ${label} 片段`);
    }
  };

  const decide = (id: string, decision: 'approved' | 'rejected') => {
    setApprovals((list) => list.map((a) => (a.id === id ? { ...a, status: decision } : a)));
    pushNotice(`${id} → ${decision === 'approved' ? '核准' : '拒絕'}（POST /approvals/${id}/${decision === 'approved' ? 'approve' : 'reject'}；mock）`);
  };

  const revokeToken = (t: AgentToken) => {
    setTokens((list) => list.map((x) => (x.id === t.id ? { ...x, state: 'revoked' } : x)));
    pushNotice(`已撤銷 token：${t.name}（${t.tokenMasked}）→ 後續請求 401／403；稽核身分已記錄（mock）`);
  };

  const toolColumns: Column<McpTool>[] = [
    {
      key: 'name',
      header: 'MCP 工具',
      render: (t) => <span className="mono cell-strong">{t.name}</span>,
    },
    { key: 'phase', header: '階段', render: (t) => <Badge tone={t.phase === 'MVP' ? 'p0mvp' : 'p1'}>{t.phase}</Badge> },
    { key: 'scope', header: 'scope', render: (t) => <Badge tone="neutral">{t.scope}</Badge> },
    { key: 'desc', header: '用途', render: (t) => <span>{t.description}</span> },
    { key: 'returns', header: '回傳', render: (t) => <span className="mono small">{t.returns}</span> },
  ];

  const tokenColumns: Column<AgentToken>[] = [
    {
      key: 'name',
      header: 'token',
      render: (t) => (
        <div>
          <div className="cell-strong">{t.name}</div>
          <div className="mono cell-sub">{t.tokenMasked}</div>
        </div>
      ),
    },
    {
      key: 'kind',
      header: '類型',
      render: (t) => <Badge tone={t.kind === 'admin' ? 'danger' : 'info'}>{t.kind === 'admin' ? 'admin（僅 REST／本機）' : 'agent'}</Badge>,
    },
    {
      key: 'scopes',
      header: 'scopes',
      render: (t) => (
        <div className="inline-tags">
          {t.scopes.map((s) => (
            <Badge key={s} tone={s === 'admin' ? 'danger' : s === 'voice' || s === 'train' ? 'p0launch' : 'neutral'} title={SCOPE_LABELS[s]}>
              {s}
            </Badge>
          ))}
        </div>
      ),
    },
    { key: 'series', header: '系列限制', render: (t) => <span className="small">{t.seriesLimit}</span> },
    {
      key: 'writes',
      header: '每日寫入',
      width: '150px',
      render: (t) => (
        <div>
          <Progress value={(t.dailyWrites / t.dailyLimit) * 100} tone={t.dailyWrites / t.dailyLimit > 0.8 ? 'warn' : 'info'} />
          <div className="cell-sub mono">
            {t.dailyWrites} / {t.dailyLimit}
          </div>
        </div>
      ),
    },
    { key: 'rate', header: 'rate limit', render: (t) => <span className="mono small">{t.rateLimit}</span> },
    { key: 'seen', header: '最後活動', render: (t) => <span className="small">{t.lastSeen}</span> },
    { key: 'state', header: '狀態', render: (t) => <StateBadge state={t.state} label={t.state === 'active' ? '有效' : '已撤銷'} /> },
    {
      key: 'op',
      header: '',
      align: 'right',
      render: (t) =>
        t.state === 'active' ? (
          <button type="button" className="btn btn-sm btn-danger" onClick={() => revokeToken(t)}>
            撤銷
          </button>
        ) : (
          <span className="muted">已撤銷</span>
        ),
    },
  ];

  const approvalColumns: Column<ApprovalRequest>[] = [
    { key: 'id', header: 'id', render: (a) => <span className="mono">{a.id}</span> },
    {
      key: 'action',
      header: '高風險操作',
      render: (a) => (
        <div>
          <div className="cell-strong">{a.action}</div>
          <div className="cell-sub">{a.detail}</div>
        </div>
      ),
    },
    { key: 'requester', header: '申請者', render: (a) => <span className="mono small">{a.requester}</span> },
    { key: 'risk', header: '風險', render: (a) => <Badge tone={a.risk === '高' ? 'danger' : 'warn'}>{a.risk}</Badge> },
    { key: 'state', header: '狀態', render: (a) => <StateBadge state={a.status} /> },
    {
      key: 'op',
      header: '',
      align: 'right',
      render: (a) =>
        a.status === 'pending' ? (
          <div className="inline-btns">
            <button type="button" className="btn btn-sm btn-primary" onClick={() => decide(a.id, 'approved')}>
              批准
            </button>
            <button type="button" className="btn btn-sm btn-danger" onClick={() => decide(a.id, 'rejected')}>
              拒絕
            </button>
          </div>
        ) : (
          <span className="muted">已處理</span>
        ),
    },
  ];

  const connectionColumns: Column<AgentConnection>[] = [
    {
      key: 'name',
      header: 'Agent',
      render: (c) => (
        <div>
          <div className="cell-strong">{c.name}</div>
          <div className="cell-sub mono">{c.tokenLabel}</div>
        </div>
      ),
    },
    { key: 'transport', header: '傳輸', render: (c) => <span className="mono small">{c.transport}</span> },
    { key: 'state', header: '狀態', render: (c) => <StateBadge state={c.state} /> },
    { key: 'seen', header: '最後活動', render: (c) => <span className="small">{c.lastSeen}</span> },
    { key: 'note', header: '設定提示', render: (c) => <span className="cell-sub">{c.note}</span> },
    {
      key: 'op',
      header: '',
      align: 'right',
      render: (c) => (
        <button type="button" className="btn btn-sm" onClick={() => pushNotice(`已呼叫 studio_status 測試 ${c.name} 連線：200 OK（mock）`)}>
          測試連線
        </button>
      ),
    },
  ];

  return (
    <div className="page">
      <PageHeader
        index={13}
        title="Agent 與 API"
        priorities={['P0-MVP']}
        subtitle="MCP server tela-studio（Streamable HTTP＋stdio）、MVP 7 工具、agent token 與 scopes、approval 審批佇列、OpenAPI 3.1 與 SSE 事件。"
        actions={
          <>
            <button type="button" className="btn" onClick={() => pushNotice('已測試連線：POST /mcp studio_status → 200 OK（引擎 ready、佇列 4、待審 4；mock）')}>
              測試連線（studio_status）
            </button>
            <button type="button" className="btn" onClick={() => pushNotice('已開啟 OpenAPI 3.1：GET http://127.0.0.1:7860/openapi.json（mock，不發真實請求）')}>
              開啟 OpenAPI 3.1
            </button>
            <button type="button" className="btn btn-primary" onClick={() => pushNotice('已產生新 agent token（mock；只顯示一次，存 hash；需 admin scope 且僅 REST／本機）')}>
              ＋ 產生 agent token
            </button>
          </>
        }
      />
      <NoticeBar notice={notice} />
      {api.mode === 'live' && (
        <InfoNote tone="warn">
          後端待接：此頁 MCP 工具清單、agent 連線（/agents/connections）、token 管理（/api-keys）與審批佇列（/approvals）目前為 mock／說明資料；live 模式實際接後端的是 API 連線與 token 輸入、REST 資訊與 SSE（GET /events）。
        </InfoNote>
      )}

      <div className="stat-grid stat-grid-4">
        <StatTile label="MVP MCP 工具" value="7 個" hint="studio_status、list_models、next_prompt_task、heartbeat_prompt_task、submit_prompt、get_job、wait_for_event" tone="p0mvp" icon="⚙" />
        <StatTile label="Agent 連線" value={`${AGENT_CONNECTIONS.filter((c) => c.state === 'connected').length} 已連線`} hint="Agent A、agent-b 已連線；Agent C 閒置；Claude Code 未設定" tone="ok" icon="⇄" />
        <StatTile label="有效 token" value={`${tokens.filter((t) => t.state === 'active').length} / ${tokens.length}`} hint="每個 agent 獨立 token；rate limit＋每日寫入上限" tone="info" icon="⚿" />
        <StatTile label="待審批" value={pendingApprovals.length} hint="approval_request：聲音克隆、外部 GPU 訓練匯出" tone={pendingApprovals.length > 0 ? 'warn' : 'ok'} icon="⚑" />
      </div>

      <Tabs
        items={[
          { id: 'mcp', label: 'MCP 工具與連線', count: MCP_TOOLS.filter((t) => t.phase === 'MVP').length },
          { id: 'tokens', label: 'Token 與 scopes', count: tokens.length },
          { id: 'approvals', label: '審批佇列', count: pendingApprovals.length },
          { id: 'api', label: 'OpenAPI 與 SSE' },
        ]}
        active={tab}
        onChange={(id) => setTab(id as TabId)}
      />

      {tab === 'mcp' && (
        <>
          <Panel
            title="MCP server：tela-studio"
            subtitle="同時提供 Streamable HTTP 與 stdio；MVP 先保留 7 個工具，其餘上線版／P1 補齊。"
            actions={
              <div className="inline-tags">
                <Badge tone="ok" dot>running · http://127.0.0.1:7860/mcp</Badge>
                <Badge tone="neutral">stdio：tela-studio-mcp --stdio</Badge>
                <Badge tone="muted">MVP 僅綁 127.0.0.1</Badge>
              </div>
            }
            padded={false}
          >
            <Table columns={toolColumns} rows={MCP_TOOLS} rowKey={(t) => t.name} dense />
            <div className="panel-foot-note">
              工具輸出遵循嚴格 JSON schema，錯誤有穩定錯誤碼；MCP/REST 回傳內容視為資料（防 prompt injection）；admin token 只允許 REST／本機、不暴露在 MCP。
            </div>
          </Panel>

          <div className="grid-2">
            <Panel title="Agent 連線狀態（GET /agents/connections）" subtitle="Agent A、agent-b、Agent C、Claude Code 的傳輸與認證方式列入 M0 冒煙驗證。" padded={false}>
              <Table columns={connectionColumns} rows={AGENT_CONNECTIONS} rowKey={(c) => c.id} dense />
            </Panel>

            <Panel title="接入設定片段" subtitle="複製後貼到各 agent 的 MCP 設定；token 使用各自的 agent token（勿用 admin）。">
              <div className="snippet-list">
                {SNIPPETS.map((s) => (
                  <div className="snippet" key={s.id}>
                    <div className="snippet-head">
                      <span className="cell-strong">{s.title}</span>
                      <button type="button" className="btn btn-sm" onClick={() => copy(s.title, s.text)}>
                        複製
                      </button>
                    </div>
                    <pre className="code-block">{s.text}</pre>
                  </div>
                ))}
              </div>
            </Panel>
          </div>
        </>
      )}

      {tab === 'tokens' && (
        <>
          <Panel
            title="Agent token 與 scopes（GET／POST／revoke /api-keys，admin）"
            subtitle="scope：read／produce／review／models／train／voice／admin；token 可限系列；rate limit＋每日寫入上限；稽核 agent 身分。"
            padded={false}
          >
            <Table columns={tokenColumns} rows={tokens} rowKey={(t) => t.id} dense />
          </Panel>
          <div className="grid-2">
            <Panel title="scope 權限分離" subtitle="審核 token 不能改寫生成參數；改路由／金鑰／外送開關／預算歸 admin。">
              <div className="scope-grid">
                {(Object.keys(SCOPE_LABELS) as (keyof typeof SCOPE_LABELS)[]).map((s) => (
                  <div className="scope-item" key={s}>
                    <Badge tone={s === 'admin' ? 'danger' : s === 'voice' || s === 'train' ? 'p0launch' : 'neutral'}>{s}</Badge>
                    <span>{SCOPE_LABELS[s]}</span>
                  </div>
                ))}
              </div>
              <InfoNote tone="warn">
                admin 僅 REST／本機、不暴露在 MCP；高風險操作（外部 GPU 匯出、聲音克隆、訓練）除 scope 外還要走 approval_request 人工審批佇列。
              </InfoNote>
            </Panel>
            <Panel title="自審防護與稽核" subtitle="同一模型／agent 不得審自己寫的提示詞或生成的版本。">
              <ul className="plain-list">
                <li>以主體判斷：記錄 <span className="mono">author_agent</span> 與 model；同一組織下同模型家族也算自審。</li>
                <li>審核 token（review scope）不能改寫生成參數；train／voice scope 才能呼叫訓練與聲音克隆。</li>
                <li>每個 agent 記獨立 token、per-token rate limit、每日寫入上限與稽核身分。</li>
                <li>刪除與覆蓋類操作只開放 admin，並寫入 audit log；所有寫入帶 idempotency 與 expected_version／lease。</li>
                <li>外送白名單：模型傳給外部 agent 的工單也納入外送白名單（per-series＋per-資料類型）。</li>
              </ul>
              <ActionRow>
                <button type="button" className="btn btn-sm" onClick={() => pushNotice('已查詢 audit/events：最近 50 筆寫入與審批紀錄（mock）')}>
                  查看 audit/events
                </button>
                <button type="button" className="btn btn-sm" onClick={() => pushNotice('已開啟 agent 連線 smoke test：含越權拒絕與斷線續接（mock）')}>
                  跑接入 smoke test
                </button>
              </ActionRow>
            </Panel>
          </div>
        </>
      )}

      {tab === 'approvals' && (
        <>
          <Panel
            title="審批佇列（GET／POST /approvals）"
            subtitle="外部 GPU 匯出、聲音克隆、訓練等不可逆高風險操作需 owner 網頁確認；approval.requested／approval.decided 事件入 audit。"
            padded={false}
          >
            <Table columns={approvalColumns} rows={approvals} rowKey={(a) => a.id} />
          </Panel>
          <InfoNote tone="info">
            審批通過後才會建立對應 job（例：voice clone／training job／外部匯出包）；拒絕時保留申請紀錄與原因。相關事件：<span className="mono">approval.requested</span>、<span className="mono">approval.decided</span>、<span className="mono">voice.consent_revoked</span>。
          </InfoNote>
        </>
      )}

      {tab === 'api' && (
        <>
          <ApiConnectionPanel />
          <div className="grid-2">
            <Panel title="REST API（前綴 /api/v1）" subtitle="預設 http://127.0.0.1:7860，請求頭 Authorization: Bearer <key>；所有寫入支援 Idempotency-Key。">
              <div className="kv-grid kv-single">
                <div className="kv">
                  <span className="kv-key">OpenAPI</span>
                  <span className="kv-val mono">GET http://127.0.0.1:7860/openapi.json（OpenAPI 3.1）</span>
                </div>
                <div className="kv">
                  <span className="kv-key">健康檢查</span>
                  <span className="kv-val mono">GET /health · GET /engines · GET /system/host</span>
                </div>
                <div className="kv">
                  <span className="kv-key">寫入通用規格</span>
                  <span className="kv-val">
                    Idempotency-Key（同 key 同內容回原結果、異內容 409）；<span className="mono">expected_version</span> 樂觀鎖；
                    <span className="mono">POST …/claim</span> 原子領單回 lease_token；狀態與事件同一交易。
                  </span>
                </div>
                <div className="kv">
                  <span className="kv-key">錯誤碼</span>
                  <span className="kv-val">
                    <span className="mono">200／202</span> 成功／已接受；<span className="mono">409</span> stale_version_or_lease_expired／idempotency conflict；
                    <span className="mono">422</span> 校驗問題清單；<span className="mono">401／403</span> token／scope；<span className="mono">429</span> rate limit。
                  </span>
                </div>
              </div>
              <h3 className="section-title">提示詞工單閉環（MVP 範例）</h3>
              <pre className="code-block">{`GET  /api/v1/prompt-tasks?status=open&limit=1        # 只列單
POST /api/v1/prompt-tasks/pt_8812/claim             # 原子領單 → lease_token, expected_version
PUT  /api/v1/prompt-tasks/pt_8812                   # Idempotency-Key + lease_token + 來源憑證
→ 200 {"status":"ready","problems":[]}
→ 422 {"status":"rejected","problems":["timeline must end at 12.25s, ends at 10s"]}
→ 409 {"error":"stale_version_or_lease_expired"}`}</pre>
            </Panel>

            <Panel title="SSE 事件（GET /events?since=<cursor>）" subtitle="單調 cursor；支援 Last-Event-ID 斷線續接；wait_for_event ≤ 25 秒＋cursor。">
              <div className="kv-grid kv-single">
                <div className="kv">
                  <span className="kv-key">端點</span>
                  <span className="kv-val mono">GET /api/v1/events?since=evt_88210（text/event-stream）</span>
                </div>
                <div className="kv">
                  <span className="kv-key">游標</span>
                  <span className="kv-val">事件有單調 cursor；游標過期需重查快照；事件表有保留策略（30 天或最近 N 筆）。</span>
                </div>
                <div className="kv">
                  <span className="kv-key">Webhook</span>
                  <span className="kv-val"><Badge tone="p1">P1／上線版</Badge> 簽章與重試；MVP 先走 SSE 與 REST。</span>
                </div>
                <div className="kv">
                  <span className="kv-key">等待</span>
                  <span className="kv-val mono">wait_for_event(timeout ≤ 25s, since) → { '{ events[], cursor }' }</span>
                </div>
              </div>
              <h3 className="section-title">事件類型（{EVENT_TYPES.length} 種）</h3>
              <div className="event-chips">
                {EVENT_TYPES.map((e) => (
                  <Badge key={e} tone={e.startsWith('training') || e.startsWith('skill') ? 'p1' : e.startsWith('music') || e.startsWith('dubbing') || e.startsWith('voice') ? 'p0launch' : 'neutral'}>
                    {e}
                  </Badge>
                ))}
              </div>
              <ActionRow>
                {api.mode === 'live' ? (
                  <>
                    <button type="button" className={`btn btn-sm ${sseRunning ? 'btn-danger' : 'btn-primary'}`} onClick={sseRunning ? stopSse : startSse}>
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
                  </>
                ) : (
                  <>
                    <button type="button" className="btn btn-sm" onClick={startSse}>
                      模擬訂閱 SSE
                    </button>
                    <button type="button" className="btn btn-sm" onClick={() => pushNotice('wait_for_event 回應範例：{ events: [job.progress], cursor: "evt_88211" }（mock）')}>
                      模擬 wait_for_event
                    </button>
                  </>
                )}
                <button type="button" className="btn btn-sm" onClick={() => onNavigate('models')}>
                  查看模型路由與預算 →
                </button>
              </ActionRow>
              {api.mode === 'live' && (
                <div className="stack">
                  <InfoNote tone={sseRunning ? 'ok' : sseError ? 'danger' : 'info'}>
                    SSE：<span className="mono">GET {api.baseUrl}/events?since={sseSince}&amp;timeout=25</span>{' '}
                    {sseRunning ? '訂閱中（fetch stream，帶 Authorization Bearer）' : '未訂閱'}。
                    瀏覽器 EventSource 無法自訂 Authorization header，因此使用 fetch stream；若跨來源，後端需允許 CORS（含 Authorization 與 text/event-stream），否則會連線失敗。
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
              )}
            </Panel>
          </div>
        </>
      )}
    </div>
  );
}
