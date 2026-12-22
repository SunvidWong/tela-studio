import { useEffect, useRef, useState } from 'react';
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
import { ErrorBlock, LoadingBlock } from '../../components/LiveStates';
import { api } from '../../lib/api';
import type {
  AuditGateSummaryOut,
  ReviewGate,
  ReviewQueueFilters,
  ReviewRecordOut,
  ReviewStatus,
  ReviewVerdict,
  SubjectType,
  VlmCheckResultOut,
  VlmReviewResultOut,
} from '../../lib/backendTypes';
import { formatTimestamp, parseCommaList, prettyJson, truncateText } from '../../lib/format';
import type { PageProps } from '../../lib/nav';
import { getSelectedEpisodeId } from '../../lib/selection';
import { useAction, useLiveResource } from '../../lib/useLive';
import { NoticeBar, useNotice } from '../../lib/useNotice';
import {
  currentTokenFingerprint,
  isBrowserOnline,
  isNetworkLikeError,
  newOfflineIdempotencyKey,
  newPendingVerdictId,
  readPendingVerdicts,
  readReviewQueueCache,
  removePendingVerdict,
  reviewQueueCacheKey,
  updatePendingVerdict,
  useOnlineStatus,
  writePendingVerdicts,
  writeReviewQueueCache,
  type PendingVerdict,
} from '../../lib/offline';
import { OFFLINE_PENDING_EVENT } from '../../lib/offlineKeys';

const STATUSES: ReviewStatus[] = ['pending', 'decided', 'shadow', 'superseded'];
const GATES: ReviewGate[] = ['Q0', 'Q1', 'Q1a', 'Q2', 'Q3'];
const SUBJECTS: SubjectType[] = ['prompt', 'render', 'cut'];
const VERDICTS: ReviewVerdict[] = ['pass', 'fail', 'unsure', 'pass-flagged'];

function displayState(record: ReviewRecordOut): string {
  if (record.status === 'pending') return 'pending';
  if (record.status === 'shadow') return 'shadow';
  if (record.status === 'superseded') return 'stale';
  switch (record.verdict) {
    case 'pass':
    case 'pass-flagged':
      return 'approved';
    case 'fail':
      return 'rejected';
    case 'unsure':
      return 'unsure';
    default:
      return 'pending';
  }
}

function extractVlm(record: ReviewRecordOut): VlmReviewResultOut | null {
  const evidence = record.evidence ?? {};
  const provider = evidence.provider;
  const checksRaw = evidence.checks;
  if (typeof provider !== 'string' || !Array.isArray(checksRaw)) return null;
  const suggestedRaw = evidence.suggested_verdict;
  const suggested: ReviewVerdict | null =
    suggestedRaw === 'pass' || suggestedRaw === 'fail' || suggestedRaw === 'unsure' || suggestedRaw === 'pass-flagged'
      ? suggestedRaw
      : null;
  const checks = checksRaw.map((item, index) => {
    const check = (item && typeof item === 'object' ? item : {}) as Record<string, unknown>;
    const verdict = check.verdict === 'pass' || check.verdict === 'fail' || check.verdict === 'unsure' ? check.verdict : 'unsure';
    return {
      name: typeof check.name === 'string' ? check.name : `check_${index + 1}`,
      verdict,
      reason: typeof check.reason === 'string' ? check.reason : null,
      reason_code: typeof check.reason_code === 'string' ? check.reason_code : null,
      timecode: typeof check.timecode === 'string' ? check.timecode : null,
      evidence: (check.evidence && typeof check.evidence === 'object' ? check.evidence : {}) as Record<string, unknown>,
      confidence: typeof check.confidence === 'number' ? check.confidence : null,
    } satisfies VlmCheckResultOut;
  });
  return {
    provider,
    model: typeof evidence.model === 'string' ? evidence.model : '—',
    request_id: typeof evidence.request_id === 'string' ? evidence.request_id : '—',
    checks,
    confidence: typeof evidence.confidence === 'number' ? evidence.confidence : null,
    summary: typeof evidence.summary === 'string' ? evidence.summary : null,
    suggested_verdict: suggested,
    shadow: evidence.shadow !== false,
    authoritative: false,
    review_id: typeof evidence.review_id === 'string' ? evidence.review_id : null,
  };
}

interface GateRow extends AuditGateSummaryOut {
  gate: ReviewGate;
}

