import type {
  AIRewriteFullResult,
  AIRewriteSelectionResult,
  ActiveJobInfo,
  AudioMixSettings,
  BatchJob,
  BrollCategory,
  BrollItem,
  DerivativeAnglesResponse,
  DisclaimerSettings,
  DurationTier,
  EnvDoctorReport,
  LivestreamPool,
  LocateResult,
  MaterialCapacityCheck,
  MediaTranscribeJob,
  MotherTopic,
  PreflightResult,
  ProductionEstimate,
  ReworkItem,
  ReworkPlan,
  RunDetail,
  RunSummary,
  ScriptDoc,
  SelectedDerivativeAngle,
  SelectedMotherItem,
  SelectionRewriteSuggestion,
  StudioConfigOverview,
  SubtitleStyle,
  SuggestSelectionResponse,
  TranscriptOption,
  TranscriptPreview,
  VerifyAndSaveResult,
} from './types'

export class ApiError extends Error {
  status: number
  detail: unknown
  constructor(status: number, message: string, detail?: unknown) {
    super(message)
    this.status = status
    this.detail = detail
  }
}

async function req<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, init)
  if (!res.ok) {
    const raw = await res.text()
    let msg = raw || `HTTP ${res.status}`
    let detail: unknown = raw
    try {
      const j = JSON.parse(raw)
      detail = j.detail ?? j
      if (typeof j.detail === 'string') msg = j.detail
      else if (j.detail && typeof j.detail === 'object' && 'message' in j.detail) {
        msg = String((j.detail as { message: string }).message)
      }
    } catch {
      /* keep raw */
    }
    throw new ApiError(res.status, msg, detail)
  }
  return res.json() as Promise<T>
}

