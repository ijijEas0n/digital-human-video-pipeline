export type ReviewStatus =
  | 'script_pending'
  | 'script_rejected'
  | 'producing'
  | 'audio_review_pending'
  | 'video_pending'
  | 'reworking'
  | 'approved'
  | 'failed'

export type DurationTier = 'short' | 'medium' | 'long'

export interface CardSpec {
  template: 'bullet_points' | 'compare_table' | 'metric_callout' | 'timeline_steps'
  kicker?: string
  heading?: string
  items?: string[]
  columns?: string[]
  rows?: string[][]
  metric?: string
  subtext?: string
  note?: string
  steps?: Array<{ stage: string; detail: string }>
}

export interface ScriptChapter {
  chapter_id: string
  label: string
  title?: string
  para_ids?: string[]
}

export interface ScriptParagraph {
  para_id: string
  chapter_id?: string | null
  seg_ids: string[]
  speed?: number
}

export interface MaterialCapacityCheck {
  target_tier: DurationTier
  target_label: string
  evidence_chars: number
  core_points_count: number
  min_source_chars: number
  recommended_source_chars: number
  status: 'sufficient' | 'tight' | 'insufficient'
  recommended_tier: DurationTier
  recommended_label: string
  message: string
  mother_count?: number
}

export interface ProductionEstimate {
  duration_tier: DurationTier
  tier_label: string
  spoken_chars: number
  seg_count: number
  para_count: number
  chapter_count: number
  anchor_count: number
  pip_count: number
  info_card_count: number
  broll_seg_count: number
  est_duration_sec: number
  est_lipsync_sec: number
  est_avatar_ratio: number
  est_tts_cny: number
  est_lipsync_cny: number
  est_total_cny: number
  est_wall_min: number
  single_video_cap_cny: number
  exceeds_single_cap: boolean
}

export interface VideoVersion {
  version: string
  version_num: number
  file: string
  voice_file?: string | null
  size_mb: number
  created_at?: string | null
  rework_summary?: Record<string, unknown> | null
  has_snapshot?: boolean
}

export interface ActiveJobInfo {
  job_id: string
  kind?: string
  type?: string
  live_name?: string
  status: 'queued' | 'running' | 'done' | 'failed' | 'needs_confirm'
  stage?: string
  progress_pct?: number
  progress_label?: string
  partial_topics?: MotherTopic[]
  topic_count?: number
  stream_chars?: number
  elapsed_sec?: number
  est_cost_cny?: number
  started_at?: string | null
  finished_at?: string | null
  error?: string | null
  overflow_required?: {
    message: string
    affected_anchors: string[]
    est_extra_cost_cny: number
  } | null
  logs?: string[]
}

export interface ErrorInfo {
  stage: string
  message_zh: string
  raw_error?: string
  recoverable?: boolean
  occurred_at?: string
}

export interface NodeSummary {
  status: string
  metric: string
  warn_count?: number
}

export interface RunSummary {
  run_id: string
  name: string
  batch: string
  live_name: string
  mother_group_key?: string | null
  mother_topic_id?: string | null
  mother_title?: string | null
  variant_index?: number
  variant_angle?: string | null
  has_source_transcript?: boolean
  mother_existing_count?: number
  is_archived: boolean
  archived_reason?: string | null
  can_unarchive?: boolean
  review_status: ReviewStatus
  script_rev: number
  approved_script_rev: number | null
  script_locked: boolean
  script_hash?: string | null
  video_version: number
  approved_video_version: number | null
  approved_at?: string | null
  exported_path?: string | null
  spoken_chars: number
  duration_sec: number
  duration_tier?: DurationTier
  chapter_count?: number
  seg_count?: number
  info_card_count?: number
  versions: VideoVersion[]
  has_cover: boolean
  cover_url: string | null
  title_line1: string
  title_line2: string
  overall_status: string
  cost_total: number
  created_at?: string | null
  updated_at: string | null
  active_job: ActiveJobInfo | null
  error_info: ErrorInfo | null
  nodes: {
    topic: NodeSummary
    script: NodeSummary
    audio: NodeSummary
    broll: NodeSummary
    lipsync: NodeSummary
    render: NodeSummary
  }
}

export interface BatchJob {
  job_id: string
  batch_id: string
  live_name: string
  num_topics: number
  status: 'queued' | 'running' | 'done' | 'failed'
  stage: string
  progress_label: string
  started_at?: string | null
  finished_at?: string | null
  created_runs: string[]
  failed_topics: { run_dir: string; reason: string }[]
  error?: string | null
}

