import { useState } from 'react';
import {
  ActionRow,
  Badge,
  EmptyState,
  InfoNote,
  Panel,
  StatTile,
  Table,
  type Column,
} from './ui';
import { ErrorBlock, LoadingBlock } from './LiveStates';
import { Details, JsonBlock, Kv } from './LiveHelpers';
import { api, describeApiError } from '../lib/api';
import type {
  DailyReportOut,
  WebhookDeliveryOut,
  WebhookSubscriptionCreateBody,
  WebhookSubscriptionListOut,
  WebhookSubscriptionOut,
  WebhookTestResultOut,
} from '../lib/backendTypes';
import { formatTimestamp, truncateText } from '../lib/format';
import { useAction, useLiveResource } from '../lib/useLive';
import { NoticeBar, useNotice } from '../lib/useNotice';

const MANAGED_EVENTS = ['episode.delivered', 'resolve_bridge.completed', 'report.daily'];
const EVENT_OPTIONS = [...MANAGED_EVENTS, '*'];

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

function deliveryTone(status: string): 'ok' | 'warn' | 'danger' | 'muted' {
  if (status === 'delivered') return 'ok';
  if (status === 'failed') return 'danger';
  if (status === 'blocked') return 'warn';
  return 'muted';
}

/* ── Webhook 訂閱管理（admin） ─────────────────────────────── */

