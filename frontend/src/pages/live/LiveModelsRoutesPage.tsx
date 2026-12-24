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
  ProviderSetupDraftOut,
  ProviderSetupTestOut,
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

type TabId = 'routes' | 'providers' | 'setup' | 'usage';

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

  const [setupDocs, setSetupDocs] = useState('');
  const [setupKind, setSetupKind] = useState('');
  const [setupTask, setSetupTask] = useState('');
  const [setupDraft, setSetupDraft] = useState<ProviderSetupDraftOut | null>(null);
  const [setupProviderId, setSetupProviderId] = useState('');
  const [setupName, setSetupName] = useState('');
  const [setupBaseUrl, setSetupBaseUrl] = useState('');
  const [setupModels, setSetupModels] = useState('');
  const [setupDefaultModel, setSetupDefaultModel] = useState('');
  const [setupAdapterType, setSetupAdapterType] = useState('');
  const [setupPath, setSetupPath] = useState('');
  const [setupPollUrl, setSetupPollUrl] = useState('');
  const [setupResultPath, setSetupResultPath] = useState('');
  const [setupModelsPath, setSetupModelsPath] = useState('/models');
  const [setupAuthHeader, setSetupAuthHeader] = useState('Authorization');
  const [setupAuthPrefix, setSetupAuthPrefix] = useState('Bearer');
  const [setupApiKey, setSetupApiKey] = useState('');
  const [setupAllowPrivate, setSetupAllowPrivate] = useState(false);
  const [setupTestResult, setSetupTestResult] = useState<ProviderSetupTestOut | null>(null);
  const [setupSaveResult, setSetupSaveResult] = useState<string[] | null>(null);

  const providersRes = useLiveResource(() => api.listProviders(), []);
  const setupsRes = useLiveResource(() => api.listProviderSetups(), [tab], tab === 'setup');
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
  const setupAction = useAction();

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

  const applySetupDraft = (draft: ProviderSetupDraftOut) => {
    setSetupDraft(draft);
    setSetupProviderId(draft.provider_id);
    setSetupName(draft.name);
    setSetupBaseUrl(draft.base_url ?? '');
    setSetupModels(draft.models.join(', '));
    setSetupDefaultModel(draft.default_model ?? '');
    setSetupAdapterType(String(draft.adapter.type ?? 'openai-compatible'));
    setSetupPath(String(draft.adapter.path ?? ''));
    setSetupPollUrl(String(draft.adapter.poll_url ?? ''));
    setSetupResultPath(String(draft.adapter.result_json_path ?? ''));
    setSetupModelsPath(String(draft.adapter.models_path ?? '/models'));
    setSetupAuthHeader(String(draft.adapter.auth_header ?? 'Authorization'));
    setSetupAuthPrefix(String(draft.adapter.auth_prefix ?? 'Bearer'));
    setSetupTestResult(null);
    setSetupSaveResult(null);
  };

  const runSetupDraft = async () => {
    if (!setupDocs.trim()) {
      pushNotice('請先貼上 API 文件文字');
      return;
    }
    const result = await setupAction.run(() =>
      api.draftProviderSetup({
        docs: setupDocs,
        kind: setupKind || undefined,
        task: setupTask.trim() || undefined,
      }),
    );
    if (result) {
      applySetupDraft(result);
      pushNotice(
        `已產生接入草稿：${result.provider_id}（來源：${result.source === 'llm' ? `LLM ${result.llm.provider ?? ''}/${result.llm.model ?? ''}` : `靜態模板 ${result.llm.reason ?? ''}`}）`,
      );
    }
  };

  const runSetupTest = async () => {
    if (!setupBaseUrl.trim()) {
      pushNotice('請先填 base_url 再測試連線');
      return;
    }
    const result = await setupAction.run(() =>
      api.testProviderSetup({
        base_url: setupBaseUrl.trim(),
        models_path: setupModelsPath.trim() || '/models',
        auth_header: setupAuthHeader.trim() || 'Authorization',
        auth_prefix: setupAuthPrefix,
        api_key: setupApiKey.trim() || undefined,
        allow_private: setupAllowPrivate,
      }),
    );
    if (result) {
      setSetupTestResult(result);
      if (result.ok) {
        pushNotice(`測試連線 OK：${result.model_count} 個模型（key 只用於本次測試，不會保存）`);
        if (result.models.length > 0 && !setupModels.trim()) setSetupModels(result.models.join(', '));
      } else {
        pushNotice(`測試連線失敗：${result.error?.message ?? 'unknown'}`);
      }
    }
  };

  const runSetupSave = async () => {
    if (!setupProviderId.trim() || !setupName.trim() || !setupBaseUrl.trim()) {
      pushNotice('保存需要 provider_id、名稱與 base_url');
      return;
    }
    const models = setupModels
      .split(',')
      .map((item) => item.trim())
      .filter(Boolean);
    const existing = (setupsRes.data?.setups ?? []).find((item) => item.provider_id === setupProviderId.trim());
    const adapter = {
      ...(setupDraft?.adapter ?? {}),
      type: setupAdapterType.trim() || 'openai-compatible',
      path: setupPath.trim(),
      poll_url: setupPollUrl.trim() || null,
      result_json_path: setupResultPath.trim() || null,
      models_path: setupModelsPath.trim() || '/models',
      auth_header: setupAuthHeader.trim() || 'Authorization',
      auth_prefix: setupAuthPrefix,
    };
    const result = await setupAction.run(() =>
      api.saveProviderSetup({
        provider_id: setupProviderId.trim(),
        name: setupName.trim(),
        kind: setupDraft?.kind ?? (setupKind || 'custom'),
        base_url: setupBaseUrl.trim(),
        models,
        default_model: setupDefaultModel.trim() || models[0] || null,
        adapter,
        env: setupDraft?.env ?? {},
        route: {
          ...(setupDraft?.route ?? {}),
          task: setupTask.trim() || String((setupDraft?.route as Record<string, unknown> | null)?.task ?? 'provider.setup'),
          target: { provider: setupProviderId.trim(), model: setupDefaultModel.trim() || models[0] || null },
        },
        notes: setupDraft?.notes ?? null,
        source: setupDraft?.source ?? 'manual',
        expected_version: existing ? existing.version : undefined,
      }),
    );
    if (result) {
      setSetupSaveResult([
        `已保存 ${result.setup.provider_id} v${result.setup.version}（persisted_key=${String(result.persisted_key)}）`,
        ...result.env_snippet.export_lines,
        result.env_snippet.note,
      ]);
      pushNotice(`已保存接入配置 ${result.setup.provider_id} v${result.setup.version}（不含 API key）`);
      setupsRes.reload();
      providersRes.reload();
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
      {setupAction.error && <ErrorBlock error={setupAction.error} title="接入助手操作失敗（draft／test／save 需 models／admin scope）" />}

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
          { id: 'setup', label: '接入助手', count: setupsRes.data?.count ?? 0 },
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

      {tab === 'setup' && (
        <>
          <Panel
            title="模型接入助手：貼上 API 文件 → 草稿 → 測試 → 保存"
            subtitle="POST /providers/setup:draft 用已註冊的 LLM 解析（沒有 LLM 時回傳靜態模板）；草稿不會包含或保存 API key。"
          >
            <div className="live-form-grid live-form-4">
              <label className="live-form-field">
                <span>能力類型（可留空自動判斷）</span>
                <select className="input" value={setupKind} onChange={(e) => setSetupKind(e.target.value)}>
                  <option value="">自動判斷</option>
                  <option value="llm">llm</option>
                  <option value="vision">vision</option>
                  <option value="image">image</option>
                  <option value="video">video</option>
                  <option value="tts">tts</option>
                  <option value="comfyui">comfyui</option>
                  <option value="custom">custom</option>
                </select>
              </label>
              <label className="live-form-field">
                <span>目標路由 task（選填）</span>
                <input className="input" value={setupTask} onChange={(e) => setSetupTask(e.target.value)} placeholder="script.generate" />
              </label>
            </div>
            <label className="live-form-field">
              <span>API 文件文字（不要貼真實 API key）</span>
              <textarea
                className="editor-area mono"
                rows={8}
                value={setupDocs}
                onChange={(e) => setSetupDocs(e.target.value)}
                placeholder={'貼上 API 文件，例如：\nBase URL: https://api.example.com/v1/chat/completions\nModels: model-a, model-b\nPOST /chat/completions'}
                aria-label="API 文件文字"
              />
            </label>
            <ActionRow>
              <button type="button" className="btn btn-primary" onClick={runSetupDraft} disabled={setupAction.pending || !setupDocs.trim()}>
                {setupAction.pending ? '解析中…' : '產生草稿（POST /providers/setup:draft）'}
              </button>
              <button type="button" className="btn" onClick={() => { setSetupDocs(''); setSetupDraft(null); setSetupTestResult(null); setSetupSaveResult(null); }}>
                清除
              </button>
            </ActionRow>
          </Panel>

          {setupDraft && (
            <Panel
              title={`草稿檢查：${setupDraft.provider_id}（${setupDraft.kind}）`}
              subtitle={`來源：${setupDraft.source === 'llm' ? `LLM ${setupDraft.llm.provider ?? ''}/${setupDraft.llm.model ?? ''}` : `靜態模板（${setupDraft.llm.reason ?? 'fallback'}）`} · local=${String(setupDraft.local)}`}
            >
              <div className="inline-tags">
                <Badge tone={setupDraft.source === 'llm' ? 'ok' : 'warn'}>{setupDraft.source === 'llm' ? 'LLM 解析' : '靜態模板'}</Badge>
                {setupDraft.missing.map((item) => <Badge key={item} tone="danger">缺 {item}</Badge>)}
                {setupDraft.warnings.map((item) => <Badge key={item} tone="warn">{item}</Badge>)}
              </div>
              <div className="live-form-grid live-form-4">
                <label className="live-form-field">
                  <span>provider_id</span>
                  <input className="input mono" value={setupProviderId} onChange={(e) => setSetupProviderId(e.target.value)} />
                </label>
                <label className="live-form-field">
                  <span>顯示名稱</span>
                  <input className="input" value={setupName} onChange={(e) => setSetupName(e.target.value)} />
                </label>
                <label className="live-form-field">
                  <span>base_url</span>
                  <input className="input mono" value={setupBaseUrl} onChange={(e) => setSetupBaseUrl(e.target.value)} />
                </label>
                <label className="live-form-field">
                  <span>models（逗號分隔）</span>
                  <input className="input mono" value={setupModels} onChange={(e) => setSetupModels(e.target.value)} />
                </label>
                <label className="live-form-field">
                  <span>default_model</span>
                  <input className="input mono" value={setupDefaultModel} onChange={(e) => setSetupDefaultModel(e.target.value)} />
                </label>
                <label className="live-form-field">
                  <span>adapter.type</span>
                  <input className="input mono" value={setupAdapterType} onChange={(e) => setSetupAdapterType(e.target.value)} />
                </label>
                <label className="live-form-field">
                  <span>adapter.path</span>
                  <input className="input mono" value={setupPath} onChange={(e) => setSetupPath(e.target.value)} />
                </label>
                <label className="live-form-field">
                  <span>poll_url</span>
                  <input className="input mono" value={setupPollUrl} onChange={(e) => setSetupPollUrl(e.target.value)} />
                </label>
                <label className="live-form-field">
                  <span>result_json_path</span>
                  <input className="input mono" value={setupResultPath} onChange={(e) => setSetupResultPath(e.target.value)} />
                </label>
                <label className="live-form-field">
                  <span>models_path</span>
                  <input className="input mono" value={setupModelsPath} onChange={(e) => setSetupModelsPath(e.target.value)} />
                </label>
                <label className="live-form-field">
                  <span>auth_header</span>
                  <input className="input mono" value={setupAuthHeader} onChange={(e) => setSetupAuthHeader(e.target.value)} />
                </label>
                <label className="live-form-field">
                  <span>auth_prefix</span>
                  <input className="input mono" value={setupAuthPrefix} onChange={(e) => setSetupAuthPrefix(e.target.value)} />
                </label>
              </div>
              <label className="live-form-field" style={{ flexDirection: 'row', alignItems: 'center', gap: 8 }}>
                <input
                  type="checkbox"
                  checked={setupAllowPrivate}
                  onChange={(e) => setSetupAllowPrivate(e.target.checked)}
                  aria-label="允許本機與內網位址"
                />
                <span>允許本機／內網位址（admin，SSRF 防護；預設封鎖 loopback／私有網段／metadata）</span>
              </label>
              <label className="live-form-field">
                <span>API key（只用於本次測試；不保存、不寫 log、不出現在回應）</span>
                <input
                  className="input mono"
                  type="password"
                  autoComplete="off"
                  value={setupApiKey}
                  onChange={(e) => setSetupApiKey(e.target.value)}
                  placeholder="只在記憶體中，重新整理即消失"
                  aria-label="接入測試 API key"
                />
              </label>
              <ActionRow>
                <button type="button" className="btn" onClick={runSetupTest} disabled={setupAction.pending || !setupBaseUrl.trim()}>
                  {setupAction.pending ? '測試中…' : '測試連線（POST /providers/setup:test）'}
                </button>
                <button type="button" className="btn btn-primary" onClick={runSetupSave} disabled={setupAction.pending || !setupProviderId.trim()}>
                  {setupAction.pending ? '保存中…' : '保存接入配置（不含 key）'}
                </button>
              </ActionRow>
              {setupTestResult && (
                <InfoNote tone={setupTestResult.ok ? 'info' : 'danger'}>
                  {setupTestResult.ok
                    ? `連線成功：HTTP ${setupTestResult.status_code} · ${setupTestResult.latency_ms} ms · ${setupTestResult.model_count} 個模型（${setupTestResult.models.slice(0, 8).join('、') || '—'}）· key_persisted=${String(setupTestResult.key_persisted)}`
                    : `連線失敗：${setupTestResult.error?.code ?? 'unknown'} — ${setupTestResult.error?.message ?? ''}`}
                </InfoNote>
              )}
              {setupSaveResult && (
                <pre className="code-block">{setupSaveResult.join('\n')}</pre>
              )}
              <details>
                <summary>草稿 JSON（唯讀）</summary>
                <pre className="code-block">{prettyJson(setupDraft)}</pre>
              </details>
            </Panel>
          )}

          <Panel
            title="已保存的接入配置（GET /providers/setup）"
            subtitle="只保存 provider/adapter/模型與 env 設定，不保存 API key；key 請在主機環境變數或 secrets 目錄設定。"
            actions={
              <button type="button" className="btn btn-sm" onClick={setupsRes.reload} disabled={setupsRes.loading}>
                重新整理
              </button>
            }
          >
            {setupsRes.loading && !setupsRes.data && <LoadingBlock label="讀取接入配置中…" />}
            {setupsRes.error && <ErrorBlock error={setupsRes.error} onRetry={setupsRes.reload} title="讀取接入配置失敗" />}
            {setupsRes.data && setupsRes.data.setups.length === 0 ? (
              <EmptyState icon="＋" title="尚未保存任何接入配置" description="貼上 API 文件產生草稿，填入 key 測試連線後按「保存接入配置」。" />
            ) : (
              setupsRes.data && (
                <Table
                  columns={[
                    { key: 'id', header: 'provider', render: (row) => <div><div className="cell-strong mono">{row.provider_id}</div><div className="cell-sub">{row.name} · v{row.version}</div></div> },
                    { key: 'kind', header: 'kind', render: (row) => <Badge tone="info">{row.kind}</Badge> },
                    { key: 'base', header: 'base_url / models', render: (row) => <div><div className="mono small">{row.base_url}</div><div className="cell-sub mono">{row.models.join('、') || '—'}</div></div> },
                    { key: 'adapter', header: 'adapter', render: (row) => <span className="mono small">{String(row.adapter.type ?? '—')} · {String(row.adapter.path ?? '—')}</span> },
                    { key: 'at', header: 'updated_at', render: (row) => <span className="mono small">{formatTimestamp(row.updated_at)}</span> },
                  ]}
                  rows={setupsRes.data.setups}
                  rowKey={(row) => row.provider_id}
                  dense
                />
              )
            )}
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
