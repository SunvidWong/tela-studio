import { useMemo } from 'react';
import { api } from './api';
import { useLiveResource } from './useLive';

export interface EpisodeOption {
  id: string;
  title: string | null;
  series_id: string;
  status: string | null;
  current_script_version: number;
}

export interface EpisodeOptionsState {
  options: EpisodeOption[];
  loading: boolean;
  error: Error | null;
  reload: () => void;
}

/**
 * Live 頁面共用的集數選單：GET /series → 逐一 GET /series/{id}/episodes。
 * 只讀取既有後端端點，不假設 /episodes 全域清單存在。
 */
export function useEpisodeOptions(enabled = true): EpisodeOptionsState {
  const resource = useLiveResource(async () => {
    const seriesList = await api.listSeries();
    const chunks = await Promise.all(
      seriesList.map(async (series) => {
        const episodes = await api.listEpisodes(series.id);
        return episodes.map<EpisodeOption>((episode) => ({
          id: episode.id,
          title: episode.title,
          series_id: series.id,
          status: episode.status,
          current_script_version: episode.current_script_version,
        }));
      }),
    );
    return chunks.flat();
  }, [], enabled);
  const options = useMemo(() => resource.data ?? [], [resource.data]);
  return { options, loading: resource.loading, error: resource.error, reload: resource.reload };
}

export function pickEpisodeId(options: EpisodeOption[], preferred: string | null): string | null {
  if (options.length === 0) return null;
  if (preferred && options.some((option) => option.id === preferred)) return preferred;
  return options[0].id;
}
