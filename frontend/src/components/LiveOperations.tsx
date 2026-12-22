import { useState } from 'react';
import {
  ActionRow,
  Badge,
  EmptyState,
  InfoNote,
  Panel,
  Progress,
  StatTile,
  Table,
  type Column,
} from './ui';
import { ErrorBlock, LoadingBlock } from './LiveStates';
import { JsonBlock, Kv } from './LiveHelpers';
import { api, describeApiError } from '../lib/api';
import type {
  BackupsStatusOut,
  CScanStatusOut,
  GpuLeaseOut,
  GpuLeasesResponse,
  GpuMetricOut,
  GpuMetricsOut,
  OpsRunOut,
  OpsRunsResponse,
  SystemDiskOut,
  SystemPrincipalOut,
} from '../lib/backendTypes';
import { formatBytes, formatEpochSeconds, formatTimestamp, prettyJson } from '../lib/format';
import { useAction, useLiveResource, type LiveResource } from '../lib/useLive';

export interface LiveOperationsState {
  enabled: boolean;
  disk: LiveResource<SystemDiskOut>;
  cscan: LiveResource<CScanStatusOut>;
  backups: LiveResource<BackupsStatusOut>;
  leases: LiveResource<GpuLeasesResponse>;
  gpu: LiveResource<GpuMetricsOut>;
  principal: LiveResource<SystemPrincipalOut>;
  opsRuns: LiveResource<OpsRunsResponse>;
  isAdmin: boolean;
  reloadAll: () => void;
}

/**
 * Operations（唯讀）：GET /system/disk、/system/c-scan、/system/backups、/gpu/leases、/system/gpu。
 * 沒有資料時誠實顯示 unknown／尚未執行，不偽造掃描結果或 GPU 讀數。
 */
export function useLiveOperations(enabled = true): LiveOperationsState {
  const disk = useLiveResource(() => api.systemDisk(), [], enabled);
  const cscan = useLiveResource(() => api.systemCScan(), [], enabled);
  const backups = useLiveResource(() => api.systemBackups(), [], enabled);
  const leases = useLiveResource(() => api.listGpuLeases({ limit: 100 }), [], enabled);
  const gpu = useLiveResource(() => api.systemGpu(), [], enabled);
  const principal = useLiveResource(() => api.systemPrincipal(), [], enabled);
  const isAdmin = Boolean(principal.data?.admin);
  const opsRuns = useLiveResource(
    () => api.listOpsRuns({ limit: 20 }),
    [],
    enabled && isAdmin,
  );
  return {
    enabled,
    disk,
    cscan,
    backups,
    leases,
    gpu,
    principal,
    opsRuns,
    isAdmin,
    reloadAll: () => {
      disk.reload();
      cscan.reload();
      backups.reload();
      leases.reload();
      gpu.reload();
      principal.reload();
      opsRuns.reload();
    },
  };
}

function useOpsTrigger(ops: LiveOperationsState) {
  const [pending, setPending] = useState<'c_scan' | 'backup' | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<Error | null>(null);
  const run = async (kind: 'c_scan' | 'backup', verifyOnly = false) => {
    if (!ops.isAdmin) return;
    setPending(kind);
    setNotice(null);
    setError(null);
    try {
      const result =
        kind === 'c_scan'
          ? await api.runCScan({})
          : await api.runBackup({ force: false, verify_only: verifyOnly });
      setNotice(
        `已送出 ${result.kind}：${result.run_id}（status ${result.status}，action ${result.action ?? '—'}）；回執列於下方 Ops 執行紀錄。`,
      );
      ops.opsRuns.reload();
      if (kind === 'c_scan') ops.cscan.reload();
      else ops.backups.reload();
    } catch (err) {
      setError(err instanceof Error ? err : new Error(String(err)));
    } finally {
      setPending(null);
    }
  };
  return { pending, notice, error, run };
}

function TriggerFeedback({ state }: { state: ReturnType<typeof useOpsTrigger> }) {
  const info = state.error ? describeApiError(state.error) : null;
  return (
    <>
      {state.notice && <InfoNote tone="info">{state.notice}</InfoNote>}
      {info && (
        <InfoNote tone="danger">
          {info.title}
          {info.message ? ` — ${info.message}` : ''}
        </InfoNote>
      )}
    </>
  );
}

function loadingOrError(state: { loading: boolean; error: Error | null; data: unknown }, retry: () => void, title: string, label: string) {
  if (state.loading && !state.data) return <LoadingBlock label={label} />;
  if (state.error) return <ErrorBlock error={state.error} onRetry={retry} title={title} />;
  return null;
}

