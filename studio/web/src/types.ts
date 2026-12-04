export type NodeKey = 'topic' | 'script' | 'audio' | 'broll' | 'lipsync' | 'render'
export type StepStatus = 'pending' | 'running' | 'waiting_review' | 'done' | 'failed'
export type ReviewStatus =
  | 'script_pending'
  | 'script_rejected'
  | 'producing'
  | 'video_pending'
  | 'reworking'
  | 'approved'
  | 'failed'

export interface NodeSummary {
  status: StepStatus
  metric: string
  warn_count?: number
}

export interface JobSnapshot {
  job_key: string
  action: string
  status: 'running' | 'done' | 'failed'
  started_at: string
  finished_at: string | null
  exit_code: number | null
  logs: string[]
}

export interface VideoVersionInfo {
  version: string
  file: string
  size_mb: number
}

export interface RunSummary {
  run_id: string
  name: string
  batch: string
  live_name: string
  is_archived: boolean
  review_status: ReviewStatus
  spoken_chars: number
  duration_sec: number
  versions: VideoVersionInfo[]
  has_cover: boolean
  cover_url: string | null
  title_line1: string
  title_line2: string
  overall_status: string
  cost_total: number
  updated_at: string
  nodes: Record<NodeKey, NodeSummary>
  active_job: JobSnapshot | null
}

export interface ScriptSegment {
  id: string
  text: string
  guide_text: string | null
  visual_type: 'avatar' | 'broll_full'
  broll_tags: string[]
  highlight: string[]
  est_duration_sec?: number
}

export interface ScriptDoc {
  title_recommended: { id?: string; line1: string; line2: string }
  tagline?: string
  segments: ScriptSegment[]
  tts_text_full?: string
  generated_by?: Record<string, unknown>
}

export interface BrollShotDetail {
  seg_id: string
  asset_id: string
  asset_type: 'video' | 'photo'
  src: string
  motion: string
  start: number
  end: number
  tags: string[]
  description: string
}

export interface SourceQuoteExcerpt {
  line_start: number
  line_end: number
  text: string
}

export interface RunDetail extends RunSummary {
  run_dir: string
  topic: {
    topic_id?: string
    title_line1?: string
    title_line2?: string
    topic_brief?: string
    transcript?: string
    line_ranges?: number[][]
  }
  source_quotes: {
    live_name: string
    line_ranges: number[][]
    excerpts: SourceQuoteExcerpt[]
  }
  script: ScriptDoc | null
  voice_meta: {
    total_duration: number
    paragraphs: Array<{ para_id: string; seg_ids: string[]; start: number; end: number; duration: number }>
  } | null
  audio_qa: {
    overall: string
    warnings: string[]
    voice_metrics: { duration_sec: number; rms_db: number; peak_db: number; clips: number }
    paragraphs: Array<{
      para_id: string
      start: number
      end: number
      status: string
      warnings: string[]
      metrics: {
        duration_sec: number
        rms_db: number
        peak_db: number
        max_hf_spike: number
        bands_db: { low_80_250: number }
      }
    }>
  } | null
  subtitles_aligned: {
    seg_timings: Record<string, { start: number; end: number; duration: number }>
    subtitles: Array<{ seg_id: string; text: string; start: number; end: number; highlight?: string[] }>
  } | null
  broll_plan: {
    total_shots: number
    video_shots: number
    photo_shots: number
    details: BrollShotDetail[]
  } | null
  rh_summary: {
    total_consumeMoney?: number
    balance_after?: string
    anchors?: string[]
  } | null
  verify_result: {
    final_dur: number
    final_size_mb: number
    av_diff: number
    avatar_body_pct: number
    broll_body_pct: number
    pass: boolean
    warnings: string[]
    final_audio: { rms_db: number; peak_db: number; clips: number }
  } | null
  job: JobSnapshot | null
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
  tags: string[]
  school: string
  description: string
  duration_sec?: number
  resolution?: string
  thumb_url: string
}

export interface Phase0Samples {
  selection_sample: {
    orig: string
    span: string
    replacement: string
    new_sentence: string
  } | null
  full_rewrite_sample: {
    instruction: string
    new_title: { line1: string; line2: string }
    changed_count: number
    full_segments: Array<{ id: string; type: 'avatar' | 'broll_full'; text: string }>
  } | null
  rework_intent_samples: Array<{
    case: string
    t_sec: number
    feedback: string
    parsed: { actions: Array<Record<string, unknown>> }
  }>
}
