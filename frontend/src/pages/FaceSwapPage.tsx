import type { PageProps } from '../lib/nav';
import { LiveFaceSwapPage } from './live/LiveFaceSwapPage';

/**
 * 影片換臉 / 換人頁：本地 ComfyUI H3 FaceRefine（修臉／換臉）。
 *
 * live 模式走 HttpTelaApi（GET /face-swap/status、POST /face-swap/jobs、
 * GET /face-swap/jobs/{id}、POST /face-swap/jobs/{id}/cancel、GET /face-swap/history），
 * mock 模式走 MockTelaApi。
 */
export function FaceSwapPage(props: PageProps) {
  return <LiveFaceSwapPage {...props} />;
}
