import { useEffect, useState } from 'react';
import {
  ActionRow,
  Badge,
  EmptyState,
  InfoNote,
  PageHeader,
  Panel,
  StateBadge,
  StatTile,
  Table,
  Tabs,
  type Column,
} from '../../components/ui';
import { BackendPendingNote, ErrorBlock, LoadingBlock } from '../../components/LiveStates';
import { Details, EpisodeSelect, FakeAdapterBadge, JsonBlock, Kv } from '../../components/LiveHelpers';
import { api } from '../../lib/api';
import type {
  ApprovalCreateBody,
  ApprovalOut,
  AudioDeliveryGateOut,
  DialogueStrategyOut,
  DubbingEpisodeBody,
  DubbingJobBody,
  DubbingJobOut,
  DubbingLineInput,
  VoiceConsentUpdateOut,
  VoiceOut,
} from '../../lib/backendTypes';
import { formatTimestamp, parseCommaList, prettyJson } from '../../lib/format';
import type { PageProps } from '../../lib/nav';
import { getSelectedEpisodeId, setSelectedEpisodeId } from '../../lib/selection';
import { pickEpisodeId, useEpisodeOptions } from '../../lib/useEpisodes';
import { useAction, useLiveResource } from '../../lib/useLive';
import { NoticeBar, useNotice } from '../../lib/useNotice';

type TabId = 'voices' | 'dubbing' | 'approvals';

const CONSENT_SCOPES = ['dubbing', 'clone', 'training', 'marketing', 'all'];
const APPROVAL_TYPES = ['voice_clone', 'training', 'external_export', 'training_export', 'skill_promote'];

function parseDubbingLines(text: string): { lines: DubbingLineInput[]; errors: string[] } {
  const lines: DubbingLineInput[] = [];
  const errors: string[] = [];
  text
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean)
    .forEach((raw, index) => {
      const parts = raw.split('|').map((part) => part.trim());
      if (parts.length < 4) {
        errors.push(`第 ${index + 1} 行需為 start_sec|end_sec|speaker|text（至少 4 欄）`);
        return;
      }
      const [startRaw, endRaw, speaker, ...rest] = parts;
      const start = Number(startRaw);
      const end = Number(endRaw);
      const lineText = rest.join('|').trim();
      if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) {
        errors.push(`第 ${index + 1} 行時間窗無效（end_sec 必須 > start_sec）`);
        return;
      }
      if (!lineText) {
        errors.push(`第 ${index + 1} 行缺少台詞文字`);
        return;
      }
      lines.push({
        text: lineText,
        speaker: speaker || null,
        start_sec: start,
        end_sec: end,
      });
    });
  return { lines, errors };
}

function consentTone(voice: VoiceOut): 'ok' | 'warn' | 'danger' | 'muted' {
  if (voice.status === 'revoked' || voice.consent.revoked_at) return 'danger';
  if (!voice.consent.hash) return 'warn';
  if (!voice.consent_valid.dubbing.valid || !voice.consent_valid.clone.valid) return 'warn';
  return 'ok';
}

/** 同意到期判斷：date-only 以 UTC 當日 23:59:59 計（與後端 parse_expiry 一致）。 */
function consentExpired(voice: VoiceOut): boolean {
  const raw = voice.consent.expires_at;
  if (!raw) return false;
  const normalized = raw.length === 10 ? `${raw}T23:59:59.999Z` : raw;
  const parsed = Date.parse(normalized);
  return Number.isFinite(parsed) && parsed <= Date.now();
}

