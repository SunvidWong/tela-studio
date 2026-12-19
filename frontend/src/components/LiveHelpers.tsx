import type { ReactNode } from 'react';
import type { EpisodeOption } from '../lib/useEpisodes';
import { Badge } from './ui';

/** Live 頁面共用：集數下拉選單。 */
export function EpisodeSelect({
  options,
  value,
  onChange,
  loading = false,
  onReload,
  allowEmpty = false,
  emptyLabel = '（不指定集數）',
  label = '集數',
}: {
  options: EpisodeOption[];
  value: string | null;
  onChange: (episodeId: string | null) => void;
  loading?: boolean;
  onReload?: () => void;
  allowEmpty?: boolean;
  emptyLabel?: string;
  label?: string;
}) {
  return (
    <div className="inline-tags">
      <label className="live-form-field">
        <span>{label}</span>
        <select
          className="input live-inline-input"
          value={value ?? ''}
          onChange={(event) => onChange(event.target.value || null)}
          disabled={loading && options.length === 0}
        >
          {allowEmpty && <option value="">{emptyLabel}</option>}
          {options.map((option) => (
            <option key={option.id} value={option.id}>
              {option.series_id} / {option.id}
              {option.title ? ` — ${option.title}` : ''}
            </option>
          ))}
        </select>
      </label>
      {onReload && (
        <button type="button" className="btn btn-sm" onClick={onReload} disabled={loading}>
          {loading ? '載入集數中…' : '重新整理集數'}
        </button>
      )}
    </div>
  );
}

/** Live 頁面共用：JSON 結果檢視（不渲染 HTML）。 */
export function JsonBlock({ value, maxHeight = 280 }: { value: unknown; maxHeight?: number }) {
  let text: string;
  try {
    text = JSON.stringify(value, null, 2);
  } catch {
    text = String(value);
  }
  return (
    <pre className="code-block" style={{ maxHeight, overflow: 'auto', whiteSpace: 'pre-wrap' }}>
      {text.length > 8000 ? `${text.slice(0, 8000)}\n…（已截斷顯示，完整內容請看後端回應）` : text}
    </pre>
  );
}

/** Live 頁面共用：fake adapter／trainer 提示（依後端回傳 metadata／名稱判斷）。 */
export function FakeAdapterBadge({ name, version, note }: { name?: string | null; version?: string | null; note?: string }) {
  const label = `${name ?? ''} ${version ?? ''}`.trim().toLowerCase();
  const isFake = label.includes('fake');
  return (
    <Badge tone={isFake ? 'warn' : 'neutral'} title={note ?? '依後端回傳的 adapter／trainer 名稱判斷'}>
      {isFake ? `fake adapter：${name ?? 'fake'}${version ? ` ${version}` : ''}` : `${name ?? 'adapter'}${version ? ` ${version}` : ''}`}
    </Badge>
  );
}

/** Live 頁面共用：唯讀鍵值列。 */
export function Kv({ k, v, mono = false, tone }: { k: string; v: ReactNode; mono?: boolean; tone?: 'danger' | 'warn' | 'ok' }) {
  return (
    <div className="kv">
      <span className="kv-key">{k}</span>
      <span className={`kv-val ${mono ? 'mono' : ''} ${tone === 'danger' ? 'text-danger' : tone === 'warn' ? 'text-warn' : ''}`}>{v}</span>
    </div>
  );
}

/** Live 頁面共用：可折疊細節區塊（原生 details，無外部依賴）。 */
export function Details({ summary, children, open = false }: { summary: ReactNode; children: ReactNode; open?: boolean }) {
  return (
    <details className="result-box" open={open}>
      <summary className="cell-strong" style={{ cursor: 'pointer' }}>
        {summary}
      </summary>
      <div style={{ marginTop: 8 }}>{children}</div>
    </details>
  );
}