export interface ScriptSegment {
  id: string
  chapter_id?: string | null
  text: string
  guide_text?: string | null
  visual_type: 'avatar' | 'avatar_pip' | 'broll_full' | 'info_card' | 'cta'
  broll_tags?: string[]
  card_spec?: CardSpec | null
  highlight?: string[]
  est_duration_sec?: number
}

export interface ScriptDoc {
  schema_version?: string
  duration_tier?: DurationTier
  target_duration_sec?: number
  title_hold_sec?: number | null
  title_recommended: { id?: string; line1: string; line2: string }
  tagline?: string
  chapters?: ScriptChapter[]
  paragraphs?: ScriptParagraph[]
  segments: ScriptSegment[]
  tts_text_full?: string
}

export interface SourceExcerpt {
  line_start: number
  line_end: number
  text: string
  full_text?: string
}

export interface SubtitleStyle {
  font: 'songti_bold' | 'songti_regular' | 'bold'
  font_size: number
  center_y: number
}

export interface AudioMixSettings {
  voice_gain_db: number
  bgm_gain_db: number
  bgm_muted: boolean
}

export interface DisclaimerSettings {
  enabled: boolean
  lines: string[]
}

export interface SubtitleItem {
  start: number
  end: number
  text: string
  seg_id?: string
  highlight?: string[]
  overridden?: boolean
}

export interface BrollShotDetail {
  shot_idx?: number
  seg_id?: string
  start: number
  end: number
  asset_id: string
  asset_type: 'video' | 'photo'
  src: string
  motion?: string
  description?: string
  tags?: string[]
}

export type TextEditScope = 'subtitle_only' | 'subtitle_audio' | 'subtitle_audio_lipsync'

export interface ReworkItem {
  id: string
  kind: 'executable' | 'unsupported' | 'need_clarification'
  time_sec?: number | null
  seg_id?: string | null
  action?: string
  scope_missing?: boolean
  label: string
  params?: Record<string, unknown>
  scope_desc?: string
  est_cost_cny?: number
  warnings?: string[]
  reason?: string
  alternatives?: Array<{
    label: string
    action?: string
    action_hint?: string
    time_sec?: number
    params?: Record<string, unknown>
  }>
  question?: string
  options?: string[]
}

export interface ReworkPlan {
  executable_items: ReworkItem[]
  pending_scope_items?: ReworkItem[]
  unsupported_items: ReworkItem[]
  clarification_items: ReworkItem[]
  missing_scope_count?: number
  missing_scope_ids?: string[]
  merged_summary: {
    edit_title?: { line1: string; line2: string } | null
    swap_broll_shots: number[]
    reroll_audio_paras: number[]
    edit_subtitle_indices: number[]
    patch_lipsync_segs: string[]
    realign_subtitles: boolean
    render_count: number
  }
  est_cost_cny: number
  needs_budget_confirm: boolean
  budget_confirm_threshold_cny: number
}

export interface ScriptRevisionEntry {
  rev: number
  script_hash: string
  note: string
  saved_at: string
  title?: { line1?: string; line2?: string }
}

export interface RunDetail extends RunSummary {
  estimate?: ProductionEstimate | null
  active_version: string | null
  active_video_file: string | null
  active_voice_file: string | null
  run_dir: string
  state: Record<string, unknown> | null
  topic: {
    topic_id?: string
    title_line1?: string
    title_line2?: string
    hook?: string
    core_points?: string[]
    audience?: string
    topic_brief?: string
    transcript?: string
    line_ranges?: number[][]
  }
  source_quotes: {
    live_name: string
    transcript_path?: string | null
    line_ranges: number[][]
    excerpts: SourceExcerpt[]
  }
  script: ScriptDoc | null
  script_revisions: ScriptRevisionEntry[]
  voice_meta: {
    total_duration: number
    paragraphs: { para_id: string; start: number; end: number; duration: number; speed: number; seg_ids: string[] }[]
  } | null
  audio_qa: {
    overall: string
    has_hard_defect?: boolean
    hard_defects?: string[]
    soft_hints?: string[]
    warnings: string[]
    voice_metrics: { rms_db: number; peak_db: number; clips: number; duration_sec: number }
    paragraphs: {
      para_id: string
      start: number
      end: number
      status: string
      hard_defects?: string[]
      soft_hints?: string[]
      warnings: string[]
      asr_text?: string
    }[]
  } | null
  subtitles_aligned: {
    seg_timings: Record<string, { start: number; end: number }>
    subtitles: SubtitleItem[]
    has_overrides?: boolean
  } | null
  subtitle_style?: SubtitleStyle | null
  default_subtitle_style?: SubtitleStyle | null
  audio_mix?: AudioMixSettings | null
  default_audio_mix?: AudioMixSettings | null
  disclaimer?: DisclaimerSettings | null
  default_disclaimer?: DisclaimerSettings | null
  bgm_url?: string | null
  broll_plan: {
    video_shots: number
    photo_shots: number
    details: BrollShotDetail[]
    visuals: { start: number; end: number; src: string; motion?: string }[]
  } | null
  verify_result: {
    pass: boolean
    final_size_mb: number
    av_diff: number
    dur_diff: number
    hard_warnings?: string[]
    soft_warnings?: string[]
    warnings: string[]
    exported_path?: string | null
  } | null
  rework_history: Array<{
    version: string
    items: ReworkItem[]
    est_cost_cny?: number
    created_at?: string
  }>
  rework_draft: ReworkItem[]
  job: ActiveJobInfo | null
  files: {
    voice_wav: boolean
    broll_preview: boolean
    contact_jpg: boolean
    final_mp4: boolean
  }
}

