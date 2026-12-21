import { useEffect, useRef, useState, type SyntheticEvent } from 'react';
import { api } from '../lib/api';
import type { ClipEditOut } from '../lib/backendTypes';
import { BlobUrlRegistry } from '../lib/blobUrl';
import { Badge, InfoNote } from './ui';

export interface ClipPlaybackWindow {
  /** Source in-point (trim head) in seconds. */
  startSec: number;
  /** Source out-point (total minus trim tail) in seconds. */
  endSec: number;
  sourceDurationSec: number;
  /** Duration on the edited timeline after speed. */
  outputDurationSec: number;
  effectiveFrames: number;
  totalFrames: number;
  speed: number;
  fps: number;
}

/** Derive the playable source window for one cut clip from its timeline edit. */
export function clipPlaybackWindow(
  edit: ClipEditOut | undefined,
  fallbackFrames: number,
  fps = 24,
): ClipPlaybackWindow {
  const rate = Number.isFinite(fps) && fps > 0 ? fps : 24;
  const total = Math.max(1, Math.round(edit?.total_frames ?? fallbackFrames ?? 294));
  const head = Math.max(0, Math.round(edit?.trim_head_frames ?? 0));
  const tail = Math.max(0, Math.round(edit?.trim_tail_frames ?? 0));
  const effectiveFrames = Math.max(1, total - head - tail);
  const rawSpeed = Number(edit?.speed ?? 1);
  const speed = Number.isFinite(rawSpeed) ? Math.min(4, Math.max(0.25, rawSpeed)) : 1;
  return {
    startSec: head / rate,
    endSec: (total - tail) / rate,
    sourceDurationSec: total / rate,
    outputDurationSec: effectiveFrames / (rate * speed),
    effectiveFrames,
    totalFrames: total,
    speed,
    fps: rate,
  };
}

function playbackRange(
  playWindow: ClipPlaybackWindow,
  videoDuration: number | null,
): { startSec: number; endSec: number; clampedByMedia: boolean } {
  const mediaEnd =
    videoDuration !== null && Number.isFinite(videoDuration) && videoDuration > 0
      ? videoDuration
      : playWindow.endSec;
  const cutEnd = Math.min(playWindow.endSec, mediaEnd);
  const maxStart = Math.max(0, cutEnd - 0.02);
  const cutStart = Math.max(0, Math.min(playWindow.startSec, maxStart));
  if (cutEnd <= cutStart) {
    return { startSec: 0, endSec: mediaEnd, clampedByMedia: true };
  }
  return {
    startSec: cutStart,
    endSec: cutEnd,
    clampedByMedia: mediaEnd + 1e-6 < playWindow.endSec,
  };
}

/**
 * Single cut-clip preview player.
 *
 * Fetches the render video through ``GET /api/v1/assets/{render_id}/content``
 * with the Authorization header (token never enters a URL), creates a short
 * lived blob URL, and plays only the clip's trimmed source window
 * (``trim_head_frames`` → ``total_frames - trim_tail_frames``) at the clip's
 * playback speed. Playback stops automatically at the window end.
 */