export function LiveOpsStatGrid({ ops }: { ops: LiveOperationsState }) {
  const disk = ops.disk.data;
  const cscan = ops.cscan.data;
  const backups = ops.backups.data;
  const leases = ops.leases.data;
  const gpu = ops.gpu.data;
  const firstGpu = gpu?.gpus[0];
  const gpuAvailable = Boolean(gpu && gpu.status === 'available' && firstGpu);
  return (
    <div className="stat-grid stat-grid-5">
      <StatTile
        label="磁碟空間（GET /system/disk）"
        value={disk ? `${formatBytes(disk.free_bytes)} free` : ops.disk.error ? 'unknown' : '…'}
        hint={
          disk
            ? `${disk.path} · ${disk.percent_used}% used · ${disk.low_space ? '低於門檻' : '空間足夠'}`
            : ops.disk.error
              ? `查詢失敗：${describeApiError(ops.disk.error).title}`
              : '載入中…'
        }
        tone={disk ? (disk.low_space ? 'danger' : 'ok') : ops.disk.error ? 'warn' : 'muted'}
        icon="◈"
      />
      <StatTile
        label="C: 掃描 baseline（GET /system/c-scan）"
        value={cscan ? cscan.status : ops.cscan.error ? 'unknown' : '…'}
        hint={
          cscan
            ? cscan.status === 'unknown'
              ? '尚無 baseline／尚未執行（後端不主動掃描）'
              : `allowlist ${cscan.allowlist.length} 項 · scan_executed=${String(cscan.scan_executed)}`
            : ops.cscan.error
              ? `查詢失敗：${describeApiError(ops.cscan.error).title}`
              : '載入中…'
        }
        tone={cscan ? (cscan.status === 'available' ? 'ok' : cscan.status === 'invalid' ? 'danger' : 'warn') : ops.cscan.error ? 'warn' : 'muted'}
        icon="⛨"
      />
      <StatTile
        label="備份（GET /system/backups）"
        value={backups ? (backups.count > 0 ? `${backups.count} 份` : 'none') : ops.backups.error ? 'unknown' : '…'}
        hint={backups ? `status ${backups.status} · 最新 ${backups.backups[0]?.name ?? '—'}` : ops.backups.error ? '查詢失敗' : '載入中…'}
        tone={backups ? (backups.count > 0 ? 'ok' : 'warn') : ops.backups.error ? 'warn' : 'muted'}
        icon="⛁"
      />
      <StatTile
        label="GPU 租約（GET /gpu/leases）"
        value={leases ? `${leases.active_count} active` : ops.leases.error ? 'unknown' : '…'}
        hint={leases ? `total ${leases.total} · expired ${leases.counts.expired} · released ${leases.counts.released}` : ops.leases.error ? '查詢失敗' : '載入中…'}
        tone={leases ? (leases.active_count > 0 ? 'info' : 'ok') : ops.leases.error ? 'warn' : 'muted'}
        icon="▶"
      />
      <StatTile
        label="GPU 即時指標（GET /system/gpu）"
        value={
          gpu
            ? gpuAvailable
              ? `${firstGpu?.utilization_percent ?? '—'}%`
              : 'unknown'
            : ops.gpu.error
              ? 'unknown'
              : '…'
        }
        hint={
          gpu
            ? gpuAvailable
              ? `${firstGpu?.name ?? 'GPU'} · ${firstGpu?.memory_used_mb ?? '—'}/${firstGpu?.memory_total_mb ?? '—'} MB · ${firstGpu?.temperature_c ?? '—'}°C${gpu.count > 1 ? ` · +${gpu.count - 1} 卡` : ''}`
              : `status ${gpu.status}${gpu.reason ? ` · ${gpu.reason}` : ''}（不偽造讀數）`
            : ops.gpu.error
              ? `查詢失敗：${describeApiError(ops.gpu.error).title}`
              : '載入中…'
        }
        tone={gpu ? (gpuAvailable ? 'info' : 'warn') : ops.gpu.error ? 'warn' : 'muted'}
        icon="◉"
      />
    </div>
  );
}

export function LiveDiskPanel({ ops }: { ops: LiveOperationsState }) {
  const { disk } = ops;
  const data = disk.data;
  return (
    <Panel
      title="磁碟用量（GET /system/disk；唯讀）"
      subtitle="回傳 data_root 路徑、drive、total／used／free bytes、percent_used、min_free_bytes 與 low_space；後端只檢查，不清理檔案。"
      actions={
        <button type="button" className="btn btn-sm" onClick={disk.reload} disabled={disk.loading}>
          {disk.loading ? '載入中…' : '重新整理'}
        </button>
      }
    >
      {loadingOrError(disk, disk.reload, '讀取磁碟用量失敗', '讀取磁碟用量中…')}
      {!data && !disk.loading && !disk.error && <InfoNote tone="warn">磁碟用量 unknown：尚無回應資料。</InfoNote>}
      {data && (
        <>
          <div className="kv-grid">
            <Kv k="data_root（path）" v={data.path} mono />
            <Kv k="drive" v={data.drive} mono />
            <Kv k="total" v={`${data.total_bytes} B（${formatBytes(data.total_bytes)}）`} mono />
            <Kv k="used" v={`${data.used_bytes} B（${formatBytes(data.used_bytes)}）`} mono />
            <Kv k="free" v={`${data.free_bytes} B（${formatBytes(data.free_bytes)}）`} mono />
            <Kv k="min_free_bytes" v={`${data.min_free_bytes} B（${formatBytes(data.min_free_bytes)}）`} mono />
            <Kv k="low_space" v={data.low_space ? 'true（低於門檻）' : 'false'} tone={data.low_space ? 'danger' : 'ok'} />
            <Kv k="read_only" v={String(data.read_only)} mono />
            <Kv k="checked_at" v={formatTimestamp(data.checked_at)} mono />
          </div>
          <Progress
            value={data.percent_used}
            tone={data.low_space ? 'danger' : data.percent_used >= 85 ? 'warn' : 'ok'}
            label={`已使用 ${data.percent_used}%（剩 ${formatBytes(data.free_bytes)}）`}
          />
          {data.low_space && (
            <InfoNote tone="danger">
              磁碟剩餘空間低於 min_free_bytes（{formatBytes(data.min_free_bytes)}）：請清理 cache／舊 checkpoint 或調整 TELA_DISK_MIN_FREE_BYTES；後端不會自動刪除素材。
            </InfoNote>
          )}
        </>
      )}
    </Panel>
  );
}

