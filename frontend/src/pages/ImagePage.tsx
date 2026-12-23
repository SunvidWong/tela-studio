import type { PageProps } from '../lib/nav';
import { LiveImagePage } from './live/LiveImagePage';

/**
 * 生圖頁：本地 ComfyUI（Krea2 白玉 AIO 文生圖）。
 *
 * 表單、狀態、結果畫廊與歷史共用同一套 API client：live 模式走
 * HttpTelaApi（GET /images/comfyui/status、/images/presets、POST /images/generate、
 * GET /images/jobs/{id}、GET /images/history），mock 模式走 MockTelaApi。
 */
export function ImagePage(props: PageProps) {
  return <LiveImagePage {...props} />;
}
