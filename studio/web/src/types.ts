export type NodeKey = 'topic' | 'script' | 'audio' | 'broll' | 'lipsync' | 'render'
export type StepStatus = 'pending' | 'running' | 'waiting_review' | 'done' | 'failed'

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

export interface RunSummary {
  run_id: string
  name: string
  batch: string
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

export interface RunDetail extends RunSummary {
  run_dir: string
  topic: {
    topic_id?: string
    title_line1?: string
    title_line2?: string
    topic_brief?: string
    transcript?: string
    line_ranges?: number[][]
    evidence_text?: string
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

export interface MinedTopic {
  topic_id: string
  title_line1: string
  title_line2: string
  hook: string
  core_points: string[]
  line_ranges: number[][]
  audience: string
}
