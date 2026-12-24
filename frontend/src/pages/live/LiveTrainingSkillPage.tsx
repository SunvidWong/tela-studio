import { useEffect, useState } from 'react';
import {
  ActionRow,
  Badge,
  EmptyState,
  InfoNote,
  PageHeader,
  Panel,
  Progress,
  StateBadge,
  StatTile,
  Table,
  Tabs,
  type Column,
} from '../../components/ui';
import { BackendPendingNote, ErrorBlock, LoadingBlock } from '../../components/LiveStates';
import { Details, FakeAdapterBadge, JsonBlock, Kv } from '../../components/LiveHelpers';
import { api } from '../../lib/api';
import type {
  ApprovalOut,
  DatasetItemSourceType,
  DatasetKind,
  TrainingBakeOut,
  TrainingCheckpointOut,
  TrainingDatasetItemOut,
  TrainingDatasetOut,
  TrainingEvalOut,
  TrainingExportOut,
  TrainingJobConfigBody,
  TrainingJobOut,
  TrainingSkillKind,
  TrainingSkillOut,
} from '../../lib/backendTypes';
import { formatTimestamp, parseCommaList, parseLines, prettyJson, truncateText } from '../../lib/format';
import type { PageProps } from '../../lib/nav';
import { useEpisodeOptions } from '../../lib/useEpisodes';
import { useAction, useLiveResource } from '../../lib/useLive';
import { NoticeBar, useNotice } from '../../lib/useNotice';
import { BlindReviewPanel } from './BlindReviewPanel';

type TabId = 'datasets' | 'jobs' | 'skills' | 'blind';

const DATASET_KINDS: DatasetKind[] = ['style', 'character', 'concept', 'first_frame', 'video'];
const SOURCE_TYPES: DatasetItemSourceType[] = ['render', 'ff', 'character', 'asset'];
const JOB_STATUSES = ['queued', 'running', 'checkpointing', 'succeeded', 'failed', 'cancelled'];
const SKILL_STATUSES = ['draft', 'evaluated', 'promoted', 'retired'];
const SKILL_KINDS: TrainingSkillKind[] = ['lora', 'baked_checkpoint'];
const QUANTS: ('int4' | 'int8' | 'w4a4' | 'w4a8')[] = ['int4', 'int8', 'w4a4', 'w4a8'];

const DEFAULT_CONFIG = JSON.stringify({ rank: 8, alpha: 16, steps: 20, lr: 0.0001, batch: 1, epochs: 1, seed: 12345 }, null, 2);

function parseJsonObject(text: string): { value: Record<string, unknown> | null; error: string | null } {
  const trimmed = text.trim();
  if (!trimmed) return { value: {}, error: null };
  try {
    const parsed: unknown = JSON.parse(trimmed);
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      return { value: null, error: '需為 JSON 物件（{...}）' };
    }
    return { value: parsed as Record<string, unknown>, error: null };
  } catch (err) {
    return { value: null, error: err instanceof Error ? err.message : 'JSON 解析失敗' };
  }
}