export function LiveCScanPanel({ ops }: { ops: LiveOperationsState }) {
  const { cscan } = ops;
  const data = cscan.data;
  const trigger = useOpsTrigger(ops);
  const statusTone = (status: string): 'ok' | 'warn' | 'danger' | 'muted' =>
    status === 'available' ? 'ok' : status === 'invalid' ? 'danger' : 'muted';
  return (
    <Panel
      title="C: 零寫入掃描 baseline（GET /system/c-scan；唯讀）"
      subtitle="後端只讀 logs／config 下的 baseline JSON 與 allowlist 摘要；不回傳掃描結果時 status=unknown、scan_executed=false。admin 可用 POST /system/c-scan:run 觸發背景掃描（202＋回執）。"
      actions={
        <>
          <button type="button" className="btn btn-sm" onClick={cscan.reload} disabled={cscan.loading}>
            {cscan.loading ? '載入中…' : '重新查詢 baseline'}
          </button>
          {ops.isAdmin && (
            <button
              type="button"
              className="btn btn-sm btn-primary"
              onClick={() => trigger.run('c_scan')}
              disabled={trigger.pending !== null}
            >
              {trigger.pending === 'c_scan' ? '送出中…' : '執行 C: 掃描'}
            </button>
          )}
        </>
      }
    >
      {loadingOrError(cscan, cscan.reload, '讀取 C: 掃描 baseline 失敗', '讀取 C: 掃描 baseline 中…')}
      <TriggerFeedback state={trigger} />
      {!ops.isAdmin && (
        <InfoNote tone="info">
          C: 掃描觸發（POST /system/c-scan:run）與執行回執需要本機 admin token；目前 token 僅能檢視唯讀 baseline 摘要。
        </InfoNote>
      )}
      {!data && !cscan.loading && !cscan.error && (
        <InfoNote tone="warn">C: 掃描狀態 unknown：尚無 baseline 資料或端點未回傳。</InfoNote>
      )}
      {data && (
        <>
          <div className="inline-tags">
            <Badge tone={statusTone(data.status)} dot>
              status：{data.status}
            </Badge>
            <Badge tone="neutral">scan_executed：{String(data.scan_executed)}</Badge>
            <Badge tone="neutral">source：{data.source ?? '—'}</Badge>
            <span className="cell-sub mono">checked_at {formatTimestamp(data.checked_at)}</span>
          </div>
          {data.status === 'unknown' && (
            <InfoNote tone="warn">
              尚未執行／沒有 baseline：後端找不到 baseline 檔案（config/zero-c-scan-baseline.json、logs/zero-c-scan.json、logs/m0-final/…）。這不是「掃描通過」，UI 不顯示 0 新檔。
            </InfoNote>
          )}
          {data.error && <InfoNote tone="danger">baseline 解析錯誤：{data.error}</InfoNote>}
          <div className="kv-grid">
            <Kv k="baseline source" v={data.source ?? '—'} mono />
            <Kv k="allowlist 摘要" v={`${data.allowlist.length} 項`} mono />
            <Kv
              k="latest"
              v={
                data.latest
                  ? `scanned_at ${String(data.latest.scanned_at ?? '—')} · status ${String(data.latest.status ?? '—')} · findings ${String(data.latest.findings_count ?? '—')}`
                  : '—'
              }
              mono
            />
            <Kv
              k="m0_final 摘要"
              v={`present=${String(data.m0_final.present)} · count=${data.m0_final.count} · ${data.m0_final.path}`}
              mono
            />
          </div>
          {data.allowlist.length > 0 ? (
            <div className="cell-sub mono small">
              allowlist：{data.allowlist.slice(0, 11).map((item) => (typeof item === 'string' ? item : prettyJson(item))).join('、')}
              {data.allowlist.length > 11 ? ' …' : ''}
            </div>
          ) : (
            <div className="cell-sub">allowlist 目前為空（無 allowed_paths 摘要）。</div>
          )}
          {data.m0_final.present && data.m0_final.files.length > 0 && (
            <ul className="plain-list">
              {data.m0_final.files.slice(0, 8).map((file) => (
                <li key={file.path}>
                  <span className="mono">{file.path}</span> · {formatBytes(file.size_bytes)} · {formatTimestamp(file.modified_at)}
                </li>
              ))}
            </ul>
          )}
          {data.baseline !== null && data.baseline !== undefined && (
            <details className="result-box">
              <summary className="cell-strong" style={{ cursor: 'pointer' }}>
                baseline JSON（去敏摘要）
              </summary>
              <JsonBlock value={data.baseline} maxHeight={220} />
            </details>
          )}
        </>
      )}
    </Panel>
  );
}

