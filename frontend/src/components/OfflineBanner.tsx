import { PENDING_VERDICTS_STORAGE_KEY } from '../lib/offline';
import { useOnlineStatus, usePendingVerdictCount } from '../lib/offline';

/** Global offline / pending-sync banner shown in the live shell. */
export function OfflineBanner() {
  const online = useOnlineStatus();
  const { count } = usePendingVerdictCount();
  if (online && count === 0) return null;
  return (
    <div
      className={`offline-banner ${online ? 'offline-banner-online' : 'offline-banner-offline'}`}
      role="status"
      data-testid="offline-banner"
      data-offline={String(!online)}
      data-pending={count}
    >
      <span className="offline-banner-dot" aria-hidden="true" />
      {!online ? (
        <span>
          離線模式：目前顯示已快取資料（唯讀）；審核判定會暫存為「待同步」（localStorage{' '}
          <span className="mono">{PENDING_VERDICTS_STORAGE_KEY}</span>），恢復連線後可同步。
        </span>
      ) : (
        <span>已恢復連線：待同步判定 {count} 筆，請到「審核中心」按「同步待同步判定」。</span>
      )}
    </div>
  );
}