export function LiveTrainingSkillPage({ onNavigate }: PageProps) {
  const episodeState = useEpisodeOptions();
  const [notice, pushNotice] = useNotice();
  const action = useAction();
  const [lastOp, setLastOp] = useState<string | null>(null);
  const [tab, setTab] = useState<TabId>('datasets');
  const busy = action.pending;

  const seriesIds = Array.from(new Set(episodeState.options.map((option) => option.series_id)));

  /* ── 列表資源 ─────────────────────────────────────────── */
  const [jobStatusFilter, setJobStatusFilter] = useState('');
  const [jobDatasetFilter, setJobDatasetFilter] = useState('');
  const [skillStatusFilter, setSkillStatusFilter] = useState('');
  const [skillKindFilter, setSkillKindFilter] = useState('');
  const [skillTriggerFilter, setSkillTriggerFilter] = useState('');

  const datasetsRes = useLiveResource(() => api.listTrainingDatasets(), []);
  const jobsRes = useLiveResource(
    () =>
      api.listTrainingJobs({
        status: jobStatusFilter || undefined,
        dataset_id: jobDatasetFilter.trim() || undefined,
      }),
    [jobStatusFilter, jobDatasetFilter],
  );
  const skillsRes = useLiveResource(
    () =>
      api.listTrainingSkills({
        status: skillStatusFilter || undefined,
        kind: skillKindFilter || undefined,
        trigger_word: skillTriggerFilter.trim() || undefined,
      }),
    [skillStatusFilter, skillKindFilter, skillTriggerFilter],
  );
  const approvalsRes = useLiveResource(() => api.listApprovals({ status: 'pending' }), []);

  const datasets = datasetsRes.data ?? [];

  /* ── 選取細節 ─────────────────────────────────────────── */
  const [selectedDatasetId, setSelectedDatasetId] = useState<string | null>(null);
  const [selectedJobId, setSelectedJobId] = useState<string | null>(null);
  const [selectedSkillId, setSelectedSkillId] = useState<string | null>(null);

  const datasetDetailRes = useLiveResource(
    () => (selectedDatasetId ? api.getTrainingDataset(selectedDatasetId) : Promise.resolve(null)),
    [selectedDatasetId],
    Boolean(selectedDatasetId),
  );
  const jobDetailRes = useLiveResource(
    () => (selectedJobId ? api.getTrainingJob(selectedJobId) : Promise.resolve(null)),
    [selectedJobId],
    Boolean(selectedJobId),
  );
  const skillDetailRes = useLiveResource(
    () => (selectedSkillId ? api.getTrainingSkill(selectedSkillId) : Promise.resolve(null)),
    [selectedSkillId],
    Boolean(selectedSkillId),
  );

  /* ── 資料集表單 ───────────────────────────────────────── */
  const [showCreateDataset, setShowCreateDataset] = useState(false);
  const [dsName, setDsName] = useState('');
  const [dsKind, setDsKind] = useState<DatasetKind>('style');
  const [dsSeries, setDsSeries] = useState('');
  const [dsDescription, setDsDescription] = useState('');
  const [dsLicense, setDsLicense] = useState('internal-approved');

  const [itemSourceType, setItemSourceType] = useState<DatasetItemSourceType>('render');
  const [itemSourceId, setItemSourceId] = useState('');
  const [itemReviewId, setItemReviewId] = useState('');
  const [itemSplit, setItemSplit] = useState('');
  const [itemNegative, setItemNegative] = useState(false);
  const [itemCaption, setItemCaption] = useState('');
  const [itemTags, setItemTags] = useState('');
  const [itemPath, setItemPath] = useState('');
  const [snapshotNote, setSnapshotNote] = useState('');
  const [manifest, setManifest] = useState<Record<string, unknown> | null>(null);

  /* ── job 表單 ─────────────────────────────────────────── */
  const [showCreateJob, setShowCreateJob] = useState(false);
  const [jobDatasetId, setJobDatasetId] = useState('');
  const [jobSkillType, setJobSkillType] = useState('style');
  const [jobSkillName, setJobSkillName] = useState('skill-ollie-style');
  const [jobBaseModel, setJobBaseModel] = useState('qwen-image-2.1');
  const [jobBaseCheckpoint, setJobBaseCheckpoint] = useState('');
  const [jobTrainerAdapter, setJobTrainerAdapter] = useState('fake-trainer');
  const [jobConfigText, setJobConfigText] = useState(DEFAULT_CONFIG);
  const [jobPriority, setJobPriority] = useState('0');
  const [jobVramMb, setJobVramMb] = useState('80000');
  const [jobGpuMode, setJobGpuMode] = useState<'exclusive' | 'shared'>('exclusive');
  const [jobPreemptible, setJobPreemptible] = useState(false);
  const [jobRequireApproval, setJobRequireApproval] = useState(false);
  const [jobApprovalId, setJobApprovalId] = useState('');
  const [jobAutoStart, setJobAutoStart] = useState(true);

  /* ── job 動作表單 ─────────────────────────────────────── */
  const [cancelReason, setCancelReason] = useState('');
  const [evalSetText, setEvalSetText] = useState('');
  const [evalSeed, setEvalSeed] = useState('12345');
  const [evalReviewer, setEvalReviewer] = useState('owner（盲審）');
  const [evalBaselineText, setEvalBaselineText] = useState('');
  const [evalSkillId, setEvalSkillId] = useState('');
  const [evalResult, setEvalResult] = useState<TrainingEvalOut | null>(null);
  const [checkpoints, setCheckpoints] = useState<TrainingCheckpointOut[] | null>(null);

  /* ── skill 表單 ───────────────────────────────────────── */
  const [showCreateSkill, setShowCreateSkill] = useState(false);
  const [skillName, setSkillName] = useState('skill-ollie-style');
  const [skillKind, setSkillKind] = useState<TrainingSkillKind>('lora');
  const [skillSemver, setSkillSemver] = useState('0.3.0');
  const [skillTrigger, setSkillTrigger] = useState('3dsrx_ollie');
  const [skillStrength, setSkillStrength] = useState('0.8');
  const [skillBaseModel, setSkillBaseModel] = useState('qwen-image-2.1');
  const [skillTrainingJobId, setSkillTrainingJobId] = useState('');
  const [skillDatasetId, setSkillDatasetId] = useState('');
  const [skillEvalId, setSkillEvalId] = useState('');
  const [skillStatus, setSkillStatus] = useState<'draft' | 'evaluated'>('evaluated');
  const [skillLicense, setSkillLicense] = useState('internal-approved');
  const [skillCompatible, setSkillCompatible] = useState('tela 0.5.20');
  const [skillFailures, setSkillFailures] = useState('雨天場景偶爾多餘雨滴');
  const [skillProhibited, setSkillProhibited] = useState('');
  const [skillNotes, setSkillNotes] = useState('');

  /* ── skill PATCH 表單（W4） ───────────────────────────── */
  const [skillPatchOpen, setSkillPatchOpen] = useState(false);
  const [patchTriggerWord, setPatchTriggerWord] = useState('');
  const [patchStrength, setPatchStrength] = useState('');
  const [patchCompatible, setPatchCompatible] = useState('');
  const [patchFailures, setPatchFailures] = useState('');
  const [patchProhibited, setPatchProhibited] = useState('');
  const [patchNotes, setPatchNotes] = useState('');
  const [patchTags, setPatchTags] = useState('');
  const [patchLicense, setPatchLicense] = useState('');
  const [patchExpectedVersion, setPatchExpectedVersion] = useState<number | null>(null);

  const [promoteApprovalId, setPromoteApprovalId] = useState('');
  const [promoteReason, setPromoteReason] = useState('');
  const [bakeQuant, setBakeQuant] = useState<'int4' | 'int8' | 'w4a4' | 'w4a8'>('int4');
  const [bakeBaseCheckpoint, setBakeBaseCheckpoint] = useState('');
  const [bakeResult, setBakeResult] = useState<TrainingBakeOut | null>(null);
  const [retireReason, setRetireReason] = useState('');
  const [exportApprovalId, setExportApprovalId] = useState('');
  const [exportResult, setExportResult] = useState<TrainingExportOut | null>(null);

  useEffect(() => {
    if (datasets.length === 0) return;
    if (!jobDatasetId) setJobDatasetId(datasets.find((dataset) => dataset.status === 'frozen')?.id ?? datasets[0].id);
  }, [datasets, jobDatasetId]);

  /* ── 動作 ─────────────────────────────────────────────── */

  const createDataset = async () => {
    if (dsName.trim().length === 0) {
      pushNotice('請輸入資料集名稱');
      return;
    }
    const result = await action.run(() =>
      api.createTrainingDataset({
        name: dsName.trim(),
        series_id: dsSeries || null,
        kind: dsKind,
        description: dsDescription.trim(),
        license: dsLicense.trim() || null,
      }),
    );
    if (result) {
      setLastOp(`POST /training/datasets → ${result.id}（${result.status}）`);
      pushNotice(`已建立資料集 ${result.id}（${result.name}；kind ${result.kind}）`);
      setDsName('');
      setDsDescription('');
      setShowCreateDataset(false);
      setSelectedDatasetId(result.id);
      datasetsRes.reload();
    }
  };

  const addDatasetItem = async () => {
    if (!selectedDatasetId) return;
    if (itemSourceId.trim().length === 0) {
      pushNotice('請輸入 source_id');
      return;
    }
    const result = await action.run(() =>
      api.addTrainingDatasetItem(selectedDatasetId, {
        source_type: itemSourceType,
        source_id: itemSourceId.trim(),
        source_review_id: itemReviewId.trim() || null,
        split: itemSplit === 'train' || itemSplit === 'val' ? itemSplit : null,
        negative: itemNegative,
        caption: itemCaption.trim() || null,
        tags: parseCommaList(itemTags),
        path: itemPath.trim() || null,
      }),
    );
    if (result) {
      setLastOp(`POST /training/datasets/${selectedDatasetId}/items → ${result.id}`);
      pushNotice(`已加入 dataset item ${result.id}（${result.source_type}:${result.source_id}；split ${result.split}）`);
      setItemSourceId('');
      setItemReviewId('');
      setItemCaption('');
      setItemTags('');
      setItemPath('');
      datasetDetailRes.reload();
      datasetsRes.reload();
    }
  };

  const snapshotDataset = async () => {
    if (!selectedDatasetId || !datasetDetailRes.data) return;
    const result = await action.run(() =>
      api.snapshotTrainingDataset(selectedDatasetId, {
        expected_version: datasetDetailRes.data?.version,
        note: snapshotNote.trim() || null,
      }),
    );
    if (result) {
      setLastOp(`POST /training/datasets/${selectedDatasetId}/snapshot → frozen（manifest ${truncateText(result.manifest_hash, 16)}）`);
      pushNotice(`已建立不可變快照 ${result.id}：manifest ${truncateText(result.manifest_hash, 20)}（items ${result.item_count}）`);
      setManifest(result.manifest ?? null);
      setSnapshotNote('');
      datasetDetailRes.reload();
      datasetsRes.reload();
    }
  };

  const loadManifest = async () => {
    if (!selectedDatasetId) return;
    const result = await action.run(() => api.getTrainingDatasetManifest(selectedDatasetId));
    if (result) {
      setManifest(result);
      setLastOp(`GET /training/datasets/${selectedDatasetId}/manifest`);
      pushNotice('已載入 manifest（dataset 需已 frozen）');
    }
  };

  const createJob = async () => {
    if (!jobDatasetId) {
      pushNotice('請選擇 dataset');
      return;
    }
    const parsed = parseJsonObject(jobConfigText);
    if (parsed.error || !parsed.value) {
      pushNotice(`config JSON 無效：${parsed.error ?? ''}`);
      return;
    }
    if (!jobBaseModel.trim() && !jobBaseCheckpoint.trim()) {
      pushNotice('base_model 或 base_checkpoint 至少需填一個');
      return;
    }
    const config: TrainingJobConfigBody = parsed.value;
    const result = await action.run(() =>
      api.createTrainingJob({
        dataset_id: jobDatasetId,
        skill_type: jobSkillType.trim() || null,
        skill_name: jobSkillName.trim() || null,
        base_model: jobBaseModel.trim() || null,
        base_checkpoint: jobBaseCheckpoint.trim() || null,
        trainer_adapter: jobTrainerAdapter.trim() || 'fake-trainer',
        config,
        priority: Number(jobPriority) || 0,
        gpu: {
          vram_mb: Math.max(1, Number(jobVramMb) || 80000),
          mode: jobGpuMode,
          preemptible: jobPreemptible,
        },
        approval_request_id: jobApprovalId.trim() || null,
        require_approval: jobRequireApproval,
        auto_start: jobAutoStart,
      }),
    );
    if (result) {
      setLastOp(
        `POST /training/jobs → ${result.id}（${result.status}；adapter ${result.trainer_adapter} ${result.trainer_version}；approval ${result.approval_status ?? '—'}）`,
      );
      pushNotice(
        `已建立訓練 job ${result.id}：${result.status}（fake adapter=${String((result.trainer_adapter ?? '').includes('fake'))}；approval_status ${result.approval_status ?? '—'}）`,
      );
      setSelectedJobId(result.id);
      setShowCreateJob(false);
      jobsRes.reload();
    }
  };

  const cancelJob = async () => {
    if (!selectedJobId || !jobDetailRes.data) return;
    const result = await action.run(() =>
      api.cancelTrainingJob(selectedJobId, {
        expected_version: jobDetailRes.data?.version,
        reason: cancelReason.trim() || null,
      }),
    );
    if (result) {
      setLastOp(`POST /training/jobs/${result.id}/cancel → ${result.status}`);
      pushNotice(`訓練 job ${result.id} → ${result.status}（checkpoint 保留：${result.latest_checkpoint ?? '—'}）`);
      setCancelReason('');
      jobDetailRes.reload();
      jobsRes.reload();
    }
  };

  const retryJob = async () => {
    if (!selectedJobId || !jobDetailRes.data) return;
    const result = await action.run(() =>
      api.retryTrainingJob(selectedJobId, { expected_version: jobDetailRes.data?.version, auto_start: true }),
    );
    if (result) {
      setLastOp(`POST /training/jobs/${result.id}/retry → ${result.status}（retry_count ${result.retry_count}）`);
      pushNotice(`已重試訓練 job ${result.id}（status ${result.status}；retry_count ${result.retry_count}）`);
      jobDetailRes.reload();
      jobsRes.reload();
    }
  };

  const runEval = async () => {
    if (!selectedJobId) return;
    const evalSet = parseLines(evalSetText);
    if (evalSet.length > 0 && (evalSet.length < 10 || evalSet.length > 20)) {
      pushNotice('eval_set 需為 10–20 個提示（或留空由後端使用預設留出集）');
      return;
    }
    let baseline: Record<string, number> | null = null;
    if (evalBaselineText.trim()) {
      const parsed = parseJsonObject(evalBaselineText);
      if (parsed.error || !parsed.value) {
        pushNotice(`baseline_metrics JSON 無效：${parsed.error ?? ''}`);
        return;
      }
      baseline = {};
      for (const [key, value] of Object.entries(parsed.value)) {
        if (typeof value === 'number') baseline[key] = value;
      }
    }
    const result = await action.run(() =>
      api.evaluateTrainingJob(selectedJobId, {
        eval_set: evalSet.length > 0 ? evalSet : null,
        seed: Number(evalSeed) || null,
        skill_id: evalSkillId.trim() || null,
        baseline_metrics: baseline,
        reviewer: evalReviewer.trim() || null,
        blind_review: true,
      }),
    );
    if (result) {
      setEvalResult(result);
      setLastOp(`POST /training/jobs/${selectedJobId}/eval → ${result.id}（${result.verdict}；thresholds_met=${String(result.thresholds_met)}）`);
      pushNotice(
        `留出集評估 ${result.verdict}：thresholds_met=${String(result.thresholds_met)}；evaluator ${result.evaluator.name} ${result.evaluator.version}（self_evaluated=${String(result.self_evaluated)}）`,
      );
      skillDetailRes.reload();
      jobsRes.reload();
    }
  };

  const loadCheckpoints = async () => {
    if (!selectedJobId) return;
    const result = await action.run(() => api.listTrainingCheckpoints(selectedJobId));
    if (result) {
      setCheckpoints(result);
      setLastOp(`GET /training/jobs/${selectedJobId}/checkpoints → ${result.length} 筆`);
    }
  };

  const createSkill = async () => {
    if (!skillName.trim() || !skillSemver.trim() || !skillTrigger.trim()) {
      pushNotice('skill 需填 name、semver 與 trigger_word');
      return;
    }
    const result = await action.run(() =>
      api.createTrainingSkill({
        name: skillName.trim(),
        kind: skillKind,
        base_model: skillBaseModel.trim() || null,
        training_job_id: skillTrainingJobId.trim() || null,
        dataset_id: skillDatasetId.trim() || null,
        semver: skillSemver.trim(),
        trigger_word: skillTrigger.trim(),
        recommended_strength: Number(skillStrength) || 0.8,
        compatible_engine_versions: parseCommaList(skillCompatible),
        known_failures: parseCommaList(skillFailures),
        prohibited_uses: parseCommaList(skillProhibited),
        license: skillLicense.trim() || null,
        status: skillStatus,
        eval_id: skillEvalId.trim() || null,
        notes: skillNotes.trim() || null,
      }),
    );
    if (result) {
      setLastOp(`POST /training/skills → ${result.id}（${result.status}；trigger_word ${result.trigger_word}）`);
      pushNotice(`已建立 skill ${result.id} ${result.name} v${result.semver}（status ${result.status}）`);
      setShowCreateSkill(false);
      setSelectedSkillId(result.id);
      setTab('skills');
      skillsRes.reload();
    }
  };

  const promoteSkill = async () => {
    if (!selectedSkillId || !skillDetailRes.data) return;
    const result = await action.run(() =>
      api.promoteTrainingSkill(selectedSkillId, {
        expected_version: skillDetailRes.data?.version,
        approval_request_id: promoteApprovalId.trim() || null,
        reason: promoteReason.trim() || null,
      }),
    );
    if (result) {
      setLastOp(`POST /training/skills/${result.id}/promote → ${result.status}`);
      pushNotice(`已 promote ${result.name} v${result.semver}（approval ${result.approval_id ?? 'admin bypass'}；promoted_by ${result.promoted_by ?? '—'}）`);
      setPromoteReason('');
      skillDetailRes.reload();
      skillsRes.reload();
    }
  };

  const bakeSkill = async () => {
    if (!selectedSkillId || !skillDetailRes.data) return;
    const result = await action.run(() =>
      api.bakeTrainingSkill(selectedSkillId, {
        expected_version: skillDetailRes.data?.version,
        base_checkpoint: bakeBaseCheckpoint.trim() || null,
        quant: bakeQuant,
      }),
    );
    if (result) {
      setBakeResult(result);
      setLastOp(`POST /training/skills/${selectedSkillId}/bake → ${result.id}（${result.quant}；placeholder=${String(result.placeholder)}）`);
      pushNotice(`已烘焙 ${result.quant}：${result.baked_checkpoint ?? result.path ?? '—'}（placeholder=${String(result.placeholder)}）`);
      skillDetailRes.reload();
      skillsRes.reload();
    }
  };

  const retireSkill = async () => {
    if (!selectedSkillId || !skillDetailRes.data) return;
    const result = await action.run(() =>
      api.retireTrainingSkill(selectedSkillId, {
        expected_version: skillDetailRes.data?.version,
        reason: retireReason.trim() || null,
      }),
    );
    if (result) {
      setLastOp(`POST /training/skills/${result.id}/retire → ${result.status}`);
      pushNotice(`已退役 ${result.name} v${result.semver}（舊版保留可回溯）`);
      setRetireReason('');
      skillDetailRes.reload();
      skillsRes.reload();
    }
  };

  const exportSkill = async () => {
    if (!selectedSkillId) return;
    const result = await action.run(() =>
      api.exportTrainingSkill(selectedSkillId, exportApprovalId.trim() || undefined),
    );
    if (result) {
      setExportResult(result);
      setLastOp(`GET /training/skills/${selectedSkillId}/export → ${result.export_id}（approved=${String(result.approved)}；secrets=${String(result.contains_secrets)}）`);
      pushNotice(`已產生外匯出包 ${result.export_id}（metadata only；approval ${String((result.approval as Record<string, unknown> | null)?.id ?? '—')}）`);
    }
  };

  const beginSkillPatch = () => {
    const detail = skillDetailRes.data;
    if (!detail) return;
    setPatchTriggerWord(detail.trigger_word);
    setPatchStrength(detail.recommended_strength !== null ? String(detail.recommended_strength) : '');
    setPatchCompatible(detail.compatible_engine_versions.join(', '));
    setPatchFailures(detail.known_failures.join(', '));
    setPatchProhibited(detail.prohibited_uses.join(', '));
    setPatchNotes(detail.notes ?? '');
    setPatchTags(detail.tags.join(', '));
    setPatchLicense(detail.license ?? '');
    setPatchExpectedVersion(detail.version);
    setSkillPatchOpen(true);
  };

  const patchSkill = async () => {
    const detail = skillDetailRes.data;
    if (!selectedSkillId || !detail) return;
    if (!patchTriggerWord.trim()) {
      pushNotice('trigger_word 不可為空');
      return;
    }
    const strength = patchStrength.trim() ? Number(patchStrength) : detail.recommended_strength ?? 0.8;
    if (!Number.isFinite(strength) || strength < 0 || strength > 2) {
      pushNotice('recommended_strength 需在 0..2 之間');
      return;
    }
    const result = await action.run(() =>
      api.patchTrainingSkill(selectedSkillId, {
        trigger_word: patchTriggerWord.trim(),
        recommended_strength: strength,
        compatible_engine_versions: parseCommaList(patchCompatible),
        known_failures: parseCommaList(patchFailures),
        prohibited_uses: parseCommaList(patchProhibited),
        notes: patchNotes.trim() || null,
        tags: parseCommaList(patchTags),
        ...(patchLicense.trim() ? { license: patchLicense.trim() } : {}),
        expected_version: patchExpectedVersion ?? detail.version,
      }),
    );
    if (result) {
      setLastOp(`PATCH /training/skills/${result.id} → v${result.version}（trigger_word ${result.trigger_word}）`);
      pushNotice(
        `已更新 Skill metadata ${result.name} v${result.semver}（v${result.version}；status 仍為 ${result.status}，未繞過 promote／retire）`,
      );
      setSkillPatchOpen(false);
      skillDetailRes.reload();
      skillsRes.reload();
    }
  };

  /* ── 表格 ─────────────────────────────────────────────── */

  const datasetColumns: Column<TrainingDatasetOut>[] = [
    {
      key: 'dataset',
      header: '資料集',
      render: (dataset) => (
        <div>
          <div className="cell-strong">{dataset.name}</div>
          <div className="cell-sub mono">
            {dataset.id} · {dataset.kind} · series {dataset.series_id ?? '—'}
          </div>
        </div>
      ),
    },
    {
      key: 'counts',
      header: 'items（train／val／negative）',
      render: (dataset) => (
        <span className="mono small">
          {dataset.item_count}（{dataset.train_count}／{dataset.val_count}／{dataset.negative_count}）
        </span>
      ),
    },
    {
      key: 'hash',
      header: 'manifest_hash',
      render: (dataset) => <span className="mono small">{dataset.manifest_hash ? truncateText(dataset.manifest_hash, 20) : '—'}</span>,
    },
    { key: 'status', header: '狀態', render: (dataset) => <StateBadge state={dataset.status} /> },
    { key: 'version', header: 'version', align: 'center', render: (dataset) => <span className="mono">v{dataset.version}</span> },
    { key: 'at', header: '建立／凍結', render: (dataset) => <span className="mono small">{formatTimestamp(dataset.created_at)}<br />{formatTimestamp(dataset.frozen_at)}</span> },
    {
      key: 'op',
      header: '',
      align: 'right',
      render: (dataset) => (
        <button
          type="button"
          className={`btn btn-sm ${dataset.id === selectedDatasetId ? 'btn-primary' : ''}`}
          onClick={() => {
            setSelectedDatasetId(dataset.id);
            setManifest(null);
          }}
        >
          {dataset.id === selectedDatasetId ? '已選取' : '檢視'}
        </button>
      ),
    },
  ];

  const itemColumns: Column<TrainingDatasetItemOut>[] = [
    {
      key: 'source',
      header: 'source',
      render: (item) => (
        <div>
          <div className="cell-strong mono">
            {item.source_type}:{item.source_id}
          </div>
          <div className="cell-sub">review {item.source_review_id ?? '—'}</div>
        </div>
      ),
    },
    {
      key: 'split',
      header: 'split / negative / status',
      render: (item) => (
        <div className="inline-tags">
          <Badge tone={item.split === 'train' ? 'info' : 'neutral'}>{item.split}</Badge>
          {item.negative && <Badge tone="warn">negative</Badge>}
          <Badge tone={item.status === 'accepted' ? 'ok' : 'neutral'}>{item.status}</Badge>
        </div>
      ),
    },
    { key: 'caption', header: 'caption／tags', render: (item) => <div><div className="small">{truncateText(item.caption ?? '—', 70)}</div><div className="cell-sub">{item.tags.join('、') || '—'}</div></div> },
    { key: 'hash', header: 'sha256', render: (item) => <span className="mono small">{item.sha256 ? truncateText(item.sha256, 14) : '—'}</span> },
    { key: 'path', header: 'path', render: (item) => <span className="cell-sub mono small">{truncateText(item.path ?? '—', 44)}</span> },
  ];

  const jobColumns: Column<TrainingJobOut>[] = [
    {
      key: 'job',
      header: 'job / skill',
      render: (job) => (
        <div>
          <div className="cell-strong mono">{job.id}</div>
          <div className="cell-sub">
            {job.skill_type ?? '—'} · {job.skill_name ?? '—'} · dataset {job.dataset_id}
          </div>
        </div>
      ),
    },
    {
      key: 'adapter',
      header: 'adapter / base',
      render: (job) => (
        <div className="inline-tags">
          <FakeAdapterBadge name={job.trainer_adapter} version={job.trainer_version} />
          <span className="cell-sub mono">{job.base_model ?? job.base_checkpoint ?? '—'}</span>
        </div>
      ),
    },
    {
      key: 'status',
      header: '狀態 / 進度',
      render: (job) => (
        <div>
          <StateBadge state={job.status} />
          <div style={{ marginTop: 4 }}>
            <Progress value={job.progress} tone={job.status === 'failed' ? 'danger' : job.status === 'succeeded' ? 'ok' : 'info'} label={`${Math.round(job.progress)}%`} />
          </div>
          <div className="cell-sub mono">
            step {job.current_step}/{job.total_steps} · loss {job.loss ?? '—'}
          </div>
        </div>
      ),
    },
    {
      key: 'approval',
      header: 'approval / gpu',
      render: (job) => (
        <div className="cell-sub">
          approval {job.approval_status ?? '—'} {job.approval_id ? `(${job.approval_id})` : ''}
          <br />
          gpu {job.gpu.mode} {job.gpu.vram_mb ?? '—'} MB
        </div>
      ),
    },
    { key: 'at', header: '建立／完成', render: (job) => <span className="mono small">{formatTimestamp(job.created_at)}<br />{formatTimestamp(job.finished_at)}</span> },
    {
      key: 'op',
      header: '',
      align: 'right',
      render: (job) => (
        <button
          type="button"
          className={`btn btn-sm ${job.id === selectedJobId ? 'btn-primary' : ''}`}
          onClick={() => {
            setSelectedJobId(job.id);
            setEvalResult(null);
            setCheckpoints(null);
          }}
        >
          {job.id === selectedJobId ? '已選取' : '檢視'}
        </button>
      ),
    },
  ];

  const skillColumns: Column<TrainingSkillOut>[] = [
    {
      key: 'skill',
      header: 'skill / semver',
      render: (skill) => (
        <div>
          <div className="cell-strong">{skill.name}</div>
          <div className="cell-sub mono">
            {skill.id} · v{skill.semver} · {skill.kind}
          </div>
        </div>
      ),
    },
    {
      key: 'trigger',
      header: 'trigger_word',
      render: (skill) => (
        <div className="inline-tags">
          <Badge tone={skill.trigger_word_conflict ? 'danger' : 'ok'}>{skill.trigger_word}</Badge>
          {skill.trigger_word_conflict && <Badge tone="danger">衝突</Badge>}
        </div>
      ),
    },
    {
      key: 'eval',
      header: 'last_eval',
      render: (skill) => (
        <div>
          <Badge tone={skill.last_eval?.verdict === 'pass' ? 'ok' : skill.last_eval ? 'danger' : 'neutral'}>
            {skill.last_eval?.verdict ?? '未評估'}
          </Badge>
          <div className="cell-sub mono small">{skill.last_eval_id ?? '—'}</div>
        </div>
      ),
    },
    { key: 'status', header: '狀態', render: (skill) => <StateBadge state={skill.status} /> },
    { key: 'baked', header: 'baked', render: (skill) => (skill.baked ? <Badge tone="ok">已烘焙 {skill.baked.quant}</Badge> : <span className="muted">—</span>) },
    { key: 'approval', header: 'approval', render: (skill) => <span className="mono small">{skill.approval_id ?? '—'}</span> },
    {
      key: 'op',
      header: '',
      align: 'right',
      render: (skill) => (
        <button
          type="button"
          className={`btn btn-sm ${skill.id === selectedSkillId ? 'btn-primary' : ''}`}
          onClick={() => {
            setSelectedSkillId(skill.id);
            setBakeResult(null);
            setExportResult(null);
          }}
        >
          {skill.id === selectedSkillId ? '已選取' : '檢視'}
        </button>
      ),
    },
  ];

  const approvalColumns: Column<ApprovalOut>[] = [
    { key: 'id', header: 'approval id', render: (approval) => <span className="mono small">{approval.id}</span> },
    { key: 'type', header: 'type', render: (approval) => <Badge tone="neutral">{approval.type}</Badge> },
    { key: 'target', header: 'target', render: (approval) => <span className="mono small">{approval.target}</span> },
    { key: 'requester', header: 'requested_by', render: (approval) => <span className="small">{approval.requested_by ?? '—'}</span> },
    {
      key: 'op',
      header: '',
      align: 'right',
      render: (approval) => (
        <button type="button" className="btn btn-sm" onClick={() => pushNotice(`approval id：${approval.id}（type ${approval.type}，target ${approval.target}）`)}>
          複製 id
        </button>
      ),
    },
  ];

  const selectedDataset = datasetDetailRes.data ?? datasets.find((dataset) => dataset.id === selectedDatasetId) ?? null;
  const jobDetail = jobDetailRes.data;
  const skillDetail = skillDetailRes.data;
  const pendingApprovals = approvalsRes.data ?? [];

  return (
    <div className="page">
      <PageHeader
        index={14}
        title="訓練 Skill 工坊（Live）"
        priorities={['P1']}
        subtitle="GET/POST /training/datasets（items／snapshot／manifest）、GET/POST /training/jobs（cancel／retry／eval／checkpoints）、GET/POST /training/skills（promote／bake／retire／export）。"
        actions={
          <>
            <button type="button" className="btn" onClick={() => onNavigate('assets')}>
              資產庫 →
            </button>
            <button type="button" className="btn" onClick={() => onNavigate('voice')}>
              審批佇列 →
            </button>
          </>
        }
      />
      <NoticeBar notice={notice} />

      <InfoNote tone="warn">
        <strong>Fake adapters 提示</strong>：後端 training 預設注入 deterministic fake-trainer（0.1.0-fake）／fake-independent-evaluator／fake-tela-quantize，不會真的訓練或配置 GPU；回傳的 job.result.simulated、eval.evaluator.name、bake.placeholder 都會標示。UI 依回傳 metadata 顯示「fake adapter」徽章，不假裝已跑真實訓練。
      </InfoNote>

      <div className="stat-grid stat-grid-4">
        <StatTile
          label="資料集"
          value={datasetsRes.data ? datasets.length : '…'}
          hint={`已凍結 ${datasets.filter((dataset) => dataset.status === 'frozen').length} · 草稿 ${datasets.filter((dataset) => dataset.status !== 'frozen').length}`}
          tone="p1"
          icon="▤"
          onClick={() => setTab('datasets')}
        />
        <StatTile
          label="訓練 job"
          value={jobsRes.data ? jobsRes.data.length : '…'}
          hint={jobsRes.data && jobsRes.data.length > 0 ? `最近 ${jobsRes.data[0].id}：${jobsRes.data[0].status}` : '目前無 job'}
          tone={jobsRes.data && jobsRes.data.some((job) => job.status === 'running') ? 'info' : 'neutral'}
          icon="✦"
          onClick={() => setTab('jobs')}
        />
        <StatTile
          label="Skill 版本"
          value={skillsRes.data ? skillsRes.data.length : '…'}
          hint={`promoted ${(skillsRes.data ?? []).filter((skill) => skill.status === 'promoted').length} · retired ${(skillsRes.data ?? []).filter((skill) => skill.status === 'retired').length}`}
          tone="p1"
          icon="❖"
          onClick={() => setTab('skills')}
        />
        <StatTile
          label="待審批"
          value={pendingApprovals.length}
          hint="GET /approvals?status=pending（promote／export／training 用 approval_request_id）"
          tone={pendingApprovals.length > 0 ? 'warn' : 'ok'}
          icon="✓"
        />
      </div>

      {lastOp && <InfoNote tone="ok">上一個操作：{lastOp}</InfoNote>}
      {action.error && <ErrorBlock error={action.error} title="操作失敗" />}
      {busy && <LoadingBlock label="後端處理中…" />}

      <Tabs
        items={[
          { id: 'datasets', label: '資料集與 manifest', count: datasets.length },
          { id: 'jobs', label: '訓練 job／checkpoint／eval', count: jobsRes.data?.length ?? 0 },
          { id: 'skills', label: 'Skill 版本與 promote', count: skillsRes.data?.length ?? 0 },
          { id: 'blind', label: 'A/B 盲審' },
        ]}
        active={tab}
        onChange={(id) => setTab(id as TabId)}
      />

      {tab === 'datasets' && (
        <>
          <Panel
            title="訓練資料集（GET/POST /training/datasets）"
            subtitle="只允許已核准素材（dataset_item.source_review_id 指向核准審核）；排除 pass-flagged／重做過的片；已退回片可另存負樣本（negative → eval_only）。"
            padded={false}
            actions={
              <>
                <button type="button" className="btn btn-sm" onClick={datasetsRes.reload} disabled={datasetsRes.loading}>
                  {datasetsRes.loading ? '載入中…' : '重新整理'}
                </button>
                <button type="button" className="btn btn-sm btn-primary" onClick={() => setShowCreateDataset((value) => !value)}>
                  {showCreateDataset ? '收合表單' : '＋ 新資料集'}
                </button>
              </>
            }
          >
            {showCreateDataset && (
              <div className="live-form-inline">
                <div className="live-form-grid">
                  <label className="live-form-field">
                    <span>name（必填）</span>
                    <input className="input" value={dsName} onChange={(event) => setDsName(event.target.value)} placeholder="Ollie 風格首幀資料集" />
                  </label>
                  <label className="live-form-field">
                    <span>kind</span>
                    <select className="input" value={dsKind} onChange={(event) => setDsKind(event.target.value as DatasetKind)}>
                      {DATASET_KINDS.map((kind) => (
                        <option key={kind} value={kind}>
                          {kind}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="live-form-field">
                    <span>series_id（選填）</span>
                    <select className="input" value={dsSeries} onChange={(event) => setDsSeries(event.target.value)}>
                      <option value="">（不指定）</option>
                      {seriesIds.map((seriesId) => (
                        <option key={seriesId} value={seriesId}>
                          {seriesId}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="live-form-field">
                    <span>license</span>
                    <input className="input" value={dsLicense} onChange={(event) => setDsLicense(event.target.value)} />
                  </label>
                  <label className="live-form-field live-form-wide">
                    <span>description</span>
                    <textarea className="editor-area" rows={2} value={dsDescription} onChange={(event) => setDsDescription(event.target.value)} />
                  </label>
                </div>
                <ActionRow>
                  <button type="button" className="btn btn-primary" disabled={busy} onClick={createDataset}>
                    {busy ? '建立中…' : '建立資料集（POST /training/datasets）'}
                  </button>
                  <button type="button" className="btn" onClick={() => setShowCreateDataset(false)}>
                    取消
                  </button>
                  <span className="cell-sub">需要 train 或 admin scope；缺 scope 回 403，缺欄位回 422。</span>
                </ActionRow>
              </div>
            )}
            {datasetsRes.loading && !datasetsRes.data && (
              <div className="panel-body">
                <LoadingBlock label="讀取資料集中…" />
              </div>
            )}
            {datasetsRes.error && (
              <div className="panel-body">
                <ErrorBlock error={datasetsRes.error} onRetry={datasetsRes.reload} title="讀取資料集失敗" />
              </div>
            )}
            {datasetsRes.data && datasets.length === 0 && (
              <EmptyState icon="▤" title="後端尚無訓練資料集" description="建立第一個資料集（POST /training/datasets），加入已核准素材後建立不可變快照。" />
            )}
            {datasetsRes.data && datasets.length > 0 && (
              <Table columns={datasetColumns} rows={datasets} rowKey={(dataset) => dataset.id} activeRowKey={selectedDataset?.id} dense />
            )}
            <div className="panel-foot-note">
              加入 item 時後端會驗證來源是否核准（未核准／pass-flagged／重做過會被拒，回 422／409 並列出問題）；snapshot 需 expected_version 相符（409 stale_version）。
            </div>
          </Panel>

          {selectedDataset && (
            <>
              <Panel
                title={`資料集 ${selectedDataset.id} · ${selectedDataset.name}`}
                subtitle="詳情與 items（GET /training/datasets/{id}）；snapshot（POST …/snapshot）；manifest（GET …/manifest）。"
                padded={false}
                actions={
                  <>
                    <button type="button" className="btn btn-sm" onClick={datasetDetailRes.reload} disabled={datasetDetailRes.loading}>
                      {datasetDetailRes.loading ? '載入中…' : '重新整理詳情'}
                    </button>
                    <button type="button" className="btn btn-sm" onClick={loadManifest} disabled={busy}>
                      載入 manifest
                    </button>
                  </>
                }
              >
                {datasetDetailRes.loading && !datasetDetailRes.data && (
                  <div className="panel-body">
                    <LoadingBlock label="讀取資料集詳情中…" />
                  </div>
                )}
                {datasetDetailRes.error && (
                  <div className="panel-body">
                    <ErrorBlock error={datasetDetailRes.error} onRetry={datasetDetailRes.reload} title="讀取資料集詳情失敗" />
                  </div>
                )}
                <div className="panel-body">
                  <div className="kv-grid">
                    <Kv k="status" v={<StateBadge state={selectedDataset.status} />} />
                    <Kv k="version" v={`v${selectedDataset.version}`} mono />
                    <Kv k="kind / series" v={`${selectedDataset.kind} · ${selectedDataset.series_id ?? '—'}`} mono />
                    <Kv k="items" v={`${selectedDataset.item_count}（train ${selectedDataset.train_count}／val ${selectedDataset.val_count}／negative ${selectedDataset.negative_count}）`} mono />
                    <Kv k="manifest_hash" v={selectedDataset.manifest_hash ?? '—'} mono />
                    <Kv k="manifest_path" v={selectedDataset.manifest_path ?? '—'} mono />
                    <Kv k="license" v={selectedDataset.license ?? '—'} />
                    <Kv k="created / frozen" v={`${formatTimestamp(selectedDataset.created_at)} → ${formatTimestamp(selectedDataset.frozen_at)}`} mono />
                    <Kv k="description" v={selectedDataset.description || '—'} />
                  </div>

                  {selectedDataset.status !== 'frozen' && (
                    <div className="live-form-inline">
                      <h3 className="section-title">建立不可變快照（POST /training/datasets/{'{id}'}/snapshot）</h3>
                      <div className="live-form-grid">
                        <label className="live-form-field live-form-wide">
                          <span>snapshot note（選填）</span>
                          <input className="input" value={snapshotNote} onChange={(event) => setSnapshotNote(event.target.value)} />
                        </label>
                      </div>
                      <ActionRow>
                        <button type="button" className="btn btn-primary" disabled={busy} onClick={snapshotDataset}>
                          {busy ? '快照中…' : '建立快照（expected_version v' + selectedDataset.version + '）'}
                        </button>
                        <span className="cell-sub">空資料集回 409 dataset_empty；負樣本不可在 train split（409 negative_in_train_split）。</span>
                      </ActionRow>
                    </div>
                  )}

                  {datasetDetailRes.data?.items && datasetDetailRes.data.items.length > 0 && (
                    <Table columns={itemColumns} rows={datasetDetailRes.data.items} rowKey={(item) => item.id} dense />
                  )}
                  {datasetDetailRes.data && (!datasetDetailRes.data.items || datasetDetailRes.data.items.length === 0) && (
                    <EmptyState icon="◇" title="資料集尚無 items" description="在下方加入已核准素材（source_type／source_id／source_review_id）。" />
                  )}
                </div>

                <div className="live-form-inline">
                  <h3 className="section-title">加入 item（POST /training/datasets/{'{id}'}/items）</h3>
                  <div className="live-form-grid live-form-4">
                    <label className="live-form-field">
                      <span>source_type</span>
                      <select className="input" value={itemSourceType} onChange={(event) => setItemSourceType(event.target.value as DatasetItemSourceType)}>
                        {SOURCE_TYPES.map((type) => (
                          <option key={type} value={type}>
                            {type}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label className="live-form-field">
                      <span>source_id</span>
                      <input className="input mono" value={itemSourceId} onChange={(event) => setItemSourceId(event.target.value)} placeholder="r_ep07_01" />
                    </label>
                    <label className="live-form-field">
                      <span>source_review_id（選填）</span>
                      <input className="input mono" value={itemReviewId} onChange={(event) => setItemReviewId(event.target.value)} placeholder="rv_…" />
                    </label>
                    <label className="live-form-field">
                      <span>split</span>
                      <select className="input" value={itemSplit} onChange={(event) => setItemSplit(event.target.value)}>
                        <option value="">（後端決定）</option>
                        <option value="train">train</option>
                        <option value="val">val</option>
                      </select>
                    </label>
                    <label className="live-form-field field-check">
                      <input type="checkbox" checked={itemNegative} onChange={(event) => setItemNegative(event.target.checked)} />
                      <span>negative（已退回片負樣本 → eval_only）</span>
                    </label>
                    <label className="live-form-field">
                      <span>tags（逗號分隔）</span>
                      <input className="input" value={itemTags} onChange={(event) => setItemTags(event.target.value)} placeholder="ollie, first_frame" />
                    </label>
                    <label className="live-form-field">
                      <span>path（選填）</span>
                      <input className="input mono" value={itemPath} onChange={(event) => setItemPath(event.target.value)} placeholder="D:/TelaStudio/..." />
                    </label>
                    <label className="live-form-field live-form-wide">
                      <span>caption（選填）</span>
                      <input className="input" value={itemCaption} onChange={(event) => setItemCaption(event.target.value)} />
                    </label>
                  </div>
                  <ActionRow>
                    <button type="button" className="btn btn-primary" disabled={busy} onClick={addDatasetItem}>
                      {busy ? '加入中…' : '加入 item'}
                    </button>
                    <span className="cell-sub">已 frozen 的資料集不可再加 item（409）；後端會計算 sha256 並 dedup。</span>
                  </ActionRow>
                </div>

                {manifest && (
                  <div className="panel-body">
                    <Details summary={`manifest 內容（${selectedDataset.id}）`} open>
                      <JsonBlock value={manifest} maxHeight={320} />
                    </Details>
                  </div>
                )}
              </Panel>
            </>
          )}
        </>
      )}

      {tab === 'jobs' && (
        <>
          <Panel
            title="訓練 job 佇列（GET/POST /training/jobs）"
            subtitle="create 回 202；dataset 需先 frozen（409 dataset_not_frozen）；gpu.mode 需 exclusive（422 exclusive_required）；require_approval 會建 approval_request（approval_pending）。"
            padded={false}
            actions={
              <>
                <label className="live-form-field">
                  <span>status</span>
                  <select className="input live-inline-input" value={jobStatusFilter} onChange={(event) => setJobStatusFilter(event.target.value)}>
                    <option value="">全部</option>
                    {JOB_STATUSES.map((status) => (
                      <option key={status} value={status}>
                        {status}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="live-form-field">
                  <span>dataset_id</span>
                  <input className="input live-inline-input mono" value={jobDatasetFilter} onChange={(event) => setJobDatasetFilter(event.target.value)} placeholder="ds_…" />
                </label>
                <button type="button" className="btn btn-sm" onClick={jobsRes.reload} disabled={jobsRes.loading}>
                  {jobsRes.loading ? '載入中…' : '重新整理'}
                </button>
                <button type="button" className="btn btn-sm btn-primary" onClick={() => setShowCreateJob((value) => !value)}>
                  {showCreateJob ? '收合表單' : '＋ 建立訓練 job'}
                </button>
              </>
            }
          >
            {showCreateJob && (
              <div className="live-form-inline">
                <div className="live-form-grid">
                  <label className="live-form-field">
                    <span>dataset_id（需 frozen）</span>
                    <select className="input" value={jobDatasetId} onChange={(event) => setJobDatasetId(event.target.value)}>
                      <option value="">（選擇資料集）</option>
                      {datasets.map((dataset) => (
                        <option key={dataset.id} value={dataset.id}>
                          {dataset.id}（{dataset.status}）
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="live-form-field">
                    <span>skill_type</span>
                    <input className="input" value={jobSkillType} onChange={(event) => setJobSkillType(event.target.value)} placeholder="style" />
                  </label>
                  <label className="live-form-field">
                    <span>skill_name</span>
                    <input className="input" value={jobSkillName} onChange={(event) => setJobSkillName(event.target.value)} />
                  </label>
                  <label className="live-form-field">
                    <span>trainer_adapter</span>
                    <input className="input" value={jobTrainerAdapter} onChange={(event) => setJobTrainerAdapter(event.target.value)} placeholder="fake-trainer" />
                  </label>
                  <label className="live-form-field">
                    <span>base_model</span>
                    <input className="input" value={jobBaseModel} onChange={(event) => setJobBaseModel(event.target.value)} />
                  </label>
                  <label className="live-form-field">
                    <span>base_checkpoint（選填）</span>
                    <input className="input mono" value={jobBaseCheckpoint} onChange={(event) => setJobBaseCheckpoint(event.target.value)} />
                  </label>
                  <label className="live-form-field">
                    <span>priority（-100..100）</span>
                    <input className="input" type="number" value={jobPriority} onChange={(event) => setJobPriority(event.target.value)} />
                  </label>
                  <label className="live-form-field">
                    <span>gpu.mode</span>
                    <select className="input" value={jobGpuMode} onChange={(event) => setJobGpuMode(event.target.value as 'exclusive' | 'shared')}>
                      <option value="exclusive">exclusive（training 必須）</option>
                      <option value="shared">shared（會回 422）</option>
                    </select>
                  </label>
                  <label className="live-form-field">
                    <span>gpu.vram_mb</span>
                    <input className="input" type="number" value={jobVramMb} onChange={(event) => setJobVramMb(event.target.value)} />
                  </label>
                  <label className="live-form-field field-check">
                    <input type="checkbox" checked={jobPreemptible} onChange={(event) => setJobPreemptible(event.target.checked)} />
                    <span>preemptible</span>
                  </label>
                  <label className="live-form-field field-check">
                    <input type="checkbox" checked={jobRequireApproval} onChange={(event) => setJobRequireApproval(event.target.checked)} />
                    <span>require_approval（建 approval_request）</span>
                  </label>
                  <label className="live-form-field field-check">
                    <input type="checkbox" checked={jobAutoStart} onChange={(event) => setJobAutoStart(event.target.checked)} />
                    <span>auto_start（fake trainer 同步跑完）</span>
                  </label>
                  <label className="live-form-field">
                    <span>approval_request_id（選填）</span>
                    <input className="input mono" value={jobApprovalId} onChange={(event) => setJobApprovalId(event.target.value)} placeholder="apr_…" />
                  </label>
                  <label className="live-form-field live-form-wide">
                    <span>config（JobConfig JSON；rank／alpha／steps／lr／batch／epochs…）</span>
                    <textarea className="editor-area mono" rows={5} value={jobConfigText} onChange={(event) => setJobConfigText(event.target.value)} />
                  </label>
                </div>
                <ActionRow>
                  <button type="button" className="btn btn-primary" disabled={busy} onClick={createJob}>
                    {busy ? '建立中…' : '建立訓練 job（POST /training/jobs）'}
                  </button>
                  <button type="button" className="btn" onClick={() => setJobConfigText(DEFAULT_CONFIG)}>
                    還原預設 config
                  </button>
                  <span className="cell-sub">config 禁止 secret／password／api_key 類 key（422）；env_lock 由後端 fake adapters 補上 pip freeze／commit／CUDA 版本。</span>
                </ActionRow>
              </div>
            )}
            {jobsRes.loading && !jobsRes.data && (
              <div className="panel-body">
                <LoadingBlock label="讀取訓練 job 中…" />
              </div>
            )}
            {jobsRes.error && (
              <div className="panel-body">
                <ErrorBlock error={jobsRes.error} onRetry={jobsRes.reload} title="讀取訓練 job 失敗" />
              </div>
            )}
            {jobsRes.data && jobsRes.data.length === 0 && (
              <EmptyState icon="✦" title="目前沒有訓練 job" description="建立訓練 job 前需先有一個 frozen 的資料集快照。" />
            )}
            {jobsRes.data && jobsRes.data.length > 0 && (
              <Table columns={jobColumns} rows={jobsRes.data} rowKey={(job) => job.id} activeRowKey={selectedJobId ?? undefined} dense />
            )}
            <div className="panel-foot-note">
              fake trainer 會立即模擬 succeeded 並產生 placeholder checkpoint；cancel 只對 queued／running／checkpointing 有效，其餘狀態回 409。
            </div>
          </Panel>

          {selectedJobId && (
            <>
              <Panel
                title={`訓練 job ${selectedJobId}`}
                subtitle="詳情（GET /training/jobs/{id}）含 env_lock、config、metrics、result、checkpoints；cancel／retry／eval 都帶 expected_version。"
                actions={
                  <div className="inline-tags">
                    <button type="button" className="btn btn-sm" onClick={jobDetailRes.reload} disabled={jobDetailRes.loading}>
                      {jobDetailRes.loading ? '載入中…' : '重新整理 job'}
                    </button>
                    <button type="button" className="btn btn-sm" disabled={busy} onClick={loadCheckpoints}>
                      載入 checkpoints
                    </button>
                  </div>
                }
              >
                {jobDetailRes.loading && !jobDetail?.checkpoints && !jobDetail && <LoadingBlock label="讀取 job 詳情中…" />}
                {jobDetailRes.error && <ErrorBlock error={jobDetailRes.error} onRetry={jobDetailRes.reload} title="讀取 job 詳情失敗" />}
                {jobDetail && (
                  <>
                    <div className="inline-tags">
                      <StateBadge state={jobDetail.status} />
                      <Badge tone="neutral">v{jobDetail.version}</Badge>
                      <FakeAdapterBadge name={jobDetail.trainer_adapter} version={jobDetail.trainer_version} />
                      <Badge tone={jobDetail.approval_status === 'pending' ? 'warn' : 'neutral'}>approval {jobDetail.approval_status ?? '—'}</Badge>
                      {Boolean(jobDetail.result.simulated) && <Badge tone="warn">result.simulated=true</Badge>}
                    </div>
                    <Progress value={jobDetail.progress} tone={jobDetail.status === 'failed' ? 'danger' : jobDetail.status === 'succeeded' ? 'ok' : 'info'} label={`${Math.round(jobDetail.progress)}% · step ${jobDetail.current_step}/${jobDetail.total_steps}`} />
                    <div className="kv-grid">
                      <Kv k="dataset / manifest" v={`${jobDetail.dataset_id} · ${truncateText(jobDetail.manifest_hash, 16)}`} mono />
                      <Kv k="skill" v={`${jobDetail.skill_type ?? '—'} · ${jobDetail.skill_name ?? '—'}`} />
                      <Kv k="base" v={`${jobDetail.base_model ?? '—'} / ${jobDetail.base_checkpoint ?? '—'}`} mono />
                      <Kv k="config_hash" v={jobDetail.config_hash ?? '—'} mono />
                      <Kv k="loss / error" v={`${jobDetail.loss ?? '—'} / ${jobDetail.error ?? '—'}`} tone={jobDetail.error ? 'danger' : undefined} />
                      <Kv k="gpu" v={`${jobDetail.gpu.mode} · ${jobDetail.gpu.vram_mb ?? '—'} MB · leased=${String(jobDetail.gpu.leased)}`} mono />
                      <Kv k="checkpoint" v={`${jobDetail.latest_checkpoint ?? '—'}（${jobDetail.checkpoint_count}）`} mono />
                      <Kv k="model_sha256" v={jobDetail.model_sha256 ?? '—'} mono />
                      <Kv k="created / finished" v={`${formatTimestamp(jobDetail.created_at)} → ${formatTimestamp(jobDetail.finished_at)}`} mono />
                    </div>
                    <Details summary="env_lock／config／metrics／result／artifact JSON">
                      <JsonBlock
                        value={{
                          env_lock: jobDetail.env_lock,
                          config: jobDetail.config,
                          metrics: jobDetail.metrics,
                          result: jobDetail.result,
                          artifact: jobDetail.artifact,
                        }}
                      />
                    </Details>
                    {(jobDetail.checkpoints ?? checkpoints ?? []).length > 0 && (
                      <>
                        <h3 className="section-title">Checkpoints（GET …/checkpoints）</h3>
                        <table className="table table-dense">
                          <thead>
                            <tr>
                              <th>id</th>
                              <th>step／epoch</th>
                              <th>path</th>
                              <th>sha256</th>
                              <th>placeholder</th>
                            </tr>
                          </thead>
                          <tbody>
                            {(jobDetail.checkpoints ?? checkpoints ?? []).map((checkpoint) => (
                              <tr key={checkpoint.id}>
                                <td className="mono small">{checkpoint.id}</td>
                                <td className="mono small">
                                  {checkpoint.step ?? '—'}／{checkpoint.epoch ?? '—'}
                                </td>
                                <td className="mono small">{truncateText(checkpoint.path ?? '—', 46)}</td>
                                <td className="mono small">{truncateText(checkpoint.sha256 ?? '—', 14)}</td>
                                <td>{checkpoint.placeholder ? <Badge tone="warn">placeholder</Badge> : <Badge tone="neutral">real</Badge>}</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </>
                    )}

                    <div className="list-divider" />
                    <h3 className="section-title">取消／重試</h3>
                    <div className="live-form-grid">
                      <label className="live-form-field live-form-wide">
                        <span>cancel reason（選填）</span>
                        <input className="input" value={cancelReason} onChange={(event) => setCancelReason(event.target.value)} />
                      </label>
                    </div>
                    <ActionRow>
                      <button
                        type="button"
                        className="btn btn-danger"
                        disabled={busy || !['queued', 'running', 'checkpointing'].includes(String(jobDetail.status))}
                        onClick={cancelJob}
                      >
                        {busy ? '處理中…' : '取消 job（cancel）'}
                      </button>
                      <button
                        type="button"
                        className="btn"
                        disabled={busy || !['failed', 'cancelled'].includes(String(jobDetail.status))}
                        onClick={retryJob}
                      >
                        重試（retry，從 checkpoint／config）
                      </button>
                      <span className="cell-sub">cancel 只允許 queued／running／checkpointing；retry 只允許 failed／cancelled，其餘回 409 invalid_state。</span>
                    </ActionRow>
                  </>
                )}
              </Panel>

              <Panel
                title="留出集評估（POST /training/jobs/{id}/eval）"
                subtitle="需 job 狀態 succeeded（409 job_not_succeeded）；eval_set 可留空使用後端預設 10–20 提示；evaluator 為 fake-independent-evaluator（非訓練模型自評）。"
              >
                <div className="live-form-grid">
                  <label className="live-form-field">
                    <span>seed</span>
                    <input className="input" type="number" value={evalSeed} onChange={(event) => setEvalSeed(event.target.value)} />
                  </label>
                  <label className="live-form-field">
                    <span>reviewer（盲審者）</span>
                    <input className="input" value={evalReviewer} onChange={(event) => setEvalReviewer(event.target.value)} />
                  </label>
                  <label className="live-form-field">
                    <span>skill_id（選填，寫回 skill）</span>
                    <input className="input mono" value={evalSkillId} onChange={(event) => setEvalSkillId(event.target.value)} placeholder="skill_…" />
                  </label>
                  <label className="live-form-field">
                    <span>baseline_metrics（選填 JSON，如 {'{"qa_pass_rate":0.79}'}）</span>
                    <input className="input mono" value={evalBaselineText} onChange={(event) => setEvalBaselineText(event.target.value)} />
                  </label>
                  <label className="live-form-field live-form-wide">
                    <span>eval_set（每行一個提示；留空＝後端預設；填了需 10–20 行）</span>
                    <textarea className="editor-area mono" rows={4} value={evalSetText} onChange={(event) => setEvalSetText(event.target.value)} placeholder="Ollie in a sunny garden\nPinch holding a shell" />
                  </label>
                </div>
                <ActionRow>
                  <button type="button" className="btn btn-primary" disabled={busy || !selectedJobId} onClick={runEval}>
                    {busy ? '評估中…' : '執行留出集評估'}
                  </button>
                  <button type="button" className="btn" disabled={!evalResult} onClick={() => setEvalResult(null)}>
                    清除結果
                  </button>
                  <span className="cell-sub">評估需 train／review／admin scope；無效範圍或 self-evaluation 會回 409／503。</span>
                </ActionRow>
                {evalResult && (
                  <div className="result-box">
                    <div className="inline-tags">
                      <Badge tone={evalResult.verdict === 'pass' ? 'ok' : 'danger'}>verdict {evalResult.verdict}</Badge>
                      <Badge tone={evalResult.thresholds_met ? 'ok' : 'danger'}>thresholds_met={String(evalResult.thresholds_met)}</Badge>
                      <Badge tone="neutral">samples {evalResult.sample_count}</Badge>
                      <Badge tone="neutral">seed {evalResult.seed ?? '—'}</Badge>
                      <FakeAdapterBadge name={evalResult.evaluator.name} version={evalResult.evaluator.version} note="獨立 evaluator；不由訓練模型自評" />
                      <Badge tone={evalResult.self_evaluated ? 'danger' : 'ok'}>self_evaluated={String(evalResult.self_evaluated)}</Badge>
                      <Badge tone={evalResult.ab_blind_review.completed ? 'ok' : 'warn'}>
                        A/B 盲審 {evalResult.ab_blind_review.completed ? 'completed' : 'required（未完成）'}
                      </Badge>
                    </div>
                    <div className="kv-grid">
                      <Kv k="eval id" v={evalResult.id} mono />
                      <Kv k="metrics" v={prettyJson(evalResult.metrics)} mono />
                      <Kv k="thresholds" v={prettyJson(evalResult.thresholds)} mono />
                      <Kv k="baseline_comparison" v={evalResult.baseline_comparison ? prettyJson(evalResult.baseline_comparison) : '—'} mono />
                      <Kv k="eval_set_hash" v={evalResult.eval_set_hash ?? '—'} mono />
                      <Kv k="sample_path" v={evalResult.sample_path ?? '—'} mono />
                    </div>
                    <div className="cell-sub">
                      留出集分數達門檻且 verdict=pass 才可 promote；A/B 盲審未完成時後端仍會允許 promote，但會標記 ab_blind_review.flag（不由訓練模型自評）。
                    </div>
                  </div>
                )}
              </Panel>
            </>
          )}

          <Panel
            title="待審批（GET /approvals?status=pending）"
            subtitle="training／training_export／skill_promote 等審批在此複製 id，填入 promote／export／job 的 approval_request_id。"
            padded={false}
            actions={
              <button type="button" className="btn btn-sm" onClick={approvalsRes.reload} disabled={approvalsRes.loading}>
                {approvalsRes.loading ? '載入中…' : '重新整理審批'}
              </button>
            }
          >
            {approvalsRes.error && (
              <div className="panel-body">
                <ErrorBlock error={approvalsRes.error} onRetry={approvalsRes.reload} title="讀取審批失敗" />
              </div>
            )}
            {approvalsRes.data && pendingApprovals.length === 0 && (
              <EmptyState icon="✓" title="沒有待審批項目" description="可在「配音與聲音 → 審批佇列」建立審批（POST /approvals）。" />
            )}
            {pendingApprovals.length > 0 && <Table columns={approvalColumns} rows={pendingApprovals} rowKey={(approval) => approval.id} dense />}
            <div className="panel-foot-note">審批 approve／reject 需 admin scope，請到「配音與聲音 → 審批佇列」操作；promote 對 admin token 可無 approval 直接通過（allow_bypass），否則需已通過的 approval_request。</div>
          </Panel>
        </>
      )}

      {tab === 'skills' && (
        <>
          <Panel
            title="Skill 版本（GET/POST /training/skills）"
            subtitle="semver、trigger_word 衝突檢查（如 3dsrx）、recommended_strength、compatible_engine_versions、known_failures、model card；只有 promoted 才能被路由與提示詞引用。"
            padded={false}
            actions={
              <>
                <label className="live-form-field">
                  <span>status</span>
                  <select className="input live-inline-input" value={skillStatusFilter} onChange={(event) => setSkillStatusFilter(event.target.value)}>
                    <option value="">全部</option>
                    {SKILL_STATUSES.map((status) => (
                      <option key={status} value={status}>
                        {status}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="live-form-field">
                  <span>kind</span>
                  <select className="input live-inline-input" value={skillKindFilter} onChange={(event) => setSkillKindFilter(event.target.value)}>
                    <option value="">全部</option>
                    {SKILL_KINDS.map((kind) => (
                      <option key={kind} value={kind}>
                        {kind}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="live-form-field">
                  <span>trigger_word</span>
                  <input className="input live-inline-input mono" value={skillTriggerFilter} onChange={(event) => setSkillTriggerFilter(event.target.value)} placeholder="3dsrx" />
                </label>
                <button type="button" className="btn btn-sm" onClick={skillsRes.reload} disabled={skillsRes.loading}>
                  {skillsRes.loading ? '載入中…' : '重新整理'}
                </button>
                <button type="button" className="btn btn-sm btn-primary" onClick={() => setShowCreateSkill((value) => !value)}>
                  {showCreateSkill ? '收合表單' : '＋ 建立 Skill'}
                </button>
              </>
            }
          >
            {showCreateSkill && (
              <div className="live-form-inline">
                <div className="live-form-grid">
                  <label className="live-form-field">
                    <span>name（必填）</span>
                    <input className="input" value={skillName} onChange={(event) => setSkillName(event.target.value)} />
                  </label>
                  <label className="live-form-field">
                    <span>kind</span>
                    <select className="input" value={skillKind} onChange={(event) => setSkillKind(event.target.value as TrainingSkillKind)}>
                      {SKILL_KINDS.map((kind) => (
                        <option key={kind} value={kind}>
                          {kind}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="live-form-field">
                    <span>semver（x.y.z）</span>
                    <input className="input mono" value={skillSemver} onChange={(event) => setSkillSemver(event.target.value)} />
                  </label>
                  <label className="live-form-field">
                    <span>trigger_word（不可與既有衝突）</span>
                    <input className="input mono" value={skillTrigger} onChange={(event) => setSkillTrigger(event.target.value)} placeholder="3dsrx_ollie" />
                  </label>
                  <label className="live-form-field">
                    <span>recommended_strength（0..2）</span>
                    <input className="input" type="number" step="0.05" value={skillStrength} onChange={(event) => setSkillStrength(event.target.value)} />
                  </label>
                  <label className="live-form-field">
                    <span>base_model</span>
                    <input className="input" value={skillBaseModel} onChange={(event) => setSkillBaseModel(event.target.value)} />
                  </label>
                  <label className="live-form-field">
                    <span>training_job_id（選填）</span>
                    <input className="input mono" value={skillTrainingJobId} onChange={(event) => setSkillTrainingJobId(event.target.value)} placeholder="trj_…" />
                  </label>
                  <label className="live-form-field">
                    <span>dataset_id（選填）</span>
                    <input className="input mono" value={skillDatasetId} onChange={(event) => setSkillDatasetId(event.target.value)} placeholder="ds_…" />
                  </label>
                  <label className="live-form-field">
                    <span>status</span>
                    <select className="input" value={skillStatus} onChange={(event) => setSkillStatus(event.target.value as 'draft' | 'evaluated')}>
                      <option value="draft">draft</option>
                      <option value="evaluated">evaluated（需 eval_id 通過門檻）</option>
                    </select>
                  </label>
                  <label className="live-form-field">
                    <span>eval_id（evaluated 時用）</span>
                    <input className="input mono" value={skillEvalId} onChange={(event) => setSkillEvalId(event.target.value)} placeholder="trev_…" />
                  </label>
                  <label className="live-form-field">
                    <span>license</span>
                    <input className="input" value={skillLicense} onChange={(event) => setSkillLicense(event.target.value)} />
                  </label>
                  <label className="live-form-field">
                    <span>compatible_engine_versions（逗號分隔）</span>
                    <input className="input" value={skillCompatible} onChange={(event) => setSkillCompatible(event.target.value)} />
                  </label>
                  <label className="live-form-field">
                    <span>known_failures（逗號分隔）</span>
                    <input className="input" value={skillFailures} onChange={(event) => setSkillFailures(event.target.value)} />
                  </label>
                  <label className="live-form-field">
                    <span>prohibited_uses（逗號分隔）</span>
                    <input className="input" value={skillProhibited} onChange={(event) => setSkillProhibited(event.target.value)} />
                  </label>
                  <label className="live-form-field live-form-wide">
                    <span>notes（選填）</span>
                    <input className="input" value={skillNotes} onChange={(event) => setSkillNotes(event.target.value)} />
                  </label>
                </div>
                <ActionRow>
                  <button type="button" className="btn btn-primary" disabled={busy} onClick={createSkill}>
                    {busy ? '建立中…' : '建立 Skill（POST /training/skills）'}
                  </button>
                  <button type="button" className="btn" onClick={() => setShowCreateSkill(false)}>
                    取消
                  </button>
                  <span className="cell-sub">trigger_word 衝突或同 semver 重複會回 409；evaluated 狀態無通過評估會回 409 evaluation_required／below_threshold。</span>
                </ActionRow>
              </div>
            )}
            {skillsRes.loading && !skillsRes.data && (
              <div className="panel-body">
                <LoadingBlock label="讀取 Skill 中…" />
              </div>
            )}
            {skillsRes.error && (
              <div className="panel-body">
                <ErrorBlock error={skillsRes.error} onRetry={skillsRes.reload} title="讀取 Skill 失敗" />
              </div>
            )}
            {skillsRes.data && skillsRes.data.length === 0 && (
              <EmptyState icon="❖" title="後端尚無 Skill" description="完成留出集評估後建立 Skill 版本，再 promote／bake。" />
            )}
            {skillsRes.data && skillsRes.data.length > 0 && (
              <Table columns={skillColumns} rows={skillsRes.data} rowKey={(skill) => skill.id} activeRowKey={skillDetail?.id} dense />
            )}
            <div className="panel-foot-note">
              promote 需最新評估 verdict=pass 且 thresholds_met；非 admin 需 approval_request；bake 只允許 promoted（409 skill_not_promoted）；export 需 train scope 與已通過 approval（409 approval_required）。
            </div>
          </Panel>

          {selectedSkillId && (
            <Panel
              title={`Skill ${skillDetail?.id ?? selectedSkillId}${skillDetail ? ` · ${skillDetail.name} v${skillDetail.semver}` : ''}`}
              subtitle="詳情含 model_card、last_eval、trigger_word_conflict、baked；promote／bake／retire／export 皆在此操作。"
              actions={
                <button type="button" className="btn btn-sm" onClick={skillDetailRes.reload} disabled={skillDetailRes.loading}>
                  {skillDetailRes.loading ? '載入中…' : '重新整理 Skill'}
                </button>
              }
            >
              {skillDetailRes.loading && !skillDetail && <LoadingBlock label="讀取 Skill 詳情中…" />}
              {skillDetailRes.error && <ErrorBlock error={skillDetailRes.error} onRetry={skillDetailRes.reload} title="讀取 Skill 詳情失敗" />}
              {skillDetail && (
                <>
                  <div className="inline-tags">
                    <StateBadge state={skillDetail.status} />
                    <Badge tone="neutral">v{skillDetail.version}</Badge>
                    <Badge tone={skillDetail.trigger_word_conflict ? 'danger' : 'ok'}>
                      trigger_word {skillDetail.trigger_word}
                      {skillDetail.trigger_word_conflict ? '（衝突）' : ''}
                    </Badge>
                    <Badge tone="neutral">strength {skillDetail.recommended_strength ?? '—'}</Badge>
                    {skillDetail.baked && <Badge tone="warn">baked placeholder={String(skillDetail.baked.placeholder)}</Badge>}
                  </div>
                  <div className="kv-grid">
                    <Kv k="kind / base" v={`${skillDetail.kind} · ${skillDetail.base_model ?? '—'}`} mono />
                    <Kv k="job / dataset" v={`${skillDetail.training_job_id ?? '—'} / ${skillDetail.dataset_id ?? '—'}`} mono />
                    <Kv k="config_hash" v={skillDetail.config_hash ?? '—'} mono />
                    <Kv k="model_sha256" v={skillDetail.model_sha256 ?? '—'} mono />
                    <Kv k="last_eval" v={skillDetail.last_eval ? `${skillDetail.last_eval.id ?? '—'}：${skillDetail.last_eval.verdict ?? '—'}（thresholds_met=${String(skillDetail.last_eval.thresholds_met ?? '—')}）` : '未評估'} />
                    <Kv k="approval_id / promoted_by" v={`${skillDetail.approval_id ?? '—'} · ${skillDetail.promoted_by ?? '—'}`} mono />
                    <Kv k="promoted_at / retired_at" v={`${formatTimestamp(skillDetail.promoted_at)} → ${formatTimestamp(skillDetail.retired_at)}`} mono />
                    <Kv k="compatible_engine_versions" v={skillDetail.compatible_engine_versions.join('、') || '—'} />
                    <Kv k="known_failures" v={skillDetail.known_failures.join('；') || '—'} />
                    <Kv k="prohibited_uses" v={skillDetail.prohibited_uses.join('；') || '—'} />
                    <Kv k="license" v={skillDetail.license ?? '—'} />
                    <Kv k="retire_reason" v={skillDetail.retire_reason ?? '—'} />
                  </div>
                  <Details summary="model_card 與 Skill JSON">
                    <JsonBlock value={skillDetail} maxHeight={320} />
                  </Details>
                  <Panel
                    title={`編輯 Skill metadata（PATCH /training/skills/${skillDetail.id}）`}
                    subtitle="只改 metadata（trigger_word／recommended_strength／compatible_engine_versions／known_failures／prohibited_uses／notes／tags／license）；不可改 status／kind／base_model，也不會繞過 promote／retire。帶 expected_version（409 stale_version）；trigger_word 衝突回 409 trigger_word_conflict。"
                    actions={
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => (skillPatchOpen ? setSkillPatchOpen(false) : beginSkillPatch())}
                      >
                        {skillPatchOpen ? '收合表單' : '編輯 metadata'}
                      </button>
                    }
                  >
                    {skillPatchOpen ? (
                      <>
                        <div className="live-form-grid">
                          <label className="live-form-field">
                            <span>trigger_word（衝突回 409 trigger_word_conflict）</span>
                            <input
                              className="input mono"
                              value={patchTriggerWord}
                              onChange={(event) => setPatchTriggerWord(event.target.value)}
                            />
                          </label>
                          <label className="live-form-field">
                            <span>recommended_strength（0..2）</span>
                            <input
                              className="input"
                              type="number"
                              step="0.05"
                              value={patchStrength}
                              onChange={(event) => setPatchStrength(event.target.value)}
                            />
                          </label>
                          <label className="live-form-field">
                            <span>compatible_engine_versions（逗號分隔）</span>
                            <input className="input" value={patchCompatible} onChange={(event) => setPatchCompatible(event.target.value)} />
                          </label>
                          <label className="live-form-field">
                            <span>known_failures（逗號分隔）</span>
                            <input className="input" value={patchFailures} onChange={(event) => setPatchFailures(event.target.value)} />
                          </label>
                          <label className="live-form-field">
                            <span>prohibited_uses（逗號分隔）</span>
                            <input className="input" value={patchProhibited} onChange={(event) => setPatchProhibited(event.target.value)} />
                          </label>
                          <label className="live-form-field">
                            <span>tags（逗號分隔，≤30 個、每個 ≤60 字元）</span>
                            <input className="input" value={patchTags} onChange={(event) => setPatchTags(event.target.value)} />
                          </label>
                          <label className="live-form-field">
                            <span>license（空 = 不送出此欄）</span>
                            <input className="input" value={patchLicense} onChange={(event) => setPatchLicense(event.target.value)} />
                          </label>
                          <label className="live-form-field live-form-wide">
                            <span>notes</span>
                            <textarea className="editor-area" rows={2} value={patchNotes} onChange={(event) => setPatchNotes(event.target.value)} />
                          </label>
                        </div>
                        <ActionRow>
                          <button type="button" className="btn btn-primary" disabled={busy} onClick={() => void patchSkill()}>
                            {busy ? '送出中…' : `儲存 metadata（expected_version ${patchExpectedVersion ?? skillDetail.version}）`}
                          </button>
                          <button type="button" className="btn" onClick={() => setSkillPatchOpen(false)}>
                            取消
                          </button>
                          <span className="cell-sub">
                            PATCH 不會改 status；要上線仍需 promote（需通過評估與 approval），retire 仍是獨立端點。
                          </span>
                        </ActionRow>
                      </>
                    ) : (
                      <div className="cell-sub">
                        目前 metadata：trigger_word <span className="mono">{skillDetail.trigger_word}</span> · strength{' '}
                        <span className="mono">{skillDetail.recommended_strength ?? '—'}</span> · license{' '}
                        <span className="mono">{skillDetail.license ?? '—'}</span> · tags{' '}
                        {skillDetail.tags.length > 0 ? skillDetail.tags.join('、') : '—'}
                      </div>
                    )}
                  </Panel>
                  <div className="grid-2">
                    <Panel title="promote 與 retire" subtitle="promote 需通過留出集評估、trigger_word 無衝突與 approval（非 admin）／admin bypass；retire 後不可 promote。">
                      <div className="live-form-grid">
                        <label className="live-form-field">
                          <span>approval_request_id（選填）</span>
                          <input className="input mono" value={promoteApprovalId} onChange={(event) => setPromoteApprovalId(event.target.value)} placeholder="apr_…（skill_promote／promote）" />
                        </label>
                        <label className="live-form-field">
                          <span>promote reason（選填）</span>
                          <input className="input" value={promoteReason} onChange={(event) => setPromoteReason(event.target.value)} />
                        </label>
                      </div>
                      <ActionRow>
                        <button type="button" className="btn btn-primary" disabled={busy || skillDetail.status === 'promoted'} onClick={promoteSkill}>
                          {busy ? '處理中…' : skillDetail.status === 'promoted' ? '已 promote' : 'promote（POST …/promote）'}
                        </button>
                        <button type="button" className="btn btn-danger" disabled={busy || skillDetail.status === 'retired'} onClick={retireSkill}>
                          retire
                        </button>
                      </ActionRow>
                      <div className="live-form-grid">
                        <label className="live-form-field live-form-wide">
                          <span>retire reason（選填）</span>
                          <input className="input" value={retireReason} onChange={(event) => setRetireReason(event.target.value)} />
                        </label>
                      </div>
                      <InfoNote tone="info">
                        預期錯誤：409 evaluation_required（先跑 eval）／evaluation_below_threshold／trigger_word_conflict／approval_pending／approval_required；403 approval_rejected；409 already_promoted／invalid_state。
                      </InfoNote>
                    </Panel>

                    <Panel title="bake 與 export" subtitle="bake 只允許 promoted（fake-tela-quantize 0.5.20-fake，placeholder=true）；export 需通過 approval_request，回傳 metadata 包（不含權重、不含密鑰）。">
                      <div className="live-form-grid live-form-4">
                        <label className="live-form-field">
                          <span>quant</span>
                          <select className="input" value={bakeQuant} onChange={(event) => setBakeQuant(event.target.value as 'int4' | 'int8' | 'w4a4' | 'w4a8')}>
                            {QUANTS.map((quant) => (
                              <option key={quant} value={quant}>
                                {quant}
                              </option>
                            ))}
                          </select>
                        </label>
                        <label className="live-form-field">
                          <span>base_checkpoint（選填）</span>
                          <input className="input mono" value={bakeBaseCheckpoint} onChange={(event) => setBakeBaseCheckpoint(event.target.value)} placeholder="h3-int4-fast8" />
                        </label>
                      </div>
                      <ActionRow>
                        <button type="button" className="btn btn-primary" disabled={busy || skillDetail.status !== 'promoted'} onClick={bakeSkill}>
                          {busy ? '烘焙中…' : 'bake（quantize --lora）'}
                        </button>
                        <span className="cell-sub">{skillDetail.status !== 'promoted' ? '需先 promote 才能 bake（409 skill_not_promoted）' : 'fake baker 只回 placeholder 命令與路徑'}</span>
                      </ActionRow>
                      {bakeResult && (
                        <div className="result-box">
                          <div className="inline-tags">
                            <Badge tone="ok">{bakeResult.id}</Badge>
                            <Badge tone="neutral">quant {bakeResult.quant}</Badge>
                            <Badge tone={bakeResult.placeholder ? 'warn' : 'ok'}>placeholder={String(bakeResult.placeholder)}</Badge>
                          </div>
                          <div className="kv-grid">
                            <Kv k="base_checkpoint" v={bakeResult.base_checkpoint ?? '—'} mono />
                            <Kv k="checkpoint_path" v={bakeResult.baked_checkpoint ?? bakeResult.path ?? '—'} mono />
                            <Kv k="model_sha256" v={bakeResult.model_sha256 ?? '—'} mono />
                            <Kv k="command" v={bakeResult.command.join(' ')} mono />
                            <Kv k="metadata" v={prettyJson(bakeResult.metadata)} mono />
                          </div>
                        </div>
                      )}

                      <div className="list-divider" />
                      <div className="live-form-grid">
                        <label className="live-form-field live-form-wide">
                          <span>export approval_request_id（external_export／training_export）</span>
                          <input className="input mono" value={exportApprovalId} onChange={(event) => setExportApprovalId(event.target.value)} placeholder="apr_…" />
                        </label>
                      </div>
                      <ActionRow>
                        <button type="button" className="btn" disabled={busy} onClick={exportSkill}>
                          {busy ? '匯出中…' : 'export 外部訓練包（GET …/export）'}
                        </button>
                        <span className="cell-sub">需 train／admin scope 與已通過的 approval；無 approval 回 409 approval_required、被拒回 403 approval_rejected。</span>
                      </ActionRow>
                      {exportResult && (
                        <div className="result-box">
                          <div className="inline-tags">
                            <Badge tone="ok">export {exportResult.export_id}</Badge>
                            <Badge tone="neutral">v{exportResult.export_version}</Badge>
                            <Badge tone={exportResult.approved ? 'ok' : 'warn'}>approved={String(exportResult.approved)}</Badge>
                            <Badge tone={exportResult.contains_secrets ? 'danger' : 'ok'}>contains_secrets={String(exportResult.contains_secrets)}</Badge>
                            <Badge tone="neutral">artifacts {exportResult.artifacts.length}</Badge>
                          </div>
                          <div className="kv-grid">
                            <Kv k="approval" v={exportResult.approval ? prettyJson(exportResult.approval) : '—'} mono />
                            <Kv k="external_gpu" v={prettyJson(exportResult.external_gpu)} mono />
                            <Kv k="redactions" v={prettyJson(exportResult.redactions)} mono />
                          </div>
                          <Details summary="export package JSON（metadata only）">
                            <JsonBlock value={exportResult} maxHeight={320} />
                          </Details>
                        </div>
                      )}
                    </Panel>
                  </div>
                </>
              )}
            </Panel>
          )}
        </>
      )}

      {tab === 'blind' && <BlindReviewPanel />}

      <Panel title="已知限制與後端待接" subtitle="下列能力仍是 fake adapter 或後端未提供端點；UI 明確標示。">
        <div className="stack">
          <BackendPendingNote>
            真實 trainer（miles-diffusion／ai-toolkit／musubi／Unsloth）與 GPU 配置：目前由 fake-trainer 模擬完成（result.simulated=true、placeholder checkpoint），env_lock 為 fake 版本；不會真的訓練或佔用 GPU。
          </BackendPendingNote>
          <BackendPendingNote>
            自動標註＋人工修訂（caption 編輯）與資料集 item 編輯／刪除端點未提供；目前只能新增 item 與建立不可變快照。A/B 人工盲審已由「A/B 盲審」分頁接上 `/training/blind-reviews*`（organizer 用 train／admin；reviewer 需僅有 review scope 的 token；secret mapping 只留 server）。
          </BackendPendingNote>
          <BackendPendingNote>
            Skill 編輯（PATCH）與 tela 升版後回歸標記未提供；compatible_engine_versions 只作為 model card 欄位顯示。實際 tela quantize 烘焙列 fake baker placeholder。
          </BackendPendingNote>
        </div>
        <ActionRow>
          <button type="button" className="btn btn-sm" onClick={() => onNavigate('voice')}>
            審批佇列（approve／reject）→
          </button>
          <button type="button" className="btn btn-sm" onClick={() => onNavigate('assets')}>
            資產庫（skills）→
          </button>
        </ActionRow>
      </Panel>
    </div>
  );
}
