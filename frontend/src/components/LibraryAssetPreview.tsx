import { useEffect, useRef, useState } from 'react';
import { api } from '../lib/api';
import type { LibraryAssetOut } from '../lib/backendTypes';
import { BlobUrlRegistry } from '../lib/blobUrl';
import { formatTimestamp } from '../lib/format';
import { JsonBlock, Kv } from './LiveHelpers';
import { ErrorBlock } from './LiveStates';
import { Badge, InfoNote } from './ui';

function FallbackSvg({ label = '無預覽資料' }: { label?: string }) {
  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      viewBox="0 0 320 180"
      role="img"
      aria-label={`library asset placeholder：${label}`}
      style={{ width: '100%', maxWidth: 360, borderRadius: 10, border: '1px solid var(--border)' }}
    >
      <rect width="320" height="180" fill="#111827" />
      <rect x="8" y="8" width="304" height="164" rx="12" fill="#1f2937" stroke="#374151" />
      <circle cx="128" cy="64" r="10" fill="#6b7280" />
      <path d="M126 116l24-30 18 22 12-14 24 30z" fill="#4b5563" />
      <text x="160" y="152" fontFamily="sans-serif" fontSize="12" fill="#9ca3af" textAnchor="middle">
        {label}
      </text>
    </svg>
  );
}

export function licenseTone(status: string): 'ok' | 'warn' | 'danger' | 'muted' {
  if (status === 'verified') return 'ok';
  if (status === 'restricted') return 'warn';
  if (status === 'rejected') return 'danger';
  return 'muted';
}

export function LicenseBadge({ status }: { status: string | null | undefined }) {
  const value = status ?? 'unverified';
  return (
    <Badge tone={licenseTone(value)} dot>
      license: {value}
    </Badge>
  );
}

/**
 * Library asset 縮圖／內容預覽：
 * - 一律用 api.fetchLibraryAssetBlob()（fetch + Authorization: Bearer）取得 Blob；
 *   token 不會出現在任何 URL（只用 blob: URL 或純文字）。
 * - blob URL 由 BlobUrlRegistry 管理，切換 asset／關閉／unmount 時 revokeObjectURL。
 * - 後端欄位 content_url／thumb_url 僅作顯示；不直接當 img src（需 Authorization）。
 */
