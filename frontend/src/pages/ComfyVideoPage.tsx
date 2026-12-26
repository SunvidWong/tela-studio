import type { PageProps } from '../lib/nav';
import { LiveComfyVideoPage } from './live/LiveComfyVideoPage';

/**
 * ComfyUI 視頻頁：本地 ComfyUI SingularityV3（MiniMax H3 TimelineDirector）。
 *
 * live 模式走 HttpTelaApi（GET /comfyui-video/status、/templates、
 * POST /comfyui-video/jobs、GET /comfyui-video/jobs/{id}、cancel、history），
 * mock 模式走 MockTelaApi。
 */
export function ComfyVideoPage(props: PageProps) {
  return <LiveComfyVideoPage {...props} />;
}
