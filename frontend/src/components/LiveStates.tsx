import type { ReactNode } from 'react';
import { describeApiError } from '../lib/api';
import { Badge, InfoNote } from './ui';

export function LoadingBlock({ label = '載入中…' }: { label?: string }) {
  return (
    <div className="live-state live-loading" role="status" aria-live="polite">
      <span className="live-spinner" aria-hidden="true" />
      <span>{label}</span>
    </div>
  );
}

export function ErrorBlock({
  error,
  onRetry,
  title,
}: {
  error: unknown;
  onRetry?: () => void;
  title?: string;
}) {
  const info = describeApiError(error);
  return (
    <div className="live-state live-error" role="alert">
      <div className="live-error-head">
        <span aria-hidden="true">⚠</span>
        <strong>{title ?? info.title}</strong>
        {info.status > 0 && <Badge tone="danger">HTTP {info.status}</Badge>}
        <Badge tone="neutral">{info.code}</Badge>
        {onRetry && (
          <button type="button" className="btn btn-sm" onClick={onRetry}>
            重新整理
          </button>
        )}
      </div>
      <div className="live-error-message">{info.message}</div>
      {info.problems.length > 0 && (
        <ul className="problem-list">
          {info.problems.map((problem) => (
            <li key={problem} className="problem-error">
              ✕ {problem}
            </li>
          ))}
        </ul>
      )}
      <div className="live-error-hint">{info.hint}</div>
      {info.requestId && (
        <div className="cell-sub mono">X-Request-ID：{info.requestId}</div>
      )}
    </div>
  );
}

export function BackendPendingNote({ children }: { children: ReactNode }) {
  return (
    <InfoNote tone="info">
      <Badge tone="muted">後端待接</Badge> {children}
    </InfoNote>
  );
}

export function LiveTag() {
  return <Badge tone="online">Live API</Badge>;
}