export function LiveBackupsPanel({ ops }: { ops: LiveOperationsState }) {
  const { backups } = ops;
  const data = backups.data;
  const trigger = useOpsTrigger(ops);
  return (
    <Panel
      title="備份狀態（GET /system/backups；唯讀）"
      subtitle="掃描 data_root/logs 下的 *backup*.json manifest 摘要；status=none 表示尚未有備份紀錄（不會偽造）。admin 可用 POST /system/backups:run 觸發備份／還原驗證。"
      actions={
        <>
          <button type="button" className="btn btn-sm" onClick={backups.reload} disabled={backups.loading}>
            {backups.loading ? '載入中…' : '重新整理'}
          </button>
          {ops.isAdmin && (
            <>
              <button
                type="button"
                className="btn btn-sm btn-primary"
                onClick={() => trigger.run('backup', false)}
                disabled={trigger.pending !== null}
              >
                {trigger.pending === 'backup' ? '送出中…' : '執行備份'}
              </button>
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => trigger.run('backup', true)}
                disabled={trigger.pending !== null}
              >
                執行還原驗證
              </button>
            </>
          )}
        </>
      }
    >
      {loadingOrError(backups, backups.reload, '讀取備份狀態失敗', '讀取備份狀態中…')}
      <TriggerFeedback state={trigger} />
      {!ops.isAdmin && (
        <InfoNote tone="info">
          備份／還原驗證觸發（POST /system/backups:run）與執行回執需要本機 admin token；目前 token 僅能檢視唯讀備份摘要。
        </InfoNote>
      )}
      {!data && !backups.loading && !backups.error && <InfoNote tone="warn">備份狀態 unknown。</InfoNote>}
      {data && (
        <>
          <div className="inline-tags">
            <Badge tone={data.count > 0 ? 'ok' : 'warn'} dot>
              status：{data.status}
            </Badge>
            <Badge tone="neutral">count：{data.count}</Badge>
            <span className="cell-sub mono">checked_at {formatTimestamp(data.checked_at)}</span>
          </div>
          {data.count === 0 ? (
            <EmptyState
              icon="⛁"
              title="尚無備份紀錄（none）"
              description="後端在 data_root/logs 找不到 *backup*.json；可由 admin 觸發 POST /system/backups:run 背景備份，UI 不顯示 mock 備份時間。"
            />
          ) : (
            <div className="stack">
              {data.backups.map((item) => (
                <div className="result-box" key={item.path}>
                  <div className="inline-tags">
                    <span className="cell-strong mono">{item.name}</span>
                    <Badge tone="neutral">{formatBytes(item.size_bytes)}</Badge>
                    <span className="cell-sub mono">{formatTimestamp(item.modified_at)}</span>
                  </div>
                  <div className="cell-sub mono small">{item.path}</div>
                  {item.manifest !== null && item.manifest !== undefined && (
                    <details>
                      <summary className="cell-sub" style={{ cursor: 'pointer' }}>
                        manifest（去敏）
                      </summary>
                      <JsonBlock value={item.manifest} maxHeight={160} />
                    </details>
                  )}
                </div>
              ))}
            </div>
          )}
        </>
      )}
    </Panel>
  );
}