export function LiveReviewCenterPage({ onNavigate }: PageProps) {
  const [statusFilter, setStatusFilter] = useState<ReviewStatus>('pending');
  const [gateFilter, setGateFilter] = useState<'' | ReviewGate>('');
  const [subjectFilter, setSubjectFilter] = useState<'' | SubjectType>('');
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [notice, pushNotice] = useNotice();

  const [verdict, setVerdict] = useState<ReviewVerdict>('pass');
  const [reasonCode, setReasonCode] = useState('');
  const [tagsInput, setTagsInput] = useState('');
  const [notes, setNotes] = useState('');
  const [reviewer, setReviewer] = useState('web-ui');
  const [vlmResult, setVlmResult] = useState<VlmReviewResultOut | null>(null);

  const [auditEpisodeId, setAuditEpisodeId] = useState(() => getSelectedEpisodeId() ?? '');
  const [auditTarget, setAuditTarget] = useState<string | null>(null);

  const online = useOnlineStatus();
  const previousOnline = useRef(online);
  const [pendingVerdicts, setPendingVerdicts] = useState<PendingVerdict[]>(() => readPendingVerdicts());
  const [cacheMeta, setCacheMeta] = useState<{ fromCache: boolean; savedAt: string | null; exact: boolean }>({
    fromCache: false,
    savedAt: null,
    exact: true,
  });
  const [syncingPending, setSyncingPending] = useState(false);

  const filters: ReviewQueueFilters = {
    status: statusFilter,
    ...(gateFilter ? { gate: gateFilter } : {}),
    ...(subjectFilter ? { subject_type: subjectFilter } : {}),
  };
  const queueKey = reviewQueueCacheKey(filters);
  const queueRes = useLiveResource(
    async () => {
      try {
        const result = await api.getReviewQueueWithMeta(filters);
        if (result.fromCache) {
          // Service worker served an offline cache entry while the browser
          // still reports online: keep the original savedAt and mark read-only.
          const cached = readReviewQueueCache(queueKey);
          setCacheMeta({
            fromCache: true,
            savedAt: cached?.savedAt ?? null,
            exact: cached?.exact ?? true,
          });
          return result.records;
        }
        const entry = writeReviewQueueCache(queueKey, result.records);
        setCacheMeta({ fromCache: false, savedAt: entry?.savedAt ?? new Date().toISOString(), exact: true });
        return result.records;
      } catch (err) {
        if (isBrowserOnline() && !isNetworkLikeError(err)) throw err;
        const cached = readReviewQueueCache(queueKey);
        if (!cached) throw err;
        setCacheMeta({ fromCache: true, savedAt: cached.savedAt, exact: cached.exact });
        return cached.records;
      }
    },
    [statusFilter, gateFilter, subjectFilter],
  );
  const detailRes = useLiveResource(
    async () => {
      if (!selectedId) return null;
      try {
        return await api.getReview(selectedId);
      } catch (err) {
        if (isBrowserOnline() && !isNetworkLikeError(err)) throw err;
        const cached = readReviewQueueCache(queueKey);
        const record = cached?.records.find((item) => item.id === selectedId);
        if (record) return record;
        throw err;
      }
    },
    [selectedId],
    Boolean(selectedId),
  );
  const auditRes = useLiveResource(
    () => (auditTarget ? api.getEpisodeAuditReport(auditTarget) : Promise.resolve(null)),
    [auditTarget],
    Boolean(auditTarget),
  );

  const verdictAction = useAction();
  const vlmAction = useAction();

  useEffect(() => {
    if (!queueRes.data) return;
    if (queueRes.data.length === 0) {
      setSelectedId(null);
      return;
    }
    if (!selectedId || !queueRes.data.some((record) => record.id === selectedId)) {
      setSelectedId(queueRes.data[0].id);
    }
  }, [queueRes.data, selectedId]);

  useEffect(() => {
    setVerdict('pass');
    setReasonCode('');
    setTagsInput('');
    setNotes('');
    setVlmResult(null);
  }, [selectedId]);

  useEffect(() => {
    const wasOnline = previousOnline.current;
    previousOnline.current = online;
    if (online && !wasOnline) {
      pushNotice('已恢復連線：重新載入審核佇列；待同步判定可手動同步。');
      queueRes.reload();
      detailRes.reload();
    }
  }, [online]);

  useEffect(() => {
    const refreshPending = () => setPendingVerdicts(readPendingVerdicts());
    const onStorage = (event: StorageEvent) => {
      if (
        !event.key ||
        event.key.startsWith('tela-offline-v2:') ||
        event.key === 'tela-offline-pending-verdicts-v1'
      ) {
        refreshPending();
      }
    };
    window.addEventListener(OFFLINE_PENDING_EVENT, refreshPending);
    window.addEventListener('storage', onStorage);
    return () => {
      window.removeEventListener(OFFLINE_PENDING_EVENT, refreshPending);
      window.removeEventListener('storage', onStorage);
    };
  }, []);

  const queue = queueRes.data ?? [];
  const selected = detailRes.data ?? queue.find((record) => record.id === selectedId) ?? null;
  const vlm = vlmResult ?? (selected ? extractVlm(selected) : null);
  const offlineReadOnly = !online || cacheMeta.fromCache;

  const submitVerdict = async (nextVerdict?: ReviewVerdict) => {
    if (!selected) return;
    const chosen = nextVerdict ?? verdict;
    setVerdict(chosen);
    const payload = {
      expected_version: selected.expected_version,
      verdict: chosen,
      subject_type: selected.subject_type,
      subject_id: selected.subject_id,
      gate: selected.gate,
      reason_code: reasonCode.trim() || null,
      tags: parseCommaList(tagsInput),
      notes: notes.trim() || null,
      reviewer: reviewer.trim() || 'web-ui',
      agent_name: 'web-ui',
    };
    if (offlineReadOnly) {
      const tokenFp = currentTokenFingerprint();
      if (!tokenFp) {
        pushNotice('未設定 API token：離線暫存需要 token 隔離，請先在設定頁輸入 token。');
        return;
      }
      const entry: PendingVerdict = {
        id: newPendingVerdictId(),
        review_id: selected.id,
        verdict: chosen,
        payload,
        idempotency_key: newOfflineIdempotencyKey(selected.id),
        created_at: new Date().toISOString(),
        token_fp: tokenFp,
        status: 'pending',
        error: null,
      };
      const next = [...readPendingVerdicts(), entry];
      setPendingVerdicts(next);
      writePendingVerdicts(next);
      pushNotice(`離線唯讀：${selected.id} → ${chosen} 已暫存待同步（共 ${next.length} 筆，恢復連線後可同步）`);
      return;
    }
    const result = await verdictAction.run(() => api.submitVerdict(selected.id, payload));
    if (result) {
      pushNotice(`已送出判定：${result.id} → ${chosen}（status=${result.status}）`);
      verdictAction.clearError();
      queueRes.reload();
      detailRes.reload();
    }
  };

  const syncPendingVerdicts = async () => {
    const currentEntries = readPendingVerdicts();
    if (currentEntries.length === 0) {
      setPendingVerdicts([]);
      return;
    }
    if (!online) {
      pushNotice('目前離線：待同步判定需恢復連線後才能同步。');
      return;
    }
    const tokenFp = currentTokenFingerprint();
    if (!tokenFp) {
      pushNotice('未設定 API token：拒絕同步待同步判定（避免以錯誤身分重放）。');
      return;
    }
    const mismatched = currentEntries.filter((entry) => entry.token_fp !== tokenFp);
    if (mismatched.length > 0) {
      pushNotice(`token 已變更（${mismatched.length} 筆待同步判定屬於其他 token）：已拒絕同步，請清除後重新操作。`);
      setPendingVerdicts(readPendingVerdicts());
      return;
    }
    setSyncingPending(true);
    let synced = 0;
    let failed = 0;
    // Iterate over the fresh snapshot but remove/update each entry from storage
    // so entries added by another tab during sync are not overwritten.
    for (const entry of currentEntries) {
      try {
        await api.submitVerdict(entry.review_id, entry.payload, entry.idempotency_key);
        removePendingVerdict(entry.id);
        synced += 1;
      } catch (err) {
        failed += 1;
        const message = err instanceof Error ? err.message : String(err);
        updatePendingVerdict(entry.id, { status: 'failed', error: message });
      }
      setPendingVerdicts(readPendingVerdicts());
    }
    setSyncingPending(false);
    pushNotice(
      `待同步判定：成功 ${synced} 筆${failed > 0 ? `，失敗 ${failed} 筆（保留待同步，可檢查 409 版本衝突或丟棄）` : ''}`,
    );
    queueRes.reload();
    detailRes.reload();
  };

  const discardPendingVerdict = (entry: PendingVerdict) => {
    removePendingVerdict(entry.id);
    setPendingVerdicts(readPendingVerdicts());
    pushNotice(`已丟棄待同步判定：${entry.review_id} → ${entry.verdict}`);
  };

  const runVlmReview = async () => {
    if (!selected) return;
    if (selected.subject_type !== 'render') {
      pushNotice('VLM 影子預審只支援 render 主體（POST /renders/{id}/vlm-review）');
      return;
    }
    const result = await vlmAction.run(() => api.vlmReview(selected.subject_id, {}));
    if (result) {
      setVlmResult(result);
      pushNotice(`VLM 影子預審完成：${result.provider}/${result.model}，建議 ${result.suggested_verdict ?? '—'}（shadow=${String(result.shadow)}）`);
      queueRes.reload();
      detailRes.reload();
    }
  };

  const loadAudit = () => {
    const id = auditEpisodeId.trim();
    if (!id) {
      pushNotice('請輸入 episode_id');
      return;
    }
    if (auditTarget === id) auditRes.reload();
    else setAuditTarget(id);
  };

  const gateRows: GateRow[] = auditRes.data
    ? (Object.keys(auditRes.data.gates) as ReviewGate[]).map((gate) => ({
        gate,
        ...auditRes.data!.gates[gate],
      }))
    : [];

  const gateColumns: Column<GateRow>[] = [
    { key: 'gate', header: 'gate', render: (row) => <Badge tone="neutral">{row.gate}</Badge> },
    { key: 'total', header: 'total', align: 'right', render: (row) => <span className="mono">{row.total}</span> },
    { key: 'pending', header: 'pending', align: 'right', render: (row) => <span className="mono">{row.by_status.pending ?? 0}</span> },
    { key: 'decided', header: 'decided', align: 'right', render: (row) => <span className="mono">{row.by_status.decided ?? 0}</span> },
    {
      key: 'verdicts',
      header: 'verdicts（authoritative）',
      render: (row) => (
        <span className="mono small">
          pass {row.verdicts.pass ?? 0} · fail {row.verdicts.fail ?? 0} · unsure {row.verdicts.unsure ?? 0}
        </span>
      ),
    },
    {
      key: 'shadow',
      header: 'shadow suggestions',
      render: (row) => (
        <span className="mono small">
          pass {row.shadow_suggestions.pass ?? 0} · fail {row.shadow_suggestions.fail ?? 0} · unsure {row.shadow_suggestions.unsure ?? 0}
        </span>
      ),
    },
  ];

  return (
    <div className="page">
      <PageHeader
        index={7}
        title="審核中心（Live）"
        subtitle="GET /reviews/queue、GET /reviews/{id}、POST /reviews/{id}/verdict（必帶 Idempotency-Key）、POST /renders/{id}/vlm-review、GET /episodes/{ep}/audit-report。"
        actions={
          <>
            <button type="button" className="btn" onClick={queueRes.reload} disabled={queueRes.loading}>
              {queueRes.loading ? '載入中…' : '重新整理佇列'}
            </button>
            <button type="button" className="btn" onClick={() => onNavigate('episode')}>
              集數詳情 →
            </button>
            <button type="button" className="btn" onClick={() => onNavigate('prompts')}>
              提示詞工坊 →
            </button>
          </>
        }
      />
      <NoticeBar notice={notice} />
      {!online && (
        <InfoNote tone="warn">
          離線模式（唯讀）：顯示上次快取的審核佇列（{cacheMeta.savedAt ? `快取時間 ${formatTimestamp(cacheMeta.savedAt)}` : '尚未有快取'}）；此時送出判定只會暫存到 localStorage 待同步，不會送往後端。
        </InfoNote>
      )}
      {online && cacheMeta.fromCache && (
        <InfoNote tone="warn">
          後端暫時無法連線（或逾時）：目前顯示 {cacheMeta.savedAt ? formatTimestamp(cacheMeta.savedAt) : '—'} 的快取審核佇列（唯讀待同步）；恢復後請重新整理。
        </InfoNote>
      )}

      {pendingVerdicts.length > 0 && (
        <Panel
          title={`離線待同步判定（${pendingVerdicts.length} 筆；localStorage）`}
          subtitle="離線時送出的判定只存本機（含 Idempotency-Key；不寫後端）；恢復連線後按「同步待同步判定」逐筆重送，409 版本衝突會保留並顯示錯誤；可逐筆丟棄。待同步佇列依 token 指紋隔離（localStorage 與 SW 快取不跨 token）。"
          actions={
            <div className="inline-btns">
              <Badge tone={online ? 'warn' : 'danger'} dot>
                {online ? '待同步' : '離線待同步'}
              </Badge>
              <button
                type="button"
                className="btn btn-sm btn-primary"
                onClick={() => void syncPendingVerdicts()}
                disabled={!online || syncingPending}
              >
                {syncingPending ? '同步中…' : '同步待同步判定'}
              </button>
            </div>
          }
        >
          <div className="stack">
            {pendingVerdicts.map((entry) => (
              <div className="offline-pending-row" key={entry.id}>
                <div>
                  <div className="cell-strong mono">
                    {entry.review_id} → {entry.verdict}
                  </div>
                  <div className="cell-sub mono small">
                    {entry.created_at} · status {entry.status} · key {entry.idempotency_key} · token_fp {entry.token_fp}
                  </div>
                  {entry.error && <div className="cell-sub text-danger">上次同步失敗：{entry.error}</div>}
                </div>
                <div className="inline-btns">
                  <Badge tone={entry.status === 'failed' ? 'danger' : 'warn'}>
                    {entry.status === 'failed' ? '同步失敗（保留）' : '待同步'}
                  </Badge>
                  <button
                    type="button"
                    className="btn btn-sm"
                    onClick={() => discardPendingVerdict(entry)}
                    disabled={syncingPending}
                  >
                    丟棄
                  </button>
                </div>
              </div>
            ))}
          </div>
        </Panel>
      )}

      <div className="stat-grid stat-grid-4">
        <StatTile label="佇列項目" value={queue.length} hint={`status=${statusFilter}${gateFilter ? ` · gate=${gateFilter}` : ''}${subjectFilter ? ` · ${subjectFilter}` : ''}`} tone="info" icon="≡" />
        <StatTile label="待審" value={statusFilter === 'pending' ? queue.length : '—'} hint="預設 GET /reviews/queue 只列 pending" tone={queue.length > 0 ? 'warn' : 'ok'} icon="◷" />
        <StatTile
          label="目前主體"
          value={selected?.gate ?? '—'}
          hint={selected ? `${selected.subject_type} · ${selected.subject_id} · v${selected.expected_version}` : '尚未選取'}
          tone="p0mvp"
          icon="◎"
        />
        <StatTile
          label="VLM 影子預審"
          value={vlm ? vlm.suggested_verdict ?? '—' : '無'}
          hint="影子模式只記錄建議，不自動放行"
          tone="shadow"
          icon="◌"
        />
      </div>

      <div className="grid-2 grid-aside">
        <Panel
          title={`待審佇列（GET /reviews/queue）${offlineReadOnly ? '［離線快取／唯讀待同步］' : ''}`}
          subtitle="多型主體 prompt／render／cut；status／gate／subject_type 可篩選；離線時載入 localStorage 快取並標示唯讀待同步。"
          actions={
            <button type="button" className="btn btn-sm" onClick={queueRes.reload} disabled={queueRes.loading}>
              重新整理
            </button>
          }
        >
          <div className="live-form-grid live-form-3">
            <label className="live-form-field">
              <span>status</span>
              <select className="input" value={statusFilter} onChange={(e) => setStatusFilter(e.target.value as ReviewStatus)}>
                {STATUSES.map((status) => (
                  <option key={status} value={status}>
                    {status}
                  </option>
                ))}
              </select>
            </label>
            <label className="live-form-field">
              <span>gate</span>
              <select className="input" value={gateFilter} onChange={(e) => setGateFilter(e.target.value as '' | ReviewGate)}>
                <option value="">全部</option>
                {GATES.map((gate) => (
                  <option key={gate} value={gate}>
                    {gate}
                  </option>
                ))}
              </select>
            </label>
            <label className="live-form-field">
              <span>subject_type</span>
              <select className="input" value={subjectFilter} onChange={(e) => setSubjectFilter(e.target.value as '' | SubjectType)}>
                <option value="">全部</option>
                {SUBJECTS.map((subject) => (
                  <option key={subject} value={subject}>
                    {subject}
                  </option>
                ))}
              </select>
            </label>
          </div>

          {queueRes.error && <ErrorBlock error={queueRes.error} onRetry={queueRes.reload} title="讀取審核佇列失敗" />}
          {queueRes.loading && !queueRes.data && <LoadingBlock label="讀取審核佇列中…" />}
          {queueRes.data && queue.length === 0 && (
            <EmptyState icon="✓" title={`沒有 ${statusFilter} 狀態的審核項目`} description="可切換 status 或 gate 篩選。" />
          )}
          {queue.length > 0 && (
            <div className="queue-cards">
              {queue.map((record) => (
                <button
                  type="button"
                  key={record.id}
                  className={`queue-card ${record.id === selectedId ? 'is-active' : ''}`}
                  onClick={() => setSelectedId(record.id)}
                  aria-pressed={record.id === selectedId}
                >
                  <div className="queue-card-top">
                    <span className={`gate-chip gate-${record.gate.toLowerCase()}`}>{record.gate}</span>
                    <span className="mono cell-sub">{record.id}</span>
                    <StateBadge state={displayState(record)} />
                  </div>
                  <div className="queue-card-title">
                    {record.subject_type} · {record.subject_id}
                  </div>
                  <div className="queue-card-meta">
                    <span>expected_version v{record.expected_version}</span>
                    <span className="mono">{record.mode}</span>
                  </div>
                  <div className="queue-card-gates">
                    {record.authoritative ? <Badge tone="p0mvp">authoritative</Badge> : <Badge tone="shadow">shadow</Badge>}
                    {record.verdict && <Badge tone="neutral">verdict {record.verdict}</Badge>}
                    {record.tags.slice(0, 2).map((tag) => (
                      <Badge key={tag} tone="warn">
                        {tag}
                      </Badge>
                    ))}
                  </div>
                </button>
              ))}
            </div>
          )}
        </Panel>

        <div className="stack">
          {selected ? (
            <>
              <Panel
                title={`${selected.subject_type} · ${selected.subject_id}`}
                subtitle={`review ${selected.id} · expected_version ${selected.expected_version} · gate ${selected.gate} · status ${selected.status}`}
                actions={
                  <div className="inline-tags">
                    <StateBadge state={displayState(selected)} />
                    <Badge tone={selected.authoritative ? 'p0mvp' : 'shadow'}>{selected.authoritative ? 'authoritative' : 'shadow'}</Badge>
                  </div>
                }
              >
                {detailRes.loading && !detailRes.data && <LoadingBlock label="讀取審核明細…" />}
                {detailRes.error && <ErrorBlock error={detailRes.error} onRetry={detailRes.reload} title="讀取審核明細失敗" />}
                <div className="kv-grid">
                  <div className="kv">
                    <span className="kv-key">mode / authoritative</span>
                    <span className="kv-val mono">
                      {selected.mode} · {String(selected.authoritative)}
                    </span>
                  </div>
                  <div className="kv">
                    <span className="kv-key">verdict / reason_code</span>
                    <span className="kv-val mono">
                      {selected.verdict ?? '—'} · {selected.reason_code ?? '—'}
                    </span>
                  </div>
                  <div className="kv">
                    <span className="kv-key">reviewer / agent / model</span>
                    <span className="kv-val small">
                      {selected.reviewer ?? '—'} · {selected.agent_name ?? '—'} · {selected.model_name ?? '—'}
                    </span>
                  </div>
                  <div className="kv">
                    <span className="kv-key">confidence</span>
                    <span className="kv-val mono">{selected.confidence ?? '—'}</span>
                  </div>
                  <div className="kv">
                    <span className="kv-key">series_id / supersedes</span>
                    <span className="kv-val mono small">
                      {selected.series_id ?? '—'} · {selected.supersedes_id ?? '—'}
                    </span>
                  </div>
                  <div className="kv">
                    <span className="kv-key">contact sheet</span>
                    <span className="kv-val">
                      {selected.contact_sheet_url ? (
                        <a href={selected.contact_sheet_url} target="_blank" rel="noreferrer">
                          {truncateText(selected.contact_sheet_url, 60)}
                        </a>
                      ) : (
                        <span className="muted">後端未提供 contact_sheet_url</span>
                      )}
                    </span>
                  </div>
                  <div className="kv">
                    <span className="kv-key">created / updated</span>
                    <span className="kv-val mono small">
                      {formatTimestamp(selected.created_at)} · {formatTimestamp(selected.updated_at)}
                    </span>
                  </div>
                </div>
                {selected.tags.length > 0 && (
                  <div className="inline-tags">
                    {selected.tags.map((tag) => (
                      <Badge key={tag} tone="warn">
                        {tag}
                      </Badge>
                    ))}
                  </div>
                )}
                {selected.notes && <div className="cell-sub">notes：{selected.notes}</div>}
                <ActionRow>
                  <button type="button" className="btn btn-sm" onClick={detailRes.reload} disabled={detailRes.loading}>
                    GET /reviews/{selected.id}
                  </button>
                  <button type="button" className="btn btn-sm" onClick={() => onNavigate('episode')}>
                    集數詳情 →
                  </button>
                </ActionRow>
              </Panel>

              <Panel
                title="送出判定（POST /reviews/{id}/verdict）"
                subtitle="必帶 Idempotency-Key、expected_version；Q2 authoritative 判定必須人類；自審（同 agent／模型家族）回 403；版本不符回 409。"
              >
                <div className="live-form-grid">
                  <label className="live-form-field">
                    <span>verdict</span>
                    <select className="input" value={verdict} onChange={(e) => setVerdict(e.target.value as ReviewVerdict)}>
                      {VERDICTS.map((item) => (
                        <option key={item} value={item}>
                          {item}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="live-form-field">
                    <span>reason_code</span>
                    <input className="input" value={reasonCode} onChange={(e) => setReasonCode(e.target.value)} placeholder="例如 character_look_mismatch" />
                  </label>
                  <label className="live-form-field">
                    <span>tags（逗號分隔）</span>
                    <input className="input" value={tagsInput} onChange={(e) => setTagsInput(e.target.value)} />
                  </label>
                  <label className="live-form-field">
                    <span>reviewer（送出者名稱）</span>
                    <input className="input" value={reviewer} onChange={(e) => setReviewer(e.target.value)} />
                  </label>
                  <label className="live-form-field live-form-wide">
                    <span>notes</span>
                    <textarea className="editor-area" rows={2} value={notes} onChange={(e) => setNotes(e.target.value)} />
                  </label>
                </div>
                <ActionRow>
                  <button type="button" className="btn btn-primary" onClick={() => submitVerdict('pass')} disabled={verdictAction.pending}>
                    pass 通過
                  </button>
                  <button type="button" className="btn btn-danger" onClick={() => submitVerdict('fail')} disabled={verdictAction.pending}>
                    fail 退回
                  </button>
                  <button type="button" className="btn" onClick={() => submitVerdict('unsure')} disabled={verdictAction.pending}>
                    unsure
                  </button>
                  <button type="button" className="btn" onClick={() => submitVerdict('pass-flagged')} disabled={verdictAction.pending}>
                    pass-flagged
                  </button>
                </ActionRow>
                {verdictAction.pending && <LoadingBlock label="送出判定中…" />}
                {verdictAction.error && <ErrorBlock error={verdictAction.error} title="送出判定失敗" />}
                <InfoNote tone="info">
                  送出會帶 subject_type／subject_id／gate 與 expected_version={selected.expected_version}；idempotency key 自動產生。若審核已被其他操作更新或主體版本變動，後端回 409 stale_version／already_decided。
                </InfoNote>
                {offlineReadOnly && (
                  <InfoNote tone="warn">
                    離線唯讀／待同步：目前按判定按鈕只會暫存到 localStorage 待同步佇列，不呼叫 POST /reviews/&#123;id&#125;/verdict；恢復連線後在上方「離線待同步判定」面板同步。
                  </InfoNote>
                )}
              </Panel>

              <Panel
                title="VLM 影子預審（POST /renders/{id}/vlm-review）"
                subtitle="只支援 render 主體；影子模式只記錄建議、不自動放行；若後端未注入 vlm_runner 會回 503 vlm_unavailable。"
                actions={<Badge tone="shadow">shadow</Badge>}
              >
                <ActionRow>
                  <button
                    type="button"
                    className="btn btn-sm btn-primary"
                    onClick={runVlmReview}
                    disabled={vlmAction.pending || selected.subject_type !== 'render'}
                  >
                    {vlmAction.pending ? 'VLM 預審中…' : `POST /renders/${selected.subject_id}/vlm-review`}
                  </button>
                  {selected.subject_type !== 'render' && <span className="muted small">此主體為 {selected.subject_type}，不適用 VLM 預審</span>}
                </ActionRow>
                {vlmAction.error && <ErrorBlock error={vlmAction.error} title="VLM 影子預審失敗" />}
                {vlm ? (
                  <>
                    <div className="kv-grid">
                      <div className="kv">
                        <span className="kv-key">provider / model</span>
                        <span className="kv-val">
                          {vlm.provider} · <span className="mono">{vlm.model}</span>
                        </span>
                      </div>
                      <div className="kv">
                        <span className="kv-key">request_id</span>
                        <span className="kv-val mono">{vlm.request_id}</span>
                      </div>
                      <div className="kv">
                        <span className="kv-key">建議 verdict</span>
                        <span className="kv-val">
                          <StateBadge state={vlm.suggested_verdict === 'pass-flagged' ? 'pass-flagged' : vlm.suggested_verdict ?? 'pending'} />{' '}
                          <Badge tone="shadow">僅建議</Badge>
                        </span>
                      </div>
                      <div className="kv">
                        <span className="kv-key">confidence / shadow</span>
                        <span className="kv-val mono">
                          {vlm.confidence ?? '—'} · {String(vlm.shadow)}
                        </span>
                      </div>
                    </div>
                    {vlm.summary && <div className="cell-sub">{vlm.summary}</div>}
                    <table className="table table-dense">
                      <thead>
                        <tr>
                          <th>check</th>
                          <th>verdict</th>
                          <th>reason / reason_code</th>
                          <th>timecode</th>
                          <th>confidence</th>
                        </tr>
                      </thead>
                      <tbody>
                        {vlm.checks.map((check, index) => (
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
                  </>
                ) : (
                  <EmptyState icon="◌" title="此審核紀錄尚無 VLM 影子預審證據" description="可按上方按鈕觸發（需 render 主體與後端已注入 vlm_runner）。" />
                )}
              </Panel>

              <Panel title="Evidence JSON（後端 evidence 欄位）" subtitle="完整保留後端審核證據（shadow 結果、request、來源等）。">
                <pre className="code-block">{prettyJson(selected.evidence)}</pre>
              </Panel>
            </>
          ) : (
            <Panel title="審核明細" subtitle="從左側佇列選擇一筆審核。">
              <EmptyState icon="✓" title="尚未選取審核項目" description="切換篩選條件或重新整理佇列。" />
            </Panel>
          )}
        </div>
      </div>

      <Panel
        title="集數審計報告（GET /episodes/{ep}/audit-report）"
        subtitle="彙整該集各 gate 的審核數與判定、pending 清單與 Q3 交付阻擋狀態。"
        actions={
          <div className="inline-btns">
            <input
              className="input live-inline-input"
              value={auditEpisodeId}
              onChange={(e) => setAuditEpisodeId(e.target.value)}
              placeholder="episode_id"
              aria-label="audit episode id"
            />
            <button type="button" className="btn btn-sm btn-primary" onClick={loadAudit} disabled={auditRes.loading}>
              {auditRes.loading ? '載入中…' : '載入審計報告'}
            </button>
            <button type="button" className="btn btn-sm" onClick={auditRes.reload} disabled={!auditTarget || auditRes.loading}>
              重新整理
            </button>
          </div>
        }
      >
        {!auditTarget && (
          <EmptyState icon="≡" title="尚未載入審計報告" description="輸入 episode_id 後按「載入審計報告」。" />
        )}
        {auditRes.error && <ErrorBlock error={auditRes.error} onRetry={auditRes.reload} title="讀取審計報告失敗" />}
        {auditRes.loading && !auditRes.data && <LoadingBlock label="讀取審計報告中…" />}
        {auditRes.data && (
          <>
            <div className="kv-grid">
              <div className="kv">
                <span className="kv-key">episode / status</span>
                <span className="kv-val mono">
                  {auditRes.data.episode_id} · {auditRes.data.episode_status ?? '—'}
                </span>
              </div>
              <div className="kv">
                <span className="kv-key">total_reviews</span>
                <span className="kv-val mono">{auditRes.data.total_reviews}</span>
              </div>
              <div className="kv">
                <span className="kv-key">pending_review_ids</span>
                <span className="kv-val mono small">
                  {auditRes.data.pending_review_ids.length > 0 ? auditRes.data.pending_review_ids.join('、') : '—'}
                </span>
              </div>
              <div className="kv">
                <span className="kv-key">Q3 / delivery_blocked</span>
                <span className="kv-val">
                  <Badge tone={auditRes.data.q3.approved ? 'ok' : 'warn'}>{auditRes.data.q3.approved ? 'approved' : '未通過'}</Badge>{' '}
                  <span className="mono small">{String(auditRes.data.q3.delivery_blocked)}</span>
                </span>
              </div>
              <div className="kv">
                <span className="kv-key">by_status</span>
                <span className="kv-val mono small">
                  pending {auditRes.data.by_status.pending ?? 0} · decided {auditRes.data.by_status.decided ?? 0} · shadow {auditRes.data.by_status.shadow ?? 0} · superseded {auditRes.data.by_status.superseded ?? 0}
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
                <h3 className="section-title">Reviews（{auditRes.data.reviews.length}）</h3>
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
                    {auditRes.data.reviews.map((record) => (
                      <tr key={record.id} className="row-clickable" onClick={() => setSelectedId(record.id)}>
                        <td className="mono small">{record.id}</td>
                        <td className="mono small">
                          {record.subject_type} · {record.subject_id} v{record.expected_version}
                        </td>
                        <td>{record.gate}</td>
                        <td>
                          <StateBadge state={record.status} />
                        </td>
                        <td className="small">{record.mode}</td>
                        <td>{record.verdict ? <StateBadge state={record.verdict === 'pass-flagged' ? 'pass-flagged' : record.verdict} /> : '—'}</td>
                        <td className="small">{record.reviewer ?? record.agent_name ?? '—'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </>
            )}
          </>
        )}
      </Panel>

      <Panel title="審核關卡與影子期規則" subtitle="Q0 擋渲染；Q1／Q1a 不擋；Q2 影子期 100% 人工複審；Q3 只擋交付。">
        <ul className="plain-list">
          <li><Badge tone="p0mvp">Q0</Badge> 提示詞閘門（擋渲染）：來源憑證、結構校驗、時間軸到 12.25 秒。</li>
          <li><Badge tone="info">Q1 / Q1a</Badge> 技術與音訊技術檢查（不擋渲染）。</li>
          <li><Badge tone="shadow">Q2</Badge> 內容審核：VLM 影子預審只記錄建議，不自動放行。</li>
          <li><Badge tone="warn">Q3</Badge> 成片審核：只擋交付，綁 cut 版本。</li>
        </ul>
        <InfoNote tone="warn">
          同一 agent／模型家族不得審自己寫的提示詞或生成的版本（後端回 403）；審核 token 需 review scope。影音預覽／contact sheet 圖檔端點（/assets）尚未提供，目前只顯示 URL。
        </InfoNote>
      </Panel>
    </div>
  );
}