export interface BrollItem {
  id: string
  type: 'video' | 'photo'
  category?: string
  tags: string[]
  school: string
  description: string
  duration_sec?: number
  resolution?: string
  thumb_url: string
  media_url?: string
}

export interface BrollCategory {
  name: string
  count: number
}

export interface ProviderVerifyStatus {
  status_code:
    | 'ok'
    | 'unconfigured'
    | 'unverified'
    | 'format_error'
    | 'auth_failed'
    | 'permission_denied'
    | 'insufficient_balance'
    | 'model_or_resource_unavailable'
    | 'network_error'
    | string
  ok: boolean
  message: string
  next_step?: string
  balance_cny?: number | null
  balance_usd?: number | null
  balance_coins?: number | null
  saved_unverified?: boolean
  has_previous_backup?: boolean
  config_changed?: boolean
  never_tested?: boolean
  checked_at?: string | null
}

export interface MiniMaxVoiceItem {
  voice_id: string
  name: string
  category: string
}

export interface ApiProviderStatus {
  id: string
  name?: string
  label: string
  role: string
  env_key: string
  configured: boolean
  masked: string
  source?: string
  env_shadow_warning?: boolean
  required?: boolean
  requirement_badge?: string
  can_switch_to_deepseek?: boolean
  console_url?: string
  billing_url?: string
  click_steps?: string[]
  copy_field?: string
  not_this?: string
  region_note?: string
  placeholder?: string
  key_type_label?: string
  status?: ProviderVerifyStatus
}

export interface LipsyncProviderOption {
  id: 'wavespeed' | 'runninghub'
  name: string
  summary: string
  cost_hint: string
}

export interface LocalEnvSummary {
  whisper_ok: boolean
  whisper_state: string
  whisper_detail: string
  verified: boolean
  verified_at?: string | null
  avatar_base_count: number
}

export interface OnboardingSummary {
  needs_setup: boolean
  missing_required_providers: string[]
  unverified_required_providers: string[]
  failed_required_providers?: string[]
  missing_avatar_bases?: boolean
  migrated_from_runninghub?: boolean
}

export interface VerifyAndSaveResult extends ProviderVerifyStatus {
  provider: string
  saved: boolean
  saved_unverified?: boolean
  previous_preserved?: boolean
  normalized_note?: string
  voices?: MiniMaxVoiceItem[]
  voice_found?: boolean
  overview?: StudioConfigOverview
}

export interface PreflightItem {
  code: string
  title: string
  detail: string
  action?: 'settings' | 'env_repair' | 'broll' | 'none' | string
  repair_target?: string
  provider_id?: string
}

export interface PreflightResult {
  ok: boolean
  ready: boolean
  task_kind: string
  disk_free_gb: number
  env_stamp_fresh: boolean
  lipsync_provider: 'wavespeed' | 'runninghub' | string
  blocking: PreflightItem[]
  warnings: PreflightItem[]
  summary_zh: string
  estimate?: (ProductionEstimate & { lipsync_provider?: string }) | null
}

export interface EnvDoctorCheck {
  name: string
  label?: string
  status: 'ok' | 'warn' | 'fail' | string
  state?: string
  detail: string
  fix?: string
  repair_action?: string
}

export interface EnvDoctorReport {
  ok: boolean
  version?: string
  summary?: { ok: number; warn: number; fail: number; total: number }
  checks: EnvDoctorCheck[]
  platform?: Record<string, unknown>
}

export interface WriterModelPreset {
  id: string
  provider: string
  model: string
  label: string
}