export function LiveGpuMetricsPanel({ ops }: { ops: LiveOperationsState }) {
  const { gpu } = ops;
  const data = gpu.data;
  const columns: Column<GpuMetricOut>[] = [
    {
      key: 'gpu',
      header: 'GPU',
      render: (item) => (
        <div>
          <div className="cell-strong mono">#{item.index} {item.name}</div>
          <div className="cell-sub">NVIDIA（nvidia-smi）</div>
        </div>
      ),
    },
    {
      key: 'util',
      header: '利用率',
      render: (item) => (
        <span className="mono">
          {item.utilization_percent === null ? 'N/A' : `${item.utilization_percent}%`}
        </span>
      ),
    },
    {
      key: 'memory',
      header: '顯存（used / total）',
      render: (item) => (
        <div>
          <div className="mono small">
            {item.memory_used_mb === null || item.memory_total_mb === null
              ? 'N/A'
              : `${item.memory_used_mb} / ${item.memory_total_mb} MB`}
          </div>
          {item.memory_used_percent !== null && (
            <Progress
              value={item.memory_used_percent}
              tone={item.memory_used_percent >= 90 ? 'danger' : item.memory_used_percent >= 75 ? 'warn' : 'info'}
              label={`${item.memory_used_percent}%`}
            />
          )}
        </div>
      ),
    },
    {
      key: 'temp',
      header: '溫度',
      render: (item) => (
        <span className="mono">
          {item.temperature_c === null ? 'N/A' : `${item.temperature_c}°C`}
        </span>
      ),
    },
  ];
  const unavailable = Boolean(data && data.status !== 'available');
  return (
    <Panel
      title="GPU 即時指標（GET /system/gpu；唯讀）"
      subtitle="後端唯讀執行 nvidia-smi（固定查詢、逾時與 TTL 快取）；找不到 nvidia-smi／非 NV GPU／逾時回 status=unknown，UI 不偽造使用率。"
      padded={false}
      actions={
        <button type="button" className="btn btn-sm" onClick={gpu.reload} disabled={gpu.loading}>
          {gpu.loading ? '載入中…' : '重新整理'}
        </button>
      }
    >
      {loadingOrError(gpu, gpu.reload, '讀取 GPU 即時指標失敗', '讀取 GPU 即時指標中…')}
      {!data && !gpu.loading && !gpu.error && <InfoNote tone="warn">GPU 即時指標 unknown：尚無回應資料。</InfoNote>}
      {data && (
        <>
          <div className="panel-body">
            <div className="inline-tags">
              <Badge tone={data.status === 'available' ? 'ok' : 'warn'} dot>
                status：{data.status}
              </Badge>
              <Badge tone="neutral">source：{data.source}</Badge>
              <Badge tone="neutral">count：{data.count}</Badge>
              <Badge tone="neutral">read_only：{String(data.read_only)}</Badge>
              <span className="cell-sub mono">checked_at {formatTimestamp(data.checked_at)}</span>
            </div>
            {unavailable && (
              <InfoNote tone="warn">
                GPU 即時指標不可用（reason：{data.reason ?? 'unknown'}
                {data.detail ? `；${data.detail}` : ''}）。這不是 0% 使用率，UI 不顯示推測數字。
              </InfoNote>
            )}
            {data.status === 'available' && data.gpus.length === 0 && (
              <InfoNote tone="warn">nvidia-smi 回報成功但沒有 GPU 資料列（狀態不一致，視為 unknown）。</InfoNote>
            )}
          </div>
          {data.gpus.length > 0 ? (
            <Table
              columns={columns}
              rows={data.gpus}
              rowKey={(item) => String(item.index)}
              dense
            />
          ) : (
            <EmptyState icon="◉" title="沒有 GPU 讀數" description="後端回報 status=unknown 或空清單；不顯示 mock GPU 數字。" />
          )}
          <div className="panel-foot-note">
            唯讀端點：不提供逐程序使用率、歷史時序或 GPU 租約申請／釋放；Windows 主機預設查 %SystemRoot%\System32\nvidia-smi.exe，可用 TELA_GPU_METRICS／TELA_NVIDIA_SMI／TELA_GPU_METRICS_TIMEOUT／TELA_GPU_METRICS_TTL 調整。
          </div>
        </>
      )}
    </Panel>
  );
}

