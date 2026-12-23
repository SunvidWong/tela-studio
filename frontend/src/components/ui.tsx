import type { ReactNode } from 'react';
import type { BadgeTone, EpisodeStage, Priority } from '../lib/types';

/* ── Badge ────────────────────────────────────────────────── */

export function Badge({
  tone = 'neutral',
  children,
  title,
  dot = false,
}: {
  tone?: BadgeTone;
  children: ReactNode;
  title?: string;
  dot?: boolean;
}) {
  return (
    <span className={`badge badge-${tone}`} title={title}>
      {dot && <span className="badge-dot" aria-hidden="true" />}
      {children}
    </span>
  );
}

const PRIORITY_TONE: Record<Priority, BadgeTone> = {
  'P0-MVP': 'p0mvp',
  'P0-上線': 'p0launch',
  P1: 'p1',
};

export function PriorityBadge({ p, title }: { p: Priority; title?: string }) {
  return (
    <Badge tone={PRIORITY_TONE[p]} title={title}>
      {p}
    </Badge>
  );
}

const STATE_LABEL: Record<string, string> = {
  pending: '待處理',
  approved: '已通過',
  rejected: '已退回',
  unsure: '不確定',
  stale: '已失效 stale',
  pass: '通過',
  passflagged: '保留標記',
  'pass-flagged': '保留標記',
  fail: '未通過',
  warn: '警示',
  warning: '警示',
  suspect: '疑點',
  ok: '正常',
  active: '租約中',
  draining: '排空中',
  expired: '已過期',
  todo: '未檢查',
  running: '執行中',
  completed: '完成',
  queued: '排隊中',
  done: '完成',
  failed: '失敗',
  parked: '擱置 parked',
  cancelled: '已取消',
  open: '待領取',
  leased: '已領取（lease）',
  submitted: '已提交',
  analyzing: '分析分鏡中',
  composing: '拼接中',
  qa: '質檢中',
  ready: '就緒',
  blocked: '受阻',
  missing: '缺漏',
  in_review: '審核中',
  retake: '重做中',
  rendering: '渲染中',
  offline: '離線',
  online: '線上',
  degraded: '降級',
  disabled: '未啟用',
  connected: '已連線',
  idle: '閒置',
  disconnected: '未連線',
  loaded: '已載入',
  unloaded: '未載入',
  available: '可用',
  needs_offload: '需 offload',
  candidate: '候選',
  promoted: '已 promote',
  retired: '已退役',
  snapshot: '已快照',
  draft: '草稿',
  exported: '已匯出',
  baking: '烘焙中',
  revoked: '已撤銷',
  expiring: '即將到期',
  settled: '已結算',
  preauthorized: '預扣中',
  reconciled: '已對帳',
  selected: '已選用',
  discarded: '棄用',
  local_mit: 'MIT（本地）',
  verified: '已確認授權',
  unverified: '未確認授權',
  overflow: '超窗',
  expired_lease: '租約過期',
  decided: '已判定',
  shadow: '影子預審',
  superseded: '已作廢',
  succeeded: '完成',
  provisional: '暫定 provisional',
  not_probed: '未探測',
  planned: '規劃中',
  claimed: '已領取',
};

export function stateTone(state: string): BadgeTone {
  switch (state) {
    case 'ok':
    case 'pass':
    case 'approved':
    case 'done':
    case 'ready':
    case 'active':
    case 'connected':
    case 'online':
    case 'loaded':
    case 'available':
    case 'promoted':
    case 'snapshot':
    case 'verified':
    case 'local_mit':
    case 'settled':
    case 'selected':
    case 'exported':
    case 'decided':
    case 'succeeded':
    case 'completed':
      return 'ok';
    case 'running':
    case 'leased':
    case 'baking':
    case 'preauthorized':
    case 'in_review':
    case 'retake':
    case 'rendering':
    case 'draining':
    case 'claimed':
    case 'submitted':
      return 'info';
    case 'shadow':
      return 'shadow';
    case 'pending':
    case 'queued':
    case 'open':
    case 'todo':
    case 'candidate':
    case 'draft':
    case 'idle':
    case 'expiring':
    case 'provisional':
      return 'warn';
    case 'warn':
    case 'warning':
    case 'suspect':
    case 'unsure':
    case 'pass-flagged':
    case 'parked':
    case 'degraded':
    case 'needs_offload':
      return 'warn';
    case 'fail':
    case 'failed':
    case 'rejected':
    case 'missing':
    case 'overflow':
    case 'revoked':
    case 'offline':
    case 'disabled':
      return 'danger';
    case 'blocked':
    case 'expired':
      return 'danger';
    case 'stale':
    case 'superseded':
      return 'muted';
    default:
      return 'neutral';
  }
}