export function WebhookSubscriptionsPanel({ isAdmin }: { isAdmin: boolean }) {
  const [notice, pushNotice] = useNotice();
  const action = useAction();
  const listRes = useLiveResource(() => api.listWebhooks({ limit: 100 }), [], isAdmin);
  const [viewDeliveriesId, setViewDeliveriesId] = useState<string | null>(null);
  const deliveryRes = useLiveResource(
    () =>
      viewDeliveriesId
        ? api.listWebhookDeliveries(viewDeliveriesId, 50)
        : Promise.resolve(null),
    [viewDeliveriesId],
    isAdmin && Boolean(viewDeliveriesId),
  );

  const [showForm, setShowForm] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [name, setName] = useState('');
  const [url, setUrl] = useState('');
  const [events, setEvents] = useState<string[]>(['episode.delivered']);
  const [description, setDescription] = useState('');
  const [enabled, setEnabled] = useState(true);
  const [rotateSecret, setRotateSecret] = useState(false);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [onceSecret, setOnceSecret] = useState<{ id: string; name: string; secret: string } | null>(
    null,
  );
  const [testResult, setTestResult] = useState<WebhookTestResultOut | null>(null);

  if (!isAdmin) {
    return (
      <Panel
        title="Webhook 訂閱管理（admin）"
        subtitle="GET/POST /webhooks、GET/PATCH/DELETE /webhooks/{id}、POST /webhooks/{id}/test、GET /webhooks/{id}/deliveries。"
      >
        <InfoNote tone="info">
          目前 token 不是 admin：隱藏 Webhook 訂閱管理（後端全部端點需要 admin scope 且只允許本機
          127.0.0.1／::1）。需要管理時請在設定／Agent 與 API 頁輸入本機 admin token。
        </InfoNote>
      </Panel>
    );
  }

  const resetForm = () => {
    setEditingId(null);
    setName('');
    setUrl('');
    setEvents(['episode.delivered']);
    setDescription('');
    setEnabled(true);
    setRotateSecret(false);
  };

  const beginCreate = () => {
    resetForm();
    setShowForm(true);
  };

  const beginEdit = (item: WebhookSubscriptionOut) => {
    setEditingId(item.id);
    setName(item.name);
    setUrl(item.url);
    setEvents(item.events.length > 0 ? [...item.events] : ['episode.delivered']);
    setDescription(item.description ?? '');
    setEnabled(item.enabled);
    setRotateSecret(false);
    setShowForm(true);
  };

  const toggleEvent = (eventName: string) => {
    setEvents((current) => {
      if (current.includes(eventName)) {
        const next = current.filter((item) => item !== eventName);
        return next.length > 0 ? next : current;
      }
      if (eventName === '*') return ['*'];
      return [...current.filter((item) => item !== '*'), eventName];
    });
  };

  const submitForm = async () => {
    if (!name.trim()) {
      pushNotice('Webhook name 為必填');
      return;
    }
    if (!url.trim()) {
      pushNotice('Webhook URL 為必填');
      return;
    }
    if (events.length === 0) {
      pushNotice('至少需選一個事件');
      return;
    }
    if (editingId) {
      const result = await action.run(() =>
        api.updateWebhook(editingId, {
          name: name.trim(),
          url: url.trim(),
          events,
          description: description.trim() || null,
          enabled,
          ...(rotateSecret ? { rotate_secret: true } : {}),
        }),
      );
      if (result) {
        pushNotice(`已更新 webhook ${result.name}（${result.id}）`);
        if (result.secret) {
          setOnceSecret({ id: result.id, name: result.name, secret: result.secret });
        }
        setShowForm(false);
        resetForm();
        listRes.reload();
      }
      return;
    }
    const body: WebhookSubscriptionCreateBody = {
      name: name.trim(),
      url: url.trim(),
      events,
      description: description.trim() || null,
      enabled,
    };
    const result = await action.run(() => api.createWebhook(body));
    if (result) {
      pushNotice(
        `已建立 webhook ${result.name}（${result.id}）；secret 只回傳一次（列表只顯示遮罩 ${result.secret_masked ?? '—'}）`,
      );
      if (result.secret) {
        setOnceSecret({ id: result.id, name: result.name, secret: result.secret });
      }
      setShowForm(false);
      resetForm();
      listRes.reload();
    }
  };

  const sendTest = async (item: WebhookSubscriptionOut) => {
    const result = await action.run(() => api.testWebhook(item.id));
    if (result) {
      setTestResult(result);
      const receipt = result.webhook as Record<string, unknown>;
      pushNotice(
        `測試送出 ${result.webhook_id}：status ${String(receipt.status ?? '—')}；delivered=${String(receipt.delivered ?? false)}；delivery ${result.delivery_id ?? '—'}`,
      );
      listRes.reload();
      if (viewDeliveriesId === item.id) deliveryRes.reload();
    }
  };

  const remove = async (item: WebhookSubscriptionOut) => {
    const result = await action.run(() => api.deleteWebhook(item.id));
    if (result) {
      pushNotice(`已刪除 webhook 訂閱 ${item.name}（${item.id}）與其 delivery 回執`);
      setConfirmDeleteId(null);
      if (viewDeliveriesId === item.id) setViewDeliveriesId(null);
      listRes.reload();
    }
  };

  const columns: Column<WebhookSubscriptionOut>[] = [
    {
      key: 'sub',
      header: '訂閱',
      render: (item) => (
        <div>
          <div className="cell-strong">{item.name}</div>
          <div className="cell-sub mono">
            {item.id} · {item.host ?? '—'}
          </div>
          <div className="cell-sub mono small">{truncateText(item.url, 64)}</div>
        </div>
      ),
    },
    {
      key: 'events',
      header: '事件',
      render: (item) => (
        <div className="inline-tags">
          {item.events.map((eventName) => (
            <Badge key={eventName} tone={eventName === '*' ? 'info' : 'neutral'}>
              {eventName}
            </Badge>
          ))}
        </div>
      ),
    },
    {
      key: 'secret',
      header: '啟用／secret',
      render: (item) => (
        <div>
          <Badge tone={item.enabled ? 'ok' : 'muted'} dot>
            {item.enabled ? 'enabled' : 'disabled'}
          </Badge>
          <div className="cell-sub mono small">
            {item.secret_present ? item.secret_masked ?? 'whsec_…' : '未簽章'}
          </div>
        </div>
      ),
    },
    {
      key: 'last',
      header: '最後投遞',
      render: (item) => (
        <div>
          {item.last_status ? (
            <Badge tone={deliveryTone(item.last_status)}>{item.last_status}</Badge>
          ) : (
            <span className="muted">尚未投遞</span>
          )}
          <div className="cell-sub mono small">
            {formatTimestamp(item.last_delivery_at)}
            {item.last_status_code !== null ? ` · HTTP ${item.last_status_code}` : ''}
          </div>
          {item.last_error && <div className="cell-sub text-danger">{truncateText(item.last_error, 60)}</div>}
        </div>
      ),
    },
    {
      key: 'op',
      header: '',
      align: 'right',
      render: (item) => (
        <div className="inline-btns">
          <button type="button" className="btn btn-sm" disabled={action.pending} onClick={() => beginEdit(item)}>
            編輯
          </button>
          <button type="button" className="btn btn-sm" disabled={action.pending} onClick={() => void sendTest(item)}>
            測試送出
          </button>
          <button
            type="button"
            className="btn btn-sm"
            disabled={deliveryRes.loading && viewDeliveriesId === item.id}
            onClick={() => setViewDeliveriesId(item.id)}
          >
            投遞紀錄
          </button>
          {confirmDeleteId === item.id ? (
            <button
              type="button"
              className="btn btn-sm btn-danger"
              disabled={action.pending}
              onClick={() => void remove(item)}
            >
              確認刪除
            </button>
          ) : (
            <button
              type="button"
              className="btn btn-sm"
              disabled={action.pending}
              onClick={() => setConfirmDeleteId(item.id)}
            >
              刪除
            </button>
          )}
        </div>
      ),
    },
  ];

  const deliveryColumns: Column<WebhookDeliveryOut>[] = [
    {
      key: 'id',
      header: 'delivery / event',
      render: (delivery) => (
        <div>
          <div className="cell-strong mono">{delivery.id}</div>
          <div className="cell-sub mono small">
            {delivery.event} · trigger {delivery.trigger ?? '—'}
          </div>
        </div>
      ),
    },
    {
      key: 'status',
      header: '狀態',
      render: (delivery) => (
        <div className="inline-tags">
          <Badge tone={deliveryTone(delivery.status)} dot>
            {delivery.status}
          </Badge>
          <Badge tone={delivery.delivered ? 'ok' : 'warn'}>delivered={String(delivery.delivered)}</Badge>
          {delivery.status_code !== null && <Badge tone="neutral">HTTP {delivery.status_code}</Badge>}
        </div>
      ),
    },
    {
      key: 'attempts',
      header: 'attempts / duration',
      render: (delivery) => (
        <span className="mono small">
          {delivery.attempts ?? '—'} 次 · {delivery.duration_ms ?? '—'} ms
        </span>
      ),
    },
    {
      key: 'error',
      header: '錯誤 / receipt',
      render: (delivery) => (
        <div>
          <div className="cell-sub">{delivery.error ?? '—'}</div>
          <Details summary="receipt 摘要">
            <JsonBlock value={delivery.receipt} maxHeight={160} />
          </Details>
        </div>
      ),
    },
    {
      key: 'at',
      header: 'created_at',
      render: (delivery) => <span className="mono small">{formatTimestamp(delivery.created_at)}</span>,
    },
  ];

  const data: WebhookSubscriptionListOut | null = listRes.data;
  const items = data?.items ?? [];

  return (
    <div className="stack">
      <NoticeBar notice={notice} />
      <Panel
        title="Webhook 訂閱管理（GET/POST /webhooks；admin）"
        subtitle="與 legacy env／YAML webhook 並存；secret（whsec_...）只於建立／rotate_secret 回傳一次，列表只顯示 secret_masked；URL 需符合后端 allowed host 政策。"
        padded={false}
        actions={
          <>
            <button type="button" className="btn btn-sm" onClick={listRes.reload} disabled={listRes.loading}>
              {listRes.loading ? '載入中…' : '重新整理'}
            </button>
            <button
              type="button"
              className="btn btn-sm btn-primary"
              onClick={() => (showForm ? setShowForm(false) : beginCreate())}
            >
              {showForm ? '收合表單' : '＋ 新增訂閱'}
            </button>
          </>
        }
      >
        {showForm && (
          <div className="live-form-inline">
            <div className="cell-strong">
              {editingId ? `編輯 webhook ${editingId}（PATCH /webhooks/{id}）` : '新增 webhook 訂閱（POST /webhooks）'}
            </div>
            <div className="live-form-grid">
              <label className="live-form-field">
                <span>name（必填）</span>
                <input className="input" value={name} onChange={(event) => setName(event.target.value)} />
              </label>
              <label className="live-form-field">
                <span>url（必填；loopback／私網或 allowlist）</span>
                <input
                  className="input mono"
                  value={url}
                  onChange={(event) => setUrl(event.target.value)}
                  placeholder="http://127.0.0.1:9911/hook"
                />
              </label>
              <label className="live-form-field live-form-wide">
                <span>description（選填）</span>
                <input className="input" value={description} onChange={(event) => setDescription(event.target.value)} />
              </label>
            </div>
            <div className="inline-tags">
              <span className="cell-sub">events（至少一個）</span>
              {EVENT_OPTIONS.map((eventName) => (
                <label key={eventName} className="inline-tags">
                  <input
                    type="checkbox"
                    checked={events.includes(eventName)}
                    onChange={() => toggleEvent(eventName)}
                  />
                  <span className="mono small">{eventName}</span>
                </label>
              ))}
              <label className="inline-tags">
                <input type="checkbox" checked={enabled} onChange={(event) => setEnabled(event.target.checked)} />
                <span className="small">enabled</span>
              </label>
              {editingId && (
                <label className="inline-tags">
                  <input
                    type="checkbox"
                    checked={rotateSecret}
                    onChange={(event) => setRotateSecret(event.target.checked)}
                  />
                  <span className="small">rotate_secret（輪換，只回傳一次）</span>
                </label>
              )}
            </div>
            <ActionRow>
              <button type="button" className="btn btn-primary" disabled={action.pending} onClick={() => void submitForm()}>
                {action.pending ? '送出中…' : editingId ? '儲存變更（PATCH）' : '建立訂閱（POST）'}
              </button>
              <button
                type="button"
                className="btn"
                onClick={() => {
                  setShowForm(false);
                  resetForm();
                }}
              >
                取消
              </button>
            </ActionRow>
          </div>
        )}

        {action.error && <ErrorBlock error={action.error} title="Webhook 操作失敗" />}
        {action.pending && <LoadingBlock label="Webhook 處理中…" />}
        {loadingOrError(listRes, listRes.reload, '讀取 Webhook 列表失敗', '讀取 Webhook 列表…')}

        {onceSecret && (
          <div className="panel-body">
            <div className="result-box" role="status">
              <div className="inline-tags">
                <Badge tone="warn">secret 只顯示一次</Badge>
                <span className="cell-strong">{onceSecret.name}（{onceSecret.id}）</span>
                <button type="button" className="btn btn-sm" onClick={() => setOnceSecret(null)}>
                  關閉（不再顯示）
                </button>
              </div>
              <pre className="code-block" style={{ whiteSpace: 'pre-wrap' }}>{onceSecret.secret}</pre>
              <div className="cell-sub">
                請立即保存此 secret；關閉後列表只會顯示掩碼（secret_masked），後端也不會再回傳明文。secret 不會寫入 localStorage／log。
              </div>
            </div>
          </div>
        )}

        {data && (
          <div className="panel-body">
            <div className="kv-grid">
              <Kv k="訂閱數" v={`${data.count}（legacy configured=${String(data.legacy.configured)}）`} mono />
              <Kv k="legacy events" v={data.legacy.events.join('、') || '—'} mono />
              <Kv k="legacy signed / host" v={`${String(data.legacy.signed)} / ${data.legacy.host ?? '—'}`} mono />
              <Kv k="allow_online / allowed_hosts" v={`${String(data.legacy.allow_online)} / ${data.legacy.allowed_hosts.join('、') || '—'}`} mono />
              <Kv k="checked_at" v={formatTimestamp(data.checked_at)} mono />
            </div>
          </div>
        )}
        {data && items.length === 0 && (
          <EmptyState
            icon="⌘"
            title="尚無受管理 webhook 訂閱"
            description="點「新增訂閱」建立第一個；事件可選 episode.delivered／resolve_bridge.completed／report.daily／*。"
          />
        )}
        {items.length > 0 && <Table columns={columns} rows={items} rowKey={(item) => item.id} dense />}

        {testResult && (
          <div className="panel-body">
            <div className="result-box">
              <div className="inline-tags">
                <Badge tone="info">測試送出結果</Badge>
                <Badge tone={deliveryTone(String((testResult.webhook as Record<string, unknown>).status ?? ''))}>
                  {(testResult.webhook as Record<string, unknown>).status as string}
                </Badge>
                <span className="mono small">{testResult.delivery_id ?? '—'}</span>
                <button type="button" className="btn btn-sm" onClick={() => setTestResult(null)}>
                  關閉
                </button>
              </div>
              <JsonBlock value={testResult.webhook} maxHeight={200} />
            </div>
          </div>
        )}

        <div className="panel-foot-note">
          每次送出（含 test）都寫入 webhook_delivery 並更新訂閱 last_status／last_delivery_at；secret 不進 receipt／log。刪除訂閱會一併刪除其 delivery 回執。
        </div>
      </Panel>

      {viewDeliveriesId && (
        <Panel
          title={`投遞紀錄（GET /webhooks/${viewDeliveriesId}/deliveries）`}
          subtitle="最多 50 筆（limit 1–200）；receipt 摘要不含 secret／payload 原文。"
          padded={false}
          actions={
            <>
              <button type="button" className="btn btn-sm" onClick={deliveryRes.reload} disabled={deliveryRes.loading}>
                {deliveryRes.loading ? '載入中…' : '重新整理'}
              </button>
              <button type="button" className="btn btn-sm" onClick={() => setViewDeliveriesId(null)}>
                關閉
              </button>
            </>
          }
        >
          {loadingOrError(deliveryRes, deliveryRes.reload, '讀取投遞紀錄失敗', '讀取投遞紀錄…')}
          {deliveryRes.data && deliveryRes.data.items.length === 0 && (
            <EmptyState icon="⌘" title="尚無投遞紀錄" description="按上方「測試送出」或觸發事件後會產生 delivery 回執。" />
          )}
          {deliveryRes.data && deliveryRes.data.items.length > 0 && (
            <Table
              columns={deliveryColumns}
              rows={deliveryRes.data.items}
              rowKey={(delivery) => delivery.id}
              dense
            />
          )}
          <div className="panel-foot-note">投遞歷史由 admin token 讀取；非 admin 不呼叫此端點。</div>
        </Panel>
      )}
    </div>
  );
}

