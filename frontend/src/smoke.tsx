// SSR／import 冒煙測試（不發真實 HTTP）：由 scripts/smoke-ssr.mjs 透過 Vite ssrLoadModule 載入執行。
import { createElement, type ComponentType } from 'react';
import { renderToString } from 'react-dom/server';
import { Shell } from './components/Shell';
import { ApiConnectionPanel } from './components/ApiConnectionPanel';
import {
  ApiError,
  HttpTelaApi,
  api,
  createApiClient,
  describeApiError,
  maskToken,
  parseSseText,
  validatePromptText,
} from './lib/api';
import type { PageProps, RouteId } from './lib/nav';
import { OverviewPage } from './pages/OverviewPage';
import { SeriesPage } from './pages/SeriesPage';
import { ScriptStoryboardPage } from './pages/ScriptStoryboardPage';
import { EpisodeDetailPage } from './pages/EpisodeDetailPage';
import { PromptWorkshopPage } from './pages/PromptWorkshopPage';
import { JobsPage } from './pages/JobsPage';
import { ReviewCenterPage } from './pages/ReviewCenterPage';
import { TimelinePage } from './pages/TimelinePage';
import { MusicSfxPage } from './pages/MusicSfxPage';
import { VoicePage } from './pages/VoicePage';
import { AssetsPage } from './pages/AssetsPage';
import { ModelsRoutesPage } from './pages/ModelsRoutesPage';
import { AgentApiPage } from './pages/AgentApiPage';
import { TrainingSkillPage } from './pages/TrainingSkillPage';
import { SettingsPage } from './pages/SettingsPage';
import { LiveOverviewPage } from './pages/live/LiveOverviewPage';
import { LiveSeriesPage } from './pages/live/LiveSeriesPage';
import { LiveScriptStoryboardPage } from './pages/live/LiveScriptStoryboardPage';
import { LiveEpisodeDetailPage } from './pages/live/LiveEpisodeDetailPage';
import { LivePromptWorkshopPage } from './pages/live/LivePromptWorkshopPage';
import { LiveJobsPage } from './pages/live/LiveJobsPage';
import { LiveReviewCenterPage } from './pages/live/LiveReviewCenterPage';
import { LiveModelsRoutesPage } from './pages/live/LiveModelsRoutesPage';

interface SmokePage {
  name: string;
  Component: ComponentType<PageProps>;
}

const MOCK_PAGES: SmokePage[] = [
  { name: 'OverviewPage(mock)', Component: OverviewPage },
  { name: 'SeriesPage(mock)', Component: SeriesPage },
  { name: 'ScriptStoryboardPage(mock)', Component: ScriptStoryboardPage },
  { name: 'EpisodeDetailPage(mock)', Component: EpisodeDetailPage },
  { name: 'PromptWorkshopPage(mock)', Component: PromptWorkshopPage },
  { name: 'JobsPage(mock)', Component: JobsPage },
  { name: 'ReviewCenterPage(mock)', Component: ReviewCenterPage },
  { name: 'TimelinePage(mock)', Component: TimelinePage },
  { name: 'MusicSfxPage(mock)', Component: MusicSfxPage },
  { name: 'VoicePage(mock)', Component: VoicePage },
  { name: 'AssetsPage(mock)', Component: AssetsPage },
  { name: 'ModelsRoutesPage(mock)', Component: ModelsRoutesPage },
  { name: 'AgentApiPage(mock)', Component: AgentApiPage },
  { name: 'TrainingSkillPage(mock)', Component: TrainingSkillPage },
  { name: 'SettingsPage(mock)', Component: SettingsPage },
];

const LIVE_PAGES: SmokePage[] = [
  { name: 'LiveOverviewPage', Component: LiveOverviewPage },
  { name: 'LiveSeriesPage', Component: LiveSeriesPage },
  { name: 'LiveScriptStoryboardPage', Component: LiveScriptStoryboardPage },
  { name: 'LiveEpisodeDetailPage', Component: LiveEpisodeDetailPage },
  { name: 'LivePromptWorkshopPage', Component: LivePromptWorkshopPage },
  { name: 'LiveJobsPage', Component: LiveJobsPage },
  { name: 'LiveReviewCenterPage', Component: LiveReviewCenterPage },
  { name: 'LiveModelsRoutesPage', Component: LiveModelsRoutesPage },
];