export function StateBadge({ state, label }: { state: string; label?: string }) {
  return (
    <Badge tone={stateTone(state)} dot>
      {label ?? STATE_LABEL[state] ?? state}
    </Badge>
  );
}

/* ── Panel / Card ─────────────────────────────────────────── */

export function Panel({
  title,
  subtitle,
  actions,
  children,
  className = '',
  padded = true,
}: {
  title?: ReactNode;
  subtitle?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
  padded?: boolean;
}) {
  return (
    <section className={`panel ${className}`}>
      {(title || actions) && (
        <header className="panel-head">
          <div>
            {title && <h2 className="panel-title">{title}</h2>}
            {subtitle && <p className="panel-subtitle">{subtitle}</p>}
          </div>
          {actions && <div className="panel-actions">{actions}</div>}
        </header>
      )}
      <div className={padded ? 'panel-body' : 'panel-body flush'}>{children}</div>
    </section>
  );
}

export function Card({
  children,
  className = '',
  onClick,
  active = false,
  title,
}: {
  children: ReactNode;
  className?: string;
  onClick?: () => void;
  active?: boolean;
  title?: string;
}) {
  if (onClick) {
    return (
      <button type="button" title={title} className={`card card-clickable ${active ? 'is-active' : ''} ${className}`} onClick={onClick}>
        {children}
      </button>
    );
  }
  return (
    <div className={`card ${active ? 'is-active' : ''} ${className}`} title={title}>
      {children}
    </div>
  );
}

/* ── Table ────────────────────────────────────────────────── */

export interface Column<T> {
  key: string;
  header: ReactNode;
  render: (row: T, index: number) => ReactNode;
  align?: 'left' | 'center' | 'right';
  width?: string;
  nowrap?: boolean;
}