export const api = {
  listRuns: () =>
    req<{ runs: RunSummary[]; archived_runs: RunSummary[]; batch_jobs: BatchJob[] }>('/api/video/runs'),

  getRun: (runId: string, version?: string | null) =>
    req<RunDetail>(
      `/api/video/runs/${encodeURIComponent(runId)}${version ? `?version=${encodeURIComponent(version)}` : ''}`
    ),

  getJob: (jobId: string) => req<ActiveJobInfo>(`/api/video/jobs/${encodeURIComponent(jobId)}`),

  saveScript: (
    runId: string,
    payload: { script: ScriptDoc; expected_rev?: number; expected_hash?: string | null; change_note?: string }
  ) =>
    req<{ ok: boolean; script_rev: number; script_hash: string; script: ScriptDoc; summary: RunSummary }>(
      `/api/video/runs/${encodeURIComponent(runId)}/script`,
      {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      }
    ),

  suggestSelectionEdits: (
    runId: string,
    body: {
      seg_id: string
      start_offset: number
      end_offset: number
      expected_span: string
      current_seg_text?: string
      exclude_labels?: string[]
    }
  ) =>
    req<SuggestSelectionResponse>(`/api/video/runs/${encodeURIComponent(runId)}/script/suggest-selection`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),

  aiRewriteSelection: (
    runId: string,
    body: {
      seg_id: string
      start_offset: number
      end_offset: number
      expected_span: string
      instruction: string
      expected_rev: number
    }
  ) =>
    req<AIRewriteSelectionResult>(`/api/video/runs/${encodeURIComponent(runId)}/script/ai-rewrite`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode: 'selection', ...body }),
    }),

  aiRewriteFull: (runId: string, body: { instruction: string; expected_rev: number }) =>
    req<AIRewriteFullResult>(`/api/video/runs/${encodeURIComponent(runId)}/script/ai-rewrite`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode: 'full', ...body }),
    }),

  getRunEstimate: (runId: string) =>
    req<ProductionEstimate>(`/api/video/runs/${encodeURIComponent(runId)}/estimate`),

  approveScript: (
    runId: string,
    body: {
      expected_rev: number
      expected_hash?: string | null
      pause_after_audio?: boolean
      budget_confirmed?: boolean
    }
  ) =>
    req<{
      ok: boolean
      approved_script_rev: number
      estimate?: ProductionEstimate
      paused_after_audio?: boolean
      pause_reason?: string | null
      job: ActiveJobInfo | null
      summary: RunSummary
    }>(`/api/video/runs/${encodeURIComponent(runId)}/script/approve`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...body, start_produce: true }),
    }),

  rerollAudioPara: (
    runId: string,
    body: { para_idx: number; speed_tier?: 'slow' | 'normal' | 'fast'; pron_overrides?: Record<string, string> }
  ) =>
    req<{ ok: boolean; audio_qa: unknown; summary: RunSummary }>(
      `/api/video/runs/${encodeURIComponent(runId)}/audio/reroll-para`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      }
    ),

  confirmAudioContinue: (runId: string) =>
    req<{ ok: boolean; job: ActiveJobInfo | null; summary: RunSummary }>(
      `/api/video/runs/${encodeURIComponent(runId)}/audio/confirm-continue`,
      { method: 'POST' }
    ),

  rejectScript: (runId: string) =>
    req<{ ok: boolean; summary: RunSummary }>(`/api/video/runs/${encodeURIComponent(runId)}/script/reject`, {
      method: 'POST',
    }),

  unlockScript: (runId: string) =>
    req<{ ok: boolean; summary: RunSummary }>(`/api/video/runs/${encodeURIComponent(runId)}/script/unlock`, {
      method: 'POST',
    }),

  retryRun: (runId: string) =>
    req<{ ok: boolean; mode: string; job?: ActiveJobInfo; summary: RunSummary }>(
      `/api/video/runs/${encodeURIComponent(runId)}/retry`,
      { method: 'POST' }
    ),

  saveReworkDraft: (runId: string, version: string, items: ReworkItem[]) =>
    req<{ ok: boolean; version: string; count: number }>(
      `/api/video/runs/${encodeURIComponent(runId)}/rework-draft`,
      {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ version, items }),
      }
    ),

  locateRework: (runId: string, timeSec: number | null, version?: string | null) =>
    req<LocateResult>(`/api/video/runs/${encodeURIComponent(runId)}/rework/locate`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ time_sec: timeSec, version }),
    }),

  compileRework: (
    runId: string,
    body: {
      note: string
      time_sec: number | null
      seg_id?: string | null
      version?: string | null
      require_scope?: boolean
      locked_mentions?: Array<{ text: string; edit_scope: string }>
    }
  ) =>
    req<{ items: ReworkItem[]; est_cost_cny: number }>(
      `/api/video/runs/${encodeURIComponent(runId)}/rework/compile`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      }
    ),

  planRework: (runId: string, body: { version?: string | null; items: ReworkItem[] }) =>
    req<ReworkPlan>(`/api/video/runs/${encodeURIComponent(runId)}/rework/plan`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),

  submitRework: (
    runId: string,
    body: {
      version: string
      items: ReworkItem[]
      confirm_executable_only?: boolean
      budget_confirmed?: boolean
      allow_overflow_recompute?: boolean
    }
  ) =>
    req<{ ok: boolean; job: ActiveJobInfo; plan: ReworkPlan; summary: RunSummary }>(
      `/api/video/runs/${encodeURIComponent(runId)}/rework/submit`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      }
    ),

  approveExportVideo: (runId: string, version: string, clearPendingDrafts = false) =>
    req<{ ok: boolean; approved_version: string; exported_path: string; summary: RunSummary }>(
      `/api/video/runs/${encodeURIComponent(runId)}/video/approve-export`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ version, clear_pending_drafts: clearPendingDrafts }),
      }
    ),

  reopenVideo: (runId: string) =>
    req<{ ok: boolean; summary: RunSummary }>(`/api/video/runs/${encodeURIComponent(runId)}/video/reopen`, {
      method: 'POST',
    }),

  runApprovedAction: (runId: string, action: 'copy_clipboard' | 'reveal_finder', version?: string | null) =>
    req<{ ok: boolean; path: string }>(`/api/video/runs/${encodeURIComponent(runId)}/actions/${action}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ version }),
    }),

  listTranscripts: (autoTranscribe = true) =>
    req<{ transcripts: TranscriptOption[]; media_jobs?: MediaTranscribeJob[]; batch_jobs: BatchJob[] }>(
      `/api/video/transcripts?auto_transcribe=${autoTranscribe ? '1' : '0'}`
    ),

  previewTranscript: (transcript: string, limit = 160) =>
    req<TranscriptPreview>(
      `/api/video/transcripts/preview?transcript=${encodeURIComponent(transcript)}&limit=${limit}`
    ),

  triggerTranscribe: (payload: { mediaPath?: string; retryFailed?: boolean }) =>
    req<{ ok: boolean; queued: MediaTranscribeJob[]; media_jobs: MediaTranscribeJob[] }>(
      '/api/video/transcripts/transcribe',
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          media_path: payload.mediaPath || null,
          retry_failed: Boolean(payload.retryFailed),
        }),
      }
    ),

  cleanupTranscript: (transcript: string, mode: 'media_only' | 'transcript_and_pool') =>
    req<{ ok: boolean; mode: string; freed_bytes: number; deleted_path: string; message: string }>(
      '/api/video/transcripts/cleanup',
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ transcript, mode }),
      }
    ),

  importTranscript: async (payload: { liveName: string; content?: string; file?: File | null }) => {
    const fd = new FormData()
    fd.append('live_name', payload.liveName)
    if (payload.content) fd.append('content', payload.content)
    if (payload.file) fd.append('file', payload.file)
    return req<{
      ok: boolean
      kind?: 'text' | 'media'
      reused?: boolean
      renamed_from?: string | null
      transcript?: TranscriptOption | null
      media_job?: MediaTranscribeJob
    }>('/api/video/transcripts/import', {
      method: 'POST',
      body: fd,
    })
  },

  getLivestreamPool: (transcript: string) =>
    req<{
      ok: boolean
      transcript: string
      live_name: string
      has_pool: boolean
      pool: LivestreamPool | null
      active_job: ActiveJobInfo | null
    }>(`/api/video/livestreams/pool?transcript=${encodeURIComponent(transcript)}`),

  analyzeLivestream: (transcript: string, force = false) =>
    req<{ ok: boolean; cached: boolean; pool: LivestreamPool | null; job: ActiveJobInfo | null }>(
      '/api/video/livestreams/analyze',
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ transcript, force }),
      }
    ),

  checkLivestreamCapacity: (transcript: string, topics: MotherTopic[], durationTier: DurationTier) =>
    req<MaterialCapacityCheck>('/api/video/livestreams/check-capacity', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ transcript, topics, duration_tier: durationTier }),
    }),

  createLivestreamBatch: (
    transcript: string,
    numTopics: number,
    selectedItems?: SelectedMotherItem[],
    opts?: { durationTier?: DurationTier; mergeMode?: boolean; mergeTitle?: string }
  ) =>
    req<{ ok: boolean; job: BatchJob }>('/api/video/livestreams/create-batch', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        transcript,
        num_topics: numTopics,
        ...(selectedItems ? { selected_items: selectedItems } : {}),
        duration_tier: opts?.durationTier || 'short',
        merge_mode: Boolean(opts?.mergeMode),
        ...(opts?.mergeTitle ? { merge_title: opts.mergeTitle } : {}),
      }),
    }),

  getDerivativeAngles: (runId: string, opts?: { refresh?: boolean; append?: boolean }) => {
    const qs = new URLSearchParams()
    if (opts?.refresh) qs.set('refresh', 'true')
    if (opts?.append) qs.set('append', 'true')
    const suffix = qs.toString() ? `?${qs.toString()}` : ''
    return req<DerivativeAnglesResponse>(
      `/api/video/runs/${encodeURIComponent(runId)}/derivative-angles${suffix}`
    )
  },

  createDerivatives: (
    runId: string,
    payload: { angles: SelectedDerivativeAngle[]; customAngle?: string; durationTier?: DurationTier }
  ) =>
    req<{
      ok: boolean
      mother_topic_id: string
      existing_count: number
      creating_count: number
      duration_tier?: DurationTier
      selected_angles: string[]
      job: BatchJob
    }>(`/api/video/runs/${encodeURIComponent(runId)}/derivatives`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        angles: payload.angles,
        custom_angle: payload.customAngle || null,
        duration_tier: payload.durationTier || 'short',
      }),
    }),

  archiveRun: (runId: string) =>
    req<{ ok: boolean; run_id: string; archived: boolean }>(`/api/video/runs/${encodeURIComponent(runId)}/archive`, {
      method: 'POST',
    }),

  unarchiveRun: (runId: string) =>
    req<{ ok: boolean; run_id: string; archived: boolean }>(`/api/video/runs/${encodeURIComponent(runId)}/unarchive`, {
      method: 'POST',
    }),

  archiveMother: (runIds: string[]) =>
    req<{ ok: boolean; archived_count: number; skipped_running: string[] }>('/api/video/mothers/archive', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ run_ids: runIds }),
    }),

  listBroll: (kind = 'all', q = '', category = 'all') =>
    req<{ total: number; categories: BrollCategory[]; items: BrollItem[] }>(
      `/api/video/broll?kind=${encodeURIComponent(kind)}&q=${encodeURIComponent(q)}&category=${encodeURIComponent(category)}`
    ),

  visionIngestBroll: async (file: File) => {
    const fd = new FormData()
    fd.append('file', file)
    return req<{ approved: boolean; qc?: Record<string, unknown> }>('/api/video/broll/vision-ingest', {
      method: 'POST',
      body: fd,
    })
  },

  mediaUrl: (runId: string, relPath: string, bust?: string | number) =>
    `/api/video/runs/${encodeURIComponent(runId)}/media/${relPath}${bust ? `?t=${bust}` : ''}`,

  bgmUrl: (runId: string) => `/api/video/runs/${encodeURIComponent(runId)}/bgm`,

  saveSubtitleStyle: (style: SubtitleStyle) =>
    req<{ ok: boolean; subtitle_style: SubtitleStyle }>('/api/video/settings/subtitle-style', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(style),
    }),

  saveAudioMix: (mix: AudioMixSettings) =>
    req<{ ok: boolean; audio_mix: AudioMixSettings }>('/api/video/settings/audio-mix', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(mix),
    }),

  saveDisclaimer: (disc: DisclaimerSettings) =>
    req<{ ok: boolean; disclaimer: DisclaimerSettings }>('/api/video/settings/disclaimer', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(disc),
    }),

  getConfigOverview: () => req<StudioConfigOverview>('/api/video/config/overview'),

  updateApiKeys: (keys: Record<string, string>) =>
    req<{ ok: boolean; updated: string[]; notes?: Record<string, string>; overview: StudioConfigOverview }>(
      '/api/video/config/api-keys',
      {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ keys }),
      }
    ),

  verifyAndSaveApiKey: (payload: {
    provider: string
    api_key?: string | null
    voice_id?: string | null
    save_if_valid?: boolean
    force_save_unverified?: boolean
  }) =>
    req<VerifyAndSaveResult>('/api/video/config/verify-and-save', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  deleteApiKey: (providerId: string) =>
    req<{ ok: boolean; removed: boolean; provider: string; overview: StudioConfigOverview }>(
      `/api/video/config/api-keys/${encodeURIComponent(providerId)}`,
      { method: 'DELETE' }
    ),

  restoreApiKey: (providerId: string) =>
    req<{ ok: boolean; provider: string; restored_masked?: string; message: string; overview: StudioConfigOverview }>(
      `/api/video/config/api-keys/${encodeURIComponent(providerId)}/restore`,
      { method: 'POST' }
    ),

  testApiProvider: (provider: string, opts?: { candidateKey?: string; voiceId?: string }) =>
    req<VerifyAndSaveResult>('/api/video/config/test-provider', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        provider,
        ...(opts?.candidateKey ? { candidate_key: opts.candidateKey } : {}),
        ...(opts?.voiceId ? { voice_id: opts.voiceId } : {}),
      }),
    }),

  updateStudioConfig: (payload: {
    writer_provider?: string
    writer_model?: string
    lipsync_provider?: 'wavespeed' | 'runninghub'
    export_dir?: string
    single_video_cap_cny?: number
    max_concurrent_jobs?: number
    voice_id?: string
  }) =>
    req<{ ok: boolean; adjustments?: string[]; overview: StudioConfigOverview }>('/api/video/config/studio', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  getEnvStatus: (opts?: { full?: boolean; checkNetwork?: boolean }) =>
    req<EnvDoctorReport>(
      `/api/video/env/status?full=${opts?.full ? '1' : '0'}&check_network=${opts?.checkNetwork ? '1' : '0'}`
    ),

  repairEnv: (target: 'whisper' | 'broll_paths' | 'full_verify' | 'ffmpeg') =>
    req<{ ok: boolean; target: string; message: string; command?: string; overview?: StudioConfigOverview }>(
      '/api/video/env/repair',
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ target }),
      }
    ),

  runPreflight: (payload: {
    task_kind: 'auto_produce' | 'script_gen' | 'livestream_transcribe' | 'rework'
    run_id?: string
    duration_tier?: DurationTier
    needs_audio?: boolean
    needs_lipsync?: boolean
    needs_realign?: boolean
  }) =>
    req<PreflightResult>('/api/video/preflight', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),
}
