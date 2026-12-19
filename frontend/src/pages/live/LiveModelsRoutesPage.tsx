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
import { api } from '../../lib/api';
import type {
  ProviderInfo,
  ProviderModelsResponse,
  ProviderTestResponse,
  RouteBudgetOut,
  RouteOut,
  RouteTargetOut,
  UsageFilters,
  UsageItemOut,
} from '../../lib/backendTypes';
import { formatMicroUsd, formatTimestamp, prettyJson, truncateText } from '../../lib/format';
import type { PageProps } from '../../lib/nav';
import { useAction, useLiveResource } from '../../lib/useLive';
import { NoticeBar, useNotice } from '../../lib/useNotice';

type TabId = 'routes' | 'providers' | 'usage';

function parseRouteEditor(text: string): { ok: true; value: Record<string, unknown> } | { ok: false; message: string } {
  try {
    const parsed: unknown = JSON.parse(text);
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      return { ok: false, message: 'JSON 必須是物件（targets／local_only／budget／timeout／expected_version）' };
    }
    return { ok: true, value: parsed as Record<string, unknown> };
  } catch (err) {
    return { ok: false, message: `JSON 解析失敗：${err instanceof Error ? err.message : String(err)}` };
  }
}

export function LiveModelsRoutesPage({ onNavigate }: PageProps) {
  const [tab, setTab] = useState<TabId>('routes');
  const [notice, pushNotice] = useNotice();

  const [routeTaskInput, setRouteTaskInput] = useState('');
  const [selectedRouteTask, setSelectedRouteTask] = useState<string | null>(null);
  const [routeEditor, setRouteEditor] = useState('');
  const [localEditorError, setLocalEditorError] = useState<string | null>(null);

  const [providerModels, setProviderModels] = useState<Record<string, ProviderModelsResponse>>({});
  const [providerTests, setProviderTests] = useState<Record<string, ProviderTestResponse>>({});

  const [usageForm, setUsageForm] = useState<UsageFilters>({ provider: '', task: '', episode: '', status: '' });
  const [usageFilters, setUsageFilters] = useState<UsageFilters>({});

  const providersRes = useLiveResource(() => api.listProviders(), []);
  const routesRes = useLiveResource(() => api.listModelRoutes(), []);
  const routeDetailRes = useLiveResource(
    () => (selectedRouteTask ? api.getModelRoute(selectedRouteTask) : Promise.resolve(null)),
    [selectedRouteTask],
    Boolean(selectedRouteTask),
  );
  const usageRes = useLiveResource(
    () => api.getUsage(usageFilters),
    [usageFilters.provider, usageFilters.task, usageFilters.episode, usageFilters.status],
  );

  const routeAction = useAction();
  const providerAction = useAction();

  useEffect(() => {
    const detail = routeDetailRes.data;
    if (!detail) return;
    setRouteEditor(
      JSON.stringify(
        {
          task: detail.task,
          targets: detail.targets,
          local_only: detail.local_only,
          budget: detail.budget,
          timeout: detail.timeout,
          expected_version: detail.version,
        },
        null,
        2,
      ),
    );
    setLocalEditorError(null);
  }, [routeDetailRes.data]);

  const providers = providersRes.data ?? [];
  const routes = routesRes.data ?? [];
  const usage = usageRes.data ?? null;

  const toggleLocalOnly = async (route: RouteOut) => {
    const result = await routeAction.run(() =>
      api.patchModelRoute({
        task: route.task,
        targets: route.targets,
        local_only: !route.local_only,
        budget: route.budget,
        timeout: route.timeout,
        expected_version: route.version,
      }),
    );
    if (result) {
      pushNotice(`${result.task}：local_only → ${String(result.local_only)}（version v${result.version}）`);
      routesRes.reload();
      if (selectedRouteTask === result.task) routeDetailRes.reload();
    }
  };

  const saveRouteEditor = async (mode: 'patch' | 'post') => {
    const detail = routeDetailRes.data;
    if (!selectedRouteTask || !detail) return;
    setLocalEditorError(null);
    const parsed = parseRouteEditor(routeEditor);
    if (!parsed.ok) {
      setLocalEditorError(parsed.message);
      return;
    }
    const value = parsed.value;
    const targets = Array.isArray(value.targets) ? (value.targets as RouteTargetOut[]) : null;
    if (!targets || targets.length === 0) {
      setLocalEditorError('targets 必須是非空陣列（每項含 provider、model）');
      return;
    }
    const localOnly = typeof value.local_only === 'boolean' ? value.local_only : detail.local_only;
    const budget =
      value.budget && typeof value.budget === 'object'
        ? (value.budget as RouteBudgetOut)
        : detail.budget;
    const timeout = typeof value.timeout === 'number' ? value.timeout : detail.timeout;
    const expectedVersion =
      typeof value.expected_version === 'number' ? value.expected_version : detail.version;
    const result =
      mode === 'patch'
        ? await routeAction.run(() =>
            api.patchModelRoute({
              task: selectedRouteTask,
              targets,
              local_only: localOnly,
              budget,
              timeout,
              expected_version: expectedVersion,
            }),
          )
        : await routeAction.run(() =>
            api.saveModelRoute(selectedRouteTask, {
              targets,
              local_only: localOnly,
              budget,
              timeout,
              expected_version: expectedVersion,
            }),
          );
    if (result) {
      pushNotice(
        mode === 'patch'
          ? `PATCH /model-routes 成功：${result.task} → v${result.version}`
          : `POST /model-routes/${result.task} 成功：v${result.version}`,
      );
      routesRes.reload();
      routeDetailRes.reload();
    }
  };

  const fetchProviderModels = async (provider: ProviderInfo) => {
    const result = await providerAction.run(() => api.listProviderModels(provider.id));
    if (result) {
      setProviderModels((prev) => ({ ...prev, [provider.id]: result }));
      pushNotice(`GET /providers/${provider.id}/models：${result.count} 個模型${result.ok ? '' : '（有錯誤）'}`);
    }
  };

  const testProvider = async (provider: ProviderInfo) => {
    const result = await providerAction.run(() => api.testProvider(provider.id));
    if (result) {
      setProviderTests((prev) => ({ ...prev, [provider.id]: result }));
      pushNotice(`POST /providers/${provider.id}/test：${result.ok ? 'OK' : '失敗'}（${result.latency_ms} ms）`);
    }
  };

  const routeColumns: Column<RouteOut>[] = [
    {
      key: 'task',
      header: '任務',
      render: (route) => (
        <div>
          <div className="cell-strong mono">{route.task}</div>
          <div className="cell-sub">
            v{route.version} · {route.updated_by ?? '—'} · {formatTimestamp(route.updated_at)}
          </div>
        </div>
      ),
    },
    {
      key: 'targets',
      header: 'targets（順序）',
      render: (route) => (
        <div className="mono small">
          {route.targets.map((target, index) => (
            <div key={`${target.provider}-${target.model}-${index}`}>
              #{index + 1} {target.provider} / {target.model}
              {target.snapshot ? ` · snapshot ${target.snapshot}` : ''}
            </div>
          ))}
        </div>
      ),
    },
    {
      key: 'local',
      header: 'local_only',
      render: (route) => (
        <button
          type="button"
          className={`toggle ${route.local_only ? 'is-on' : ''}`}
          onClick={() => toggleLocalOnly(route)}
          disabled={routeAction.pending}
          aria-pressed={route.local_only}
          title="local_only 必須優先於任何備援；切換需 admin scope"
        >
          <span className="toggle-knob" />
          {route.local_only ? '開' : '關'}
        </button>
      ),
    },
    {
      key: 'budget',
      header: '預算（per_episode／per_day／per_call）',
      render: (route) => (
        <span className="mono small">
          {formatMicroUsd(route.budget.per_episode)} · {formatMicroUsd(route.budget.per_day)} · {formatMicroUsd(route.budget.per_call)}
        </span>
      ),
    },
    { key: 'timeout', header: 'timeout', render: (route) => <span className="mono small">{route.timeout ?? '—'}</span> },
    {
      key: 'ops',
      header: '',
      align: 'right',
      render: (route) => (
        <button
          type="button"
          className="btn btn-sm"
          onClick={() => {
            setSelectedRouteTask(route.task);
            setRouteTaskInput(route.task);
          }}
        >
          詳情／編輯
        </button>
      ),
    },
  ];

  const usageColumns: Column<UsageItemOut>[] = [
    { key: 'id', header: 'provider_call', render: (item) => <span className="mono small">{item.call_id}</span> },
    { key: 'at', header: 'created_at', render: (item) => <span className="mono small">{item.created_at ?? '—'}</span> },
    {
      key: 'task',
      header: 'task / provider / model',
      render: (item) => (
        <div>
          <div className="cell-strong mono">{item.task}</div>
          <div className="cell-sub mono">
            {item.provider} / {item.model}
          </div>
          <div className="cell-sub mono">snapshot {item.model_snapshot ?? '—'}</div>
        </div>
      ),
    },
    { key: 'request', header: 'request_id', render: (item) => <span className="mono small">{item.request_id ?? '—'}</span> },
    { key: 'cost', header: '成本', align: 'right', render: (item) => <span className="mono">${item.cost.toFixed(4)}</span> },
    {
      key: 'usage',
      header: 'usage',
      render: (item) => <span className="mono small">{truncateText(JSON.stringify(item.usage ?? {}), 70)}</span>,
    },
    {
      key: 'outbound',
      header: '外送資料',
      render: (item) => <span className="small">{item.data_types.length > 0 ? item.data_types.join('、') : '本地／無'}</span>,
    },
    { key: 'status', header: '狀態', render: (item) => <StateBadge state={item.status} /> },
  ];

  return (
    <div className="page">
      <PageHeader
        index={12}
        title="模型與路由（Live）"
        subtitle="GET /providers、GET /providers/{id}/models、POST /providers/{id}/test、GET／PATCH /model-routes、GET／POST /model-routes/{task}、GET /usage。"
        actions={
          <>
            <button type="button" className="btn" onClick={() => { providersRes.reload(); routesRes.reload(); usageRes.reload(); }}>
              重新整理全部
            </button>
            <button type="button" className="btn" onClick={() => onNavigate('overview')}>
              回總覽 →
            </button>
          </>
        }
      />
      <NoticeBar notice={notice} />

      {providersRes.error && <ErrorBlock error={providersRes.error} onRetry={providersRes.reload} title="讀取 providers 失敗" />}
      {routesRes.error && <ErrorBlock error={routesRes.error} onRetry={routesRes.reload} title="讀取 model-routes 失敗" />}
      {routeAction.error && <ErrorBlock error={routeAction.error} title="路由操作失敗（PATCH／POST 需 admin scope）" />}
      {providerAction.error && <ErrorBlock error={providerAction.error} title="供應商操作失敗（test 需 models／admin scope）" />}

      <div className="stat-grid stat-grid-4">
        <StatTile
          label="model routes"
          value={routesRes.data ? routes.length : '…'}
          hint={`local_only ${routes.filter((route) => route.local_only).length} / ${routes.length}`}
          tone="p0mvp"
          icon="⇄"
        />
        <StatTile
          label="providers"
          value={providersRes.data ? providers.length : '…'}
          hint={`${providers.filter((provider) => provider.ok).length} 個可用 · 本地 ${providers.filter((provider) => provider.local).length}`}
          tone="online"
          icon="☁"
        />
        <StatTile
          label="用量成本"
          value={usage ? formatMicroUsd(usage.totals.cost_microcredits) : '…'}
          hint={usage ? `${usage.count} 筆 · 預扣中 ${usage.totals.pending_records}` : 'GET /usage'}
          tone="info"
          icon="$"
        />
        <StatTile
          label="tokens（in／out）"
          value={usage ? `${usage.totals.input_tokens} / ${usage.totals.output_tokens}` : '…'}
          hint={usage ? `${usage.totals.seconds}s · settled ${usage.totals.settled_records}` : 'provider_call ledger'}
          tone="neutral"
          icon="Σ"
        />
      </div>

      <Tabs
        items={[
          { id: 'routes', label: 'per-task 路由表', count: routes.length },
          { id: 'providers', label: '供應商與模型', count: providers.length },
          { id: 'usage', label: '用量帳本 provider_call', count: usage ? usage.count : 0 },
        ]}
        active={tab}
        onChange={(id) => setTab(id as TabId)}
      />

      {tab === 'routes' && (
        <>
          <Panel
            title="per-task 路由表（GET /model-routes）"
            subtitle="PATCH /model-routes 與 POST /model-routes/{task} 需 admin scope（且 admin 僅 REST／本機）。"
            padded={false}
            actions={
              <div className="inline-btns">
                <input
                  className="input live-inline-input"
                  value={routeTaskInput}
                  onChange={(e) => setRouteTaskInput(e.target.value)}
                  placeholder="task（例如 prompt.write）"
                  aria-label="route task"
                />
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => setSelectedRouteTask(routeTaskInput.trim() || null)}
                  disabled={!routeTaskInput.trim()}
                >
                  GET /model-routes/{'{task}'}
                </button>
                <button type="button" className="btn btn-sm" onClick={routesRes.reload} disabled={routesRes.loading}>
                  重新整理
                </button>
              </div>
            }
          >
            {routesRes.loading && !routesRes.data && <LoadingBlock label="讀取 model routes 中…" />}
            {routesRes.data && routes.length === 0 ? (
              <EmptyState
                icon="⇄"
                title="後端尚無 model route"
                description="可在下方輸入 task 並以 POST /model-routes/{task} 建立第一條路由（需 admin scope）。"
              />
            ) : (
              routesRes.data && (
                <Table columns={routeColumns} rows={routes} rowKey={(route) => route.task} dense />
              )
            )}
          </Panel>

          {selectedRouteTask && (
            <Panel
              title={`路由詳情與編輯（${selectedRouteTask}）`}
              subtitle="GET /model-routes/{task} 取得目前版本；編輯 JSON 後可 PATCH /model-routes 或 POST /model-routes/{task}。"
              actions={
                <button type="button" className="btn btn-sm" onClick={routeDetailRes.reload} disabled={routeDetailRes.loading}>
                  重新載入
                </button>
              }
            >
              {routeDetailRes.loading && !routeDetailRes.data && <LoadingBlock label="讀取路由詳情…" />}
              {routeDetailRes.error && (
                <ErrorBlock error={routeDetailRes.error} onRetry={routeDetailRes.reload} title="讀取路由詳情失敗" />
              )}
              {routeDetailRes.data && (
                <>
                  <div className="kv-grid">
                    <div className="kv">
                      <span className="kv-key">task / version</span>
                      <span className="kv-val mono">
                        {routeDetailRes.data.task} · v{routeDetailRes.data.version}
                      </span>
                    </div>
                    <div className="kv">
                      <span className="kv-key">local_only</span>
                      <span className="kv-val">
                        <Badge tone={routeDetailRes.data.local_only ? 'ok' : 'warn'}>{String(routeDetailRes.data.local_only)}</Badge>
                      </span>
                    </div>
                    <div className="kv">
                      <span className="kv-key">updated_by / at</span>
                      <span className="kv-val mono small">
                        {routeDetailRes.data.updated_by ?? '—'} · {formatTimestamp(routeDetailRes.data.updated_at)}
                      </span>
                    </div>
                    <div className="kv">
                      <span className="kv-key">timeout</span>
                      <span className="kv-val mono">{routeDetailRes.data.timeout ?? '—'}</span>
                    </div>
                  </div>
                  <textarea
                    className="editor-area mono"
                    rows={14}
                    value={routeEditor}
                    onChange={(event) => setRouteEditor(event.target.value)}
                    spellCheck={false}
                    aria-label="路由 JSON 編輯器"
                  />
                  <ActionRow>
                    <button type="button" className="btn btn-primary" onClick={() => saveRouteEditor('patch')} disabled={routeAction.pending}>
                      {routeAction.pending ? '送出中…' : '儲存（PATCH /model-routes）'}
                    </button>
                    <button type="button" className="btn" onClick={() => saveRouteEditor('post')} disabled={routeAction.pending}>
                      建立／覆寫（POST /model-routes/{selectedRouteTask}）
                    </button>
                    <button
                      type="button"
                      className="btn"
                      onClick={() => {
                        const detail = routeDetailRes.data;
                        if (!detail) return;
                        setRouteEditor(
                          JSON.stringify(
                            {
                              task: detail.task,
                              targets: detail.targets,
                              local_only: detail.local_only,
                              budget: detail.budget,
                              timeout: detail.timeout,
                              expected_version: detail.version,
                            },
                            null,
                            2,
                          ),
                        );
                        setLocalEditorError(null);
                      }}
                    >
                      還原
                    </button>
                  </ActionRow>
                  {localEditorError && <InfoNote tone="danger">{localEditorError}</InfoNote>}
                  <pre className="code-block">{prettyJson(routeDetailRes.data)}</pre>
                </>
              )}
            </Panel>
          )}
        </>
      )}

      {tab === 'providers' && (
        <>
          {providersRes.loading && !providersRes.data && <LoadingBlock label="讀取 providers 中…" />}
          <Panel
            title="供應商（GET /providers）"
            subtitle="POST /providers/{id}/test 需 models／admin scope；金鑰由後端 secrets 管理，介面不顯示完整 key。"
            actions={
              <button type="button" className="btn btn-sm" onClick={providersRes.reload} disabled={providersRes.loading}>
                重新整理
              </button>
            }
          >
            {providersRes.data && providers.length === 0 ? (
              <EmptyState icon="☁" title="後端沒有註冊供應商" description="GenerationRuntime 預設註冊 FakeProvider；其他 adapter 由部署設定注入。" />
            ) : (
              <div className="provider-grid">
                {providers.map((provider) => {
                  const models = providerModels[provider.id];
                  const test = providerTests[provider.id];
                  return (
                    <div className={`provider-card provider-${provider.ok ? 'online' : 'offline'}`} key={provider.id}>
                      <div className="provider-head">
                        <div>
                          <div className="cell-strong">{provider.id}</div>
                          <div className="cell-sub">{provider.kind}</div>
                        </div>
                        <div className="inline-tags">
                          <Badge tone={provider.local ? 'ok' : 'info'}>{provider.local ? '本地' : '線上'}</Badge>
                          <Badge tone={provider.enabled ? 'ok' : 'muted'}>{provider.enabled ? '啟用' : '停用'}</Badge>
                          <Badge tone={provider.ok ? 'ok' : 'danger'}>{provider.ok ? '可用' : '錯誤'}</Badge>
                        </div>
                      </div>
                      <div className="kv-grid kv-single">
                        <div className="kv">
                          <span className="kv-key">models（list）</span>
                          <span className="kv-val mono small">{provider.models.join('、') || '—'}</span>
                        </div>
                        <div className="kv">
                          <span className="kv-key">error</span>
                          <span className="kv-val small">{provider.error ?? '—'}</span>
                        </div>
                        {models && (
                          <div className="kv">
                            <span className="kv-key">GET models（{models.count}）</span>
                            <span className="kv-val mono small">
                              {models.ok ? models.models.join('、') || '—' : models.error ?? '失敗'}
                            </span>
                          </div>
                        )}
                        {test && (
                          <div className="kv">
                            <span className="kv-key">POST test</span>
                            <span className="kv-val mono small">
                              {test.ok ? 'OK' : 'FAIL'} · {test.latency_ms} ms · {formatTimestamp(new Date(test.tested_at * 1000).toISOString())}
                              {test.error ? ` · ${test.error}` : ''}
                            </span>
                          </div>
                        )}
                      </div>
                      <ActionRow>
                        <button type="button" className="btn btn-sm" onClick={() => fetchProviderModels(provider)} disabled={providerAction.pending}>
                          取得模型
                        </button>
                        <button type="button" className="btn btn-sm" onClick={() => testProvider(provider)} disabled={providerAction.pending}>
                          測試連線
                        </button>
                      </ActionRow>
                    </div>
                  );
                })}
              </div>
            )}
          </Panel>
          <Panel title="新增／編輯供應商與金鑰（後端待接）" subtitle="此 integration branch 只有 GET /providers、models、test。">
            <InfoNote tone="info">
              POST /providers、金鑰設定／遮罩管理與線上模型外送白名單尚未提供後端端點；相關設定保留在 mock 頁面說明，live 模式請以部署設定檔／環境變數配置。
            </InfoNote>
          </Panel>
        </>
      )}

      {tab === 'usage' && (
        <>
          <Panel
            title="用量篩選（GET /usage）"
            subtitle="provider／task／episode／status 皆為選填 query；成本以 microcredits 計，介面換算 USD。"
          >
            <div className="live-form-grid live-form-4">
              <label className="live-form-field">
                <span>provider</span>
                <input className="input" value={usageForm.provider ?? ''} onChange={(e) => setUsageForm((prev) => ({ ...prev, provider: e.target.value }))} placeholder="fake / ollama" />
              </label>
              <label className="live-form-field">
                <span>task</span>
                <input className="input" value={usageForm.task ?? ''} onChange={(e) => setUsageForm((prev) => ({ ...prev, task: e.target.value }))} placeholder="review.vlm" />
              </label>
              <label className="live-form-field">
                <span>episode</span>
                <input className="input" value={usageForm.episode ?? ''} onChange={(e) => setUsageForm((prev) => ({ ...prev, episode: e.target.value }))} placeholder="EP07" />
              </label>
              <label className="live-form-field">
                <span>status</span>
                <input className="input" value={usageForm.status ?? ''} onChange={(e) => setUsageForm((prev) => ({ ...prev, status: e.target.value }))} placeholder="reserved / settled" />
              </label>
            </div>
            <ActionRow>
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => {
                  const next: UsageFilters = {};
                  if (usageForm.provider?.trim()) next.provider = usageForm.provider.trim();
                  if (usageForm.task?.trim()) next.task = usageForm.task.trim();
                  if (usageForm.episode?.trim()) next.episode = usageForm.episode.trim();
                  if (usageForm.status?.trim()) next.status = usageForm.status.trim();
                  setUsageFilters(next);
                }}
              >
                查詢（GET /usage）
              </button>
              <button
                type="button"
                className="btn"
                onClick={() => {
                  setUsageForm({ provider: '', task: '', episode: '', status: '' });
                  setUsageFilters({});
                }}
              >
                清除篩選
              </button>
            </ActionRow>
          </Panel>

          {usageRes.error && <ErrorBlock error={usageRes.error} onRetry={usageRes.reload} title="讀取用量帳本失敗" />}
          {usageRes.loading && !usage && <LoadingBlock label="讀取用量帳本中…" />}

          <Panel
            title="用量帳本（provider_call）"
            subtitle={usage ? `source=${usage.source} · mirrored_table=${usage.mirrored_table} · mirrored=${usage.mirrored}` : '—'}
            padded={false}
            actions={
              <button type="button" className="btn btn-sm" onClick={usageRes.reload} disabled={usageRes.loading}>
                重新整理
              </button>
            }
          >
            {usage && usage.items.length === 0 ? (
              <EmptyState icon="$" title="沒有符合條件的用量紀錄" description="調整篩選條件或等待 provider 呼叫產生 provider_call。" />
            ) : (
              usage && <Table columns={usageColumns} rows={usage.items} rowKey={(item) => item.call_id} dense />
            )}
            {usage && (
              <div className="panel-foot-note">
                totals：records {usage.totals.records} · input_tokens {usage.totals.input_tokens} · output_tokens {usage.totals.output_tokens} · seconds {usage.totals.seconds} · cost {formatMicroUsd(usage.totals.cost_microcredits)} · settled {usage.totals.settled_records} · pending {usage.totals.pending_records}
              </div>
            )}
          </Panel>

          <Panel title="成本圖表與預扣對帳（後端待接）" subtitle="此分支 /usage 已回 ledger 紀錄，但無獨立預扣／對帳端點。">
            <InfoNote tone="info">
              成本圖表、預算上限調整 API、預扣對帳（reconcile）與外送白名單設定端點尚未提供；目前僅能顯示 GET /usage 的帳本與 totals。
            </InfoNote>
          </Panel>
        </>
      )}
    </div>
  );
}
