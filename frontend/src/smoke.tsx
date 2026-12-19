// SSR／import 冒煙測試（不發真實 HTTP）：由 scripts/smoke-ssr.mjs 透過 Vite ssrLoadModule 載入執行。
import { createElement, type ComponentType } from 'react';
import { renderToString } from 'react-dom/server';
import { Shell } from './components/Shell';
import { ApiConnectionPanel } from './components/ApiConnectionPanel';
import { AssetPreview } from './components/AssetPreview';
import {
  ApiError,
  HttpTelaApi,
  api,
  artifactContentUrl,
  assetBlobPath,
  createApiClient,
  describeApiError,
  maskToken,
  parseSseText,
  validatePromptText,
} from './lib/api';
import { assetMediaKind } from './lib/assetMedia';
import { BlobUrlRegistry } from './lib/blobUrl';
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
import { LiveTimelinePage } from './pages/live/LiveTimelinePage';
import { LiveMusicSfxPage } from './pages/live/LiveMusicSfxPage';
import { LiveVoicePage } from './pages/live/LiveVoicePage';
import { LiveTrainingSkillPage } from './pages/live/LiveTrainingSkillPage';
import { LiveAssetsPage } from './pages/live/LiveAssetsPage';
import { LiveAgentApiPage } from './pages/live/LiveAgentApiPage';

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
  { name: 'LiveTimelinePage', Component: LiveTimelinePage },
  { name: 'LiveMusicSfxPage', Component: LiveMusicSfxPage },
  { name: 'LiveVoicePage', Component: LiveVoicePage },
  { name: 'LiveTrainingSkillPage', Component: LiveTrainingSkillPage },
  { name: 'LiveAssetsPage', Component: LiveAssetsPage },
  { name: 'LiveAgentApiPage', Component: LiveAgentApiPage },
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
  const originalFetchForLiveSsr = globalThis.fetch;
  let liveSsrFetchCalled = false;
  globalThis.fetch = ((..._args: Parameters<typeof fetch>) => {
    void _args;
    liveSsrFetchCalled = true;
    return Promise.reject(new Error('unexpected fetch during live SSR smoke'));
  }) as typeof fetch;
  try {
    for (const { name, Component } of LIVE_PAGES) {
      const html = renderToString(createElement(Component, { onNavigate: noop }));
      check(html.length > 0, `${name} rendered empty`);
      livePages.push(`${name}:${html.length}`);
    }
  } finally {
    globalThis.fetch = originalFetchForLiveSsr;
  }
  check(!liveSsrFetchCalled, 'live page SSR must not call fetch');

  const checks: string[] = [];
  const client = createApiClient();
  check(client.mode === 'mock', 'default mode should be mock');
  checks.push(`createApiClient().mode=${client.mode}`);

  const http = new HttpTelaApi('http://127.0.0.1:8000/api/v1/', 500);
  check(http.mode === 'live', 'HttpTelaApi.mode should be live');
  check(http.baseUrl === 'http://127.0.0.1:8000/api/v1', 'HttpTelaApi baseUrl should strip trailing slash');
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

    // 剪輯時間線 / tracks / 後期 / 交付（live 頁面依賴的 client 方法；mock 不發 HTTP）
    const cuts = await api.listCuts('EP07');
    check(cuts.count === cuts.cuts.length && cuts.cuts.length >= 1, 'mock cuts list');
    const cut = await api.createCut('EP07', { render_ids: ['r_ep07_01'] });
    check(cut.render_ids.length === 1, 'mock create cut');
    const patchedCut = await api.patchCut(cut.id, { expected_version: cut.version, note: 'mock' });
    check(patchedCut.version === cut.version + 1, 'mock patch cut');
    const approvedCut = await api.approveCut(cut.id, { expected_version: cut.version });
    check(approvedCut.status === 'frozen' && approvedCut.approved_by !== null, 'mock approve cut');
    const impact = await api.impactCut(cut.id, { change_type: 'track', track_type: 'music', asset_id: 'music_colors_v2' });
    check(impact.dry_run === true && impact.audio.length === 1 && impact.requires_new_cut_version === false, 'mock impact preview');
    const tracks = await api.getEpisodeTracks('EP07');
    check(tracks.tracks.length >= 1 && tracks.audio_policy === 'native', 'mock episode tracks');
    const patchedTracks = await api.patchEpisodeTracks('EP07', {
      expected_version: tracks.version,
      tracks: [{ type: 'music', asset_id: 'music_colors_v3', version: 3 }],
    });
    check(patchedTracks.version === tracks.version + 1 && patchedTracks.tracks[0].asset_id === 'music_colors_v3', 'mock patch tracks');
    const assemble = await api.assembleEpisode('EP07', { cut_id: cut.id });
    check(assemble.job_id.length > 0 && assemble.artifact.placeholder === true, 'mock assemble');
    const subtitles = await api.generateSubtitles('EP07', { cut_id: cut.id });
    check(subtitles.cues.length === subtitles.count && subtitles.srt.artifact_id.length > 0, 'mock subtitles');
    const dialogue = await api.dialogueCheck('EP07', { cut_id: cut.id });
    check(dialogue.auto_reject === false && Array.isArray(dialogue.flags), 'mock dialogue check');
    const deliver = await api.deliverEpisode('EP07', { cut_id: cut.id });
    check(deliver.gates.every((gate) => gate.passed) && deliver.deliverables.full_subs.placeholder === true, 'mock deliver');
    check(deliver.deliverables.srt.url?.includes('/artifacts/') === true, 'mock deliverable url');
    const exportDoc = await api.resolveExport('EP07', 'fcpxml', { force: true });
    check(exportDoc.validation.passed === true && exportDoc.content.length > 0, 'mock resolve export fcpxml');
    const edlDoc = await api.resolveExport('EP07', 'edl');
    check(edlDoc.format === 'edl' && edlDoc.resolve_bridge.status === 'planned', 'mock resolve export edl');
    const artifacts = await api.listArtifacts('EP07', 'srt');
    check(artifacts.count === artifacts.artifacts.length, 'mock artifacts list');
    const artifact = await api.getArtifact('EP07', 'art_mock_srt');
    check(artifact.id === 'art_mock_srt', 'mock artifact metadata');
    const artifactText = await api.getArtifactContent('EP07', 'art_mock_srt');
    check(artifactText.length > 0, 'mock artifact content preview');
    check(artifactContentUrl('EP07', 'art_mock_srt').endsWith('/episodes/EP07/artifacts/art_mock_srt/content'), 'artifactContentUrl helper');

    // 音樂與音效
    const musicGen = await api.generateMusic({ prompt: 'mock prompt', duration_sec: 8 });
    check(musicGen.status === 'succeeded' && musicGen.license_status === 'unverified' && musicGen.deliverable === false, 'mock music generate');
    check(musicGen.asset?.metadata.placeholder === true, 'mock music asset metadata placeholder');
    const sfxGen = await api.generateSfx({ prompt: 'mock sfx', duration_sec: 2 });
    check(sfxGen.kind === 'sfx' && sfxGen.license_status === 'unverified', 'mock sfx generate');
    const generation = await api.getAudioGeneration(musicGen.id);
    check(generation.id === musicGen.id, 'mock generation lookup');
    const audioTracks = await api.listAudioTracks({ type: 'music' });
    check(audioTracks.length >= 1 && audioTracks.every((asset) => asset.type === 'music'), 'mock audio tracks filter');
    const library = await api.listMusicLibrary({ license_status: 'verified' });
    check(library.every((asset) => asset.license_status === 'verified'), 'mock music library filter');
    const selection = await api.selectEpisodeMusic('EP07', { asset_id: 'music_colors_v2', track_type: 'music' });
    check(selection.license_status === 'unverified' && selection.warnings.length >= 1 && selection.tracks.length >= 1, 'mock music select');
    const gate = await api.getAudioDeliveryGate({ episode_id: 'EP07', informative: true });
    check(gate.ok === false && gate.blocked.length >= 1 && gate.blocked[0].reasons.includes('license_unverified'), 'mock delivery gate informative');
    let gateBlocked = false;
    try {
      await api.getAudioDeliveryGate({ episode_id: 'EP07' });
    } catch (err) {
      gateBlocked = err instanceof ApiError && err.status === 409 && err.code === 'delivery_blocked';
    }
    check(gateBlocked, 'mock delivery gate non-informative should 409');
    const strategyKeep = await api.getDialogueStrategy({ episode_id: 'EP07', retries: 1, whisper_issues: true });
    check(strategyKeep.should_replace === false && strategyKeep.recommended_action === 'keep_native_audio', 'mock dialogue strategy keep native');
    const strategyReplace = await api.getDialogueStrategy({ episode_id: 'EP07', retries: 2, whisper_issues: true });
    check(strategyReplace.should_replace === true && strategyReplace.recommended_action === 'replace_with_tts_or_external_dub', 'mock dialogue strategy replace');

    // 配音與聲音 / 審批
    const voices = await api.listVoices();
    check(voices.length >= 2 && voices[0].consent_valid.dubbing.valid === true && voices[1].consent_valid.dubbing.valid === false, 'mock voices + consent validity');
    const voice = await api.getVoice('voice_mock_1');
    check(voice.id === 'voice_mock_1' && voice.consent.hash !== null, 'mock voice detail');
    const createdVoice = await api.createVoice({
      name: 'mock voice',
      consent_hash: 'consent_hash_1234',
      consent_scope: ['dubbing'],
      expires_at: '2027-12-31',
    });
    check(createdVoice.status === 'active' && createdVoice.consent.scope.includes('dubbing'), 'mock create voice with consent');
    const designed = await api.designVoice({ name: 'mock design', description: 'mock design voice' });
    check(designed.voice.status === 'designed' && designed.design !== null, 'mock design voice');
    const cloned = await api.cloneVoice('voice_mock_1', {});
    check(cloned.status === 'pending_approval' && cloned.approval_id.length > 0 && cloned.approval.type === 'voice_clone', 'mock clone voice pending approval');
    let cloneBlocked = false;
    try {
      await api.cloneVoice('voice_mock_2', {});
    } catch (err) {
      cloneBlocked = err instanceof ApiError && err.status === 409;
    }
    check(cloneBlocked, 'mock clone without consent should fail 409');
    const revoked = await api.revokeVoice('voice_mock_1', { reason: 'mock revoke' });
    check(revoked.voice.status === 'revoked' && revoked.cascade.audio_assets.length >= 1 && revoked.event === 'voice.consent_revoked', 'mock revoke cascade');
    const approvals = await api.listApprovals({ status: 'pending' });
    check(approvals.length >= 1 && approvals.every((item) => item.status === 'pending'), 'mock approvals filter');
    const approval = await api.getApproval('apr_mock_1');
    check(approval.id === 'apr_mock_1', 'mock approval detail');
    const newApproval = await api.createApproval({ type: 'external_export', target: 'skill_mock_1' });
    check(newApproval.status === 'pending' && newApproval.type === 'external_export', 'mock create approval');
    const approvedApproval = await api.approveApproval('apr_mock_1');
    check(approvedApproval.approval.status === 'approved', 'mock approve approval');
    const rejectedApproval = await api.rejectApproval('apr_mock_1', { reason: 'mock no' });
    check(rejectedApproval.approval.status === 'rejected', 'mock reject approval');
    const dubbing = await api.createDubbingJob({
      episode_id: 'EP07',
      script_version: 1,
      target_language: 'en',
      voice_map: { ollie: 'voice_mock_1' },
      lines: [{ text: 'What color is it?', start_sec: 0.5, end_sec: 2.5 }],
    });
    check(dubbing.status === 'succeeded' && dubbing.results.length >= 1 && dubbing.output !== null, 'mock dubbing job');
    const dubbingEpisode = await api.dubEpisode('EP07', {
      script_version: 1,
      target_language: 'en',
      voice_map: { ollie: 'voice_mock_1' },
    });
    check(dubbingEpisode.episode_id === 'EP07', 'mock dub episode route');
    const dubbingDetail = await api.getDubbingJob(dubbing.id);
    check(dubbingDetail.id === dubbing.id, 'mock dubbing detail');
    const dubbingCancelled = await api.cancelDubbingJob(dubbing.id, { reason: 'mock cancel' });
    check(dubbingCancelled.status === 'cancelled', 'mock dubbing cancel');
    let lipsync501 = false;
    try {
      await api.requestLipsync({ episode_id: 'EP07' });
    } catch (err) {
      lipsync501 = err instanceof ApiError && err.status === 501 && err.code === 'lipsync_planned';
    }
    check(lipsync501, 'mock lipsync should 501 planned');

    // 訓練 Skill 工坊
    const datasets = await api.listTrainingDatasets();
    check(datasets.length >= 1, 'mock training datasets');
    const dataset = await api.createTrainingDataset({ name: 'mock dataset', kind: 'style' });
    check(dataset.status === 'draft' && dataset.kind === 'style', 'mock create dataset');
    const datasetDetail = await api.getTrainingDataset(dataset.id);
    check(Array.isArray(datasetDetail.items), 'mock dataset detail items');
    const datasetItem = await api.addTrainingDatasetItem(dataset.id, { source_type: 'render', source_id: 'r_ep07_01' });
    check(datasetItem.dataset_id === dataset.id && datasetItem.split === 'train', 'mock add dataset item');
    const snapshot = await api.snapshotTrainingDataset(dataset.id, { expected_version: 1 });
    check(snapshot.status === 'frozen' && typeof snapshot.manifest_hash === 'string', 'mock dataset snapshot');
    const manifest = await api.getTrainingDatasetManifest(dataset.id);
    check(typeof manifest.dataset_id === 'string', 'mock dataset manifest');
    const trainingJobs = await api.listTrainingJobs();
    check(trainingJobs.length >= 1 && trainingJobs[0].trainer_adapter === 'fake-trainer', 'mock training jobs');
    const trainingJob = await api.createTrainingJob({ dataset_id: dataset.id, base_model: 'qwen-image-2.1' });
    check(trainingJob.trainer_adapter === 'fake-trainer' && trainingJob.status === 'succeeded' && trainingJob.result.simulated === true, 'mock create training job');
    const trainingJobDetail = await api.getTrainingJob(trainingJob.id);
    check(trainingJobDetail.id === trainingJob.id && Array.isArray(trainingJobDetail.checkpoints), 'mock training job detail');
    const trainingCancelled = await api.cancelTrainingJob(trainingJob.id, { expected_version: 1 });
    check(trainingCancelled.status === 'cancelled', 'mock cancel training job');
    const trainingRetried = await api.retryTrainingJob(trainingJob.id, { expected_version: 1 });
    check(trainingRetried.retry_count === 1 && trainingRetried.status === 'succeeded', 'mock retry training job');
    const evaluation = await api.evaluateTrainingJob(trainingJob.id, { seed: 7 });
    check(evaluation.verdict === 'pass' && evaluation.thresholds_met === true && evaluation.evaluator.name.includes('fake'), 'mock training eval');
    const checkpoints = await api.listTrainingCheckpoints(trainingJob.id);
    check(checkpoints.length >= 1 && checkpoints[0].placeholder === true, 'mock training checkpoints');
    const skills = await api.listTrainingSkills();
    check(skills.length >= 1, 'mock training skills');
    const skill = await api.createTrainingSkill({ name: 'mock skill', semver: '1.0.0', trigger_word: 'mock_trigger' });
    check(skill.status === 'draft' && skill.trigger_word_conflict === false, 'mock create skill');
    const skillDetail = await api.getTrainingSkill(skill.id);
    check(skillDetail.id === skill.id && Array.isArray(skillDetail.known_failures), 'mock skill detail');
    const promoted = await api.promoteTrainingSkill(skill.id, { expected_version: 1 });
    check(promoted.status === 'promoted' && promoted.promoted_by !== null, 'mock promote skill');
    const baked = await api.bakeTrainingSkill(skill.id, { quant: 'int4' });
    check(baked.placeholder === true && baked.quant === 'int4' && baked.command.includes('quantize'), 'mock bake skill');
    const retired = await api.retireTrainingSkill(skill.id, { reason: 'mock retire' });
    check(retired.status === 'retired', 'mock retire skill');
    const exported = await api.exportTrainingSkill(skill.id, 'apr_mock_1');
    check(exported.approved === true && exported.contains_secrets === false && exported.export_id.length > 0, 'mock export skill');

    // Admin / Assets / Audit（W3 admin_api；mock 不發 HTTP）
    const initialKeys = await api.listApiKeys();
    check(initialKeys.length >= 3 && initialKeys.some((key) => key.status === 'revoked'), 'mock api keys list');
    const initialKeysJson = JSON.stringify(initialKeys);
    check(!initialKeysJson.includes('"key"') && !initialKeysJson.includes('key_hash'), 'mock api keys list must not expose key/key_hash');
    check(initialKeys.every((key) => 'key_prefix' in key && 'key_hint' in key && 'last_used_at' in key), 'mock api keys shape');
    const activeKeys = await api.listApiKeys({ status: 'active' });
    check(activeKeys.length >= 1 && activeKeys.every((key) => key.status === 'active'), 'mock api keys status filter');
    const createdKey = await api.createApiKey({
      name: 'Smoke Key',
      agent: 'smoke-agent',
      scopes: ['read', 'produce', 'read'],
      series_scope: ['ollie'],
      rate_limit: 120,
      daily_write_limit: 50,
    });
    check(createdKey.key.length >= 32 && createdKey.token === createdKey.key, 'mock create api key one-time plaintext');
    check(maskToken(createdKey.key).includes('••••') && !maskToken(createdKey.key).includes(createdKey.key.slice(4, 20)), 'one-time key masked for display');
    check(createdKey.scopes.join(',') === 'read,produce' && createdKey.agent === 'smoke-agent', 'mock create api key scopes/agent');
    check(createdKey.key_prefix === createdKey.key.slice(0, 8) && createdKey.key_hint === `${createdKey.key_prefix}…`, 'mock create api key prefix/hint');
    const afterCreate = await api.listApiKeys();
    const afterCreateJson = JSON.stringify(afterCreate);
    check(!afterCreateJson.includes(createdKey.key), 'mock api keys list must not include plaintext key after create');
    check(!afterCreateJson.includes('key_hash') && !afterCreateJson.includes('"key"'), 'mock api keys list has no key material');
    const createdView = afterCreate.find((key) => key.id === createdKey.id);
    check(Boolean(createdView && createdView.key_prefix === createdKey.key_prefix && createdView.status === 'active'), 'mock created key listed with prefix only');
    const byAgent = await api.listApiKeys({ agent: 'smoke-agent' });
    check(byAgent.length === 1 && byAgent[0].id === createdKey.id, 'mock api keys agent filter');
    let createInvalid422 = false;
    try {
      await api.createApiKey({ agent: 'x', scopes: ['bogus'] });
    } catch (err) {
      createInvalid422 = err instanceof ApiError && err.status === 422;
    }
    check(createInvalid422, 'mock create api key invalid scope 422');

    const connections = await api.listAgentConnections();
    const connectionsJson = JSON.stringify(connections);
    check(connections.length === afterCreate.length, 'mock agents connections count');
    check(!connectionsJson.includes('key_hash') && !connectionsJson.includes(createdKey.key) && !connectionsJson.includes('"key"'), 'mock agents connections must not leak keys');
    const smokeConnection = connections.find((item) => item.agent_name === 'smoke-agent');
    check(Boolean(smokeConnection && smokeConnection.scopes.includes('read') && smokeConnection.key_hint === createdKey.key_hint), 'mock agents connections fields');

    const auditAll = await api.listAuditEvents({ limit: 100 });
    check(auditAll.count === auditAll.events.length && auditAll.events.length >= 6, 'mock audit events list');
    check(auditAll.events.every((event, index, arr) => index === 0 || arr[index - 1].cursor < event.cursor), 'mock audit events cursor ascending');
    const auditKey = await api.listAuditEvents({ type: 'api_key' });
    check(auditKey.events.length >= 3 && auditKey.events.every((event) => event.type === 'api_key' || event.type.startsWith('api_key.')), 'mock audit type prefix filter');
    check(auditKey.events.some((event) => event.type === 'api_key.created' && event.actor === 'mock-admin'), 'mock audit api_key.created recorded');
    check(!JSON.stringify(auditKey.events).includes(createdKey.key), 'mock audit must not contain plaintext key');
    const auditActor = await api.listAuditEvents({ actor: 'agent-b-worker' });
    check(auditActor.events.length >= 1 && auditActor.events.every((event) => event.actor === 'agent-b-worker'), 'mock audit actor filter');
    const auditSeries = await api.listAuditEvents({ series: 'ollie' });
    check(auditSeries.events.length >= 1 && auditSeries.events.every((event) => event.series_id === 'ollie'), 'mock audit series filter');
    const auditRange = await api.listAuditEvents({ from: '2026-12-19', to: '2026-12-19' });
    check(auditRange.events.length >= 4 && auditRange.events.every((event) => (event.created_at ?? '').startsWith('2026-12-19')), 'mock audit from/to date filter');
    const auditPage1 = await api.listAuditEvents({ limit: 2 });
    check(auditPage1.count === 2 && auditPage1.has_more === true && auditPage1.next_cursor !== null, 'mock audit cursor page 1');
    const auditPage2 = await api.listAuditEvents({ limit: 2, after: auditPage1.next_cursor ?? undefined });
    check(auditPage2.count === 2 && auditPage2.events[0].cursor > (auditPage1.events[1]?.cursor ?? 0), 'mock audit cursor page 2 after');
    let auditInvalid422 = false;
    try {
      await api.listAuditEvents({ limit: 0 });
    } catch (err) {
      auditInvalid422 = err instanceof ApiError && err.status === 422;
    }
    check(auditInvalid422, 'mock audit invalid limit 422');

    const revokedKey = await api.revokeApiKey(createdKey.id);
    check(revokedKey.status === 'revoked' && revokedKey.revoked_by === 'mock-admin' && Boolean(revokedKey.revoked_at), 'mock revoke api key');
    const afterRevoke = await api.listAuditEvents({ type: 'api_key.revoked' });
    check(afterRevoke.events.some((event) => event.target === createdKey.id), 'mock revoke records audit event');
    const revokedOnly = await api.listApiKeys({ status: 'revoked' });
    check(revokedOnly.some((key) => key.id === createdKey.id), 'mock revoked key listed');
    let revokeMissing404 = false;
    try {
      await api.revokeApiKey('key_does_not_exist');
    } catch (err) {
      revokeMissing404 = err instanceof ApiError && err.status === 404;
    }
    check(revokeMissing404, 'mock revoke missing key 404');
    const secondKey = await api.createApiKey({ agent: 'smoke-delete', scopes: ['read'] });
    const deletedKey = await api.deleteApiKey(secondKey.id);
    check(deletedKey.status === 'revoked' && !JSON.stringify(deletedKey).includes(secondKey.key), 'mock delete api key soft revoke');

    const assetPage = await api.listAssets({ limit: 3, offset: 0 });
    check(assetPage.items.length === 3 && assetPage.total !== null && assetPage.total >= 6, 'mock assets page 1');
    check(assetPage.limit === 3 && assetPage.offset === 0 && assetPage.nextOffset === 3 && assetPage.headersAvailable === true, 'mock assets pagination metadata');
    const assetPage2 = await api.listAssets({ limit: 3, offset: 3 });
    check(assetPage2.items.length >= 1 && assetPage2.items[0].id !== assetPage.items[0].id, 'mock assets page 2');
    const audioAssets = await api.listAssets({ kind: 'audio_asset', limit: 50 });
    check(audioAssets.items.length >= 1 && audioAssets.items.every((asset) => asset.kind === 'audio_asset'), 'mock assets kind audio_asset filter');
    const renderAssets = await api.listAssets({ kind: 'render', limit: 50 });
    check(renderAssets.items.length >= 2 && renderAssets.items.every((asset) => asset.kind === 'render'), 'mock assets kind render filter');
    const voiceAssets = await api.listAssets({ kind: 'voice_profile', limit: 50 });
    check(voiceAssets.items.length >= 1 && voiceAssets.items.every((asset) => asset.kind === 'voice_profile'), 'mock assets kind voice_profile filter');
    const assetDetail = await api.getAsset('audio_m1');
    check(assetDetail.id === 'audio_m1' && assetDetail.content_url === '/api/v1/assets/audio_m1/content' && assetDetail.kind === 'audio_asset', 'mock asset detail');
    check(assetDetail.metadata !== undefined && assetDetail.created_at !== undefined, 'mock asset detail metadata/created_at');
    let assetMissing404 = false;
    try {
      await api.getAsset('asset_does_not_exist');
    } catch (err) {
      assetMissing404 = err instanceof ApiError && err.status === 404;
    }
    check(assetMissing404, 'mock asset detail 404');
    const thumbBlob = await api.fetchAssetBlob('audio_m1', 'thumb');
    check(thumbBlob.blob.size > 0 && thumbBlob.contentType.startsWith('image/svg+xml'), 'mock asset thumb blob');
    const audioBlob = await api.fetchAssetBlob('audio_m1', 'content');
    check(audioBlob.contentType === 'audio/wav' && audioBlob.blob.size > 0, 'mock asset audio content blob');
    const videoBlob = await api.fetchAssetBlob('r_ep07_clip', 'content');
    check(videoBlob.contentType === 'video/mp4', 'mock asset video content blob');
    const imageBlob = await api.fetchAssetBlob('r_ep07_frame', 'content');
    check(imageBlob.contentType === 'image/png', 'mock asset image content blob');
    const srtBlob = await api.fetchAssetBlob('art_ep07_srt', 'content');
    check(srtBlob.contentType.startsWith('text/plain'), 'mock asset text content blob');
    check(assetBlobPath('audio_m1', 'thumb', '/api/v1/') === '/api/v1/assets/audio_m1/thumb', 'assetBlobPath thumb path');
    check(assetBlobPath('audio_m1', 'content', '/api/v1') === '/api/v1/assets/audio_m1/content', 'assetBlobPath content path');
    check(!assetBlobPath('audio_m1', 'thumb', '/api/v1').includes('token'), 'assetBlobPath must not include token');
    check(assetMediaKind(assetDetail) === 'audio' && assetMediaKind(renderAssets.items[0]) === 'video', 'assetMediaKind audio/video');
    check(assetMediaKind(renderAssets.items.find((asset) => asset.type === 'first_frame') ?? renderAssets.items[0]) === 'image', 'assetMediaKind first_frame image');
    const srtAsset = (await api.listAssets({ kind: 'srt', limit: 10 })).items[0];
    check(Boolean(srtAsset) && assetMediaKind(srtAsset) === 'text', 'assetMediaKind srt text');

    checks.push(`mock endpoints: engines=${engines.length}, series=${series.length}, tasks=${tasks.length}, reviews=${reviews.length}, jobs=${jobs.length}, routes=${routes.length}, usage=${usage.count}, cuts=${cuts.count}, artifacts=${artifacts.count}, voices=${voices.length}, approvals=${approvals.length}, datasets=${datasets.length}, trainingJobs=${trainingJobs.length}, skills=${skills.length}, apiKeys=${afterCreate.length}, connections=${connections.length}, audit=${auditAll.count}, assets=${assetPage.total ?? assetPage.items.length}`);
  } finally {
    globalThis.fetch = originalFetch;
  }
  check(!fetchCalled, 'MockTelaApi must not call fetch');
  checks.push(
    'admin/assets/audit mock checks: api-key one-time plaintext + mask + prefix-only list + revoke/delete soft revoke; agents connections no key leak; audit type/actor/from/to/series/limit/after filters; assets pagination/kind/detail/thumb+content blob OK',
  );

  // blob URL 生命週期：建立／覆寫／釋放都必須呼叫 revokeObjectURL（不洩漏 token 到 URL）。
  let createdUrls = 0;
  const revokedUrls: string[] = [];
  const registry = new BlobUrlRegistry({
    createObjectURL: () => {
      createdUrls += 1;
      return `blob:smoke-${createdUrls}`;
    },
    revokeObjectURL: (url) => {
      revokedUrls.push(url);
    },
  });
  const fakeBlob = new Blob(['mock'], { type: 'text/plain' });
  const firstUrl = registry.set('thumb', fakeBlob);
  check(firstUrl === 'blob:smoke-1' && registry.activeCount === 1, 'blob registry create');
  const secondUrl = registry.set('thumb', fakeBlob);
  check(secondUrl === 'blob:smoke-2' && revokedUrls.includes('blob:smoke-1') && registry.activeCount === 1, 'blob registry replaces and revokes old URL');
  const contentUrl = registry.set('content', fakeBlob);
  check(contentUrl === 'blob:smoke-3' && registry.activeCount === 2, 'blob registry keeps thumb+content');
  registry.release('thumb');
  check(registry.activeCount === 1 && !registry.get('thumb') && revokedUrls.includes('blob:smoke-2'), 'blob registry release key');
  registry.releaseAll();
  check(registry.activeCount === 0 && revokedUrls.includes('blob:smoke-3'), 'blob registry releaseAll');
  check(revokedUrls.length === 3, 'blob registry revoke count');

  // AssetPreview SSR（不執行 effect、不發 HTTP）：初始顯示 placeholder／未載入提示，token 不在任何 URL。
  const previewAsset = await api.getAsset('audio_m1');
  const previewHtml = renderToString(createElement(AssetPreview, { asset: previewAsset }));
  check(previewHtml.includes('Asset 詳情與預覽') && previewHtml.includes('audio_m1'), 'AssetPreview SSR renders asset info');
  check(previewHtml.includes('縮圖') && previewHtml.includes('載入內容預覽'), 'AssetPreview SSR renders thumb/content placeholders');
  check(!previewHtml.includes('Authorization: Bearer') && !previewHtml.includes('token='), 'AssetPreview must not embed token in URL');

  // HttpTelaApi：用 fake fetch 驗證 GET /assets 分頁 header 與 asset blob fetch（不發真 HTTP）。
  const fakeCalls: { url: string; method: string; headers: Record<string, string> }[] = [];
  const realFetchForFake = globalThis.fetch;
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
    const headers: Record<string, string> = {};
    if (init?.headers && typeof init.headers === 'object' && !Array.isArray(init.headers)) {
      for (const [key, value] of Object.entries(init.headers as Record<string, string>)) {
        headers[key] = String(value);
      }
    }
    fakeCalls.push({ url, method: init?.method ?? 'GET', headers });
    if (url.includes('/assets?')) {
      return new Response(
        JSON.stringify([
          {
            id: 'a1',
            kind: 'render',
            type: 'video',
            metadata: {},
            content_url: '/api/v1/assets/a1/content',
            thumb_url: '/api/v1/assets/a1/thumb',
          },
        ]),
        {
          status: 200,
          headers: {
            'Content-Type': 'application/json',
            'X-Total-Count': '7',
            'X-Limit': '2',
            'X-Offset': '0',
            'X-Next-Offset': '2',
          },
        },
      );
    }
    if (url.includes('/assets/a1/thumb')) {
      return new Response(new Blob(['<svg></svg>'], { type: 'image/svg+xml' }), {
        status: 200,
        headers: { 'Content-Type': 'image/svg+xml' },
      });
    }
    return new Response(JSON.stringify({ code: 'not_found', message: 'not_found', details: {} }), {
      status: 404,
      headers: { 'Content-Type': 'application/json' },
    });
  }) as typeof fetch;
  try {
    const liveHttp = new HttpTelaApi('http://127.0.0.1:8000/api/v1', 500);
    const livePage = await liveHttp.listAssets({ limit: 2, offset: 0 });
    check(livePage.items.length === 1 && livePage.total === 7 && livePage.nextOffset === 2 && livePage.headersAvailable === true, 'HttpTelaApi listAssets parses pagination headers');
    check(livePage.limit === 2 && livePage.offset === 0, 'HttpTelaApi listAssets limit/offset');
    check(fakeCalls[0]?.url === 'http://127.0.0.1:8000/api/v1/assets?limit=2&offset=0', 'HttpTelaApi listAssets url');
    const liveBlob = await liveHttp.fetchAssetBlob('a1', 'thumb');
    check(liveBlob.contentType === 'image/svg+xml' && liveBlob.blob.size > 0, 'HttpTelaApi fetchAssetBlob returns blob');
    const blobCall = fakeCalls.find((call) => call.url.includes('/assets/a1/thumb'));
    check(Boolean(blobCall && blobCall.method === 'GET'), 'HttpTelaApi fetchAssetBlob GET');
    check(Boolean(blobCall && !blobCall.url.includes('token') && !blobCall.url.includes('?')), 'HttpTelaApi asset blob URL has no token/query');
    check(
      Boolean(blobCall && (!blobCall.headers.Authorization || blobCall.headers.Authorization.startsWith('Bearer '))),
      'HttpTelaApi asset blob auth uses header only',
    );
    let live404 = false;
    try {
      await liveHttp.getAsset('missing');
    } catch (err) {
      live404 = err instanceof ApiError && err.status === 404 && err.code === 'not_found';
    }
    check(live404, 'HttpTelaApi asset 404 error mapping');
  } finally {
    globalThis.fetch = realFetchForFake;
  }
  checks.push('asset blob URL registry create/release OK; AssetPreview SSR OK; HttpTelaApi asset pagination/blob fetch (fake fetch, 0 real HTTP) OK');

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
  const lipsyncInfo = describeApiError(new ApiError(501, 'lipsync_planned'));
  check(lipsyncInfo.status === 501 && lipsyncInfo.title.includes('P1'), 'describeApiError 501 lipsync planned');
  const forbiddenInfo = describeApiError(new ApiError(403, 'forbidden'));
  check(forbiddenInfo.auth && forbiddenInfo.hint.includes('voice') && forbiddenInfo.hint.includes('admin'), 'describeApiError 403 scope hint');
  const frozenInfo = describeApiError(new ApiError(409, 'cut_frozen'));
  check(frozenInfo.stale && frozenInfo.hint.includes('凍結'), 'describeApiError 409 cut_frozen hint');
  const gateFailInfo = describeApiError(
    new ApiError(409, 'delivery_gate_failed', 'delivery_gate_failed', {
      details: {
        gates: [
          { gate: 'cut_frozen', passed: true, detail: {} },
          { gate: 'q3_review', passed: false, detail: {} },
        ],
        reasons: [{ gate: 'q3_review', code: 'q3_review_not_passed', message: 'Q3 final review has not passed' }],
      },
    }),
  );
  check(gateFailInfo.stale && gateFailInfo.problems.some((line) => line.includes('q3_review')), 'describeApiError 409 delivery gate details');
  const gateListInfo = describeApiError(
    new ApiError(422, 'missing_track', 'missing_track', { details: { missing: ['dialogue'], fields: ['gpu.mode'] } }),
  );
  check(gateListInfo.problems.some((line) => line.includes('dialogue')) && gateListInfo.problems.some((line) => line.includes('gpu.mode')), 'describeApiError 422 missing/fields');
  const providerFailInfo = describeApiError(new ApiError(502, 'provider_failed'));
  check(providerFailInfo.status === 502, 'describeApiError 502 provider_failed');

  const sseBlocks = parseSseText(
    'retry: 2000\n\nid: 5\ndata: {"cursor":5,"type":"job.queued","target":"job_1","payload":{}}\n\n',
  );
  check(sseBlocks.length === 2, 'parseSseText block count');
  const dataBlock = sseBlocks.find((block) => block.data);
  check(
    Boolean(dataBlock && dataBlock.data && (JSON.parse(dataBlock.data) as { cursor?: number }).cursor === 5),
    'parseSseText data frame',
  );
  checks.push('pure helpers: validatePromptText, maskToken, describeApiError, parseSseText, artifactContentUrl OK');

  return { mockPages, livePages, checks };
}
