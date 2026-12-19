import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from './api';

/** 輕量操作回饋：setNotice 顯示 3.2 秒後自動消失。 */
export function useNotice(): [string | null, (msg: string) => void] {
  const [notice, setNotice] = useState<string | null>(null);
  const timer = useRef<number | null>(null);

  const push = useCallback((msg: string) => {
    setNotice(msg);
    if (timer.current !== null) window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setNotice(null), 3200);
  }, []);

  useEffect(
    () => () => {
      if (timer.current !== null) window.clearTimeout(timer.current);
    },
    [],
  );

  return [notice, push];
}

export function NoticeBar({ notice, tag }: { notice: string | null; tag?: string }) {
  if (!notice) return null;
  return (
    <div className="notice-bar" role="status" aria-live="polite">
      <span className="notice-icon" aria-hidden="true">
        ✓
      </span>
      {notice}
      <span className="notice-tag">{tag ?? (api.mode === 'mock' ? 'mock 操作，不會送到後端' : 'Live API')}</span>
    </div>
  );
}