export function LibraryAssetPreview({
  asset,
  onClose,
}: {
  asset: LibraryAssetOut;
  onClose?: () => void;
}) {
  const registryRef = useRef<BlobUrlRegistry | null>(null);
  const [thumbUrl, setThumbUrl] = useState<string | null>(null);
  const [thumbLoading, setThumbLoading] = useState(true);
  const [thumbError, setThumbError] = useState<Error | null>(null);
  const [contentUrl, setContentUrl] = useState<string | null>(null);
  const [contentLoading, setContentLoading] = useState(false);
  const [contentError, setContentError] = useState<Error | null>(null);
  const [contentType, setContentType] = useState<string | null>(null);
  const [textPreview, setTextPreview] = useState<string | null>(null);
  const [contentKind, setContentKind] = useState<string | null>(null);

  const getRegistry = (): BlobUrlRegistry => {
    if (!registryRef.current) registryRef.current = new BlobUrlRegistry();
    return registryRef.current;
  };

  useEffect(() => {
    let cancelled = false;
    const registry = getRegistry();
    registry.releaseAll();
    setThumbUrl(null);
    setThumbError(null);
    setThumbLoading(true);
    setContentUrl(null);
    setContentError(null);
    setContentType(null);
    setTextPreview(null);
    setContentKind(null);
    setContentLoading(false);

    api
      .fetchLibraryAssetBlob(asset.id, 'thumb')
      .then((result) => {
        if (cancelled) return;
        const url = registry.set('thumb', result.blob);
        if (url) setThumbUrl(url);
        else setThumbError(new Error('此環境不支援物件 URL（URL.createObjectURL 不可用）'));
      })
      .catch((err: unknown) => {
        if (!cancelled) setThumbError(err instanceof Error ? err : new Error(String(err)));
      })
      .finally(() => {
        if (!cancelled) setThumbLoading(false);
      });

    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [asset.id]);

  useEffect(
    () => () => {
      registryRef.current?.releaseAll();
      registryRef.current = null;
    },
    [],
  );

  const loadContent = async () => {
    setContentLoading(true);
    setContentError(null);
    try {
      const result = await api.fetchLibraryAssetBlob(asset.id, 'content');
      const header = result.contentType;
      const kind = header.startsWith('image/')
        ? 'image'
        : header.startsWith('video/')
          ? 'video'
          : header.startsWith('audio/')
            ? 'audio'
            : header.startsWith('text/') || header.includes('json') || header.includes('xml')
              ? 'text'
              : asset.kind;
      setContentKind(kind);
      setContentType(header);
      if (kind === 'text') {
        const text = await result.blob.text();
        setTextPreview(text.length > 8000 ? `${text.slice(0, 8000)}\n…（已截斷，完整內容請下載）` : text);
        registryRef.current?.release('content');
        setContentUrl(null);
      } else {
        const url = getRegistry().set('content', result.blob);
        if (url) setContentUrl(url);
        else setContentError(new Error('此環境不支援物件 URL（URL.createObjectURL 不可用）'));
      }
    } catch (err) {
      setContentError(err instanceof Error ? err : new Error(String(err)));
    } finally {
      setContentLoading(false);
    }
  };

  const releaseContent = () => {
    registryRef.current?.release('content');
    setContentUrl(null);
    setTextPreview(null);
    setContentType(null);
    setContentKind(null);
    setContentError(null);
  };

  return (
    <div className="result-box">
      <div className="inline-tags">
        <Badge tone="info">Library asset 詳情與預覽</Badge>
        <span className="mono small">{asset.id}</span>
        <Badge tone="neutral">{asset.kind}</Badge>
        <LicenseBadge status={asset.license_status} />
        {asset.status !== 'active' && <Badge tone="danger">{asset.status}</Badge>}
        {onClose && (
          <button type="button" className="btn btn-sm" onClick={onClose}>
            關閉並釋放 Blob URL
          </button>
        )}
      </div>

      <div className="grid-2">
        <div>
          <div className="cell-sub" style={{ marginBottom: 6 }}>
            縮圖（{thumbLoading ? 'fetch + Authorization 載入中…' : thumbUrl ? 'blob URL' : 'placeholder'}）
          </div>
          {thumbUrl ? (
            <img
              src={thumbUrl}
              alt={`library asset ${asset.filename} 縮圖`}
              style={{ width: '100%', maxWidth: 360, borderRadius: 10, border: '1px solid var(--border)' }}
            />
          ) : (
            <FallbackSvg label={thumbLoading ? '正在載入縮圖…' : thumbError ? '縮圖載入失敗' : '無縮圖'} />
          )}
          {thumbError && <ErrorBlock error={thumbError} title="縮圖讀取失敗" />}
        </div>
        <div>
          <div className="kv-grid kv-single">
            <Kv k="filename" v={asset.filename} mono />
            <Kv k="content_type" v={asset.content_type} mono />
            <Kv k="size_bytes" v={`${asset.size_bytes.toLocaleString()} B`} mono />
            <Kv k="sha256" v={<span className="mono small">{asset.sha256}</span>} />
            <Kv k="path（data_root 相對）" v={asset.path} mono />
            <Kv k="content_url（需 Bearer）" v={asset.content_url} mono />
            <Kv k="thumb_url（需 Bearer）" v={asset.thumb_url} mono />
            <Kv k="source / episode" v={`${asset.source ?? '—'} / ${asset.episode_id ?? '—'}`} mono />
            <Kv k="tags" v={asset.tags.length > 0 ? asset.tags.join('、') : '—'} />
            <Kv k="version" v={`v${asset.version}`} mono />
            <Kv k="created_at" v={formatTimestamp(asset.created_at)} mono />
            <Kv k="updated_at" v={formatTimestamp(asset.updated_at)} mono />
          </div>
        </div>
      </div>

      <div className="inline-tags" style={{ marginTop: 10 }}>
        <button type="button" className="btn btn-sm btn-primary" onClick={() => void loadContent()} disabled={contentLoading}>
          {contentLoading ? '載入內容中…' : '載入內容預覽（fetch + Authorization blob）'}
        </button>
        {(contentUrl || textPreview !== null) && (
          <button type="button" className="btn btn-sm" onClick={releaseContent}>
            釋放內容 Blob URL
          </button>
        )}
        {contentType && <span className="cell-sub mono">Content-Type：{contentType}</span>}
      </div>
      {contentError && <ErrorBlock error={contentError} title="內容讀取失敗" />}
      {contentUrl && contentKind === 'image' && (
        <img
          src={contentUrl}
          alt={`library asset ${asset.filename} 內容`}
          style={{ maxWidth: '100%', borderRadius: 10, border: '1px solid var(--border)' }}
        />
      )}
      {contentUrl && contentKind === 'video' && <video controls src={contentUrl} style={{ maxWidth: '100%' }} />}
      {contentUrl && contentKind === 'audio' && <audio controls src={contentUrl} style={{ width: '100%' }} />}
      {contentUrl && (contentKind === 'other' || contentKind === null) && (
        <a className="btn btn-sm" href={contentUrl} download={asset.filename}>
          下載 blob（{asset.filename}）
        </a>
      )}
      {textPreview !== null && (
        <pre className="code-block" style={{ maxHeight: 280, overflow: 'auto', whiteSpace: 'pre-wrap' }}>
          {textPreview}
        </pre>
      )}

      <div className="cell-sub" style={{ marginTop: 8 }}>
        License metadata：status {asset.license.status} · verified_by {asset.license.verified_by ?? '—'} · verified_at{' '}
        {formatTimestamp(asset.license.verified_at)} · notes {asset.license.notes ?? '—'}
      </div>
      {asset.license.evidence !== null && asset.license.evidence !== undefined && (
        <details className="result-box">
          <summary className="cell-strong" style={{ cursor: 'pointer' }}>
            license evidence（去敏後）
          </summary>
          {typeof asset.license.evidence === 'string' ? (
            <pre className="code-block" style={{ maxHeight: 200, overflow: 'auto', whiteSpace: 'pre-wrap' }}>
              {asset.license.evidence}
            </pre>
          ) : (
            <JsonBlock value={asset.license.evidence} maxHeight={200} />
          )}
        </details>
      )}
      <details className="result-box">
        <summary className="cell-strong" style={{ cursor: 'pointer' }}>
          metadata（去敏）與原始 JSON
        </summary>
        <JsonBlock value={asset} maxHeight={320} />
      </details>
      <InfoNote tone="info">
        token 不在任何 URL：縮圖／內容皆以 <span className="mono">fetch + Authorization: Bearer</span> 取得 Blob 後建立{' '}
        <span className="mono">blob:</span> URL；切換 asset／關閉／unmount 會自動{' '}
        <span className="mono">revokeObjectURL</span>。
      </InfoNote>
    </div>
  );
}