export function LiveGpuLeasesPanel({ ops }: { ops: LiveOperationsState }) {
  const { leases } = ops;
  const data = leases.data;
  const principal = ops.principal.data;
  const action = useAction();
  const [notice, setNotice] = useState<string | null>(null);
  const [showAcquire, setShowAcquire] = useState(false);
  const [jobType, setJobType] = useState('render');
  const [target, setTarget] = useState('EP07-01');
  const [vramMb, setVramMb] = useState('14336');
  const [mode, setMode] = useState<'shared' | 'exclusive'>('shared');
  const [preemptible, setPreemptible] = useState(true);
  const [ttlSec, setTtlSec] = useState('60');
  const [confirmReleaseId, setConfirmReleaseId] = useState<string | null>(null);

  const scopes = principal?.scopes ?? [];
  const canWrite = Boolean(principal && (principal.admin || scopes.includes('produce') || scopes.includes('train')));
  const canExclusive = Boolean(principal && (principal.admin || scopes.includes('train')));

  const acquire = async () => {
    if (!jobType.trim() || !target.trim()) {
      setNotice('job_type 與 target 為必填');
      return;
    }
    const vram = Number(vramMb);
    const ttl = Number(ttlSec);
    if (!Number.isFinite(vram) || vram <= 0) {
      setNotice('vram_mb 需為正整數');
      return;
    }
    if (!Number.isFinite(ttl) || ttl < 1 || ttl > 3600) {
      setNotice('ttl_sec 需在 1–3600 之間');
      return;
    }
    const result = await action.run(() =>
      api.acquireGpuLease({
        job_type: jobType.trim(),
        target: target.trim(),
        vram_mb: Math.floor(vram),
        mode,
        preemptible,
        ttl_sec: Math.floor(ttl),
      }),
    );
    if (result) {
      setNotice(
        `已申請 GPU 租約 ${result.id}（${result.job_type}／${result.target}，${result.vram_mb} MB ${result.mode}，ttl ${result.ttl_sec ?? ttl}s）`,
      );
      setShowAcquire(false);
      leases.reload();
    }
  };

  const release = async (lease: GpuLeaseOut) => {
    if (!lease.id) return;
    const result = await action.run(() => api.releaseGpuLease(lease.id as string));
    if (result) {
      setNotice(
        `已釋放 GPU 租約 ${result.id}（released=${String(result.released)}；already_released=${String(result.already_released)}；was_active=${String(result.was_active)}）`,
      );
      setConfirmReleaseId(null);
      leases.reload();
    }
  };

  const releasable = (lease: GpuLeaseOut): boolean =>
    Boolean(
      principal &&
        lease.id &&
        lease.id.startsWith('gl_') &&
        lease.origin === 'http' &&
        lease.state !== 'released' &&
        (ops.isAdmin || lease.owner === principal.agent),
    );

  const columns: Column<GpuLeaseOut>[] = [
    {
      key: 'lease',
      header: 'lease',
      render: (lease) => (
        <div>
          <div className="cell-strong mono">{lease.id ?? '—'}</div>
          <div className="cell-sub">
            {lease.job_type ?? '—'} · {lease.target ?? '—'}
          </div>
        </div>
      ),
    },
    {
      key: 'owner',
      header: 'origin / owner',
      render: (lease) => (
        <div className="cell-sub mono small">
          <div>{lease.origin ?? '—'}</div>
          <div>{lease.owner ?? '—'}</div>
        </div>
      ),
    },
    {
      key: 'gpu',
      header: 'vram / mode',
      render: (lease) => (
        <span className="mono small">
          {lease.vram_mb ?? '—'} MB · {lease.mode ?? '—'} · {lease.preemptible ? 'preemptible' : 'non-preemptible'}
        </span>
      ),
    },
    {
      key: 'state',
      header: '狀態',
      render: (lease) => (
        <div className="inline-tags">
          <Badge tone={lease.state === 'active' && !lease.expired ? 'info' : lease.expired ? 'danger' : lease.state === 'released' ? 'muted' : 'neutral'}>
            {lease.state ?? 'unknown'}
          </Badge>
          {lease.expired && <Badge tone="danger">expired</Badge>}
          <Badge tone={lease.lease_token_present ? 'neutral' : 'ok'} title="lease_token 只回 presence，不回 token">
            token_present {String(lease.lease_token_present)}
          </Badge>
        </div>
      ),
    },
    {
      key: 'time',
      header: 'expires / heartbeat',
      render: (lease) => (
        <span className="mono small">
          {typeof lease.lease_expires_at === 'number' ? formatEpochSeconds(lease.lease_expires_at) : formatTimestamp(lease.lease_expires_at)} /{' '}
          {typeof lease.heartbeat_at === 'number' ? formatEpochSeconds(lease.heartbeat_at) : formatTimestamp(lease.heartbeat_at)}
        </span>
      ),
    },
    {
      key: 'created',
      header: 'created',
      render: (lease) => (
        <span className="mono small">
          {typeof lease.created_at === 'number' ? formatEpochSeconds(lease.created_at) : formatTimestamp(lease.created_at)}
        </span>
      ),
    },
    {
      key: 'op',
      header: '',
      align: 'right',
      render: (lease) => {
        if (lease.state === 'released') return <span className="muted small">已釋放</span>;
        if (!releasable(lease)) {
          return (
            <span className="cell-sub small" title="僅 HTTP 建立（gl_...）的租約 owner 或 admin 可釋放">
              {lease.origin === 'http' ? '非 owner／admin' : '不可由此釋放'}
            </span>
          );
        }
        if (confirmReleaseId === lease.id) {
          return (
            <div className="inline-btns">
              <button
                type="button"
                className="btn btn-sm btn-danger"
                disabled={action.pending}
                onClick={() => void release(lease)}
              >
                確認釋放
              </button>
              <button type="button" className="btn btn-sm" onClick={() => setConfirmReleaseId(null)}>
                取消
              </button>
            </div>
          );
        }
        return (
          <button
            type="button"
            className="btn btn-sm"
            disabled={action.pending}
            onClick={() => setConfirmReleaseId(lease.id ?? null)}
          >
            釋放
          </button>
        );
      },
    },
  ];
  return (
    <Panel
      title="GPU 租約管理（GET/POST/DELETE /gpu/leases）"
      subtitle="gpu_lease 列表／狀態（active／expired／released）、vram_mb、mode、preemptible、origin／owner、租約到期與 heartbeat；lease_token 只回 presence。申請需 produce／train／admin scope（exclusive／training 需 train／admin）；釋放僅 HTTP 建立（gl_...）租約的 owner 或 admin。"
      padded={false}
      actions={
        <>
          <button type="button" className="btn btn-sm" onClick={leases.reload} disabled={leases.loading}>
            {leases.loading ? '載入中…' : '重新整理'}
          </button>
          {canWrite && (
            <button
              type="button"
              className="btn btn-sm btn-primary"
              onClick={() => setShowAcquire((value) => !value)}
            >
              {showAcquire ? '收合表單' : '＋ 申請租約'}
            </button>
          )}
        </>
      }
    >
      {loadingOrError(leases, leases.reload, '讀取 GPU 租約失敗', '讀取 GPU 租約中…')}
      {action.error && <ErrorBlock error={action.error} title="GPU 租約操作失敗" />}
      {notice && <InfoNote tone="info">{notice}</InfoNote>}
      {!canWrite && ops.principal.data && (
        <InfoNote tone="info">
          目前 token 無 produce／train／admin scope：隱藏申請租約表單；釋放按鈕僅對 HTTP 租約（gl_...）的 owner 或 admin 顯示（後端仍會回 403 兜底）。
        </InfoNote>
      )}
      {showAcquire && canWrite && (
        <div className="live-form-inline">
          <div className="cell-strong">申請 GPU 租約（POST /gpu/leases；produce／train／admin）</div>
          <div className="live-form-grid">
            <label className="live-form-field">
              <span>job_type（必填）</span>
              <input className="input" value={jobType} onChange={(event) => setJobType(event.target.value)} placeholder="render / training" />
            </label>
            <label className="live-form-field">
              <span>target（必填）</span>
              <input className="input" value={target} onChange={(event) => setTarget(event.target.value)} placeholder="EP07-01" />
            </label>
            <label className="live-form-field">
              <span>vram_mb（必填）</span>
              <input className="input mono" value={vramMb} onChange={(event) => setVramMb(event.target.value)} />
            </label>
            <label className="live-form-field">
              <span>mode</span>
              <select
                className="input"
                value={mode}
                onChange={(event) => setMode(event.target.value as 'shared' | 'exclusive')}
              >
                <option value="shared">shared</option>
                <option value="exclusive" disabled={!canExclusive}>
                  exclusive{canExclusive ? '' : '（需 train／admin）'}
                </option>
              </select>
            </label>
            <label className="live-form-field">
              <span>ttl_sec（1–3600）</span>
              <input className="input mono" value={ttlSec} onChange={(event) => setTtlSec(event.target.value)} />
            </label>
            <label className="inline-tags">
              <input
                type="checkbox"
                checked={preemptible}
                onChange={(event) => setPreemptible(event.target.checked)}
              />
              <span className="small">preemptible</span>
            </label>
          </div>
          <ActionRow>
            <button type="button" className="btn btn-primary" disabled={action.pending} onClick={() => void acquire()}>
              {action.pending ? '申請中…' : '申請 GPU 租約（POST /gpu/leases）'}
            </button>
            <button type="button" className="btn" onClick={() => setShowAcquire(false)}>
              取消
            </button>
            <span className="cell-sub">exclusive／training 租約需要 train 或 admin scope；lease_token 永不回傳。</span>
          </ActionRow>
        </div>
      )}
      {!data && !leases.loading && !leases.error && <InfoNote tone="warn">GPU 租約 unknown。</InfoNote>}
      {data && (
        <>
          <div className="panel-body">
            <div className="kv-grid">
              <Kv k="counts" v={`active ${data.counts.active} · expired ${data.counts.expired} · released ${data.counts.released} · other ${data.counts.other}`} mono />
              <Kv k="total / 回傳" v={`${data.total} / ${data.count}`} mono />
              <Kv k="active_count" v={String(data.active_count)} mono />
              <Kv k="checked_at" v={formatTimestamp(data.checked_at)} mono />
              <Kv k="GPU 即時使用率／顯存" v="見 GET /system/gpu 面板" />
            </div>
          </div>
          {data.leases.length === 0 ? (
            <EmptyState icon="▶" title="目前沒有 GPU 租約" description="gpu_lease 表為空或沒有符合篩選條件的租約（不顯示 mock 租約）。" />
          ) : (
            <Table columns={columns} rows={data.leases} rowKey={(lease, index) => lease.id ?? `lease-${index}`} dense />
          )}
          <div className="panel-foot-note">
            DELETE /gpu/leases/&#123;lease_id&#125; 只允許 HTTP 建立（origin=http、id=gl_...）的租約 owner 或 admin；bridge／training／legacy 租約由其生命週期管理，後端回 403 gpu_lease_not_releasable。lease_token 只回 presence。
          </div>
        </>
      )}
    </Panel>
  );
}