export function LiveVoicePage({ onNavigate }: PageProps) {
  const episodeState = useEpisodeOptions();
  const [episodeId, setEpisodeId] = useState<string | null>(() => getSelectedEpisodeId());
  const [notice, pushNotice] = useNotice();
  const action = useAction();
  const [lastOp, setLastOp] = useState<string | null>(null);
  const [tab, setTab] = useState<TabId>('voices');

  useEffect(() => {
    if (episodeState.options.length === 0) return;
    const next = pickEpisodeId(episodeState.options, episodeId);
    if (next && next !== episodeId) {
      setEpisodeId(next);
      setSelectedEpisodeId(next);
    }
  }, [episodeState.options, episodeId]);

  const selectEpisode = (value: string | null) => {
    setEpisodeId(value);
    setSelectedEpisodeId(value);
  };

  const busy = action.pending;

  /* ── 資源 ─────────────────────────────────────────────── */
  const [voiceStatusFilter, setVoiceStatusFilter] = useState('');
  const [voiceLanguageFilter, setVoiceLanguageFilter] = useState('');
  const [approvalStatusFilter, setApprovalStatusFilter] = useState('');
  const [approvalTypeFilter, setApprovalTypeFilter] = useState('');

  const voicesRes = useLiveResource(
    () =>
      api.listVoices({
        status: voiceStatusFilter || undefined,
        language: voiceLanguageFilter || undefined,
      }),
    [voiceStatusFilter, voiceLanguageFilter],
  );

  const approvalsRes = useLiveResource(
    () =>
      api.listApprovals({
        status: approvalStatusFilter || undefined,
        type: approvalTypeFilter || undefined,
      }),
    [approvalStatusFilter, approvalTypeFilter],
  );

  const gateRes = useLiveResource(
    () =>
      episodeId
        ? api.getAudioDeliveryGate({ episode_id: episodeId, informative: true })
        : Promise.resolve(null),
    [episodeId],
    Boolean(episodeId),
  );

  const voices = voicesRes.data ?? [];

  /* ── 聲音卡表單 ───────────────────────────────────────── */
  const [showCreateVoice, setShowCreateVoice] = useState(false);
  const [voiceName, setVoiceName] = useState('');
  const [voiceRole, setVoiceRole] = useState('');
  const [voiceLanguage, setVoiceLanguage] = useState('en');
  const [voiceDescription, setVoiceDescription] = useState('');
  const [voiceStyleText, setVoiceStyleText] = useState('');
  const [voiceRefAudio, setVoiceRefAudio] = useState('');
  const [voiceProvider, setVoiceProvider] = useState('');
  const [consentHash, setConsentHash] = useState('');
  const [consentScope, setConsentScope] = useState<string[]>(['dubbing', 'clone']);
  const [consentSignedAt, setConsentSignedAt] = useState('');
  const [consentExpiresAt, setConsentExpiresAt] = useState('');
  const [createdVoice, setCreatedVoice] = useState<VoiceOut | null>(null);

  /* ── 聲音設計 ─────────────────────────────────────────── */
  const [designName, setDesignName] = useState('');
  const [designDescription, setDesignDescription] = useState('');
  const [designLanguage, setDesignLanguage] = useState('en');
  const [designStyle, setDesignStyle] = useState('');
  const [designProvider, setDesignProvider] = useState('');
  const [designResult, setDesignResult] = useState<{ voice: VoiceOut; design: Record<string, unknown> } | null>(null);

  /* ── 克隆／撤銷 ───────────────────────────────────────── */
  const [cloneResult, setCloneResult] = useState<{ approvalId: string; voice: VoiceOut } | null>(null);
  const [revokeReason, setRevokeReason] = useState('');
  const [revokeResult, setRevokeResult] = useState<{
    voice: VoiceOut;
    cascade: { dubbing_jobs: string[]; audio_assets: string[]; rejected_approvals: string[] };
  } | null>(null);
  const [voiceDetail, setVoiceDetail] = useState<VoiceOut | null>(null);

  /* ── 聲音卡 PATCH／同意 metadata 更新（W4） ─────────────── */
  const [editingVoiceId, setEditingVoiceId] = useState<string | null>(null);
  const [editName, setEditName] = useState('');
  const [editRole, setEditRole] = useState('');
  const [editLanguage, setEditLanguage] = useState('en');
  const [editDescription, setEditDescription] = useState('');
  const [editStyle, setEditStyle] = useState('');
  const [editTags, setEditTags] = useState('');
  const [editExpectedVersion, setEditExpectedVersion] = useState<number | null>(null);

  const [consentTargetId, setConsentTargetId] = useState<string | null>(null);
  const [consentExpectedVersion, setConsentExpectedVersion] = useState<number | null>(null);
  const [consentUpdateHash, setConsentUpdateHash] = useState('');
  const [consentUpdateScope, setConsentUpdateScope] = useState<string[]>(['dubbing', 'clone']);
  const [consentUpdatePurpose, setConsentUpdatePurpose] = useState('');
  const [consentUpdateExpiresAt, setConsentUpdateExpiresAt] = useState('');
  const [consentUpdateSignedAt, setConsentUpdateSignedAt] = useState('');
  const [consentAttachFilename, setConsentAttachFilename] = useState('');
  const [consentAttachPath, setConsentAttachPath] = useState('');
  const [consentAttachSha, setConsentAttachSha] = useState('');
  const [consentAttachType, setConsentAttachType] = useState('');
  const [consentAttachSignedBy, setConsentAttachSignedBy] = useState('');
  const [consentAttachNotes, setConsentAttachNotes] = useState('');
  const [consentUpdateResult, setConsentUpdateResult] = useState<VoiceConsentUpdateOut | null>(null);

  /* ── 配音工單 ─────────────────────────────────────────── */
  const [scriptVersion, setScriptVersion] = useState('1');
  const [targetLanguage, setTargetLanguage] = useState('en');
  const [voiceMapRows, setVoiceMapRows] = useState<{ speaker: string; voiceId: string }[]>([
    { speaker: 'ollie', voiceId: '' },
  ]);
  const [dubbingLinesText, setDubbingLinesText] = useState(
    "0.5|2.5|ollie|What color is it?\n2.8|4.8|pinch|It's yellow!",
  );
  const [lipSync, setLipSync] = useState(false);
  const [dubbingJob, setDubbingJob] = useState<DubbingJobOut | null>(null);
  const [lookupJobId, setLookupJobId] = useState('');

  /* ── 對白策略 ─────────────────────────────────────────── */
  const [strategyPolicy, setStrategyPolicy] = useState('');
  const [strategyRetries, setStrategyRetries] = useState('0');
  const [strategyWhisperIssues, setStrategyWhisperIssues] = useState(false);
  const [strategyExternalAudio, setStrategyExternalAudio] = useState('');
  const [strategyResult, setStrategyResult] = useState<DialogueStrategyOut | null>(null);

  /* ── 審批 ─────────────────────────────────────────────── */
  const [approvalReason, setApprovalReason] = useState('');
  const [approvalDecision, setApprovalDecision] = useState<{ id: string; result: string } | null>(null);
  const [newApprovalType, setNewApprovalType] = useState('voice_clone');
  const [newApprovalTarget, setNewApprovalTarget] = useState('');
  const [newApprovalPayload, setNewApprovalPayload] = useState('{}');

  /* ── 動作 ─────────────────────────────────────────────── */

  const createVoice = async () => {
    if (voiceName.trim().length === 0) {
      pushNotice('請輸入聲音卡名稱');
      return;
    }
    const body = {
      name: voiceName.trim(),
      role: voiceRole.trim() || null,
      language: voiceLanguage.trim() || 'en',
      description: voiceDescription.trim() || null,
      style: voiceStyleText.trim() || null,
      ref_audio_path: voiceRefAudio.trim() || null,
      consent_hash: consentHash.trim() || null,
      consent_scope: consentHash.trim() ? consentScope : [],
      consent_signed_at: consentSignedAt.trim() || null,
      expires_at: consentExpiresAt.trim() || null,
      provider: voiceProvider.trim() || null,
      metadata: {},
    };
    const result = await action.run(() => api.createVoice(body));
    if (result) {
      setCreatedVoice(result);
      setLastOp(`POST /voices → ${result.id}（status ${result.status}；consent ${result.consent.hash ? '已登記' : '缺'}）`);
      pushNotice(`已建立聲音卡 ${result.id}（${result.name}）`);
      setVoiceName('');
      setConsentHash('');
      voicesRes.reload();
      setTab('voices');
    }
  };

  const designVoice = async () => {
    if (designName.trim().length === 0 || designDescription.trim().length === 0) {
      pushNotice('聲音設計需要 name 與 description');
      return;
    }
    const result = await action.run(() =>
      api.designVoice({
        name: designName.trim(),
        description: designDescription.trim(),
        language: designLanguage.trim() || 'en',
        role: voiceRole.trim() || null,
        style: designStyle.trim() || null,
        provider: designProvider.trim() || null,
        metadata: {},
      }),
    );
    if (result) {
      setDesignResult(result);
      setLastOp(`POST /voices:design → ${result.voice.id}（status ${result.voice.status}）`);
      pushNotice(`已建立聲音設計 ${result.voice.id}（designed；同意書尚未簽署，需再建立 consent）`);
      voicesRes.reload();
    }
  };

  const cloneVoice = async (voice: VoiceOut) => {
    const result = await action.run(() => api.cloneVoice(voice.id, {}));
    if (result) {
      setCloneResult({ approvalId: result.approval_id, voice: result.voice });
      setLastOp(`POST /voices/${voice.id}/clone → 202 pending_approval ${result.approval_id}`);
      pushNotice(`已建立克隆審批 ${result.approval_id}（pending_approval；需 admin 於審批佇列 approve 後才會執行克隆）`);
      approvalsRes.reload();
      setTab('approvals');
    }
  };

  const revokeVoice = async (voice: VoiceOut) => {
    const result = await action.run(() => api.revokeVoice(voice.id, { reason: revokeReason.trim() || null }));
    if (result) {
      setRevokeResult({ voice: result.voice, cascade: result.cascade });
      setLastOp(`POST /voices/${voice.id}/revoke → 級聯 ${result.cascade.dubbing_jobs.length} dub／${result.cascade.audio_assets.length} asset`);
      pushNotice(
        `已撤銷 ${voice.id} 同意：dubbing_jobs ${result.cascade.dubbing_jobs.length}、audio_assets ${result.cascade.audio_assets.length}、rejected_approvals ${result.cascade.rejected_approvals.length}`,
      );
      setRevokeReason('');
      voicesRes.reload();
      gateRes.reload();
      approvalsRes.reload();
    }
  };

  const loadVoiceDetail = async (voiceId: string) => {
    const result = await action.run(() => api.getVoice(voiceId));
    if (result) {
      setVoiceDetail(result);
      setLastOp(`GET /voices/${voiceId}（status ${result.status}）`);
    }
  };

  const beginVoiceEdit = (voice: VoiceOut) => {
    setEditingVoiceId(voice.id);
    setEditName(voice.name);
    setEditRole(voice.role ?? '');
    setEditLanguage(voice.language);
    setEditDescription(voice.description ?? '');
    setEditStyle(voice.style ?? '');
    setEditTags(voice.tags.join(', '));
    setEditExpectedVersion(voice.version);
    setVoiceDetail(null);
  };

  const submitVoicePatch = async () => {
    if (!editingVoiceId) return;
    if (!editName.trim()) {
      pushNotice('聲音卡 name 不可為空');
      return;
    }
    if (editLanguage.trim().length < 2) {
      pushNotice('language 至少 2 個字元（例 en）');
      return;
    }
    const result = await action.run(() =>
      api.patchVoice(editingVoiceId, {
        name: editName.trim(),
        role: editRole.trim() || null,
        language: editLanguage.trim(),
        description: editDescription.trim() || null,
        style: editStyle.trim() || null,
        tags: parseCommaList(editTags),
        expected_version: editExpectedVersion ?? undefined,
      }),
    );
    if (result) {
      setLastOp(`PATCH /voices/${result.id} → v${result.version}（${result.name}）`);
      pushNotice(`已更新聲音卡 ${result.id}：${result.name}（v${result.version}；同意欄位不可由 PATCH 修改）`);
      setEditingVoiceId(null);
      setVoiceDetail(result);
      voicesRes.reload();
    }
  };

  const beginConsentUpdate = (voice: VoiceOut) => {
    setConsentTargetId(voice.id);
    setConsentExpectedVersion(voice.version);
    setConsentUpdateHash('');
    setConsentUpdateScope(voice.consent.scope.length > 0 ? [...voice.consent.scope] : ['dubbing', 'clone']);
    setConsentUpdatePurpose('');
    setConsentUpdateExpiresAt(voice.consent.expires_at ?? '');
    setConsentUpdateSignedAt('');
    setConsentAttachFilename('');
    setConsentAttachPath('');
    setConsentAttachSha('');
    setConsentAttachType('');
    setConsentAttachSignedBy('');
    setConsentAttachNotes('');
    setConsentUpdateResult(null);
    setVoiceDetail(null);
  };

  const submitVoiceConsent = async () => {
    if (!consentTargetId) return;
    const hash = consentUpdateHash.trim();
    if (!/^[A-Za-z0-9+/=_-]{8,256}$/.test(hash)) {
      pushNotice('consent_hash 需 8–256 字元（只允許 A-Za-z0-9+/=_-）');
      return;
    }
    if (consentUpdateScope.length === 0) {
      pushNotice('consent_scope 至少選一個用途（dubbing／clone／training／marketing／all）');
      return;
    }
    if (!consentUpdateExpiresAt.trim()) {
      pushNotice('expires_at 為必填（ISO 日期或日期時間，例 2027-12-31）');
      return;
    }
    const sha = consentAttachSha.trim();
    if (sha && !/^[0-9a-fA-F]{64}$/.test(sha)) {
      pushNotice('attachment.sha256 需 64 個 hex 字元');
      return;
    }
    const hasAttachment = Boolean(
      consentAttachFilename.trim() ||
        consentAttachPath.trim() ||
        sha ||
        consentAttachType.trim() ||
        consentAttachSignedBy.trim() ||
        consentAttachNotes.trim(),
    );
    const attachment = hasAttachment
      ? {
          filename: consentAttachFilename.trim() || null,
          path: consentAttachPath.trim() || null,
          sha256: sha || null,
          content_type: consentAttachType.trim() || null,
          signed_by: consentAttachSignedBy.trim() || null,
          notes: consentAttachNotes.trim() || null,
        }
      : null;
    // 只送同意 metadata（hash／scope／到期／附件 metadata）；不送也不記錄同意文件內容或密鑰。
    const result = await action.run(() =>
      api.updateVoiceConsent(consentTargetId, {
        consent_hash: hash,
        consent_scope: consentUpdateScope,
        purpose: consentUpdatePurpose.trim() || null,
        expires_at: consentUpdateExpiresAt.trim(),
        consent_signed_at: consentUpdateSignedAt.trim() || null,
        attachment,
        expected_version: consentExpectedVersion ?? undefined,
      }),
    );
    if (result) {
      setConsentUpdateResult(result);
      setLastOp(`POST /voices/${result.voice.id}/consent → ${result.consent.id}（scope ${result.consent.consent_scope.join('、')}；expires ${result.consent.expires_at ?? '—'}）`);
      pushNotice(
        `已更新聲音同意 metadata：consent ${result.consent.id}（scope ${result.consent.consent_scope.join('、')}；到期 ${result.consent.expires_at ?? '—'}；voice v${result.voice.version}）`,
      );
      setConsentUpdateHash('');
      setVoiceDetail(result.voice);
      voicesRes.reload();
      approvalsRes.reload();
    }
  };

  const submitDubbing = async (viaEpisodeRoute: boolean) => {
    if (viaEpisodeRoute && !episodeId) {
      pushNotice('缺少集數：POST /episodes/{ep}/dub 需要 episode id');
      return;
    }
    if (!viaEpisodeRoute && !episodeId) {
      pushNotice('缺少集數：POST /dubbing/jobs 也需要 episode_id；請先在上方選擇集數');
      return;
    }
    const voiceMap: Record<string, string> = {};
    for (const row of voiceMapRows) {
      const speaker = row.speaker.trim();
      const voiceId = row.voiceId.trim();
      if (!speaker && !voiceId) continue;
      if (!speaker || !voiceId) {
        pushNotice('voice_map 每列需同時填 speaker 與 voice_id');
        return;
      }
      voiceMap[speaker] = voiceId;
    }
    if (Object.keys(voiceMap).length === 0) {
      pushNotice('voice_map 不可為空（例如 ollie → voice_...）');
      return;
    }
    const parsed = parseDubbingLines(dubbingLinesText);
    if (parsed.errors.length > 0) {
      pushNotice(`lines 格式錯誤：${parsed.errors[0]}`);
      return;
    }
    const base = {
      script_version: Math.max(1, Number(scriptVersion) || 1),
      target_language: targetLanguage.trim() || 'en',
      voice_map: voiceMap,
      lines: parsed.lines,
      lip_sync: lipSync,
    };
    const result = await action.run(() =>
      viaEpisodeRoute && episodeId
        ? api.dubEpisode(episodeId, base as DubbingEpisodeBody)
        : api.createDubbingJob({ ...(base as DubbingJobBody), episode_id: episodeId ?? '' }),
    );
    if (result) {
      setDubbingJob(result);
      setLastOp(
        `${viaEpisodeRoute ? `POST /episodes/${episodeId}/dub` : 'POST /dubbing/jobs'} → ${result.id}（${result.status}；lines ${result.results.length}）`,
      );
      pushNotice(
        `配音工單 ${result.id}：${result.status}（provider ${result.provider ?? '—'}；needs_human ${String(result.metrics.needs_human ?? '—')}）`,
      );
      gateRes.reload();
    }
  };

  const lookupDubbingJob = async () => {
    const id = lookupJobId.trim();
    if (!id) {
      pushNotice('請輸入 dubbing job id');
      return;
    }
    const result = await action.run(() => api.getDubbingJob(id));
    if (result) {
      setDubbingJob(result);
      setLastOp(`GET /dubbing/jobs/${result.id} → ${result.status}`);
      pushNotice(`已載入配音工單 ${result.id}（${result.status}）`);
    }
  };

  const cancelDubbingJob = async () => {
    if (!dubbingJob) return;
    const result = await action.run(() =>
      api.cancelDubbingJob(dubbingJob.id, { expected_version: dubbingJob.version, reason: '取消（live UI）' }),
    );
    if (result) {
      setDubbingJob(result);
      setLastOp(`POST /dubbing/jobs/${result.id}/cancel → ${result.status}（v${result.version}）`);
      pushNotice(`已取消配音工單 ${result.id}（status ${result.status}）`);
    }
  };

  const runDialogueStrategy = async () => {
    const result = await action.run(() =>
      api.getDialogueStrategy({
        episode_id: episodeId,
        audio_policy: strategyPolicy || null,
        retries: Number(strategyRetries) || 0,
        whisper_issues: strategyWhisperIssues ? ['dialogue_check_failed'] : null,
        external_audio_path: strategyExternalAudio.trim() || null,
      }),
    );
    if (result) {
      setStrategyResult(result);
      setLastOp(`POST /audio/dialogue-strategy → ${result.recommended_action}`);
      pushNotice(`對白策略：${result.recommended_action}（should_replace=${String(result.should_replace)}；policy ${result.audio_policy}）`);
    }
  };

  const runLipsync = async () => {
    const result = await action.run(() => api.requestLipsync({ episode_id: episodeId }));
    if (result) {
      setLastOp('POST /audio/lipsync（未預期成功）');
      pushNotice('lipsync 回應成功（請確認後端版本）');
    }
  };

  const decideApproval = async (approval: ApprovalOut, decision: 'approve' | 'reject') => {
    const body = { reason: approvalReason.trim() || null };
    const result = await action.run(() =>
      decision === 'approve'
        ? api.approveApproval(approval.id, body)
        : api.rejectApproval(approval.id, body),
    );
    if (result) {
      setApprovalDecision({ id: approval.id, result: result.approval.status });
      setLastOp(`POST /approvals/${approval.id}/${decision} → ${result.approval.status}`);
      pushNotice(`審批 ${approval.id} 已 ${result.approval.status}（decided_by ${result.approval.decided_by ?? '—'}）`);
      approvalsRes.reload();
      voicesRes.reload();
    }
  };

  const createApproval = async () => {
    let payload: Record<string, unknown> = {};
    try {
      const parsed: unknown = JSON.parse(newApprovalPayload || '{}');
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
        pushNotice('payload 必須是 JSON 物件');
        return;
      }
      payload = parsed as Record<string, unknown>;
    } catch {
      pushNotice('payload 不是有效 JSON');
      return;
    }
    if (!newApprovalTarget.trim()) {
      pushNotice('請輸入 target（voice id／job id／skill id）');
      return;
    }
    const body: ApprovalCreateBody = {
      type: newApprovalType,
      target: newApprovalTarget.trim(),
      payload,
    };
    const result = await action.run(() => api.createApproval(body));
    if (result) {
      setLastOp(`POST /approvals → ${result.id}（${result.type}／${result.target}）`);
      pushNotice(`已建立審批 ${result.id}（${result.type} → ${result.target}；pending）`);
      setNewApprovalTarget('');
      approvalsRes.reload();
    }
  };

  /* ── 欄位 ─────────────────────────────────────────────── */

  const approvalColumns: Column<ApprovalOut>[] = [
    {
      key: 'approval',
      header: 'id / type',
      render: (approval) => (
        <div>
          <div className="cell-strong mono">{approval.id}</div>
          <div className="cell-sub">
            {approval.type} · target {approval.target}
          </div>
        </div>
      ),
    },
    { key: 'requester', header: 'requester', render: (approval) => <span className="small">{approval.requested_by ?? '—'}</span> },
    { key: 'status', header: 'status', render: (approval) => <StateBadge state={approval.status} /> },
    {
      key: 'decision',
      header: 'decided_by / reason',
      render: (approval) => (
        <div className="cell-sub">
          {approval.decided_by ?? '—'}
          {approval.reason ? `：${approval.reason}` : ''}
        </div>
      ),
    },
    { key: 'at', header: '建立／決定', render: (approval) => <span className="mono small">{formatTimestamp(approval.created_at)}<br />{formatTimestamp(approval.decided_at)}</span> },
    {
      key: 'op',
      header: '',
      align: 'right',
      render: (approval) =>
        approval.status === 'pending' ? (
          <div className="inline-btns">
            <button type="button" className="btn btn-sm btn-primary" disabled={busy} onClick={() => decideApproval(approval, 'approve')}>
              approve
            </button>
            <button type="button" className="btn btn-sm btn-danger" disabled={busy} onClick={() => decideApproval(approval, 'reject')}>
              reject
            </button>
          </div>
        ) : (
          <button type="button" className="btn btn-sm" disabled={busy} onClick={() => decideApproval(approval, 'reject')}>
            重新決定（409）
          </button>
        ),
    },
  ];

  const pendingApprovals = approvalsRes.data ? approvalsRes.data.filter((approval) => approval.status === 'pending') : [];
  const validVoices = voices.filter((voice) => voice.consent_valid.dubbing.valid).length;
  const gate: AudioDeliveryGateOut | null = gateRes.data;

  return (
    <div className="page">
      <PageHeader
        index={10}
        title="配音與聲音（Live）"
        priorities={['P0-上線']}
        subtitle="GET/POST /voices、POST /voices:design、POST /voices/{id}/clone|revoke、GET/POST /approvals、POST /audio/dialogue-strategy、POST /dubbing/jobs、/episodes/{ep}/dub、GET /audio/delivery-gate、POST /audio/lipsync（501 planned）。"
        actions={
          <>
            <button type="button" className="btn" onClick={() => onNavigate('music')}>
              音樂與音效 →
            </button>
            <button type="button" className="btn" onClick={() => onNavigate('timeline')}>
              剪輯時間線 →
            </button>
          </>
        }
      />
      <NoticeBar notice={notice} />

      <Panel
        title="集數與後端狀態"
        subtitle="聲音卡與審批不需集數；配音工單、delivery gate 與 dialogue-strategy 會使用目前集數。"
        actions={
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => {
              voicesRes.reload();
              approvalsRes.reload();
              gateRes.reload();
            }}
          >
            重新整理全部
          </button>
        }
      >
        <EpisodeSelect
          options={episodeState.options}
          value={episodeId}
          onChange={selectEpisode}
          loading={episodeState.loading}
          onReload={episodeState.reload}
          allowEmpty
          emptyLabel="（不指定集數）"
        />
        {episodeState.error && <ErrorBlock error={episodeState.error} onRetry={episodeState.reload} title="讀取集數失敗" />}
        {lastOp && <InfoNote tone="ok">上一個操作：{lastOp}</InfoNote>}
      </Panel>

      <div className="stat-grid stat-grid-4">
        <StatTile
          label="聲音卡"
          value={voicesRes.data ? voices.length : '…'}
          hint={`dubbing 同意有效 ${validVoices}／${voices.length}`}
          tone={validVoices === voices.length && voices.length > 0 ? 'ok' : 'warn'}
          icon="◍"
          onClick={() => setTab('voices')}
        />
        <StatTile
          label="待審批"
          value={approvalsRes.data ? pendingApprovals.length : '…'}
          hint="GET /approvals?status=pending（approve／reject 需 admin scope）"
          tone={pendingApprovals.length > 0 ? 'warn' : 'ok'}
          icon="✓"
          onClick={() => setTab('approvals')}
        />
        <StatTile
          label="對白策略"
          value={strategyResult ? strategyResult.recommended_action : '原生優先'}
          hint="POST /audio/dialogue-strategy：retries≥2 + Whisper 失敗才 replace"
          tone="info"
          icon="◎"
          onClick={() => setTab('dubbing')}
        />
        <StatTile
          label="交付 gate"
          value={gate ? (gate.ok ? '通過' : `阻擋 ${gate.blocked.length}`) : '…'}
          hint={gate ? `checked ${gate.checked} · allowed ${gate.allowed.length}` : '需選擇集數'}
          tone={gate ? (gate.ok ? 'ok' : 'warn') : 'neutral'}
          icon="◈"
          onClick={() => gateRes.reload()}
        />
      </div>

      {action.error && <ErrorBlock error={action.error} title="操作失敗" />}
      {busy && <LoadingBlock label="後端處理中…" />}

      <Tabs
        items={[
          { id: 'voices', label: '聲音卡與同意', count: voices.length },
          { id: 'dubbing', label: '配音工單與對白策略', count: dubbingJob ? 1 : 0 },
          { id: 'approvals', label: '審批佇列', count: pendingApprovals.length },
        ]}
        active={tab}
        onChange={(id) => setTab(id as TabId)}
      />

      {tab === 'voices' && (
        <>
          <Panel
            title="角色聲音卡（GET /voices）"
            subtitle="同意／授權簽署 hash、用途範圍、到期日與撤銷狀態；同意撤銷（POST /voices/{id}/revoke）會級聯標 stale 並阻擋交付。"
            actions={
              <>
                <label className="live-form-field">
                  <span>status</span>
                  <select className="input live-inline-input" value={voiceStatusFilter} onChange={(event) => setVoiceStatusFilter(event.target.value)}>
                    <option value="">全部</option>
                    <option value="active">active</option>
                    <option value="draft">draft</option>
                    <option value="designed">designed</option>
                    <option value="revoked">revoked</option>
                  </select>
                </label>
                <label className="live-form-field">
                  <span>language</span>
                  <input className="input live-inline-input" value={voiceLanguageFilter} onChange={(event) => setVoiceLanguageFilter(event.target.value)} placeholder="en" />
                </label>
                <button type="button" className="btn btn-sm" onClick={voicesRes.reload} disabled={voicesRes.loading}>
                  {voicesRes.loading ? '載入中…' : '重新整理'}
                </button>
                <button type="button" className="btn btn-sm btn-primary" onClick={() => setShowCreateVoice((value) => !value)}>
                  {showCreateVoice ? '收合表單' : '＋ 新建聲音卡'}
                </button>
              </>
            }
          >
            {showCreateVoice && (
              <div className="live-form-inline">
                <div className="live-form-grid">
                  <label className="live-form-field">
                    <span>name（必填）</span>
                    <input className="input" value={voiceName} onChange={(event) => setVoiceName(event.target.value)} placeholder="Ollie 聲音卡" />
                  </label>
                  <label className="live-form-field">
                    <span>role（角色）</span>
                    <input className="input" value={voiceRole} onChange={(event) => setVoiceRole(event.target.value)} placeholder="ollie" />
                  </label>
                  <label className="live-form-field">
                    <span>language</span>
                    <input className="input" value={voiceLanguage} onChange={(event) => setVoiceLanguage(event.target.value)} />
                  </label>
                  <label className="live-form-field">
                    <span>provider（選填）</span>
                    <input className="input" value={voiceProvider} onChange={(event) => setVoiceProvider(event.target.value)} />
                  </label>
                  <label className="live-form-field live-form-wide">
                    <span>description</span>
                    <textarea className="editor-area" rows={2} value={voiceDescription} onChange={(event) => setVoiceDescription(event.target.value)} />
                  </label>
                  <label className="live-form-field">
                    <span>style</span>
                    <input className="input" value={voiceStyleText} onChange={(event) => setVoiceStyleText(event.target.value)} placeholder="warm, clear, slow" />
                  </label>
                  <label className="live-form-field">
                    <span>ref_audio_path</span>
                    <input className="input mono" value={voiceRefAudio} onChange={(event) => setVoiceRefAudio(event.target.value)} placeholder="D:/TelaStudio/library/voices/ollie_ref.wav" />
                  </label>
                  <label className="live-form-field">
                    <span>consent_hash（設定後需 scope＋到期日）</span>
                    <input className="input mono" value={consentHash} onChange={(event) => setConsentHash(event.target.value)} placeholder="8+ 字元簽署檔 hash" />
                  </label>
                  <label className="live-form-field">
                    <span>consent_signed_at（選填 ISO）</span>
                    <input className="input mono" value={consentSignedAt} onChange={(event) => setConsentSignedAt(event.target.value)} placeholder="2026-12-19" />
                  </label>
                  <label className="live-form-field">
                    <span>expires_at（consent_hash 設定時必填）</span>
                    <input className="input mono" value={consentExpiresAt} onChange={(event) => setConsentExpiresAt(event.target.value)} placeholder="2027-12-31" />
                  </label>
                </div>
                <div className="inline-tags">
                  {CONSENT_SCOPES.map((scope) => (
                    <label key={scope} className="live-form-field field-check">
                      <input
                        type="checkbox"
                        checked={consentScope.includes(scope)}
                        onChange={(event) =>
                          setConsentScope((list) =>
                            event.target.checked ? [...list, scope] : list.filter((item) => item !== scope),
                          )
                        }
                      />
                      <span>{scope}</span>
                    </label>
                  ))}
                </div>
                <ActionRow>
                  <button type="button" className="btn btn-primary" disabled={busy} onClick={createVoice}>
                    {busy ? '建立中…' : '建立聲音卡（POST /voices）'}
                  </button>
                  <button type="button" className="btn" onClick={() => setShowCreateVoice(false)}>
                    取消
                  </button>
                  <span className="cell-sub">需要 voice 或 train scope；缺 scope 回 403，缺必填或 consent 欄位不完整回 422。</span>
                </ActionRow>
              </div>
            )}

            {voicesRes.loading && !voicesRes.data && <LoadingBlock label="讀取聲音卡中…" />}
            {voicesRes.error && <ErrorBlock error={voicesRes.error} onRetry={voicesRes.reload} title="讀取聲音卡失敗" />}
            {voicesRes.data && voices.length === 0 && (
              <EmptyState icon="◍" title="後端尚無聲音卡" description="建立第一張聲音卡（POST /voices），或使用聲音設計（POST /voices:design）。" />
            )}

            {voices.length > 0 && (
              <>
                <div className="live-form-grid">
                  <label className="live-form-field live-form-wide">
                    <span>撤銷原因（套用到所有撤銷動作；選填）</span>
                    <input className="input" value={revokeReason} onChange={(event) => setRevokeReason(event.target.value)} placeholder="例如：角色合約到期" />
                  </label>
                </div>
                <div className="voice-grid">
                  {voices.map((voice) => (
                    <div className={`voice-card voice-${voice.status === 'revoked' ? 'revoked' : voice.consent.hash ? 'active' : 'missing'}`} key={voice.id}>
                      <div className="voice-head">
                        <div>
                          <div className="cell-strong">{voice.name}</div>
                          <div className="cell-sub mono">{voice.id}</div>
                          <div className="cell-sub">
                            {voice.role ?? '—'} · {voice.language} · {voice.provider ?? '—'} · {voice.model ?? '—'}
                          </div>
                        </div>
                        <div className="inline-tags">
                          <Badge tone={consentTone(voice)}>{voice.status ?? '—'}</Badge>
                          {(voice.consent.revoked_at || voice.status === 'revoked') && <Badge tone="danger">revoked</Badge>}
                          {consentExpired(voice) && <Badge tone="danger">expired</Badge>}
                          {voice.status === 'stale' && <Badge tone="warn">stale</Badge>}
                          {voice.clone_status && <Badge tone="info">clone：{voice.clone_status}</Badge>}
                          <FakeAdapterBadge name={voice.provider} version={voice.model} />
                          {(approvalsRes.data ?? [])
                            .filter((approval) => approval.target === voice.id)
                            .slice(0, 3)
                            .map((approval) => (
                              <Badge
                                key={approval.id}
                                tone={approval.status === 'approved' ? 'ok' : approval.status === 'rejected' ? 'danger' : 'warn'}
                                title={`approval ${approval.id}（${approval.type}）`}
                              >
                                approval {approval.type}: {approval.status}
                              </Badge>
                            ))}
                        </div>
                      </div>
                      <div className="voice-desc">{voice.description ?? '（無描述）'}</div>
                      <div className="kv-grid kv-single voice-kv">
                        <Kv k="同意簽署 hash" v={voice.consent.hash ?? '（缺同意）'} mono tone={voice.consent.hash ? undefined : 'danger'} />
                        <Kv k="用途範圍" v={voice.consent.scope.length > 0 ? voice.consent.scope.join('、') : '—'} />
                        <Kv k="簽署／到期" v={`${voice.consent.signed_at ?? '—'} → ${voice.consent.expires_at ?? '—'}`} mono />
                        <Kv k="撤銷時間" v={voice.consent.revoked_at ?? '—'} mono tone={voice.consent.revoked_at ? 'danger' : undefined} />
                        <Kv k="版本" v={`v${voice.version}`} mono />
                        <Kv
                          k="同意狀態"
                          v={
                            voice.consent.revoked_at || voice.status === 'revoked'
                              ? 'revoked（同意已撤銷）'
                              : consentExpired(voice)
                                ? 'expired（同意已到期）'
                                : voice.status === 'stale'
                                  ? 'stale'
                                  : voice.consent_valid.dubbing.valid && voice.consent_valid.clone.valid
                                    ? '有效'
                                    : '需更新同意'
                          }
                          tone={
                            voice.consent.revoked_at || voice.status === 'revoked' || consentExpired(voice)
                              ? 'danger'
                              : voice.status === 'stale' || !voice.consent.hash
                                ? 'warn'
                                : 'ok'
                          }
                        />
                        <Kv
                          k="dubbing 同意"
                          v={voice.consent_valid.dubbing.valid ? '有效' : voice.consent_valid.dubbing.reasons.join('、')}
                          tone={voice.consent_valid.dubbing.valid ? 'ok' : 'danger'}
                        />
                        <Kv
                          k="clone 同意"
                          v={voice.consent_valid.clone.valid ? '有效' : voice.consent_valid.clone.reasons.join('、')}
                          tone={voice.consent_valid.clone.valid ? 'ok' : 'warn'}
                        />
                        <Kv k="參考音檔" v={voice.ref_audio_path ?? '—'} mono />
                        <Kv k="voice_design" v={Object.keys(voice.voice_design).length > 0 ? prettyJson(voice.voice_design) : '—'} mono />
                      </div>
                      <div className="voice-actions">
                        <button type="button" className="btn btn-sm" disabled={busy} onClick={() => loadVoiceDetail(voice.id)}>
                          詳細（GET）
                        </button>
                        <button type="button" className="btn btn-sm" disabled={busy} onClick={() => beginVoiceEdit(voice)}>
                          編輯聲音卡
                        </button>
                        <button
                          type="button"
                          className="btn btn-sm"
                          disabled={busy || voice.status === 'revoked' || Boolean(voice.consent.revoked_at)}
                          title={
                            voice.status === 'revoked' || voice.consent.revoked_at
                              ? '同意已撤銷：後端會回 409 voice_consent_revoked'
                              : '更新同意 metadata（POST /voices/{id}/consent）'
                          }
                          onClick={() => beginConsentUpdate(voice)}
                        >
                          更新同意
                        </button>
                        <button
                          type="button"
                          className="btn btn-sm"
                          disabled={busy || !voice.consent_valid.clone.valid}
                          title={voice.consent_valid.clone.valid ? '建立克隆審批（202）' : `clone 同意無效：${voice.consent_valid.clone.reasons.join('、')}`}
                          onClick={() => cloneVoice(voice)}
                        >
                          克隆（需審批）
                        </button>
                        <button
                          type="button"
                          className="btn btn-sm btn-danger"
                          disabled={busy || voice.status === 'revoked'}
                          onClick={() => revokeVoice(voice)}
                        >
                          {voice.status === 'revoked' ? '已撤銷' : '撤銷同意（級聯）'}
                        </button>
                      </div>
                    </div>
                  ))}
                </div>

                {editingVoiceId && (
                  <Panel
                    title={`編輯聲音卡 ${editingVoiceId}（PATCH /voices/{id}）`}
                    subtitle="只改非同意欄位（name／role／language／description／style／tags）；同意 hash／scope／到期只能走「更新同意」。帶 expected_version（409 stale_version）；需要 voice 或 train scope。"
                    actions={
                      <button type="button" className="btn btn-sm" onClick={() => setEditingVoiceId(null)}>
                        收合
                      </button>
                    }
                  >
                    <div className="live-form-grid">
                      <label className="live-form-field">
                        <span>name（必填）</span>
                        <input className="input" value={editName} onChange={(event) => setEditName(event.target.value)} />
                      </label>
                      <label className="live-form-field">
                        <span>role</span>
                        <input className="input" value={editRole} onChange={(event) => setEditRole(event.target.value)} />
                      </label>
                      <label className="live-form-field">
                        <span>language（至少 2 字元）</span>
                        <input className="input" value={editLanguage} onChange={(event) => setEditLanguage(event.target.value)} />
                      </label>
                      <label className="live-form-field">
                        <span>tags（逗號分隔）</span>
                        <input className="input" value={editTags} onChange={(event) => setEditTags(event.target.value)} />
                      </label>
                      <label className="live-form-field">
                        <span>style</span>
                        <input className="input" value={editStyle} onChange={(event) => setEditStyle(event.target.value)} />
                      </label>
                      <label className="live-form-field live-form-wide">
                        <span>description</span>
                        <textarea className="editor-area" rows={2} value={editDescription} onChange={(event) => setEditDescription(event.target.value)} />
                      </label>
                    </div>
                    <ActionRow>
                      <button type="button" className="btn btn-primary" disabled={busy} onClick={() => void submitVoicePatch()}>
                        {busy ? '送出中…' : `儲存（expected_version ${editExpectedVersion ?? '—'}）`}
                      </button>
                      <button type="button" className="btn" onClick={() => setEditingVoiceId(null)}>
                        取消
                      </button>
                      <span className="cell-sub">敏感欄位（consent_hash／consent_scope／expires_at／revoked_at）不在 PATCH schema 內，後端會以 422 拒絕偷渡。</span>
                    </ActionRow>
                  </Panel>
                )}

                {consentTargetId && (
                  <Panel
                    title={`更新同意 metadata ${consentTargetId}（POST /voices/{id}/consent）`}
                    subtitle="只送同意 hash、scope、purpose、到期／簽署時間與附件 metadata；不可送同意文件內容。scope 限 dubbing／clone／training／marketing／all；expires_at 必填。已撤銷回 409 voice_consent_revoked、版本衝突回 409 stale_version。"
                    actions={
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => {
                          setConsentTargetId(null);
                          setConsentUpdateResult(null);
                        }}
                      >
                        收合
                      </button>
                    }
                  >
                    <div className="live-form-grid">
                      <label className="live-form-field">
                        <span>consent_hash（必填；8–256 字元）</span>
                        <input
                          className="input mono"
                          value={consentUpdateHash}
                          onChange={(event) => setConsentUpdateHash(event.target.value)}
                          placeholder="簽署文件 hash（非文件內容）"
                          autoComplete="off"
                        />
                      </label>
                      <label className="live-form-field">
                        <span>expires_at（必填；ISO 日期）</span>
                        <input
                          className="input mono"
                          value={consentUpdateExpiresAt}
                          onChange={(event) => setConsentUpdateExpiresAt(event.target.value)}
                          placeholder="2027-12-31"
                        />
                      </label>
                      <label className="live-form-field">
                        <span>consent_signed_at（選填 ISO）</span>
                        <input
                          className="input mono"
                          value={consentUpdateSignedAt}
                          onChange={(event) => setConsentUpdateSignedAt(event.target.value)}
                          placeholder="2026-12-19"
                        />
                      </label>
                      <label className="live-form-field">
                        <span>purpose（選填）</span>
                        <input className="input" value={consentUpdatePurpose} onChange={(event) => setConsentUpdatePurpose(event.target.value)} />
                      </label>
                    </div>
                    <div className="inline-tags">
                      {CONSENT_SCOPES.map((scope) => (
                        <label key={scope} className="live-form-field field-check">
                          <input
                            type="checkbox"
                            checked={consentUpdateScope.includes(scope)}
                            onChange={(event) =>
                              setConsentUpdateScope((list) =>
                                event.target.checked ? [...list, scope] : list.filter((item) => item !== scope),
                              )
                            }
                          />
                          <span>{scope}</span>
                        </label>
                      ))}
                    </div>
                    <div className="cell-strong">附件 metadata（選填；不送文件內容）</div>
                    <div className="live-form-grid">
                      <label className="live-form-field">
                        <span>attachment.filename</span>
                        <input className="input" value={consentAttachFilename} onChange={(event) => setConsentAttachFilename(event.target.value)} placeholder="consent_ollie_signed.pdf" />
                      </label>
                      <label className="live-form-field">
                        <span>attachment.path（data_root 相對路徑）</span>
                        <input className="input mono" value={consentAttachPath} onChange={(event) => setConsentAttachPath(event.target.value)} placeholder="library/voices/consent/ollie.pdf" />
                      </label>
                      <label className="live-form-field">
                        <span>attachment.sha256（64 hex）</span>
                        <input className="input mono" value={consentAttachSha} onChange={(event) => setConsentAttachSha(event.target.value)} />
                      </label>
                      <label className="live-form-field">
                        <span>attachment.content_type</span>
                        <input className="input mono" value={consentAttachType} onChange={(event) => setConsentAttachType(event.target.value)} placeholder="application/pdf" />
                      </label>
                      <label className="live-form-field">
                        <span>attachment.signed_by</span>
                        <input className="input" value={consentAttachSignedBy} onChange={(event) => setConsentAttachSignedBy(event.target.value)} />
                      </label>
                      <label className="live-form-field live-form-wide">
                        <span>attachment.notes</span>
                        <input className="input" value={consentAttachNotes} onChange={(event) => setConsentAttachNotes(event.target.value)} />
                      </label>
                    </div>
                    <ActionRow>
                      <button type="button" className="btn btn-primary" disabled={busy} onClick={() => void submitVoiceConsent()}>
                        {busy ? '送出中…' : `更新同意（expected_version ${consentExpectedVersion ?? '—'}）`}
                      </button>
                      <button type="button" className="btn" onClick={() => setConsentTargetId(null)}>
                        取消
                      </button>
                      <span className="cell-sub">同意文件內容與密鑰不會寫入表單、console 或 log；只顯示後端回傳的 metadata。</span>
                    </ActionRow>
                    {consentUpdateResult && (
                      <div className="result-box">
                        <div className="inline-tags">
                          <Badge tone="ok">同意已更新</Badge>
                          <span className="mono small">consent {consentUpdateResult.consent.id}</span>
                          <Badge tone="neutral">scope {consentUpdateResult.consent.consent_scope.join('、')}</Badge>
                        </div>
                        <div className="kv-grid">
                          <Kv k="purpose" v={consentUpdateResult.consent.purpose ?? '—'} />
                          <Kv k="signed_at / expires_at" v={`${consentUpdateResult.consent.signed_at ?? '—'} → ${consentUpdateResult.consent.expires_at ?? '—'}`} mono />
                          <Kv k="document_path" v={consentUpdateResult.consent.document_path ?? '—'} mono />
                          <Kv k="granted_by" v={consentUpdateResult.consent.granted_by ?? '—'} />
                          <Kv
                            k="attachment"
                            v={
                              consentUpdateResult.consent.attachment
                                ? `${consentUpdateResult.consent.attachment.filename ?? '—'} · ${consentUpdateResult.consent.attachment.content_type ?? '—'} · signed_by ${consentUpdateResult.consent.attachment.signed_by ?? '—'}`
                                : '—'
                            }
                          />
                          <Kv k="voice version" v={`v${consentUpdateResult.voice.version} · status ${consentUpdateResult.voice.status ?? '—'}`} mono />
                          <Kv k="event" v={consentUpdateResult.event} mono />
                        </div>
                      </div>
                    )}
                  </Panel>
                )}
              </>
            )}
            <InfoNote tone="info">
              克隆（POST /voices/{'{id}'}/clone）需 voice 或 train scope ＋ clone 同意有效；成功只會回 202 pending_approval，必須由 admin 在審批佇列 approve 後才執行（approve 時會再檢查同意，失敗回 409／403）。
            </InfoNote>
          </Panel>

          <div className="grid-2">
            <Panel
              title="聲音設計（POST /voices:design）"
              subtitle="Qwen3-TTS Voice Design／VoxCPM2 本地候選；後端目前由 fake-voice-design adapter 回傳 design metadata（designed 狀態，尚無同意書）。"
            >
              <div className="live-form-grid">
                <label className="live-form-field">
                  <span>name（必填）</span>
                  <input className="input" value={designName} onChange={(event) => setDesignName(event.target.value)} placeholder="Pinch 聲音設計" />
                </label>
                <label className="live-form-field">
                  <span>language</span>
                  <input className="input" value={designLanguage} onChange={(event) => setDesignLanguage(event.target.value)} />
                </label>
                <label className="live-form-field">
                  <span>style</span>
                  <input className="input" value={designStyle} onChange={(event) => setDesignStyle(event.target.value)} />
                </label>
                <label className="live-form-field">
                  <span>provider hint</span>
                  <input className="input" value={designProvider} onChange={(event) => setDesignProvider(event.target.value)} />
                </label>
                <label className="live-form-field live-form-wide">
                  <span>description（必填）</span>
                  <textarea className="editor-area" rows={2} value={designDescription} onChange={(event) => setDesignDescription(event.target.value)} placeholder="活潑、快速、帶點頑皮的兒童英語配角" />
                </label>
              </div>
              <ActionRow>
                <button type="button" className="btn btn-primary" disabled={busy} onClick={designVoice}>
                  {busy ? '設計中…' : '聲音設計（POST /voices:design）'}
                </button>
                <button type="button" className="btn" onClick={() => setDesignResult(null)} disabled={!designResult}>
                  清除結果
                </button>
              </ActionRow>
              {designResult && (
                <div className="result-box">
                  <div className="inline-tags">
                    <Badge tone="ok">{designResult.voice.id}</Badge>
                    <Badge tone="neutral">status {designResult.voice.status}</Badge>
                    <FakeAdapterBadge name={designResult.voice.provider} version={designResult.voice.model} />
                  </div>
                  <div className="kv-grid">
                    <Kv k="voice_design" v={prettyJson(designResult.design)} mono />
                  </div>
                </div>
              )}
            </Panel>

            <Panel title="聲音卡詳細／建立結果" subtitle="建立、設計、詳細查詢的單筆結果；同意狀態與 metadata 完整呈現。">
              {createdVoice && (
                <div className="result-box">
                  <div className="inline-tags">
                    <Badge tone="ok">新聲音卡 {createdVoice.id}</Badge>
                    <Badge tone={consentTone(createdVoice)}>{createdVoice.status ?? '—'}</Badge>
                  </div>
                  <JsonBlock value={createdVoice} />
                </div>
              )}
              {voiceDetail && (
                <div className="result-box">
                  <div className="inline-tags">
                    <Badge tone="info">GET /voices/{voiceDetail.id}</Badge>
                    <button type="button" className="btn btn-sm" onClick={() => setVoiceDetail(null)}>
                      關閉
                    </button>
                  </div>
                  <JsonBlock value={voiceDetail} />
                </div>
              )}
              {!createdVoice && !voiceDetail && (
                <div className="cell-sub">建立聲音卡、執行聲音設計或點聲音卡「詳細（GET）」後，結果會顯示在這裡。</div>
              )}
              {cloneResult && (
                <div className="result-box">
                  <div className="inline-tags">
                    <Badge tone="warn">pending_approval</Badge>
                    <Badge tone="neutral">approval {cloneResult.approvalId}</Badge>
                  </div>
                  <div className="cell-sub">
                    克隆審批已建立：請到「審批佇列」以 admin token  approve（POST /approvals/{'{id}'}/approve）；通過前不會執行克隆。
                  </div>
                  <ActionRow>
                    <button type="button" className="btn btn-sm btn-primary" onClick={() => setTab('approvals')}>
                      前往審批佇列 →
                    </button>
                    <button type="button" className="btn btn-sm" onClick={() => setCloneResult(null)}>
                      關閉
                    </button>
                  </ActionRow>
                </div>
              )}
              {revokeResult && (
                <div className="result-box">
                  <div className="inline-tags">
                    <Badge tone="danger">已撤銷 {revokeResult.voice.id}</Badge>
                    <Badge tone="neutral">dubbing_jobs {revokeResult.cascade.dubbing_jobs.length}</Badge>
                    <Badge tone="neutral">audio_assets {revokeResult.cascade.audio_assets.length}</Badge>
                    <Badge tone="neutral">rejected_approvals {revokeResult.cascade.rejected_approvals.length}</Badge>
                  </div>
                  <div className="cell-sub">
                    級聯：dub jobs（{revokeResult.cascade.dubbing_jobs.join('、') || '—'}）、assets（
                    {revokeResult.cascade.audio_assets.join('、') || '—'}）、approvals（{revokeResult.cascade.rejected_approvals.join('、') || '—'}）已標 stale／rejected，會阻擋交付。
                  </div>
                </div>
              )}
            </Panel>
          </div>
        </>
      )}

      {tab === 'dubbing' && (
        <>
          <div className="grid-2 grid-aside">
            <Panel
              title="配音工單（POST /dubbing/jobs、POST /episodes/{ep}/dub）"
              subtitle="逐句 TTS：voice_map（角色→voice_profile）＋ lines（時間窗）；後端以 fake-qwen3-tts adapter 合成，逐句對齊並檢查 12.25s 上限。"
            >
              <div className="live-form-grid live-form-4">
                <label className="live-form-field">
                  <span>script_version（≥1）</span>
                  <input className="input" type="number" min={1} value={scriptVersion} onChange={(event) => setScriptVersion(event.target.value)} />
                </label>
                <label className="live-form-field">
                  <span>target_language</span>
                  <input className="input" value={targetLanguage} onChange={(event) => setTargetLanguage(event.target.value)} placeholder="en" />
                </label>
                <label className="live-form-field">
                  <span>episode_id（POST /dubbing/jobs 用）</span>
                  <span className="mono small">{episodeId ?? '（未選集數）'}</span>
                </label>
                <label className="live-form-field field-check">
                  <input type="checkbox" checked={lipSync} onChange={(event) => setLipSync(event.target.checked)} />
                  <span>lip_sync（旗標；TBDub P1）</span>
                </label>
              </div>

              <h3 className="section-title">voice_map（角色 → voice_profile id）</h3>
              <div className="stack">
                {voiceMapRows.map((row, index) => (
                  <div className="inline-tags" key={index}>
                    <label className="live-form-field">
                      <span>speaker</span>
                      <input
                        className="input live-inline-input"
                        value={row.speaker}
                        onChange={(event) =>
                          setVoiceMapRows((rows) => rows.map((item, i) => (i === index ? { ...item, speaker: event.target.value } : item)))
                        }
                        placeholder="ollie"
                      />
                    </label>
                    <label className="live-form-field">
                      <span>voice_profile</span>
                      <select
                        className="input live-inline-input"
                        value={row.voiceId}
                        onChange={(event) =>
                          setVoiceMapRows((rows) => rows.map((item, i) => (i === index ? { ...item, voiceId: event.target.value } : item)))
                        }
                      >
                        <option value="">（選擇聲音卡）</option>
                        {voices.map((voice) => (
                          <option key={voice.id} value={voice.id}>
                            {voice.name}（{voice.id}）
                          </option>
                        ))}
                      </select>
                    </label>
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => setVoiceMapRows((rows) => rows.filter((_, i) => i !== index))}
                      disabled={voiceMapRows.length <= 1}
                    >
                      移除
                    </button>
                  </div>
                ))}
                <ActionRow>
                  <button type="button" className="btn btn-sm" onClick={() => setVoiceMapRows((rows) => [...rows, { speaker: '', voiceId: '' }])}>
                    ＋ 新增角色
                  </button>
                  <span className="cell-sub">也可直接貼 voice id（若下拉沒有資料，請先到聲音卡頁建立）。</span>
                </ActionRow>
              </div>

              <h3 className="section-title">lines（每行：start_sec|end_sec|speaker|text）</h3>
              <label className="live-form-field live-form-wide">
                <textarea
                  className="editor-area mono"
                  rows={5}
                  value={dubbingLinesText}
                  onChange={(event) => setDubbingLinesText(event.target.value)}
                  placeholder={"0.5|2.5|ollie|What color is it?\n2.8|4.8|pinch|It's yellow!"}
                />
              </label>
              <ActionRow>
                <button type="button" className="btn btn-primary" disabled={busy} onClick={() => submitDubbing(false)}>
                  {busy ? '送出中…' : '建立配音工單（POST /dubbing/jobs）'}
                </button>
                <button type="button" className="btn" disabled={busy || !episodeId} onClick={() => submitDubbing(true)}>
                  用集數路徑（POST /episodes/{'{ep}'}/dub）
                </button>
              </ActionRow>
              <InfoNote tone="warn">
                lines 的 start_frame/end_frame 或 start_sec/end_sec 必須成對；每句時間窗不可超過鏡頭長度（frame_count／fps，預設 12.25s）。此頁以秒輸入並帶 speaker；voice_map 的角色必須在 voices 內且有 dubbing 同意才能交付。
              </InfoNote>
            </Panel>

            <div className="stack">
              <Panel
                title="查詢與取消配音工單"
                subtitle="GET /dubbing/jobs/{id}；POST /dubbing/jobs/{id}/cancel（帶 expected_version；非 queued／started／pending 回 409 invalid_state）。"
              >
                <div className="live-form-grid">
                  <label className="live-form-field live-form-wide">
                    <span>dubbing job id</span>
                    <input className="input mono" value={lookupJobId} onChange={(event) => setLookupJobId(event.target.value)} placeholder="dub_…" />
                  </label>
                </div>
                <ActionRow>
                  <button type="button" className="btn" disabled={busy} onClick={lookupDubbingJob}>
                    {busy ? '查詢中…' : '查詢工單'}
                  </button>
                  <button type="button" className="btn" disabled={!dubbingJob} onClick={() => setLookupJobId(dubbingJob?.id ?? '')}>
                    帶入目前工單
                  </button>
                  <button type="button" className="btn btn-danger" disabled={busy || !dubbingJob} onClick={cancelDubbingJob}>
                    取消工單
                  </button>
                </ActionRow>
                {dubbingJob && (
                  <div className="result-box">
                    <div className="inline-tags">
                      <Badge tone={dubbingJob.status === 'succeeded' ? 'ok' : dubbingJob.status === 'failed' ? 'danger' : 'info'}>{dubbingJob.status}</Badge>
                      <Badge tone="neutral">v{dubbingJob.version}</Badge>
                      <Badge tone="neutral">{dubbingJob.target_language}</Badge>
                      <FakeAdapterBadge name={dubbingJob.provider} version={dubbingJob.model} />
                      {dubbingJob.stale && <Badge tone="danger">stale：{dubbingJob.stale_reason ?? '—'}</Badge>}
                    </div>
                    <div className="kv-grid">
                      <Kv k="job" v={`${dubbingJob.id} · episode ${dubbingJob.episode_id}`} mono />
                      <Kv k="script_version" v={dubbingJob.script_version ?? '—'} mono />
                      <Kv k="lines / results" v={`${dubbingJob.lines.length} / ${dubbingJob.results.length}`} mono />
                      <Kv k="metrics" v={prettyJson(dubbingJob.metrics)} mono />
                      <Kv k="voice_map" v={prettyJson(dubbingJob.voice_map)} mono />
                      <Kv k="voice_consent" v={prettyJson(dubbingJob.voice_consent)} mono />
                      <Kv k="stems" v={`${dubbingJob.stems.length} 筆`} mono />
                      <Kv k="error" v={dubbingJob.error ?? '—'} tone={dubbingJob.error ? 'danger' : undefined} />
                    </div>
                    {dubbingJob.output && (
                      <div className="result-box">
                        <div className="inline-tags">
                          <Badge tone="info">output asset {dubbingJob.output.id}</Badge>
                          <StateBadge state={dubbingJob.output.license_status} />
                          <Badge tone={dubbingJob.output.deliverable ? 'ok' : 'warn'}>
                            {dubbingJob.output.deliverable ? '可交付' : dubbingJob.output.delivery_reasons.join('、') || '不可交付'}
                          </Badge>
                        </div>
                        <div className="cell-sub mono">{dubbingJob.output.path ?? '—'}</div>
                      </div>
                    )}
                    {dubbingJob.results.length > 0 && (
                      <table className="table table-dense">
                        <thead>
                          <tr>
                            <th>#</th>
                            <th>status</th>
                            <th>text</th>
                            <th>dur</th>
                            <th>fit</th>
                          </tr>
                        </thead>
                        <tbody>
                          {dubbingJob.results.slice(0, 12).map((line, index) => (
                            <tr key={index}>
                              <td className="mono">{String(line.index ?? index)}</td>
                              <td>
                                <StateBadge state={String(line.status ?? 'ok')} />
                              </td>
                              <td className="small">{String(line.text ?? line.line ?? '—')}</td>
                              <td className="mono small">{String(line.duration_sec ?? line.tts_duration_sec ?? '—')}</td>
                              <td className="mono small">{String(line.fit_status ?? line.strategy ?? '—')}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    )}
                    <Details summary="配音工單 JSON">
                      <JsonBlock value={dubbingJob} />
                    </Details>
                  </div>
                )}
              </Panel>

              <Panel
                title="對白策略（POST /audio/dialogue-strategy）"
                subtitle="預設 native：H3 原生音訊＋Whisper 核對；只有 retries ≥ 2 且 dialogue-check 失敗才建議 replace_with_tts_or_external_dub。"
              >
                <div className="live-form-grid live-form-4">
                  <label className="live-form-field">
                    <span>audio_policy（可覆寫；留空用集數）</span>
                    <select className="input" value={strategyPolicy} onChange={(event) => setStrategyPolicy(event.target.value)}>
                      <option value="">（依 episode_id）</option>
                      <option value="native">native</option>
                      <option value="native_music_off">native_music_off</option>
                      <option value="external_dub">external_dub</option>
                    </select>
                  </label>
                  <label className="live-form-field">
                    <span>retries（0..100）</span>
                    <input className="input" type="number" min={0} max={100} value={strategyRetries} onChange={(event) => setStrategyRetries(event.target.value)} />
                  </label>
                  <label className="live-form-field field-check">
                    <input type="checkbox" checked={strategyWhisperIssues} onChange={(event) => setStrategyWhisperIssues(event.target.checked)} />
                    <span>whisper_issues（ dialogue-check 失敗）</span>
                  </label>
                  <label className="live-form-field">
                    <span>external_audio_path（選填）</span>
                    <input className="input mono" value={strategyExternalAudio} onChange={(event) => setStrategyExternalAudio(event.target.value)} placeholder="D:/TelaStudio/.../dub.wav" />
                  </label>
                </div>
                <ActionRow>
                  <button type="button" className="btn btn-primary" disabled={busy} onClick={runDialogueStrategy}>
                    {busy ? '計算中…' : '評估對白策略'}
                  </button>
                  <button type="button" className="btn" onClick={() => setStrategyResult(null)} disabled={!strategyResult}>
                    清除
                  </button>
                </ActionRow>
                {strategyResult && (
                  <div className="result-box">
                    <div className="inline-tags">
                      <Badge tone={strategyResult.should_replace ? 'warn' : 'ok'}>{strategyResult.recommended_action}</Badge>
                      <Badge tone="neutral">policy {strategyResult.audio_policy}</Badge>
                      <Badge tone="neutral">retries {strategyResult.retries} / min {strategyResult.min_retries_before_replace}</Badge>
                      <Badge tone={strategyResult.should_replace ? 'warn' : 'ok'}>should_replace={String(strategyResult.should_replace)}</Badge>
                    </div>
                    <div className="kv-grid">
                      <Kv k="tela_audio_args" v={Array.isArray(strategyResult.tela_audio_args) ? strategyResult.tela_audio_args.join(' ') : String(strategyResult.tela_audio_args ?? '—')} mono />
                      <Kv k="reason" v={strategyResult.reason} />
                    </div>
                  </div>
                )}
              </Panel>
            </div>
          </div>

          <div className="grid-2">
            <Panel
              title="音訊交付 gate（GET /audio/delivery-gate?informative=true）"
              subtitle="檢查 episode 全部音訊資產與最新 cut tracks：license_status 必須 verified、asset 不能 stale、引用聲音卡同意必須有效。"
              actions={
                <button type="button" className="btn btn-sm" onClick={gateRes.reload} disabled={gateRes.loading || !episodeId}>
                  {gateRes.loading ? '檢查中…' : '重新檢查'}
                </button>
              }
            >
              {!episodeId && <InfoNote tone="warn">請先選擇集數。</InfoNote>}
              {gateRes.error && <ErrorBlock error={gateRes.error} onRetry={gateRes.reload} title="讀取交付 gate 失敗" />}
              {gate && (
                <div className="result-box">
                  <div className="inline-tags">
                    <Badge tone={gate.ok ? 'ok' : 'warn'}>{gate.ok ? 'gate 通過' : `gate 阻擋 ${gate.blocked.length}`}</Badge>
                    <Badge tone="neutral">checked {gate.checked}</Badge>
                    <Badge tone="ok">allowed {gate.allowed.length}</Badge>
                  </div>
                  {gate.blocked.length > 0 ? (
                    <table className="table table-dense">
                      <thead>
                        <tr>
                          <th>asset</th>
                          <th>reasons</th>
                        </tr>
                      </thead>
                      <tbody>
                        {gate.blocked.map((item, index) => (
                          <tr key={`${item.asset_id ?? 'none'}-${index}`}>
                            <td className="mono small">{item.asset_id ?? '（cut／episode）'}</td>
                            <td>
                              {item.reasons.map((reason) => (
                                <Badge key={reason} tone="danger">
                                  {reason}
                                </Badge>
                              ))}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  ) : (
                    <div className="cell-sub">無阻擋項目。</div>
                  )}
                </div>
              )}
            </Panel>

            <Panel
              title="口型同步（POST /audio/lipsync）— P1 規劃中"
              subtitle="後端明確回 501 lipsync_planned（planned=true, milestone=P1）；UI 不假裝接通。"
            >
              <InfoNote tone="warn">
                對白策略預設沿用 H3 原生音訊；若 --audio 無法驅動口型，TBDub 口型同步列 P1（約 15–20 GB VRAM，可 CPU offload）。按下按鈕會實際呼叫後端並顯示 501。
              </InfoNote>
              <ActionRow>
                <button type="button" className="btn" disabled={busy} onClick={runLipsync}>
                  {busy ? '呼叫中…' : '呼叫 POST /audio/lipsync（預期 501）'}
                </button>
                <span className="cell-sub">預期錯誤碼：lipsync_planned／HTTP 501。</span>
              </ActionRow>
            </Panel>
          </div>
        </>
      )}

      {tab === 'approvals' && (
        <>
          <Panel
            title="審批佇列（GET /approvals）"
            subtitle="高風險操作（聲音克隆、外部 GPU 匯出、訓練、promote）走 approval_request；approve／reject 需 admin scope（admin token 僅本機 REST）。"
            padded={false}
            actions={
              <div className="inline-tags">
                <label className="live-form-field">
                  <span>status</span>
                  <select className="input live-inline-input" value={approvalStatusFilter} onChange={(event) => setApprovalStatusFilter(event.target.value)}>
                    <option value="">全部</option>
                    <option value="pending">pending</option>
                    <option value="approved">approved</option>
                    <option value="rejected">rejected</option>
                  </select>
                </label>
                <label className="live-form-field">
                  <span>type</span>
                  <select className="input live-inline-input" value={approvalTypeFilter} onChange={(event) => setApprovalTypeFilter(event.target.value)}>
                    <option value="">全部</option>
                    {APPROVAL_TYPES.map((type) => (
                      <option key={type} value={type}>
                        {type}
                      </option>
                    ))}
                  </select>
                </label>
                <button type="button" className="btn btn-sm" onClick={approvalsRes.reload} disabled={approvalsRes.loading}>
                  {approvalsRes.loading ? '載入中…' : '重新整理'}
                </button>
              </div>
            }
          >
            <div className="live-form-inline">
              <div className="live-form-grid">
                <label className="live-form-field live-form-wide">
                  <span>決定原因（approve／reject 共用；選填）</span>
                  <input className="input" value={approvalReason} onChange={(event) => setApprovalReason(event.target.value)} placeholder="例如：owner 已確認同意書" />
                </label>
              </div>
              {approvalDecision && (
                <InfoNote tone="ok">
                  最近決定：{approvalDecision.id} → {approvalDecision.result}
                </InfoNote>
              )}
              <InfoNote tone="info">
                沒有 admin scope 時 approve／reject 會回 403 forbidden；已決定的審批再決定會回 409 already_decided（可點右側按鈕驗證錯誤提示）。
              </InfoNote>
            </div>
            {approvalsRes.loading && !approvalsRes.data && (
              <div className="panel-body">
                <LoadingBlock label="讀取審批佇列中…" />
              </div>
            )}
            {approvalsRes.error && (
              <div className="panel-body">
                <ErrorBlock error={approvalsRes.error} onRetry={approvalsRes.reload} title="讀取審批失敗" />
              </div>
            )}
            {approvalsRes.data && approvalsRes.data.length === 0 && (
              <EmptyState icon="✓" title="目前沒有審批項目" description="建立聲音克隆、訓練 job 或外部匯出時會產生 approval_request。" />
            )}
            {approvalsRes.data && approvalsRes.data.length > 0 && (
              <Table columns={approvalColumns} rows={approvalsRes.data} rowKey={(approval) => approval.id} dense />
            )}
            <div className="panel-foot-note">
              approval payload 由後端 redact 後回傳；approve voice_clone 會實際呼叫 fake-voice-clone adapter 並更新 voice_profile.clone_status='cloned'。
            </div>
          </Panel>

          <Panel title="建立審批（POST /approvals）" subtitle="測試或預先建立審批；type 需符合後端允許的審批種類（例如 external_export、skill_promote、training）。">
            <div className="live-form-grid">
              <label className="live-form-field">
                <span>type</span>
                <select className="input" value={newApprovalType} onChange={(event) => setNewApprovalType(event.target.value)}>
                  {APPROVAL_TYPES.map((type) => (
                    <option key={type} value={type}>
                      {type}
                    </option>
                  ))}
                </select>
              </label>
              <label className="live-form-field">
                <span>target（voice／job／skill／dataset id）</span>
                <input className="input mono" value={newApprovalTarget} onChange={(event) => setNewApprovalTarget(event.target.value)} placeholder="skill_…" />
              </label>
              <label className="live-form-field live-form-wide">
                <span>payload（JSON 物件）</span>
                <textarea className="editor-area mono" rows={3} value={newApprovalPayload} onChange={(event) => setNewApprovalPayload(event.target.value)} />
              </label>
            </div>
            <ActionRow>
              <button type="button" className="btn btn-primary" disabled={busy} onClick={createApproval}>
                {busy ? '建立中…' : '建立審批（POST /approvals）'}
              </button>
              <button type="button" className="btn" onClick={() => onNavigate('agent-api')}>
                Agent 與 API →
              </button>
            </ActionRow>
            <InfoNote tone="info">
              建立審批需要 produce／voice／train 其中之一 scope；approve／reject 需要 admin scope。訓練 promote／export 的 approval_request_id 可在「訓練 Skill 工坊」頁填入此處建立的 id。
            </InfoNote>
          </Panel>
        </>
      )}

      <Panel title="已知限制與後端待接" subtitle="下列能力後端目前沒有端點，或仍是 fake adapter；UI 明確標示。">
        <div className="stack">
          <BackendPendingNote>
            本地 TTS／克隆引擎（Qwen3-TTS、VoxCPM2）與線上供應商（MiniMax Speech 2.8 HD、Qwen-Audio-3.0-TTS、ElevenLabs Dubbing v2）：目前注入 fake-qwen3-tts／fake-voice-clone／fake-voice-design adapters，回傳 placeholder 與完整 metadata；沒有真實音訊串流或試聽端點。
          </BackendPendingNote>
          <BackendPendingNote>
            聲音卡編輯（PATCH /voices/{'{id}'}）與補簽同意端點目前未提供；目前只能建立新卡或撤銷（POST /voices/{'{id}'}/revoke）。同意檔上傳與 hash 計算未提供（hash 由呼叫端提供）。
          </BackendPendingNote>
          <BackendPendingNote>
            多語言翻譯配音、逐句重跑個別台詞與 A/B 回聽 QA：後端 dubbing_job 一次建立即完成；無單句重跑端點。lipsync（TBDub）為 P1，後端回 501。
          </BackendPendingNote>
        </div>
        <ActionRow>
          <button type="button" className="btn btn-sm" onClick={() => onNavigate('training')}>
            訓練 Skill 工坊（promote／export 審批）→
          </button>
          <button type="button" className="btn btn-sm" onClick={() => onNavigate('timeline')}>
            剪輯時間線（tracks）→
          </button>
        </ActionRow>
      </Panel>
    </div>
  );
}