/* ── 每日營運報表 ────────────────────────────────────────── */

function PrimitiveSummary({ value }: { value: Record<string, unknown> }) {
  const entries = Object.entries(value).filter(
    ([, item]) => item === null || ['string', 'number', 'boolean'].includes(typeof item),
  );
  if (entries.length === 0) return <span className="muted">（無摘要欄位）</span>;
  return (
    <div className="kv-grid">
      {entries.map(([key, item]) => (
        <Kv key={key} k={key} v={item === null ? 'null' : String(item)} mono />
      ))}
    </div>
  );
}

export function DailyReportPanel({ isAdmin }: { isAdmin: boolean }) {
  const [notice, pushNotice] = useNotice();
  const action = useAction();
  const [dayInput, setDayInput] = useState('');
  const [refresh, setRefresh] = useState(false);
  const [applied, setApplied] = useState<{ day: string; refresh: boolean }>({ day: '', refresh: false });
  const [lastGenerated, setLastGenerated] = useState<DailyReportOut | null>(null);
  const [push, setPush] = useState(false);

  const reportRes = useLiveResource(
    () =>
      api.getDailyReport({
        day: applied.day.trim() || undefined,
        refresh: applied.refresh || undefined,
      }),
    [applied.day, applied.refresh],
  );

  const load = () => {
    setLastGenerated(null);
    setApplied({ day: dayInput.trim(), refresh });
  };

  const generate = async () => {
    if (!isAdmin) return;
    const result = await action.run(() =>
      api.generateDailyReport({
        day: dayInput.trim() || null,
        push,
      }),
    );
    if (result) {
      setLastGenerated(result);
      pushNotice(
        `已產生每日報表 ${result.day}（revision ${result.revision}，stored=${String(result.stored)}，trigger ${result.trigger}）${
          push ? '，並已推送 report.daily webhook' : '（未推送）'
        }`,
      );
      reportRes.reload();
    }
  };

  const report = lastGenerated ?? reportRes.data;
  const webhookReceipt = report?.webhook ?? null;
  const snapshot = report?.snapshot;
  const redaction = report?.redaction;

  return (
    <div className="stack">
      <NoticeBar notice={notice} />
      <Panel
        title="每日營運報表（GET /system/reports/daily、POST /system/reports:daily）"
        subtitle="彙整單一 UTC 日的 renders／jobs／qa／deliveries／failures／disk／gpu／gpu_leases／backups；GET 有存檔回快取，否則即時計算不寫 DB；POST（admin）重建、持久化並可推送 report.daily。"
        actions={
          <div className="inline-tags">
            <label className="live-form-field">
              <span>day（YYYY-MM-DD，UTC；留空 today）</span>
              <input
                className="input live-inline-input mono"
                value={dayInput}
                onChange={(event) => setDayInput(event.target.value)}
                placeholder="2026-12-22"
              />
            </label>
            <label className="inline-tags">
              <input
                type="checkbox"
                checked={refresh}
                onChange={(event) => setRefresh(event.target.checked)}
              />
              <span className="small">refresh=true（跳過快取）</span>
            </label>
            <button type="button" className="btn btn-sm" onClick={load} disabled={reportRes.loading}>
              {reportRes.loading ? '載入中…' : '查詢報表'}
            </button>
          </div>
        }
      >
        {isAdmin ? (
          <ActionRow>
            <label className="inline-tags">
              <input type="checkbox" checked={push} onChange={(event) => setPush(event.target.checked)} />
              <span className="small">push=true（推 legacy＋受管理 report.daily 訂閱；預設不推送）</span>
            </label>
            <button
              type="button"
              className="btn btn-primary"
              disabled={action.pending}
              onClick={() => void generate()}
            >
              {action.pending ? '產生中…' : '產生並推送報表（POST /system/reports:daily）'}
            </button>
            <span className="cell-sub">POST 需要 admin scope；GET 只需要 read／admin。</span>
          </ActionRow>
        ) : (
          <InfoNote tone="info">
            目前 token 不是 admin：隱藏 POST /system/reports:daily 產生／推送按鈕；仍可 GET 查詢報表（後端 403 兜底）。
          </InfoNote>
        )}
        {action.error && <ErrorBlock error={action.error} title="產生每日報表失敗" />}
        {loadingOrError(reportRes, reportRes.reload, '讀取每日報表失敗', '讀取每日報表…')}
        {reportRes.error && lastGenerated && (
          <InfoNote tone="warn">
            重新載入失敗（{describeApiError(reportRes.error).title}）；以下顯示剛產生的結果。
          </InfoNote>
        )}
      </Panel>

      {report && (
        <>
          <div className="stat-grid stat-grid-4">
            <StatTile
              label={`報表日 ${report.day}`}
              value={`revision ${report.revision}`}
              hint={`stored=${String(report.stored)} · cached=${String(report.cached)} · trigger ${report.trigger}`}
              tone={report.stored ? 'ok' : 'info'}
              icon="☰"
            />
            <StatTile
              label="renders / jobs"
              value={`${String(report.renders.total ?? '—')} / ${String(report.jobs.total ?? '—')}`}
              hint={`renders succeeded ${String(report.renders.succeeded_today ?? '—')} · failed ${String(report.renders.failed_today ?? '—')}`}
              tone="info"
              icon="▶"
            />
            <StatTile
              label="QA / deliveries"
              value={`${String(report.qa.total ?? '—')} / ${String(report.deliveries.total ?? '—')}`}
              hint={`pending_current ${String(report.qa.pending_current ?? '—')} · failures items ${Array.isArray(report.failures.items) ? report.failures.items.length : 0}`}
              tone="warn"
              icon="✓"
            />
            <StatTile
              label="GPU 租約 / 備份"
              value={`${String(report.gpu_leases.active_count ?? '—')} / ${String(report.backups.count ?? '—')}`}
              hint={`gpu status ${String(report.gpu.status ?? '—')} · backups ${String(report.backups.status ?? '—')}`}
              tone="neutral"
              icon="◉"
            />
          </div>

          <Panel
            title={`報表 ${report.id}（${report.day}）`}
            subtitle={`schema ${report.schema} · generated_at ${formatTimestamp(report.generated_at)} · trigger ${report.trigger} · generated_by ${report.generated_by ?? '—'} · timezone ${report.timezone}`}
            actions={
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => {
                  setLastGenerated(null);
                  reportRes.reload();
                }}
                disabled={reportRes.loading}
              >
                {reportRes.loading ? '載入中…' : '重新載入 GET'}
              </button>
            }
          >
            <div className="inline-tags">
              <Badge tone={report.stored ? 'ok' : 'info'}>stored={String(report.stored)}</Badge>
              <Badge tone={report.cached ? 'ok' : 'muted'}>cached={String(report.cached)}</Badge>
              <Badge tone="neutral">revision {report.revision}</Badge>
              <Badge tone="neutral">window {report.window.start} → {report.window.end}</Badge>
            </div>

            <div className="result-box">
              <div className="cell-strong">snapshot（live 快照欄位）</div>
              {snapshot ? (
                <>
                  <div className="kv-grid">
                    <Kv k="captured_at" v={formatTimestamp(snapshot.captured_at)} mono />
                    <Kv
                      k="is_current_day"
                      v={String(snapshot.is_current_day)}
                      tone={snapshot.is_current_day ? 'ok' : 'warn'}
                    />
                    {snapshot.preserved !== undefined && (
                      <Kv k="preserved" v={String(snapshot.preserved)} tone={snapshot.preserved ? 'warn' : 'ok'} />
                    )}
                    {snapshot.preserved_from_generated_at && (
                      <Kv k="preserved_from" v={formatTimestamp(snapshot.preserved_from_generated_at)} mono />
                    )}
                    {snapshot.preserved_fields && snapshot.preserved_fields.length > 0 && (
                      <Kv k="preserved_fields" v={snapshot.preserved_fields.join('、')} mono />
                    )}
                  </div>
                  {snapshot.note && <div className="cell-sub">{snapshot.note}</div>}
                  {!snapshot.is_current_day && (
                    <InfoNote tone="warn">
                      過去日期（is_current_day=false）：disk／gpu／gpu_leases／backups／jobs.backlog／qa.pending_current 是擷取當下 live 值，非該日歷史快照。
                    </InfoNote>
                  )}
                </>
              ) : (
                <InfoNote tone="warn">回應沒有 snapshot 欄位（舊版報表或後端未提供）。</InfoNote>
              )}
            </div>

            <div className="result-box">
              <div className="cell-strong">redaction（推送版 payload 脫敏）</div>
              <InfoNote tone="info">
                本地存檔保留完整診斷；推送（push=true）時 payload 為 tela.webhook.daily_report.v1，failures 的 error／target／reviewer／subject_id
                會脫敏截斷（failure_errors=redacted_and_truncated）、磁碟與備份 path 只留 basename
                （paths=basename_or_removed）、URL／token 移除，並標記 redaction.applied=true（details_redacted 旗標）。
              </InfoNote>
              {redaction ? (
                <JsonBlock value={redaction} maxHeight={140} />
              ) : (
                <div className="cell-sub">
                  此 GET／POST 回應未附 redaction 物件（脫敏在推送 payload 產生時套用；見 POST push 的 webhook 回執）。
                </div>
              )}
              {typeof report.failures.details_redacted === 'boolean' && (
                <div className="cell-sub mono small">
                  failures.details_redacted={String(report.failures.details_redacted)}
                </div>
              )}
            </div>

            {webhookReceipt && (
              <div className="result-box">
                <div className="inline-tags">
                  <Badge tone="info">webhook receipt</Badge>
                  <Badge tone={webhookReceipt.delivered ? 'ok' : 'warn'}>
                    delivered={String(webhookReceipt.delivered ?? false)}
                  </Badge>
                  <span className="mono small">
                    {String(webhookReceipt.event ?? 'report.daily')} · {String(webhookReceipt.schema ?? '—')} · payload{' '}
                    {String(webhookReceipt.payload_id ?? '—')}
                  </span>
                </div>
                <JsonBlock value={webhookReceipt} maxHeight={180} />
              </div>
            )}

            <div className="grid-2">
              {(
                [
                  ['renders', report.renders],
                  ['jobs', report.jobs],
                  ['qa', report.qa],
                  ['deliveries', report.deliveries],
                  ['failures', report.failures],
                  ['disk', report.disk],
                  ['gpu', report.gpu],
                  ['gpu_leases', report.gpu_leases],
                  ['backups', report.backups],
                ] as Array<[string, Record<string, unknown>]>
              ).map(([label, section]) => (
                <div className="result-box" key={label}>
                  <div className="cell-strong mono">{label}</div>
                  <PrimitiveSummary value={section} />
                  <Details summary={`${label} JSON`}>
                    <JsonBlock value={section} maxHeight={180} />
                  </Details>
                </div>
              ))}
            </div>

            <Details summary="完整報表 JSON">
              <JsonBlock value={report} maxHeight={320} />
            </Details>
          </Panel>
        </>
      )}
    </div>
  );
}