export function LiveOpsRunsPanel({ ops }: { ops: LiveOperationsState }) {
  const data = ops.opsRuns.data;
  const columns: Column<OpsRunOut>[] = [
    {
      key: 'run',
      header: 'run',
      render: (run) => (
        <div>
          <div className="cell-strong mono">{run.run_id}</div>
          <div className="cell-sub">
            {run.kind} · {run.action ?? '—'} · {run.actor ?? '—'}
          </div>
        </div>
      ),
    },
    {
      key: 'status',
      header: '狀態 / 結果',
      render: (run) => (
        <div className="inline-tags">
          <Badge
            tone={
              run.status === 'completed'
                ? 'ok'
                : run.status === 'running'
                  ? 'info'
                  : run.status === 'timeout'
                    ? 'warn'
                    : 'danger'
            }
            dot
          >
            {run.status}
          </Badge>
          {run.outcome && <Badge tone="neutral">{run.outcome}</Badge>}
          {run.returncode !== null && <Badge tone="neutral">rc {run.returncode}</Badge>}
        </div>
      ),
    },
    {
      key: 'time',
      header: 'started / duration',
      render: (run) => (
        <span className="mono small">
          {formatTimestamp(run.started_at)} /{' '}
          {run.duration_sec === null ? '—' : `${run.duration_sec}s`}
        </span>
      ),
    },
    {
      key: 'error',
      header: '錯誤 / 備註',
      render: (run) => (
        <div>
          <div className="cell-sub">{run.error ?? '—'}</div>
          {run.backup_receipt && (
            <div className="cell-sub mono small">{run.backup_receipt}</div>
          )}
        </div>
      ),
    },
    {
      key: 'receipt',
      header: 'receipt',
      render: (run) => <span className="mono small">{run.receipt_path ?? '—'}</span>,
    },
  ];
  const title = 'Ops 執行紀錄（GET /system/ops/runs；admin）';
  if (ops.principal.loading && !ops.principal.data) {
    return (
      <Panel title={title} subtitle="查詢 C: 掃描／備份背景執行回執（GET /system/ops/runs）。">
        <LoadingBlock label="讀取目前 token 權限中…" />
      </Panel>
    );
  }
  if (!ops.isAdmin) {
    return (
      <Panel title={title} subtitle="C: 掃描／備份背景執行回執與觸發按鈕僅限本機 admin token。">
        <InfoNote tone="info">
          目前 token 不是 admin：隱藏 ops runs 回執列表與 POST /system/c-scan:run／POST /system/backups:run 觸發按鈕。需要時請在設定／Agent 與 API 頁輸入本機 admin token。
        </InfoNote>
      </Panel>
    );
  }
  return (
    <Panel
      title={title}
      subtitle="合併記憶體即時狀態與 logs/ops-runs/*.json 回執；202 背景執行，完成後狀態轉 completed／failed／timeout。"
      padded={false}
      actions={
        <button
          type="button"
          className="btn btn-sm"
          onClick={ops.opsRuns.reload}
          disabled={ops.opsRuns.loading}
        >
          {ops.opsRuns.loading ? '載入中…' : '重新整理回執'}
        </button>
      }
    >
      {loadingOrError(
        ops.opsRuns,
        ops.opsRuns.reload,
        '讀取 ops 執行回執失敗',
        '讀取 ops 執行回執中…',
      )}
      {data && data.runs.length === 0 && (
        <EmptyState
          icon="⛨"
          title="尚無 ops 執行紀錄"
          description="尚未執行 C: 掃描或備份；按上方「執行 C: 掃描」或「執行備份」後重新整理。"
        />
      )}
      {data && data.runs.length > 0 && (
        <Table columns={columns} rows={data.runs} rowKey={(run) => run.run_id} dense />
      )}
      <div className="panel-foot-note">
        非 admin token 不顯示本列表與觸發按鈕；GET /system/ops/runs 與 POST 端點由後端 scope 把關（admin 僅限 127.0.0.1／::1）。
      </div>
    </Panel>
  );
}