export function Table<T>({
  columns,
  rows,
  rowKey,
  emptyText = '目前沒有資料',
  dense = false,
  onRowClick,
  activeRowKey,
  rowClassName,
}: {
  columns: Column<T>[];
  rows: T[];
  rowKey: (row: T, index: number) => string;
  emptyText?: string;
  dense?: boolean;
  onRowClick?: (row: T) => void;
  activeRowKey?: string;
  rowClassName?: (row: T) => string;
}) {
  if (rows.length === 0) {
    return <EmptyState icon="◇" title="沒有資料" description={emptyText} />;
  }
  return (
    <div className="table-wrap">
      <table className={`table ${dense ? 'table-dense' : ''}`}>
        <thead>
          <tr>
            {columns.map((col) => (
              <th key={col.key} style={{ textAlign: col.align ?? 'left', width: col.width }}>
                {col.header}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, i) => {
            const key = rowKey(row, i);
            const cls = [
              onRowClick ? 'row-clickable' : '',
              activeRowKey === key ? 'row-active' : '',
              rowClassName ? rowClassName(row) : '',
            ]
              .filter(Boolean)
              .join(' ');
            return (
              <tr key={key} className={cls} onClick={onRowClick ? () => onRowClick(row) : undefined}>
                {columns.map((col) => (
                  <td
                    key={col.key}
                    style={{ textAlign: col.align ?? 'left', whiteSpace: col.nowrap ? 'nowrap' : undefined }}
                  >
                    {col.render(row, i)}
                  </td>
                ))}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/* ── Tabs ─────────────────────────────────────────────────── */

export interface TabItem {
  id: string;
  label: ReactNode;
  count?: number | string;
}

export function Tabs({
  items,
  active,
  onChange,
  className = '',
}: {
  items: TabItem[];
  active: string;
  onChange: (id: string) => void;
  className?: string;
}) {
  return (
    <div role="tablist" className={`tabs ${className}`}>
      {items.map((item) => (
        <button
          key={item.id}
          type="button"
          role="tab"
          aria-selected={active === item.id}
          className={`tab ${active === item.id ? 'is-active' : ''}`}
          onClick={() => onChange(item.id)}
        >
          {item.label}
          {item.count !== undefined && <span className="tab-count">{item.count}</span>}
        </button>
      ))}
    </div>
  );
}

/* ── EmptyState ───────────────────────────────────────────── */

export function EmptyState({
  icon = '◇',
  title,
  description,
  action,
}: {
  icon?: ReactNode;
  title: string;
  description?: ReactNode;
  action?: ReactNode;
}) {
  return (
    <div className="empty-state">
      <div className="empty-icon" aria-hidden="true">
        {icon}
      </div>
      <div className="empty-title">{title}</div>
      {description && <div className="empty-desc">{description}</div>}
      {action && <div className="empty-action">{action}</div>}
    </div>
  );
}

/* ── Progress / StageBar / KeyCap / StatTile ──────────────── */

export function Progress({
  value,
  tone = 'info',
  label,
  height = 8,
}: {
  value: number;
  tone?: 'info' | 'ok' | 'warn' | 'danger' | 'muted';
  label?: string;
  height?: number;
}) {
  const clamped = Math.max(0, Math.min(100, value));
  return (
    <div className="progress-wrap" title={label ?? `${clamped}%`}>
      <div className="progress" style={{ height }}>
        <div className={`progress-bar progress-${tone}`} style={{ width: `${clamped}%` }} />
      </div>
      {label && <span className="progress-label">{label}</span>}
    </div>
  );
}

export function StageBar({ stages, showLabels = false }: { stages: EpisodeStage[]; showLabels?: boolean }) {
  return (
    <div className="stage-bar" role="img" aria-label={`階段進度：${stages.filter((s) => s.state === 'done').length}/${stages.length}`}>
      <div className="stage-cells">
        {stages.map((s) => (
          <span
            key={s.key}
            className={`stage-cell stage-${s.state}`}
            title={`${s.label}：${s.state === 'done' ? '完成' : s.state === 'active' ? '進行中' : s.state === 'blocked' ? '受阻' : '未開始'}`}
          />
        ))}
      </div>
      {showLabels && (
        <div className="stage-labels">
          {stages.map((s) => (
            <span key={s.key} className={`stage-label stage-${s.state}`}>
              {s.label}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}

export function KeyCap({ children, tone = 'default' }: { children: ReactNode; tone?: 'default' | 'ok' | 'danger' | 'warn' | 'info' }) {
  return <kbd className={`kbd kbd-${tone}`}>{children}</kbd>;
}

export function StatTile({
  label,
  value,
  hint,
  tone = 'neutral',
  icon,
  onClick,
}: {
  label: string;
  value: ReactNode;
  hint?: ReactNode;
  tone?: BadgeTone;
  icon?: ReactNode;
  onClick?: () => void;
}) {
  const inner = (
    <>
      <div className="stat-label">
        {icon && <span className="stat-icon">{icon}</span>}
        {label}
      </div>
      <div className={`stat-value tone-${tone}`}>{value}</div>
      {hint && <div className="stat-hint">{hint}</div>}
    </>
  );
  if (onClick) {
    return (
      <button type="button" className="stat-tile stat-tile-btn" onClick={onClick}>
        {inner}
      </button>
    );
  }
  return <div className="stat-tile">{inner}</div>;
}

/* ── 假縮圖（用 CSS 漸層示意，不載入外部圖） ─────────────── */

export function Thumb({
  colorA,
  colorB,
  label,
  sub,
  aspect = '16 / 9',
  badge,
}: {
  colorA: string;
  colorB: string;
  label?: ReactNode;
  sub?: ReactNode;
  aspect?: string;
  badge?: ReactNode;
}) {
  return (
    <div className="thumb" style={{ aspectRatio: aspect, background: `linear-gradient(135deg, ${colorA}, ${colorB})` }}>
      {badge && <div className="thumb-badge">{badge}</div>}
      {label && <div className="thumb-label">{label}</div>}
      {sub && <div className="thumb-sub">{sub}</div>}
    </div>
  );
}

export function Waveform({ seed = 1, active = false }: { seed?: number; active?: boolean }) {
  const bars = Array.from({ length: 42 }, (_, i) => {
    const v = Math.abs(Math.sin((i + seed) * 1.7) * Math.cos((i + seed) * 0.61));
    return 18 + Math.round(v * 72);
  });
  return (
    <div className={`waveform ${active ? 'is-active' : ''}`} aria-hidden="true">
      {bars.map((h, i) => (
        <span key={i} style={{ height: `${h}%` }} />
      ))}
    </div>
  );
}

export function InfoNote({ children, tone = 'info' }: { children: ReactNode; tone?: 'info' | 'warn' | 'danger' | 'ok' }) {
  return <div className={`info-note note-${tone}`}>{children}</div>;
}

export function ActionRow({ children }: { children: ReactNode }) {
  return <div className="action-row">{children}</div>;
}

export function PageHeader({
  index,
  title,
  subtitle,
  priorities,
  actions,
  extra,
}: {
  index: number;
  title: string;
  subtitle?: ReactNode;
  priorities?: Priority[];
  actions?: ReactNode;
  extra?: ReactNode;
}) {
  return (
    <header className="page-header">
      <div className="page-header-main">
        <div className="page-index" aria-hidden="true">
          {String(index).padStart(2, '0')}
        </div>
        <div>
          <h1 className="page-title">
            {title}
            {priorities?.map((p) => (
              <PriorityBadge key={p} p={p} />
            ))}
            {extra}
          </h1>
          {subtitle && <p className="page-subtitle">{subtitle}</p>}
        </div>
      </div>
      {actions && <div className="page-actions">{actions}</div>}
    </header>
  );
}