export function ClipPlayer({
  renderId,
  edit,
  fallbackFrames = 294,
  fps = 24,
}: {
  renderId: string | null;
  edit?: ClipEditOut;
  fallbackFrames?: number;
  fps?: number;
}) {
  const registryRef = useRef<BlobUrlRegistry | null>(null);
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const pendingPlayRef = useRef(false);
  const seqRef = useRef(0);
  const [status, setStatus] = useState<'empty' | 'loading' | 'ready' | 'error'>('empty');
  const [error, setError] = useState<string | null>(null);
  const [videoUrl, setVideoUrl] = useState<string | null>(null);
  const [videoDuration, setVideoDuration] = useState<number | null>(null);
  const [playing, setPlaying] = useState(false);
  const [currentTime, setCurrentTime] = useState(0);

  const playWindow = clipPlaybackWindow(edit, fallbackFrames, fps);

  const getRegistry = (): BlobUrlRegistry => {
    if (!registryRef.current) registryRef.current = new BlobUrlRegistry();
    return registryRef.current;
  };

  useEffect(() => {
    seqRef.current += 1;
    pendingPlayRef.current = false;
    registryRef.current?.releaseAll();
    setStatus('empty');
    setError(null);
    setVideoUrl(null);
    setVideoDuration(null);
    setPlaying(false);
    setCurrentTime(0);
  }, [renderId]);

  useEffect(
    () => () => {
      seqRef.current += 1;
      registryRef.current?.releaseAll();
      registryRef.current = null;
    },
    [],
  );

  const load = async (autoplay: boolean) => {
    if (!renderId) return;
    const seq = ++seqRef.current;
    pendingPlayRef.current = autoplay;
    setStatus('loading');
    setError(null);
    try {
      const result = await api.fetchAssetBlob(renderId, 'content');
      if (seq !== seqRef.current) return;
      const url = getRegistry().set('content', result.blob);
      if (!url) throw new Error('此環境不支援物件 URL（URL.createObjectURL 不可用）');
      setVideoUrl(url);
      setStatus('ready');
    } catch (err) {
      if (seq !== seqRef.current) return;
      pendingPlayRef.current = false;
      setStatus('error');
      setPlaying(false);
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const startPendingPlay = (video: HTMLVideoElement) => {
    if (!pendingPlayRef.current) return;
    pendingPlayRef.current = false;
    video.muted = true;
    video.play().catch((err: unknown) => {
      setPlaying(false);
      setError(err instanceof Error ? err.message : String(err));
    });
  };

  const handleLoadedMetadata = (event: SyntheticEvent<HTMLVideoElement>) => {
    const video = event.currentTarget;
    const duration =
      Number.isFinite(video.duration) && video.duration > 0 ? video.duration : null;
    setVideoDuration(duration);
    const range = playbackRange(playWindow, duration);
    video.muted = true;
    video.playbackRate = playWindow.speed;
    try {
      video.currentTime = range.startSec;
    } catch {
      /* metadata may be reset by the browser; onCanPlay retries playback */
    }
    setCurrentTime(range.startSec);
    startPendingPlay(video);
  };

  const handleTimeUpdate = (event: SyntheticEvent<HTMLVideoElement>) => {
    const video = event.currentTarget;
    const range = playbackRange(playWindow, videoDuration);
    setCurrentTime(video.currentTime);
    if (video.currentTime >= range.endSec - 0.03) {
      video.pause();
      try {
        video.currentTime = range.endSec;
      } catch {
        /* ignore */
      }
      setCurrentTime(range.endSec);
    }
  };

  const handleSeeked = (event: SyntheticEvent<HTMLVideoElement>) => {
    const video = event.currentTarget;
    const range = playbackRange(playWindow, videoDuration);
    if (video.currentTime < range.startSec - 0.02) {
      video.currentTime = range.startSec;
    } else if (video.currentTime > range.endSec + 0.02) {
      video.pause();
      video.currentTime = range.endSec;
    }
  };

  const togglePlayback = async () => {
    if (!renderId) return;
    if (status === 'empty' || status === 'error') {
      await load(true);
      return;
    }
    if (status === 'loading') return;
    const video = videoRef.current;
    if (!video) return;
    if (video.paused) {
      const range = playbackRange(playWindow, videoDuration);
      if (
        video.currentTime >= range.endSec - 0.05 ||
        video.currentTime < range.startSec - 0.02
      ) {
        video.currentTime = range.startSec;
      }
      video.playbackRate = playWindow.speed;
      try {
        await video.play();
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err));
        setPlaying(false);
      }
    } else {
      video.pause();
    }
  };

  if (!renderId) {
    return (
      <div className="panel-foot-note" data-clip-player-empty>
        尚未選取片段；在時間線上點選片段即可預覽播放。
      </div>
    );
  }

  const mediaRange = playbackRange(playWindow, videoDuration);
  const progressPct =
    mediaRange.endSec > mediaRange.startSec
      ? Math.min(
          100,
          Math.max(
            0,
            ((currentTime - mediaRange.startSec) /
              (mediaRange.endSec - mediaRange.startSec)) *
              100,
          ),
        )
      : 0;

  return (
    <div
      className="result-box"
      data-clip-player={renderId}
      data-clip-start={mediaRange.startSec.toFixed(3)}
      data-clip-end={mediaRange.endSec.toFixed(3)}
    >
      <div className="inline-tags" style={{ justifyContent: 'space-between' }}>
        <span className="inline-tags">
          <Badge tone="info">cut 片段播放器</Badge>
          <span className="mono small">{renderId}</span>
          <Badge tone={status === 'ready' ? 'ok' : status === 'error' ? 'danger' : 'neutral'}>
            {status === 'empty'
              ? '尚未載入'
              : status === 'loading'
                ? '載入中…'
                : status === 'ready'
                  ? '已載入'
                  : '載入失敗'}
          </Badge>
        </span>
        <span className="cell-sub mono small">
          片段 {playWindow.startSec.toFixed(2)}s → {playWindow.endSec.toFixed(2)}s · 輸出{' '}
          {playWindow.outputDurationSec.toFixed(2)}s @ {playWindow.speed}x
        </span>
      </div>

      <div className="stack">
        <div className="cell-sub">
          來源 {playWindow.sourceDurationSec.toFixed(2)}s（{playWindow.totalFrames} 幀 @ {playWindow.fps}fps；有效{' '}
          {playWindow.effectiveFrames} 幀）
          {mediaRange.clampedByMedia && videoDuration !== null
            ? ` · 媒體實際長度 ${videoDuration.toFixed(2)}s，播放將在 ${mediaRange.endSec.toFixed(2)}s 停止`
            : ''}
        </div>

        {videoUrl ? (
          <video
            ref={videoRef}
            src={videoUrl}
            data-clip-video
            controls
            muted
            playsInline
            preload="metadata"
            onLoadedMetadata={handleLoadedMetadata}
            onCanPlay={(event) => startPendingPlay(event.currentTarget)}
            onTimeUpdate={handleTimeUpdate}
            onSeeked={handleSeeked}
            onPlay={() => setPlaying(true)}
            onPause={() => setPlaying(false)}
            onEnded={() => setPlaying(false)}
            style={{
              width: '100%',
              maxHeight: 320,
              background: '#000',
              borderRadius: 8,
              border: '1px solid var(--border)',
            }}
          />
        ) : (
          <div className="cell-sub">
            尚未載入影片：按「播放片段」以 Bearer token 取得{' '}
            <span className="mono">GET /api/v1/assets/{renderId}/content</span>（blob URL，token
            不進 URL）。
          </div>
        )}

        <div className="cutpoint-progress">
          <div
            style={{
              height: 6,
              borderRadius: 3,
              background: 'var(--border)',
              overflow: 'hidden',
              flex: 1,
            }}
          >
            <div
              data-clip-progress
              style={{
                width: `${progressPct}%`,
                height: '100%',
                background: 'var(--accent, #3b82f6)',
              }}
            />
          </div>
          <span className="mono small">
            {Math.max(0, currentTime - mediaRange.startSec).toFixed(2)}s /{' '}
            {Math.max(0, mediaRange.endSec - mediaRange.startSec).toFixed(2)}s
          </span>
        </div>

        <div className="inline-tags">
          <button
            type="button"
            className="btn btn-primary btn-sm"
            disabled={status === 'loading'}
            onClick={togglePlayback}
          >
            {status === 'loading'
              ? '載入中…'
              : playing
                ? '暫停片段'
                : '播放片段'}
          </button>
          <button
            type="button"
            className="btn btn-sm"
            disabled={status !== 'ready'}
            onClick={() => {
              const video = videoRef.current;
              if (!video) return;
              video.pause();
              video.currentTime = playbackRange(playWindow, videoDuration).startSec;
            }}
          >
            ⏮ 回到片段開頭
          </button>
        </div>

        {error && (
          <InfoNote tone="danger">
            <span data-clip-player-error>
              無法載入片段 {renderId}：{error}
            </span>
          </InfoNote>
        )}
        <div className="panel-foot-note">
          只播放此 cut 片段的來源時間範圍（trim 後）；播放到片段結尾自動停止。預覽為靜音 blob
          播放，不影響交付輸出。
        </div>
      </div>
    </div>
  );
}