/** 總覽頁用的完整 Operations 區塊（單一 hook 實例）。 */
export function LiveOperationsPanel() {
  const ops = useLiveOperations(true);
  return (
    <>
      <LiveOpsStatGrid ops={ops} />
      <div className="grid-2">
        <LiveDiskPanel ops={ops} />
        <LiveCScanPanel ops={ops} />
      </div>
      <div className="grid-2">
        <LiveGpuMetricsPanel ops={ops} />
        <LiveBackupsPanel ops={ops} />
      </div>
      <LiveGpuLeasesPanel ops={ops} />
      <LiveOpsRunsPanel ops={ops} />
      <Panel title="Operations 區塊說明" subtitle="唯讀 operations 端點；沒有資料時顯示 unknown／尚未執行。">
        <ActionRow>
          <button
            type="button"
            className="btn btn-sm"
            onClick={ops.reloadAll}
            disabled={ops.disk.loading || ops.cscan.loading || ops.backups.loading || ops.leases.loading || ops.gpu.loading}
          >
            重新整理全部 Operations
          </button>
          <span className="cell-sub">
            GET /system/disk（磁碟 free/total/used）、GET /system/c-scan（baseline／allowlist 摘要，無資料 status=unknown）、GET /system/backups（摘要或空）、GET /gpu/leases（leases 列表／狀態，無資料空）、GET /system/gpu（nvidia-smi 即時利用率／顯存／溫度，不可用回 unknown）。全部唯讀，不會執行掃描或刪檔。
          </span>
        </ActionRow>
        <InfoNote tone="info">
          磁碟／baseline／備份／GPU 指標與租約列表為唯讀摘要；C: 掃描與備份觸發按鈕、GET /system/ops/runs 回執列表僅對本機 admin token 顯示（非 admin 隱藏並說明）。GPU 租約申請／釋放（POST／DELETE /gpu/leases，owner／admin 才能釋放）已接在租約面板；Webhook 訂閱管理與每日報表（GET／POST /system/reports/daily）在設定頁分頁。總覽與設定頁不顯示 mock 掃描結果或假裝的磁碟／GPU 數字。
        </InfoNote>
      </Panel>
    </>
  );
}