export interface StudioConfigOverview {
  app_version?: string
  standalone_mode?: boolean
  data_dir?: string
  voice_id?: string
  lipsync_provider?: 'wavespeed' | 'runninghub' | string
  lipsync_provider_source?: string
  lipsync_options?: LipsyncProviderOption[]
  providers: ApiProviderStatus[]
  writer_presets: WriterModelPreset[]
  models: Record<string, { provider?: string; model?: string; fallback_provider?: string; fallback_model?: string }>
  export_dir: string
  budgets: {
    single_video_cap_cny?: number
    batch_cap_cny?: number
    rework_confirm_threshold_cny?: number
  }
  concurrency: {
    max_concurrent_jobs?: number
    max_audio_heal_retries?: number
  }
  subtitle_style: SubtitleStyle
  audio_mix: AudioMixSettings
  disclaimer: DisclaimerSettings
  local_env?: LocalEnvSummary
  onboarding?: OnboardingSummary
}

export interface TranscriptOption {
  path: string
  live_name: string
  lines: number
  valid: boolean
  label: string
  pool_topic_count?: number | null
  analyzed_at?: string | null
  analyzing?: boolean
  is_managed?: boolean
  linked_run_count?: number
  source_media_name?: string | null
  source_media_size_bytes?: number
  source_media_exists?: boolean
  can_delete_media?: boolean
  can_delete_transcript?: boolean
  transcribed_at?: string | null
}

export interface MediaTranscribeJob {
  media_fp: string
  media_path: string
  media_name: string
  live_name: string
  size_bytes: number
  status: 'pending' | 'queued' | 'transcribing' | 'transcribed' | 'failed'
  percent: number
  processed_sec: number
  duration_sec: number
  lines: number
  transcript_path?: string | null
  transcribed_at?: string | null
  error?: string | null
}

export interface TranscriptPreview {
  ok: boolean
  transcript: string
  live_name: string
  total_lines: number
  non_empty_lines: number
  total_chars: number
  lines: string[]
  truncated: boolean
}

export interface MotherTopic {
  topic_id: string
  topic_name?: string
  title_line1: string
  title_line2: string
  hook: string
  evidence_summary?: string
  evidence_preview?: string
  core_points: string[]
  audience?: string
  line_ranges: number[][]
  source_line_count?: number
  generated_count?: number
  generated_titles?: string[]
}

export interface LivestreamPool {
  pool_id: string
  live_name: string
  transcript_path: string
  transcript_lines: number
  analyzed_at: string
  est_cost_cny: number
  topics: MotherTopic[]
}

export interface SelectedMotherItem {
  topic: MotherTopic
  count: number
  duration_tier?: DurationTier
}

export interface AIRewriteSelectionResult {
  ok: boolean
  candidate_id: string
  mode: 'selection'
  base_script_rev: number
  base_script_hash: string
  seg_id: string
  seg_idx: number
  start_offset: number
  end_offset: number
  original_span: string
  replacement_span: string
  full_segment_before: string
  full_segment_after: string
  reason: string
  candidate_script: ScriptDoc | null
  validation_errors: string[]
  est_cost_cny: number
}

export interface SelectionRewriteSuggestion {
  label: string
  instruction: string
  hint?: string
}

export interface SuggestSelectionResponse {
  ok: boolean
  seg_id: string
  span: string
  options: SelectionRewriteSuggestion[]
  source: 'ai' | 'heuristic' | string
  est_cost_cny: number
}

export interface AIRewriteFullResult {
  ok: boolean
  candidate_id: string
  mode: 'full'
  base_script_rev: number
  base_script_hash: string
  candidate_script: ScriptDoc | null
  changed_seg_ids: string[]
  title_changed?: boolean
  validation_errors: string[]
  kept_original: boolean
  est_cost_cny: number
}

export interface LocateResult {
  valid: boolean
  error?: string
  time_sec?: number
  seg_id?: string
  seg_text?: string
  para_idx?: number
  chapter_id?: string | null
  sub_idx?: number | null
  sub_text?: string
  shot_idx?: number | null
  shot_detail?: BrollShotDetail | null
  is_avatar?: boolean
  is_info_card?: boolean
  card_spec?: CardSpec | null
  is_lipsync_anchor?: boolean
  applicable_quick_actions?: string[]
}

export interface DerivativeAngleOption {
  id: string
  name: string
  target_audience: string
  hook_preview: string
  description: string
  source: 'ai' | 'fallback_preset' | 'custom' | string
  used: boolean
  used_by_variant?: number | null
}

export interface ExistingBranchBrief {
  run_id: string
  variant_index: number
  variant_angle: string
  title: string
  opening: string
}

export interface DerivativeAnglesResponse {
  ok: boolean
  mother_topic_id: string
  mother_title: string
  live_name: string
  existing_branches: ExistingBranchBrief[]
  angles: DerivativeAngleOption[]
  available_count: number
  cached: boolean
  source: string
  warning?: string | null
  capacity_by_tier?: Partial<Record<DurationTier, MaterialCapacityCheck>>
}

export interface SelectedDerivativeAngle {
  name: string
  description?: string
  hook_preview?: string
}
