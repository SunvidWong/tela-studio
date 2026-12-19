// 目前選取的系列／集數（live 頁面之間共用；只存 localStorage，mock 模式不依賴）。

const SERIES_KEY = 'tela-selected-series';
const EPISODE_KEY = 'tela-selected-episode';
const SELECTION_EVENT = 'tela-selection-changed';

function readValue(key: string): string | null {
  try {
    if (typeof window === 'undefined') return null;
    const value = window.localStorage.getItem(key);
    return value && value.trim() ? value.trim() : null;
  } catch {
    return null;
  }
}

function writeValue(key: string, value: string | null): void {
  if (typeof window === 'undefined') return;
  try {
    if (value && value.trim()) window.localStorage.setItem(key, value.trim());
    else window.localStorage.removeItem(key);
    window.dispatchEvent(new Event(SELECTION_EVENT));
  } catch {
    /* localStorage 不可用時忽略 */
  }
}

export function getSelectedSeriesId(): string | null {
  return readValue(SERIES_KEY);
}

export function setSelectedSeriesId(id: string | null): void {
  writeValue(SERIES_KEY, id);
}

export function getSelectedEpisodeId(): string | null {
  return readValue(EPISODE_KEY);
}

export function setSelectedEpisodeId(id: string | null): void {
  writeValue(EPISODE_KEY, id);
}

export function subscribeSelection(listener: () => void): () => void {
  if (typeof window === 'undefined') return () => undefined;
  window.addEventListener(SELECTION_EVENT, listener);
  window.addEventListener('storage', listener);
  return () => {
    window.removeEventListener(SELECTION_EVENT, listener);
    window.removeEventListener('storage', listener);
  };
}