function check(condition: boolean, message: string): void {
  if (!condition) throw new Error(`smoke check failed: ${message}`);
}

export async function runSmoke(): Promise<{
  mockPages: string[];
  livePages: string[];
  checks: string[];
}> {
  const noop = (_route: RouteId) => undefined;
  const mockPages: string[] = [];
  for (const { name, Component } of MOCK_PAGES) {
    const html = renderToString(createElement(Component, { onNavigate: noop }));
    check(html.length > 0, `${name} rendered empty`);
    mockPages.push(`${name}:${html.length}`);
  }

  const shellHtml = renderToString(
    createElement(
      Shell,
      {
        route: 'overview',
        onNavigate: noop,
        theme: 'dark',
        onToggleTheme: () => undefined,
        children: createElement(OverviewPage, { onNavigate: noop }),
      },
    ),
  );
  check(shellHtml.includes('Tela Studio'), 'Shell SSR did not contain brand');
  mockPages.push(`Shell:${shellHtml.length}`);

  const connectionPanelHtml = renderToString(createElement(ApiConnectionPanel));
  check(connectionPanelHtml.length > 0, 'ApiConnectionPanel rendered empty');
  mockPages.push(`ApiConnectionPanel:${connectionPanelHtml.length}`);

  const livePages: string[] = [];
  for (const { name, Component } of LIVE_PAGES) {
    const html = renderToString(createElement(Component, { onNavigate: noop }));
    check(html.length > 0, `${name} rendered empty`);
    livePages.push(`${name}:${html.length}`);
  }

  const checks: string[] = [];
  const client = createApiClient();
  check(client.mode === 'mock', 'default mode should be mock');
  checks.push(`createApiClient().mode=${client.mode}`);

  const http = new HttpTelaApi('http://127.0.0.1:7860/api/v1/', 500);
  check(http.mode === 'live', 'HttpTelaApi.mode should be live');
  check(http.baseUrl === 'http://127.0.0.1:7860/api/v1', 'HttpTelaApi baseUrl should strip trailing slash');
  checks.push(`HttpTelaApi.baseUrl=${http.baseUrl}`);

  // MockTelaApi 不得發任何 HTTP：用 fetch guard 驗證。
  const originalFetch = globalThis.fetch;
  let fetchCalled = false;
  globalThis.fetch = ((..._args: Parameters<typeof fetch>) => {
    void _args;
    fetchCalled = true;
    return Promise.reject(new Error('unexpected fetch during mock smoke'));
  }) as typeof fetch;
  try {
    const health = await api.health();
    check(health.status === 'ok', 'mock health status');
    const host = await api.systemHost();
    check(typeof host.system === 'string', 'mock host system');
    const engines = await api.listEngines();
    check(engines.length >= 1, 'mock engines');
    const series = await api.listSeries();
    check(series.length >= 1 && Array.isArray(series[0].characters), 'mock series');
    const episodes = await api.listEpisodes(series[0].id);
    check(episodes.length >= 1, 'mock episodes');
    const episode = await api.getEpisode('EP07');
    check(episode.shots.length >= 1, 'mock episode EP07 shots');
    const script = await api.getScript('EP07');
    check(Array.isArray(script.script.segments), 'mock script storyboard');
    const validation = await api.validateScript('EP07', { script: script.script });
    check(typeof validation.valid === 'boolean', 'mock validate script');
    const tasks = await api.listPromptTasks('open');
    check(Array.isArray(tasks), 'mock prompt tasks');
    const episodeTasks = await api.listEpisodePromptTasks('EP07');
    check(episodeTasks.count === episodeTasks.tasks.length, 'mock episode prompt tasks');
    const reviews = await api.getReviewQueue({ status: 'pending' });
    check(Array.isArray(reviews), 'mock review queue');
    const audit = await api.getEpisodeAuditReport('EP07');
    check(audit.episode_id === 'EP07' && audit.gates.Q2.total >= 0, 'mock audit report');
    const jobs = await api.listJobs();
    check(jobs.length >= 1, 'mock jobs');
    const job = await api.getJob(jobs[0].id);
    check(job.id === jobs[0].id, 'mock job detail');
    const renders = await api.listShotRenders('EP07-03');
    check(renders.length >= 1, 'mock shot renders');
    const render = await api.getRender(renders[0].id);
    check(render.id === renders[0].id, 'mock render detail');
    const providers = await api.listProviders();
    check(providers.length >= 1, 'mock providers');
    const routes = await api.listModelRoutes();
    check(routes.length >= 1, 'mock model routes');
    const usage = await api.getUsage();
    check(usage.items.length === usage.count, 'mock usage response');
    const vlm = await api.vlmReview('r_mock');
    check(vlm.shadow === true && vlm.checks.length >= 1, 'mock vlm review');
    checks.push(`mock endpoints: engines=${engines.length}, series=${series.length}, tasks=${tasks.length}, reviews=${reviews.length}, jobs=${jobs.length}, routes=${routes.length}, usage=${usage.count}`);
  } finally {
    globalThis.fetch = originalFetch;
  }
  check(!fetchCalled, 'MockTelaApi must not call fetch');

  const validPrompt = [
    'integrated_multimodal_description: 3dsrx, timeline 0.00s to 12.25s.',
    'overall_soundscape: clear dialogue.',
    'non_diegetic_music: low volume under the dialogue, fade at 12.25s.',
  ].join('\n');
  check(validatePromptText(validPrompt, '3dsrx').length === 0, 'validatePromptText should accept valid prompt');
  check(validatePromptText('empty', '3dsrx').length >= 3, 'validatePromptText should flag invalid prompt');

  const masked = maskToken('tela_agent_1234567890abcd');
  check(masked.includes('••••') && !masked.includes('1234567890'), 'maskToken must mask middle');
  check(maskToken('') === '（未設定）', 'maskToken empty placeholder');

  const authInfo = describeApiError(new ApiError(401, 'unauthorized'));
  check(authInfo.auth && authInfo.status === 401, 'describeApiError 401');
  const staleInfo = describeApiError(new ApiError(409, 'stale_version'));
  check(staleInfo.stale && staleInfo.status === 409, 'describeApiError 409 stale');
  const netInfo = describeApiError(new ApiError(0, 'network_error', 'network', { kind: 'network' }));
  check(netInfo.offline && netInfo.hint.includes('CORS'), 'describeApiError network/CORS hint');
  const vlmInfo = describeApiError(new ApiError(503, 'vlm_unavailable'));
  check(vlmInfo.status === 503 && vlmInfo.hint.includes('VLM'), 'describeApiError vlm_unavailable 503');
  const invalidInfo = describeApiError(
    new ApiError(422, 'invalid_input', 'validation', { details: { problems: [{ path: 'segments[0]', message: 'bad' }] } }),
  );
  check(invalidInfo.validation && invalidInfo.problems.length === 1, 'describeApiError 422 problems');

  const sseBlocks = parseSseText(
    'retry: 2000\n\nid: 5\ndata: {"cursor":5,"type":"job.queued","target":"job_1","payload":{}}\n\n',
  );
  check(sseBlocks.length === 2, 'parseSseText block count');
  const dataBlock = sseBlocks.find((block) => block.data);
  check(
    Boolean(dataBlock && dataBlock.data && (JSON.parse(dataBlock.data) as { cursor?: number }).cursor === 5),
    'parseSseText data frame',
  );
  checks.push('pure helpers: validatePromptText, maskToken, describeApiError, parseSseText OK');

  return { mockPages, livePages, checks };
}
