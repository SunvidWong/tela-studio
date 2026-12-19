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
  SystemDiskOut,
} from '../lib/backendTypes';
import { formatBytes, formatEpochSeconds, formatTimestamp, prettyJson } from '../lib/format';
import { useLiveResource, type LiveResource } from '../lib/useLive';

export interface LiveOperationsState {
  enabled: boolean;
  disk: LiveResource<SystemDiskOut>;
  cscan: LiveResource<CScanStatusOut>;
  backups: LiveResource<BackupsStatusOut>;
  leases: LiveResource<GpuLeasesResponse>;
  reloadAll: () => void;
}

/**
 * Operations（W4 唯讀）：GET /system/disk、/system/c-scan、/system/backups、/gpu/leases。
 * 沒有資料時誠實顯示 unknown／尚未執行，不偽造掃描結果。
 */
export function useLiveOperations(enabled = true): LiveOperationsState {
  const disk = useLiveResource(() => api.systemDisk(), [], enabled);
  const cscan = useLiveResource(() => api.systemCScan(), [], enabled);
  const backups = useLiveResource(() => api.systemBackups(), [], enabled);
  const leases = useLiveResource(() => api.listGpuLeases({ limit: 100 }), [], enabled);
  return {
    enabled,
    disk,
    cscan,
    backups,
    leases,
    reloadAll: () => {
      disk.reload();
      cscan.reload();
      backups.reload();
      leases.reload();
    },
  };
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
  return (
    <div className="stat-grid stat-grid-4">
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
  const statusTone = (status: string): 'ok' | 'warn' | 'danger' | 'muted' =>
    status === 'available' ? 'ok' : status === 'invalid' ? 'danger' : 'muted';
  return (
    <Panel
      title="C: 零寫入掃描 baseline（GET /system/c-scan；唯讀）"
      subtitle="後端只讀 logs／config 下的 baseline JSON 與 allowlist 摘要；不回傳掃描結果時 status=unknown、scan_executed=false，UI 不假裝已掃描。"
      actions={
        <button type="button" className="btn btn-sm" onClick={cscan.reload} disabled={cscan.loading}>
          {cscan.loading ? '載入中…' : '重新查詢 baseline'}
        </button>
      }
    >
      {loadingOrError(cscan, cscan.reload, '讀取 C: 掃描 baseline 失敗', '讀取 C: 掃描 baseline 中…')}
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
  return (
    <Panel
      title="備份狀態（GET /system/backups；唯讀）"
      subtitle="掃描 data_root/logs 下的 *backup*.json manifest 摘要；status=none 表示尚未有備份紀錄（不會偽造）。備份執行端點尚未提供。"
      actions={
        <button type="button" className="btn btn-sm" onClick={backups.reload} disabled={backups.loading}>
          {backups.loading ? '載入中…' : '重新整理'}
        </button>
      }
    >
      {loadingOrError(backups, backups.reload, '讀取備份狀態失敗', '讀取備份狀態中…')}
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
              description="後端在 data_root/logs 找不到 *backup*.json；備份與還原驗證端點不在本里程碑，UI 不顯示 mock 備份時間。"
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

export function LiveGpuLeasesPanel({ ops }: { ops: LiveOperationsState }) {
  const { leases } = ops;
  const data = leases.data;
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
  ];
  return (
    <Panel
      title="GPU 租約（GET /gpu/leases；唯讀）"
      subtitle="gpu_lease 表列表／狀態（active／expired／released）、vram_mb、mode、preemptible、租約到期與 heartbeat；lease_token 只回 presence。即時 GPU 使用率／顯存佔用沒有端點，維持 unknown。"
      padded={false}
      actions={
        <button type="button" className="btn btn-sm" onClick={leases.reload} disabled={leases.loading}>
          {leases.loading ? '載入中…' : '重新整理'}
        </button>
      }
    >
      {loadingOrError(leases, leases.reload, '讀取 GPU 租約失敗', '讀取 GPU 租約中…')}
      {!data && !leases.loading && !leases.error && <InfoNote tone="warn">GPU 租約 unknown。</InfoNote>}
      {data && (
        <>
          <div className="panel-body">
            <div className="kv-grid">
              <Kv k="counts" v={`active ${data.counts.active} · expired ${data.counts.expired} · released ${data.counts.released} · other ${data.counts.other}`} mono />
              <Kv k="total / 回傳" v={`${data.total} / ${data.count}`} mono />
              <Kv k="active_count" v={String(data.active_count)} mono />
              <Kv k="checked_at" v={formatTimestamp(data.checked_at)} mono />
              <Kv k="GPU 即時使用率／顯存" v="unknown（後端無對應端點；請看引擎 health／probe）" tone="warn" />
            </div>
          </div>
          {data.leases.length === 0 ? (
            <EmptyState icon="▶" title="目前沒有 GPU 租約" description="gpu_lease 表為空或沒有符合篩選條件的租約（不顯示 mock 租約）。" />
          ) : (
            <Table columns={columns} rows={data.leases} rowKey={(lease, index) => lease.id ?? `lease-${index}`} dense />
          )}
          <div className="panel-foot-note">
            後端只讀 gpu_lease 表（table 不存在時回空列表）；不提供申請／釋放端點，UI 不顯示 mock GPU 使用率。
          </div>
        </>
      )}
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
        <LiveBackupsPanel ops={ops} />
        <LiveGpuLeasesPanel ops={ops} />
      </div>
      <Panel title="Operations 區塊說明" subtitle="W4 新增唯讀 operations 端點；沒有資料時顯示 unknown／尚未執行。">
        <ActionRow>
          <button type="button" className="btn btn-sm" onClick={ops.reloadAll} disabled={ops.disk.loading || ops.cscan.loading || ops.backups.loading || ops.leases.loading}>
            重新整理全部 Operations
          </button>
          <span className="cell-sub">
            GET /system/disk（磁碟 free/total/used）、GET /system/c-scan（baseline／allowlist 摘要，無資料 status=unknown）、GET /system/backups（摘要或空）、GET /gpu/leases（leases 列表／狀態，無資料空）。全部唯讀，不會執行掃描或刪檔。
          </span>
        </ActionRow>
        <InfoNote tone="info">
          仍後端待接：備份執行／還原驗證、C: 掃描執行、GPU 即時使用率、GPU 租約申請／釋放。總覽與設定頁不再顯示 mock 掃描結果或假裝的磁碟數字。
        </InfoNote>
      </Panel>
    </>
  );
}
