import { useEffect, useRef, useState } from 'react';
import { api, describeApiError } from '../lib/api';
import { assetDisplayName, assetMediaKind, assetTypeLabel, type AssetMediaKind } from '../lib/assetMedia';
import type { AssetOut } from '../lib/backendTypes';
import { BlobUrlRegistry } from '../lib/blobUrl';
import { ErrorBlock, LoadingBlock } from './LiveStates';
import { JsonBlock } from './LiveHelpers';
import { Badge, InfoNote } from './ui';

function FallbackSvg({ label = '無預覽資料' }: { label?: string }) {
  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      viewBox="0 0 320 180"
      role="img"
      aria-label={`asset placeholder：${label}`}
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

/**
 * Asset 縮圖與內容預覽：
 * - 一律用 api.fetchAssetBlob()（fetch + Authorization: Bearer）取得 Blob；
 *   token 不會出現在 <img src>／<video src>／<audio src> 或任何 URL。
 * - blob: URL 由 BlobUrlRegistry 管理，切換 asset／關閉／unmount 時 revokeObjectURL。
 * - 無資料或請求失敗時顯示 SVG placeholder／錯誤提示。
 */
export function AssetPreview({ asset, onClose }: { asset: AssetOut; onClose?: () => void }) {
  const registryRef = useRef<BlobUrlRegistry | null>(null);
  const [thumbUrl, setThumbUrl] = useState<string | null>(null);
  const [thumbLoading, setThumbLoading] = useState(true);
  const [thumbError, setThumbError] = useState<Error | null>(null);
  const [contentUrl, setContentUrl] = useState<string | null>(null);
  const [contentLoading, setContentLoading] = useState(false);
  const [contentError, setContentError] = useState<Error | null>(null);
  const [contentType, setContentType] = useState<string | null>(null);
  const [textPreview, setTextPreview] = useState<string | null>(null);
  const [contentKind, setContentKind] = useState<AssetMediaKind | null>(null);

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
      .fetchAssetBlob(asset.id, 'thumb')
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

  const mediaKind = assetMediaKind(asset);

  const loadContent = async () => {
    setContentLoading(true);
    setContentError(null);
    try {
      const result = await api.fetchAssetBlob(asset.id, 'content');
      const declared = assetMediaKind(asset);
      const byHeader: AssetMediaKind = result.contentType.startsWith('image/')
        ? 'image'
        : result.contentType.startsWith('video/')
          ? 'video'
          : result.contentType.startsWith('audio/')
            ? 'audio'
            : result.contentType.startsWith('text/') || result.contentType.includes('json') || result.contentType.includes('xml')
              ? 'text'
              : declared;
      setContentKind(byHeader);
      setContentType(result.contentType);
      if (byHeader === 'text') {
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

  const sortedMeta = Object.entries(asset.metadata ?? {});

  return (
    <div className="result-box asset-preview">
      <div className="inline-tags" style={{ justifyContent: 'space-between' }}>
        <span className="inline-tags">
          <Badge tone="info">Asset 詳情與預覽</Badge>
          <span className="mono small">{asset.id}</span>
          <Badge tone="neutral">{assetTypeLabel(asset)}</Badge>
          <Badge tone="muted">預覽：{mediaKind}</Badge>
        </span>
        {onClose && (
          <button type="button" className="btn btn-sm" onClick={onClose}>
            關閉詳情（釋放 blob URL）
          </button>
        )}
      </div>

      <div className="cell-strong">{assetDisplayName(asset)}</div>

      <div className="grid-2">
        <div className="stack">
          <div className="cell-sub">縮圖（GET /assets/{'{id}'}/thumb，fetch + Authorization → blob URL）</div>
          {thumbLoading && <LoadingBlock label="讀取縮圖中…" />}
          {!thumbLoading && thumbUrl && (
            <img
              src={thumbUrl}
              alt={`asset ${asset.id} thumbnail`}
              style={{ width: '100%', maxWidth: 360, borderRadius: 10, border: '1px solid var(--border)' }}
            />
          )}
          {!thumbLoading && !thumbUrl && (
            <>
              <FallbackSvg label="縮圖無法載入" />
              {thumbError && (
                <div className="cell-sub">
                  {describeApiError(thumbError).title}：{describeApiError(thumbError).message}
                </div>
              )}
            </>
          )}
          {thumbUrl && <div className="cell-sub mono small">blob: URL 已建立（不含 token；關閉時釋放）</div>}
        </div>

        <div className="stack">
          <div className="cell-sub">內容（GET /assets/{'{id}'}/content，fetch + Authorization → blob URL）</div>
          {asset.content_url ? (
            <>
              <div className="inline-tags">
                <button type="button" className="btn btn-sm btn-primary" onClick={loadContent} disabled={contentLoading}>
                  {contentLoading ? '讀取內容中…' : contentUrl || textPreview !== null ? '重新載入內容' : '載入內容預覽'}
                </button>
                {(contentUrl || textPreview !== null) && (
                  <button type="button" className="btn btn-sm" onClick={releaseContent}>
                    釋放內容 blob URL
                  </button>
                )}
                {contentType && <Badge tone="neutral">{contentType}</Badge>}
              </div>
              {contentLoading && <LoadingBlock label="下載 asset 內容中…" />}
              {contentError && <ErrorBlock error={contentError} title="讀取 asset 內容失敗" />}
              {!contentLoading && contentError && <FallbackSvg label="內容無預覽" />}
              {!contentLoading && !contentError && contentUrl === null && textPreview === null && (
                <InfoNote tone="info">
                  尚未載入內容。內容端點需要 Bearer token，因此不使用未認證的直連 URL；請按「載入內容預覽」以 fetch 取得 blob。
                </InfoNote>
              )}
              {contentKind === 'image' && contentUrl && (
                <img
                  src={contentUrl}
                  alt={`asset ${asset.id} content`}
                  style={{ width: '100%', maxWidth: 420, borderRadius: 10, border: '1px solid var(--border)' }}
                />
              )}
              {contentKind === 'video' && contentUrl && (
                <video controls src={contentUrl} style={{ width: '100%', maxWidth: 480, borderRadius: 10, background: '#000' }} />
              )}
              {contentKind === 'audio' && contentUrl && (
                <audio controls src={contentUrl} style={{ width: '100%' }} />
              )}
              {contentKind === 'text' && textPreview !== null && (
                <pre className="code-block" style={{ maxHeight: 240, overflow: 'auto', whiteSpace: 'pre-wrap' }}>
                  {textPreview}
                </pre>
              )}
              {contentKind === 'binary' && contentUrl && (
                <div className="stack">
                  <div className="cell-sub">此格式沒有內建播放器，提供 blob URL 下載預覽（不含 token）。</div>
                  <a className="btn btn-sm" href={contentUrl} download={`${asset.id}.bin`}>
                    下載 {asset.id}
                  </a>
                </div>
              )}
              {contentUrl && <div className="cell-sub mono small">內容 blob: URL 已建立（關閉／重新載入／釋放時 revokeObjectURL）</div>}
            </>
          ) : (
            <InfoNote tone="warn">
              後端回傳的 content_url 為 null（可能檔案不存在或路徑不在 data_root 可安全存取範圍）；無法預覽內容。
            </InfoNote>
          )}
        </div>
      </div>

      <div className="kv-grid">
        <div className="kv">
          <span className="kv-key">kind / type</span>
          <span className="kv-val mono">
            {asset.kind} / {asset.type ?? '—'}
            {asset.artifact_kind ? `（artifact ${asset.artifact_kind}）` : ''}
          </span>
        </div>
        <div className="kv">
          <span className="kv-key">來源</span>
          <span className="kv-val mono small">
            {[asset.provider, asset.model, asset.created_by].filter(Boolean).join(' · ') || '—'}
          </span>
        </div>
        <div className="kv">
          <span className="kv-key">series / episode / shot</span>
          <span className="kv-val mono small">
            {[asset.series_id, asset.episode_id, asset.shot_id].filter(Boolean).join(' / ') || '—'}
          </span>
        </div>
        <div className="kv">
          <span className="kv-key">建立時間</span>
          <span className="kv-val mono small">{asset.created_at ?? '—'}</span>
        </div>
        <div className="kv">
          <span className="kv-key">path</span>
          <span className="kv-val mono small">{asset.path ?? '—'}</span>
        </div>
        <div className="kv">
          <span className="kv-key">sha256 / size</span>
          <span className="kv-val mono small">
            {asset.sha256 ? `${asset.sha256.slice(0, 16)}…` : '—'} · {asset.size_bytes ?? '—'} B
          </span>
        </div>
      </div>

      {sortedMeta.length > 0 && (
        <details className="result-box">
          <summary className="cell-strong" style={{ cursor: 'pointer' }}>
            metadata（去敏後，{sortedMeta.length} 個欄位）
          </summary>
          <JsonBlock value={asset.metadata} maxHeight={200} />
        </details>
      )}
      <details className="result-box">
        <summary className="cell-strong" style={{ cursor: 'pointer' }}>
          完整 asset JSON（GET /assets/{'{id}'}）
        </summary>
        <JsonBlock value={asset} maxHeight={220} />
      </details>
    </div>
  );
}
