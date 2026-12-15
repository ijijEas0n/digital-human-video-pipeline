import { useEffect, useMemo, useState } from 'react'
import {
  AlertCircle,
  Archive,
  ArrowLeft,
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  CopyPlus,
  FileText,
  FolderOpen,
  Layers,
  Loader2,
  MoreHorizontal,
  Play,
  Plus,
  RefreshCw,
  RotateCcw,
  Settings,
  Sparkles,
  Trash2,
  Upload,
  X,
} from 'lucide-react'
import { AnimatePresence, motion, useReducedMotion } from 'motion/react'
import { api } from '../api'
import { DerivativeModal } from './DerivativeModal'
import type {
  ActiveJobInfo,
  BatchJob,
  DurationTier,
  LivestreamPool,
  LocalEnvSummary,
  MaterialCapacityCheck,
  MediaTranscribeJob,
  MotherTopic,
  OnboardingSummary,
  ReviewStatus,
  RunSummary,
  TranscriptOption,
  TranscriptPreview,
} from '../types'

const ALLOWED_IMPORT_EXTS = new Set([
  '.txt',
  '.srt',
  '.md',
  '.vtt',
  '.mp4',
  '.mov',
  '.mkv',
  '.m4a',
  '.mp3',
  '.wav',
  '.aac',
  '.flac',
  '.webm',
])

type FilterTab = 'all' | 'script_pending' | 'producing' | 'video_pending' | 'approved' | 'failed' | 'archived'

interface Props {
  runs: RunSummary[]
  archivedRuns: RunSummary[]
  batchJobs: BatchJob[]
  loading: boolean
  onboarding?: OnboardingSummary
  localEnv?: LocalEnvSummary
  onOpenSettings?: () => void
  onOpenScript: (runId: string) => void
  onOpenVideo: (runId: string) => void
  onOpenLaunched?: (run: RunSummary) => void
  onRefresh: () => void
}

const STAGE_STEPS = ['文案', '制作', '成片', '完成']

function getStageProgress(status: ReviewStatus, hasVideo: boolean): {
  completed: number
  activeIdx: number
  isRunning: boolean
  isFailed: boolean
} {
  switch (status) {
    case 'script_pending':
    case 'script_rejected':
      return { completed: 0, activeIdx: 0, isRunning: false, isFailed: false }
    case 'producing':
      return { completed: 1, activeIdx: 1, isRunning: true, isFailed: false }
    case 'audio_review_pending':
      return { completed: 1, activeIdx: 1, isRunning: false, isFailed: false }
    case 'reworking':
      return { completed: 2, activeIdx: 2, isRunning: true, isFailed: false }
    case 'video_pending':
      return { completed: 2, activeIdx: 2, isRunning: false, isFailed: false }
    case 'approved':
      return { completed: 4, activeIdx: 3, isRunning: false, isFailed: false }
    case 'failed':
      return { completed: hasVideo ? 2 : 1, activeIdx: hasVideo ? 2 : 1, isRunning: false, isFailed: true }
  }
}

function primaryCtaLabel(status: ReviewStatus): string {
  switch (status) {
    case 'script_pending':
      return '审核文案'
    case 'audio_review_pending':
      return '试听配音'
    case 'producing':
    case 'reworking':
      return '查看进度'
    case 'video_pending':
      return '审核成片'
    case 'approved':
      return '查看成片'
    case 'failed':
      return '查看问题'
    case 'script_rejected':
      return '查看文案'
  }
}

function isRunWritingScript(run: RunSummary): boolean {
  return (
    run.review_status === 'script_pending' &&
    run.spoken_chars === 0 &&
    (run.nodes?.script?.status === 'running' || run.nodes?.script?.status === 'pending')
  )
}

function statusMetaLabel(run: RunSummary): string {
  const tierPrefix =
    run.duration_tier === 'long' ? '长口播 · ' : run.duration_tier === 'medium' ? '中视频 · ' : ''
  if (isRunWritingScript(run)) return `${tierPrefix}正在写稿…`
  if (run.review_status === 'audio_review_pending') return `${tierPrefix}配音待试听确认`
  if (run.review_status === 'producing') return run.active_job?.progress_label || `${tierPrefix}正在制作`
  if (run.review_status === 'reworking') return run.active_job?.progress_label || '正在返工'
  if (run.review_status === 'failed') return '制作异常'
  if (run.review_status === 'approved') return `${tierPrefix}已通过 · v${run.approved_video_version || run.video_version || 1}`
  if (run.review_status === 'video_pending') return `${tierPrefix}待审成片`
  if (run.review_status === 'script_rejected') return '已放弃'
  return `${tierPrefix}待审文案`
}

export function OverviewPage({
  runs,
  archivedRuns,
  batchJobs,
  loading,
  onboarding,
  localEnv,
  onOpenSettings,
  onOpenScript,
  onOpenVideo,
  onOpenLaunched,
  onRefresh,
}: Props) {
  const prefersReduced = useReducedMotion()
  const [tab, setTab] = useState<FilterTab>('all')
  const [expandedRunId, setExpandedRunId] = useState<string | null>(null)
  const [menuOpenId, setMenuOpenId] = useState<string | null>(null)
  const [createOpen, setCreateOpen] = useState(false)
  const [createTab, setCreateTab] = useState<'select' | 'import'>('select')
  const [modalStep, setModalStep] = useState<'pick_live' | 'analyzing' | 'pick_topics'>('pick_live')
  const [transcripts, setTranscripts] = useState<TranscriptOption[]>([])
  const [mediaJobs, setMediaJobs] = useState<MediaTranscribeJob[]>([])
  const [selectedTranscript, setSelectedTranscript] = useState('')
  const [previewOpen, setPreviewOpen] = useState(false)
  const [previewLoading, setPreviewLoading] = useState(false)
  const [previewData, setPreviewData] = useState<TranscriptPreview | null>(null)
  const [cleanupConfirmMode, setCleanupConfirmMode] = useState<'media_only' | 'transcript_and_pool' | null>(null)
  const [cleaningBusy, setCleaningBusy] = useState(false)
  const [currentPool, setCurrentPool] = useState<LivestreamPool | null>(null)
  const [loadingPool, setLoadingPool] = useState(false)
  const [analyzeJob, setAnalyzeJob] = useState<ActiveJobInfo | null>(null)
  const [analyzeError, setAnalyzeError] = useState<string | null>(null)
  const [liveTopics, setLiveTopics] = useState<MotherTopic[]>([])
  const [analyzeElapsed, setAnalyzeElapsed] = useState(0)
  const [topicSelections, setTopicSelections] = useState<
    Record<string, { checked: boolean; count: number; tier: DurationTier }>
  >({})
  const [expandedEvidenceId, setExpandedEvidenceId] = useState<string | null>(null)
  const [submittingBatch, setSubmittingBatch] = useState(false)
  const [selectedTier, setSelectedTier] = useState<DurationTier>('medium')
  const [mergeTopicsMode, setMergeTopicsMode] = useState(false)
  const [capacityCheck, setCapacityCheck] = useState<MaterialCapacityCheck | null>(null)
  const [perTopicCapacity, setPerTopicCapacity] = useState<Record<string, MaterialCapacityCheck>>({})
  const [importName, setImportName] = useState('')
  const [importText, setImportText] = useState('')
  const [importFile, setImportFile] = useState<File | null>(null)
  const [importingLive, setImportingLive] = useState(false)
  const [modalError, setModalError] = useState<string | null>(null)
  const [retryingId, setRetryingId] = useState<string | null>(null)
  const [derivTarget, setDerivTarget] = useState<RunSummary | null>(null)
  const [collapsedMothers, setCollapsedMothers] = useState<Record<string, boolean>>({})
  const [confirmArchiveMotherKey, setConfirmArchiveMotherKey] = useState<string | null>(null)
  const [archivingBusy, setArchivingBusy] = useState<string | null>(null)
  const [toast, setToast] = useState<string | null>(null)

  const flash = (msg: string) => {
    setToast(msg)
    setTimeout(() => setToast(null), 3200)
  }

  const initSelectionsFromPool = (pool: LivestreamPool, preserveExisting = false) => {
    const hasUngenerated = pool.topics.some((t) => (t.generated_count ?? 0) === 0)
    setTopicSelections((prev) => {
      const next: Record<string, { checked: boolean; count: number; tier: DurationTier }> = {}
      for (const t of pool.topics) {
        if (preserveExisting && prev[t.topic_id]) {
          next[t.topic_id] = prev[t.topic_id]
        } else {
          next[t.topic_id] = {
            checked: hasUngenerated ? (t.generated_count ?? 0) === 0 : false,
            count: 1,
            tier: 'short',
          }
        }
      }
      return next
    })
    if (!preserveExisting) setExpandedEvidenceId(null)
  }

  const mergeStreamedTopics = (topics: MotherTopic[]) => {
    setLiveTopics(topics)
    setTopicSelections((prev) => {
      let changed = false
      const next = { ...prev }
      for (const t of topics) {
        if (!next[t.topic_id]) {
          next[t.topic_id] = { checked: true, count: 1, tier: 'short' }
          changed = true
        }
      }
      return changed ? next : prev
    })
  }

  const refreshTranscripts = async (preferPath?: string, autoTranscribe = true, autoSwitchEmpty = false) => {
    try {
      const r = await api.listTranscripts(autoTranscribe)
      const list = r.transcripts || []
      const mjobs = r.media_jobs || []
      setTranscripts(list)
      setMediaJobs(mjobs)
      if (autoSwitchEmpty && list.length === 0 && !mjobs.some((m) => m.status === 'pending' || m.status === 'queued' || m.status === 'transcribing')) {
        setCreateTab('import')
      }
      if (preferPath) {
        setSelectedTranscript(preferPath)
      } else if (!selectedTranscript || !list.some((t) => t.path === selectedTranscript)) {
        const firstValid = list.find((t) => t.valid)
        setSelectedTranscript(firstValid ? firstValid.path : '')
      }
    } catch {
      /* ignore */
    }
  }

  const activeMediaJobs = useMemo(
    () => mediaJobs.filter((m) => m.status === 'pending' || m.status === 'queued' || m.status === 'transcribing'),
    [mediaJobs]
  )
  const failedMediaJobs = useMemo(() => mediaJobs.filter((m) => m.status === 'failed'), [mediaJobs])
  const selectedTranscriptObj = useMemo(
    () => transcripts.find((t) => t.path === selectedTranscript) || null,
    [transcripts, selectedTranscript]
  )

  useEffect(() => {
    if (!createOpen) return
    setModalStep('pick_live')
    setAnalyzeError(null)
    setModalError(null)
    setPreviewOpen(false)
    setPreviewData(null)
    setCleanupConfirmMode(null)
    refreshTranscripts(undefined, true, true)
  }, [createOpen])

  useEffect(() => {
    if (!createOpen && !menuOpenId && !confirmArchiveMotherKey) return
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        if (createOpen) setCreateOpen(false)
        if (menuOpenId) setMenuOpenId(null)
        if (confirmArchiveMotherKey) setConfirmArchiveMotherKey(null)
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [createOpen, menuOpenId, confirmArchiveMotherKey])

  useEffect(() => {
    setPreviewOpen(false)
    setPreviewData(null)
    setCleanupConfirmMode(null)
  }, [selectedTranscript])

  useEffect(() => {
    if (!createOpen || activeMediaJobs.length === 0) return
    const iv = window.setInterval(() => {
      refreshTranscripts(undefined, false)
    }, 2500)
    return () => window.clearInterval(iv)
  }, [createOpen, activeMediaJobs.length])

  const handleTogglePreview = async () => {
    if (!selectedTranscript) return
    if (previewOpen) {
      setPreviewOpen(false)
      return
    }
    setPreviewOpen(true)
    if (previewData && previewData.transcript === selectedTranscript) return
    setPreviewLoading(true)
    try {
      const res = await api.previewTranscript(selectedTranscript, 120)
      setPreviewData(res)
    } catch (e) {
      flash(e instanceof Error ? e.message : '读取文字稿预览失败')
      setPreviewOpen(false)
    } finally {
      setPreviewLoading(false)
    }
  }

  const handleCleanupSelected = async (mode: 'media_only' | 'transcript_and_pool') => {
    if (!selectedTranscript) return
    setCleaningBusy(true)
    try {
      const res = await api.cleanupTranscript(selectedTranscript, mode)
      setCleanupConfirmMode(null)
      flash(res.message || '清理完成')
      if (mode === 'transcript_and_pool') {
        setSelectedTranscript('')
        setCurrentPool(null)
        setPreviewOpen(false)
        setPreviewData(null)
      }
      await refreshTranscripts(undefined, false)
    } catch (e) {
      flash(e instanceof Error ? e.message : '清理失败')
    } finally {
      setCleaningBusy(false)
    }
  }

  const handleRetryMediaTranscribe = async (mediaPath?: string) => {
    try {
      await api.triggerTranscribe({ mediaPath, retryFailed: true })
      flash('已重新加入离线转录队列')
      await refreshTranscripts(undefined, false)
    } catch (e) {
      flash(e instanceof Error ? e.message : '触发转录失败')
    }
  }

  // Load cached mother-topic pool whenever selected livestream changes
  useEffect(() => {
    if (!createOpen || !selectedTranscript) {
      setCurrentPool(null)
      return
    }
    let cancelled = false
    setLoadingPool(true)
    api
      .getLivestreamPool(selectedTranscript)
      .then((res) => {
        if (cancelled) return
        setCurrentPool(res.pool)
        if (res.active_job && (res.active_job.status === 'queued' || res.active_job.status === 'running')) {
          setAnalyzeJob(res.active_job)
          mergeStreamedTopics(res.active_job.partial_topics || [])
          setModalStep('analyzing')
        }
      })
      .catch(() => {
        if (!cancelled) setCurrentPool(null)
      })
      .finally(() => {
        if (!cancelled) setLoadingPool(false)
      })
    return () => {
      cancelled = true
    }
  }, [createOpen, selectedTranscript])

  // Live elapsed-second ticker while streaming analysis is running
  useEffect(() => {
    if (!createOpen || modalStep !== 'analyzing' || analyzeError) return
    const startedMs = analyzeJob?.started_at ? Date.parse(analyzeJob.started_at) : Date.now()
    const syncTick = () => {
      const sec = Math.max(0, Math.floor((Date.now() - (Number.isFinite(startedMs) ? startedMs : Date.now())) / 1000))
      setAnalyzeElapsed(sec)
    }
    syncTick()
    const iv = window.setInterval(syncTick, 1000)
    return () => window.clearInterval(iv)
  }, [createOpen, modalStep, analyzeError, analyzeJob?.job_id, analyzeJob?.started_at])

  // Poll active analyze job every 650ms for real progress bar + live streamed mother topics
  // IMPORTANT: Do NOT include analyzeJob.status in deps, otherwise setAnalyzeJob(done) cancels the transition!
  useEffect(() => {
    const jid = analyzeJob?.job_id
    if (!createOpen || modalStep !== 'analyzing' || !jid) return
    let cancelled = false
    let finished = false

    const pollOnce = async () => {
      if (cancelled || finished) return
      try {
        const j = await api.getJob(jid)
        if (cancelled) return
        setAnalyzeJob(j)
        if (Array.isArray(j.partial_topics) && j.partial_topics.length > 0) {
          mergeStreamedTopics(j.partial_topics)
        }
        if (j.status === 'done') {
          finished = true
          window.clearInterval(timer)
          const res = await api.getLivestreamPool(selectedTranscript)
          if (cancelled) return
          if (res.pool) {
            setCurrentPool(res.pool)
            initSelectionsFromPool(res.pool, true)
            setModalStep('pick_topics')
            refreshTranscripts(selectedTranscript)
          } else {
            setAnalyzeError('分析完成但未能读取到母料池，请重试')
          }
        } else if (j.status === 'failed') {
          finished = true
          window.clearInterval(timer)
          setAnalyzeError(j.error || j.progress_label || '直播母料分析失败')
        }
      } catch (e) {
        if (!cancelled) {
          setAnalyzeError(e instanceof Error ? e.message : '轮询分析进度失败')
        }
      }
    }

    pollOnce()
    const timer = window.setInterval(pollOnce, 650)
    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
  }, [createOpen, modalStep, analyzeJob?.job_id, selectedTranscript])

  // Formal homepage counts NEVER include archived legacy runs
  const counts = useMemo(
    () => ({
      all: runs.length,
      script_pending: runs.filter((r) => r.review_status === 'script_pending').length,
      producing: runs.filter(
        (r) => r.review_status === 'producing' || r.review_status === 'reworking' || r.review_status === 'audio_review_pending'
      ).length,
      video_pending: runs.filter((r) => r.review_status === 'video_pending').length,
      approved: runs.filter((r) => r.review_status === 'approved').length,
      failed: runs.filter((r) => r.review_status === 'failed').length,
      archived: archivedRuns.length,
    }),
    [runs, archivedRuns]
  )

  const filtered = useMemo(() => {
    if (tab === 'archived') return archivedRuns
    if (tab === 'all') return runs
    if (tab === 'producing') {
      return runs.filter(
        (r) => r.review_status === 'producing' || r.review_status === 'reworking' || r.review_status === 'audio_review_pending'
      )
    }
    return runs.filter((r) => r.review_status === tab)
  }, [runs, archivedRuns, tab])

  // Group runs into Mother Topic Containers -> Derivative Branches (v1, v2, v3...)
  const motherGroups = useMemo(() => {
    const map = new Map<
      string,
      {
        key: string
        motherTitle: string
        liveName: string
        hasSourceTranscript: boolean
        isArchivedGroup: boolean
        totalInMother: number
        anchorRun: RunSummary
        items: RunSummary[]
      }
    >()
    for (const r of filtered) {
      const mid =
        r.mother_group_key || (r.mother_topic_id ? `${r.live_name}::${r.mother_topic_id}` : `solo::${r.run_id}`)
      let g = map.get(mid)
      if (!g) {
        g = {
          key: mid,
          motherTitle: r.mother_title || `${r.title_line1}${r.title_line2 ? ` · ${r.title_line2}` : ''}`,
          liveName: r.live_name,
          hasSourceTranscript: Boolean(r.has_source_transcript),
          isArchivedGroup: Boolean(r.is_archived),
          totalInMother: r.mother_existing_count || 1,
          anchorRun: r,
          items: [],
        }
        map.set(mid, g)
      }
      g.items.push(r)
      if (!g.hasSourceTranscript && r.has_source_transcript) g.hasSourceTranscript = true
      if ((r.variant_index || 1) < (g.anchorRun.variant_index || 1)) {
        g.anchorRun = r
      }
    }
    const groups = Array.from(map.values())
    const extractBatchStamp = (batch: string): string => {
      const m = batch.match(/(\d{4}_\d{4})(?:_|$)/)
      return m ? m[1] : ''
    }
    for (const g of groups) {
      g.items.sort((a, b) => (a.variant_index || 1) - (b.variant_index || 1) || a.run_id.localeCompare(b.run_id))
      g.totalInMother = Math.max(g.totalInMother, g.items.length)
      if (g.items[0]) g.anchorRun = g.items[0]
    }
    // Stable deterministic order: newest batch first, then topic_01..topic_N ascending.
    // Never depends on mutable file mtime / active_job updates, so cards never jump while jobs run.
    groups.sort((a, b) => {
      const stampA = extractBatchStamp(a.anchorRun.batch || '')
      const stampB = extractBatchStamp(b.anchorRun.batch || '')
      if (stampA !== stampB) return stampB.localeCompare(stampA)

      const batchCmp = (b.anchorRun.batch || '').localeCompare(a.anchorRun.batch || '')
      if (batchCmp !== 0) return batchCmp

      const tidA = a.anchorRun.mother_topic_id || ''
      const tidB = b.anchorRun.mother_topic_id || ''
      if (tidA && tidB && tidA !== tidB) {
        return tidA.localeCompare(tidB, undefined, { numeric: true })
      }

      const ca = a.anchorRun.created_at || ''
      const cb = b.anchorRun.created_at || ''
      if (ca !== cb) return cb.localeCompare(ca)

      return a.key.localeCompare(b.key)
    })
    return groups
  }, [filtered])

  const activeBatchJobs = useMemo(() => {
    const running = batchJobs.filter((b) => b.status === 'queued' || b.status === 'running')
    if (running.length > 0) return running.slice(0, 2)
    // Only surface a failed batch if it is the most recent batch job (never linger after a newer success)
    if (batchJobs[0]?.status === 'failed') return [batchJobs[0]]
    return []
  }, [batchJobs])

  const handleCardPrimary = (run: RunSummary) => {
    if (run.review_status === 'producing' && onOpenLaunched) {
      onOpenLaunched(run)
      return
    }
    if (run.review_status === 'producing' || run.review_status === 'reworking' || run.review_status === 'failed') {
      setExpandedRunId((cur) => (cur === run.run_id ? null : run.run_id))
      return
    }
    if (run.review_status === 'video_pending' || run.review_status === 'approved' || run.review_status === 'audio_review_pending') {
      onOpenVideo(run.run_id)
      return
    }
    onOpenScript(run.run_id)
  }

  const handleRetry = async (runId: string) => {
    setRetryingId(runId)
    try {
      await api.retryRun(runId)
      flash('已从断点重新启动任务')
      onRefresh()
    } catch (e) {
      flash(e instanceof Error ? e.message : '重试失败')
    } finally {
      setRetryingId(null)
    }
  }

  const displayedTopics = useMemo(
    () => (modalStep === 'analyzing' ? liveTopics : currentPool?.topics || []),
    [modalStep, liveTopics, currentPool]
  )

  const selectedTopicsList = useMemo(
    () => displayedTopics.filter((t) => topicSelections[t.topic_id]?.checked),
    [displayedTopics, topicSelections]
  )

  const selectedSummary = useMemo(
    () => ({ motherCount: selectedTopicsList.length }),
    [selectedTopicsList]
  )

  useEffect(() => {
    if (selectedTopicsList.length < 2 && mergeTopicsMode) {
      setMergeTopicsMode(false)
    }
  }, [selectedTopicsList.length, mergeTopicsMode])

  const selectedTierCounts = useMemo(() => {
    const counts: Record<DurationTier, number> = { short: 0, medium: 0, long: 0 }
    for (const t of selectedTopicsList) {
      const tr = topicSelections[t.topic_id]?.tier || 'short'
      counts[tr] += 1
    }
    return counts
  }, [selectedTopicsList, topicSelections])

  // Track which checked topics currently have non-short duration so capacity check only runs when needed
  const nonShortSelectedKey = useMemo(
    () =>
      selectedTopicsList
        .map((t) => `${t.topic_id}:${topicSelections[t.topic_id]?.tier || 'short'}`)
        .join('|'),
    [selectedTopicsList, topicSelections]
  )

  useEffect(() => {
    if (!createOpen || modalStep !== 'pick_topics' || !selectedTranscript || selectedTopicsList.length === 0) {
      setCapacityCheck(null)
      setPerTopicCapacity({})
      return
    }
    let cancelled = false
    if (mergeTopicsMode && selectedTopicsList.length >= 2) {
      setPerTopicCapacity({})
      api
        .checkLivestreamCapacity(selectedTranscript, selectedTopicsList, selectedTier)
        .then((res) => {
          if (!cancelled) setCapacityCheck(res)
        })
        .catch(() => {
          if (!cancelled) setCapacityCheck(null)
        })
    } else {
      setCapacityCheck(null)
      const targets = selectedTopicsList.filter((t) => (topicSelections[t.topic_id]?.tier || 'short') !== 'short')
      if (targets.length === 0) {
        setPerTopicCapacity({})
        return
      }
      Promise.all(
        targets.map((t) => {
          const tTier = topicSelections[t.topic_id]?.tier || 'short'
          return api
            .checkLivestreamCapacity(selectedTranscript, [t], tTier)
            .then((res) => [t.topic_id, res] as const)
            .catch(() => null)
        })
      ).then((entries) => {
        if (cancelled) return
        const map: Record<string, MaterialCapacityCheck> = {}
        for (const e of entries) {
          if (e) map[e[0]] = e[1]
        }
        setPerTopicCapacity(map)
      })
    }
    return () => {
      cancelled = true
    }
  }, [createOpen, modalStep, selectedTranscript, nonShortSelectedKey, selectedTier, mergeTopicsMode])

  const topicDisplayNumMap = useMemo(() => {
    const m: Record<string, string> = {}
    displayedTopics.forEach((t, idx) => {
      m[t.topic_id] = String(idx + 1).padStart(2, '0')
    })
    return m
  }, [displayedTopics])

  const handleStartAnalyze = async (force = false) => {
    if (!selectedTranscript) {
      setModalError('请先选择一场可用的直播文字稿')
      return
    }
    setModalError(null)
    setAnalyzeError(null)
    try {
      const res = await api.analyzeLivestream(selectedTranscript, force)
      if (res.cached && res.pool) {
        setCurrentPool(res.pool)
        initSelectionsFromPool(res.pool, false)
        setModalStep('pick_topics')
        return
      }
      if (res.job) {
        setLiveTopics(res.job.partial_topics || [])
        setTopicSelections({})
        setExpandedEvidenceId(null)
        setAnalyzeElapsed(0)
        setAnalyzeJob(res.job)
        setModalStep('analyzing')
      }
    } catch (e) {
      setModalError(e instanceof Error ? e.message : '启动直播分析失败')
    }
  }

  const handleEnterCachedPool = () => {
    if (!currentPool) return
    initSelectionsFromPool(currentPool)
    setModalStep('pick_topics')
  }

  const toggleTopicChecked = (topicId: string) => {
    setTopicSelections((prev) => {
      const cur = prev[topicId] || { checked: false, count: 1, tier: 'short' as DurationTier }
      return { ...prev, [topicId]: { ...cur, checked: !cur.checked, count: 1 } }
    })
  }

  const setTopicTier = (topicId: string, tier: DurationTier) => {
    setTopicSelections((prev) => {
      const cur = prev[topicId] || { checked: true, count: 1, tier: 'short' as DurationTier }
      return { ...prev, [topicId]: { ...cur, checked: true, tier } }
    })
  }

  const selectAllTopics = (checked: boolean) => {
    const topics = currentPool?.topics || []
    setTopicSelections((prev) => {
      const next: Record<string, { checked: boolean; count: number; tier: DurationTier }> = {}
      for (const t of topics) {
        next[t.topic_id] = { checked, count: 1, tier: prev[t.topic_id]?.tier || 'short' }
      }
      return next
    })
  }

  const handleCreateBatchFromPool = async () => {
    if (!selectedTranscript || !currentPool) return
    const items = currentPool.topics
      .filter((t: MotherTopic) => topicSelections[t.topic_id]?.checked)
      .map((t: MotherTopic) => ({
        topic: t,
        count: 1,
        duration_tier: topicSelections[t.topic_id]?.tier || 'short',
      }))
    if (items.length === 0) {
      setModalError('请至少勾选 1 个原始母料')
      return
    }
    setModalError(null)
    const effectiveMerge = mergeTopicsMode && items.length >= 2
    setSubmittingBatch(true)
    try {
      await api.createLivestreamBatch(selectedTranscript, effectiveMerge ? 1 : items.length, items, {
        durationTier: effectiveMerge ? selectedTier : 'short',
        mergeMode: effectiveMerge,
      })
      setCreateOpen(false)
      setTab('all')
      const mergeTierTxt =
        selectedTier === 'long' ? '长口播(4–6分)' : selectedTier === 'medium' ? '中视频(2–3分)' : '短片(~75秒)'
      const mixParts: string[] = []
      if (selectedTierCounts.short > 0) mixParts.push(`${selectedTierCounts.short} 篇短片`)
      if (selectedTierCounts.medium > 0) mixParts.push(`${selectedTierCounts.medium} 篇中视频`)
      if (selectedTierCounts.long > 0) mixParts.push(`${selectedTierCounts.long} 篇长口播`)
      flash(
        effectiveMerge
          ? `已开始将 ${items.length} 个母料合写为 1 篇「${mergeTierTxt}」专题稿`
          : `已开始生成 ${mixParts.join(' + ')}，进面板看稿后可随时挑角度二创`
      )
      onRefresh()
    } catch (e) {
      setModalError(e instanceof Error ? e.message : '提交写稿失败')
    } finally {
      setSubmittingBatch(false)
    }
  }

  const handleImportTranscript = async () => {
    setModalError(null)
    const name = importName.trim() || (importFile?.name.replace(/\.[^.]+$/, '') ?? '')
    if (!name) {
      setModalError('请先填写直播场次名称')
      return
    }
    if (!importFile && !importText.trim()) {
      setModalError('请上传直播文字稿（.txt/.srt/.md）或直播视频/音频（.mp4/.mov/.m4a/.mp3），或直接粘贴逐字稿内容')
      return
    }
    if (importFile) {
      const m = importFile.name.toLowerCase().match(/\.[^.]+$/)
      const ext = m ? m[0] : ''
      if (ext && !ALLOWED_IMPORT_EXTS.has(ext)) {
        setModalError(`暂不支持 ${ext} 格式文件，请上传 .txt/.srt/.md/.vtt 文字稿或 .mp4/.mov/.m4a/.mp3 音视频`)
        return
      }
    }
    setImportingLive(true)
    try {
      const res = await api.importTranscript({ liveName: name, content: importText, file: importFile })
      setImportName('')
      setImportText('')
      setImportFile(null)
      setModalError(null)
      setCreateTab('select')
      if (res.kind === 'media') {
        if (res.reused && res.transcript) {
          await refreshTranscripts(res.transcript.path, false)
          flash(`检测到同内容已转过，直接复用「${res.transcript.live_name}」（${res.transcript.lines} 行，无需重转）`)
        } else {
          await refreshTranscripts(undefined, false)
          flash(`已开始离线自动转录「${name}」，完成后会自动加入列表`)
        }
      } else if (res.transcript) {
        const added = res.transcript
        setTranscripts((prev) => [added, ...prev.filter((t) => t.path !== added.path)])
        setSelectedTranscript(added.path)
        const renameNote = res.renamed_from ? `（原名已存在，为防覆盖自动保存为「${added.live_name}」）` : ''
        flash(`已添加直播「${added.live_name}」（${added.lines} 行）${renameNote}，点下方按钮即可让 AI 拆解原始母料`)
      }
    } catch (e) {
      setModalError(e instanceof Error ? e.message : '添加直播失败')
    } finally {
      setImportingLive(false)
    }
  }

  const handleExportUtility = async (run: RunSummary, action: 'copy_clipboard' | 'reveal_finder') => {
    setMenuOpenId(null)
    try {
      const res = await api.runApprovedAction(run.run_id, action)
      flash(action === 'copy_clipboard' ? `已复制成品文件：${res.path}` : '已在访达中定位成品文件')
    } catch (e) {
      flash(e instanceof Error ? e.message : '操作未允许')
    }
  }

  const handleArchiveRun = async (run: RunSummary) => {
    setMenuOpenId(null)
    setArchivingBusy(run.run_id)
    try {
      await api.archiveRun(run.run_id)
      flash(`已将「${run.title_line1}」移入历史归档，随时可恢复`)
      onRefresh()
    } catch (e) {
      flash(e instanceof Error ? e.message : '归档分档失败')
    } finally {
      setArchivingBusy(null)
    }
  }

  const handleUnarchiveRun = async (run: RunSummary) => {
    setMenuOpenId(null)
    setArchivingBusy(run.run_id)
    try {
      await api.unarchiveRun(run.run_id)
      flash(`已将「${run.title_line1}」恢复到工作台`)
      onRefresh()
    } catch (e) {
      flash(e instanceof Error ? e.message : '恢复失败')
    } finally {
      setArchivingBusy(null)
    }
  }

  const handleArchiveMotherGroup = async (groupKey: string, title: string, items: RunSummary[]) => {
    setArchivingBusy(groupKey)
    setConfirmArchiveMotherKey(null)
    try {
      const res = await api.archiveMother(items.map((x) => x.run_id))
      const skipNote = res.skipped_running.length > 0 ? `（${res.skipped_running.length} 篇制作中已跳过）` : ''
      flash(`已归档母版「${title}」（共 ${res.archived_count} 篇分档）${skipNote}`)
      onRefresh()
    } catch (e) {
      flash(e instanceof Error ? e.message : '归档母版失败')
    } finally {
      setArchivingBusy(null)
    }
  }

  const tabs: { id: FilterTab; label: string; count: number }[] = [
    { id: 'all', label: '全部', count: counts.all },
    { id: 'script_pending', label: '待审文案', count: counts.script_pending },
    { id: 'producing', label: '制作中', count: counts.producing },
    { id: 'video_pending', label: '待审成片', count: counts.video_pending },
    { id: 'approved', label: '已完成', count: counts.approved },
    ...(counts.failed > 0 ? [{ id: 'failed' as const, label: '异常', count: counts.failed }] : []),
  ]

  return (
    <div className="flex h-full flex-col">
      {/* Top Bar */}
      <header className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-black/[0.055] bg-white/80 px-6 py-3.5 backdrop-blur-md">
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="text-[17px] font-semibold tracking-[-0.02em] text-[#141416]">
            {tab === 'archived' ? '历史归档' : '数字人口播'}
          </h1>
          {tab !== 'archived' && (
            <div className="flex items-center gap-0.5 rounded-full bg-[#efeff2] p-1">
              {tabs.map((t) => {
                const active = tab === t.id
                return (
                  <button
                    key={t.id}
                    type="button"
                    onClick={() => setTab(t.id)}
                    className={`relative flex cursor-pointer items-center gap-1.5 rounded-full px-3 py-1 text-[12px] font-medium transition-colors ${
                      active ? 'text-[#141416]' : 'text-[#71717a] hover:text-[#141416]'
                    }`}
                  >
                    {active && (
                      <motion.span
                        layoutId="overview-filter-pill"
                        transition={{ type: 'spring', stiffness: 460, damping: 36 }}
                        className="absolute inset-0 rounded-full bg-white shadow-[0_1px_3px_rgba(0,0,0,0.08)]"
                      />
                    )}
                    <span className="relative z-10">{t.label}</span>
                    {t.count > 0 && (
                      <span className={`relative z-10 font-mono text-[11px] ${active ? 'text-[#141416]/65' : 'text-[#a1a1aa]'}`}>
                        {t.count}
                      </span>
                    )}
                  </button>
                )
              })}
            </div>
          )}
        </div>

        <div className="flex items-center gap-2">
          {/* Isolated Historical Archive Entry */}
          <button
            type="button"
            onClick={() => setTab(tab === 'archived' ? 'all' : 'archived')}
            className={`flex h-9 cursor-pointer items-center gap-1.5 rounded-full border px-3.5 text-[12.5px] font-medium transition ${
              tab === 'archived'
                ? 'border-[#161618] bg-[#161618] text-white'
                : 'border-black/[0.09] bg-white text-[#52525b] hover:border-black/25 hover:text-[#161618]'
            }`}
          >
            <Archive className="size-3.5" />
            历史归档
            {counts.archived > 0 && (
              <span className={`font-mono text-[11px] ${tab === 'archived' ? 'text-white/75' : 'text-[#9c9ca5]'}`}>
                {counts.archived}
              </span>
            )}
          </button>

          <button
            type="button"
            onClick={() => setCreateOpen(true)}
            className="flex h-9 cursor-pointer items-center gap-1.5 rounded-full bg-[#161618] px-4 text-[13px] font-medium text-white shadow-[0_2px_8px_-2px_rgba(0,0,0,0.22)] transition hover:bg-[#2c2c30] active:scale-[0.98]"
          >
            <Plus className="size-4" />
            从直播创作
          </button>
        </div>
      </header>

      {/* Toast */}
      <AnimatePresence>
        {toast && (
          <motion.div
            initial={{ opacity: 0, y: -8 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -8 }}
            className="relative z-[100] mx-6 mt-3 flex items-center justify-between rounded-xl bg-[#161618] px-4 py-2.5 text-[12.5px] text-white"
          >
            <span>{toast}</span>
            <button type="button" onClick={() => setToast(null)} className="cursor-pointer text-white/60 hover:text-white">
              <X className="size-3.5" />
            </button>
          </motion.div>
        )}
      </AnimatePresence>

      {/* Subtle First-Run Setup Readiness Banner (non-blocking, disappears once ready) */}
      {onboarding?.needs_setup && tab !== 'archived' && onOpenSettings && (
        <div className="mx-auto w-full max-w-[1040px] px-6 pt-4">
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-amber-200/80 bg-amber-50/75 px-4 py-2.5 text-[12.5px] text-amber-950">
            <div className="flex min-w-0 items-center gap-2">
              <AlertCircle className="size-4 shrink-0 text-amber-700" />
              <span>
                开始制作前还需完成少量准备：
                {(onboarding.missing_required_providers?.length || 0) > 0 &&
                  `缺少 ${onboarding.missing_required_providers.length} 项必配 API 密钥`}
                {(onboarding.missing_required_providers?.length || 0) > 0 && localEnv && !localEnv.whisper_ok && '，且 '}
                {localEnv && !localEnv.whisper_ok && '离线语音模型尚未就绪'}
                （设置页含一步步获取指引与免费验证）。
              </span>
            </div>
            <button
              type="button"
              onClick={onOpenSettings}
              className="flex h-8 shrink-0 cursor-pointer items-center gap-1.5 rounded-full bg-[#161618] px-3.5 text-[12px] font-medium text-white hover:bg-[#2c2c30]"
            >
              <Settings className="size-3.5" />
              前往完成配置
            </button>
          </div>
        </div>
      )}

      {/* Active Livestream Creation Batch Banner */}
      {activeBatchJobs.length > 0 && tab !== 'archived' && (
        <div className="mx-auto w-full max-w-[1040px] space-y-2 px-6 pt-4">
          {activeBatchJobs.map((bj) => {
            const total = Math.max(1, bj.num_topics || 1)
            const doneCount = bj.created_runs.length + bj.failed_topics.length
            const pct =
              bj.status === 'done'
                ? 100
                : Math.min(96, Math.max(6, Math.round(((doneCount + 0.35) / total) * 100)))
            return (
              <div
                key={bj.job_id}
                className="rounded-2xl border border-black/[0.08] bg-white px-4 py-3 shadow-[0_2px_10px_-6px_rgba(0,0,0,0.08)]"
              >
                <div className="flex items-center justify-between gap-3">
                  <div className="flex min-w-0 items-center gap-3">
                    {bj.status === 'failed' ? (
                      <AlertCircle className="size-4 shrink-0 text-red-600" />
                    ) : (
                      <Loader2 className="size-4 shrink-0 animate-spin text-[#161618]" />
                    )}
                    <div className="min-w-0">
                      <div className="truncate text-[13px] font-medium text-[#161618]">
                        {bj.live_name} · {bj.progress_label}
                      </div>
                      <div className="mt-0.5 text-[11.5px] text-[#71717a]">
                        已实时生成 {bj.created_runs.length} / {bj.num_topics} 篇（每写完 1 篇自动出现在下方列表）
                        {bj.failed_topics.length > 0 ? ` · ${bj.failed_topics.length} 篇需单独重试` : ''}
                      </div>
                    </div>
                  </div>
                  <div className="flex shrink-0 items-center gap-2">
                    {bj.status !== 'failed' && (
                      <span className="font-mono text-[12px] font-semibold text-[#141416]">{pct}%</span>
                    )}
                    {bj.status === 'failed' && (
                      <button
                        type="button"
                        onClick={() => setCreateOpen(true)}
                        className="shrink-0 cursor-pointer rounded-full border border-black/[0.12] px-3 py-1 text-[12px] font-medium text-[#161618] hover:bg-[#f2f2f4]"
                      >
                        重新提交
                      </button>
                    )}
                  </div>
                </div>
                {bj.status !== 'failed' && (
                  <div className="mt-2.5 h-1.5 w-full overflow-hidden rounded-full bg-black/[0.07]">
                    <div
                      className="h-full rounded-full bg-[#161618] transition-all duration-500 ease-out"
                      style={{ width: `${pct}%` }}
                    />
                  </div>
                )}
              </div>
            )
          })}
        </div>
      )}

      {/* Archive Context Sub-bar */}
      {tab === 'archived' && (
        <div className="mx-auto flex w-full max-w-[1040px] items-center justify-between px-6 pt-4 text-[12.5px] text-[#71717a]">
          <div className="flex items-center gap-2">
            <Archive className="size-3.5" />
            <span>历史归档仅用于回看与只读体验，不计入正式待办队列，也不会被新操作覆盖。</span>
          </div>
          <button
            type="button"
            onClick={() => setTab('all')}
            className="cursor-pointer rounded-full border border-black/[0.1] bg-white px-3 py-1 text-[12px] text-[#161618] hover:bg-[#f4f4f6]"
          >
            返回正式列表
          </button>
        </div>
      )}

      {/* Horizontal Long Cards Feed */}
      <div className="flex-1 overflow-y-auto px-6 py-5">
        <div className="mx-auto max-w-[1040px] space-y-3">
          {loading && runs.length === 0 && archivedRuns.length === 0 ? (
            <div className="flex items-center justify-center py-24 text-[13px] text-[#9c9ca5]">
              <Loader2 className="mr-2 size-4 animate-spin" />
              正在加载任务…
            </div>
          ) : filtered.length === 0 ? (
            <div className="xm-surface-card flex flex-col items-center justify-center px-6 py-20 text-center">
              <div className="flex size-12 items-center justify-center rounded-2xl bg-[#f2f2f4] text-[#52525b]">
                <FileText className="size-5" />
              </div>
              <div className="mt-4 text-[15px] font-semibold text-[#161618]">
                {tab === 'all' ? '还没有正式生产中的视频' : '该分类下暂无任务'}
              </div>
              <p className="mt-1.5 text-[13px] text-[#71717a]">
                {tab === 'all'
                  ? '从一场已有直播提炼选题并批量出稿，审核通过后自动出片'
                  : '切换筛选条件或从直播新建一批口播稿'}
              </p>
              <div className="mt-5 flex flex-wrap items-center justify-center gap-2.5">
                <button
                  type="button"
                  onClick={() => setCreateOpen(true)}
                  className="flex h-9 cursor-pointer items-center gap-1.5 rounded-full bg-[#161618] px-4 text-[13px] font-medium text-white hover:bg-[#2c2c30]"
                >
                  <Plus className="size-4" />
                  从直播创作
                </button>
                {tab !== 'archived' && archivedRuns.length > 0 && (
                  <button
                    type="button"
                    onClick={() => setTab('archived')}
                    className="flex h-9 cursor-pointer items-center gap-1.5 rounded-full border border-black/[0.1] bg-white px-4 text-[13px] font-medium text-[#3f3f46] hover:border-black/25 hover:text-[#161618]"
                  >
                    <Archive className="size-3.5" />
                    查看历史归档（{archivedRuns.length}）
                  </button>
                )}
              </div>
            </div>
          ) : (
            motherGroups.map((group, gIdx) => {
              const isCollapsed = Boolean(collapsedMothers[group.key])
              const isConfirmingArchive = confirmArchiveMotherKey === group.key
              const hasAnyMenuOpen = group.items.some((it) => menuOpenId === it.run_id)
              const activeInGroup = group.items.filter((it) => !it.is_archived)

              return (
                <motion.div
                  key={group.key}
                  initial={prefersReduced ? false : { opacity: 0, y: 8 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={{ duration: 0.2, delay: Math.min(gIdx * 0.03, 0.18) }}
                  className={`relative rounded-[20px] border border-black/[0.08] bg-white shadow-[0_2px_12px_-6px_rgba(0,0,0,0.08)] ${
                    hasAnyMenuOpen ? 'z-30' : 'z-0'
                  }`}
                >
                  {/* Mother Header Bar */}
                  <div
                    className={`flex flex-wrap items-center justify-between gap-3 bg-[#f8f8fa] px-4 py-3 ${
                      isCollapsed ? 'rounded-[20px]' : 'rounded-t-[20px] border-b border-black/[0.055]'
                    }`}
                  >
                    <button
                      type="button"
                      onClick={() =>
                        setCollapsedMothers((prev) => ({ ...prev, [group.key]: !prev[group.key] }))
                      }
                      className="flex min-w-0 flex-1 cursor-pointer items-center gap-2.5 text-left"
                    >
                      <ChevronDown
                        className={`size-4 shrink-0 text-[#71717a] transition-transform ${
                          isCollapsed ? '-rotate-90' : ''
                        }`}
                      />
                      <span className="inline-flex shrink-0 items-center gap-1 rounded-md bg-[#161618] px-2 py-0.5 text-[10.5px] font-semibold tracking-wide text-white">
                        <Layers className="size-3" />
                        母版
                      </span>
                      <span className="truncate text-[14px] font-semibold text-[#141416]">
                        {group.motherTitle}
                      </span>
                      <span className="hidden shrink-0 text-[11.5px] text-[#71717a] sm:inline">
                        · {group.liveName}
                      </span>
                      <span className="shrink-0 rounded-full bg-white px-2.5 py-0.5 font-mono text-[11px] font-medium text-[#52525b] ring-1 ring-black/[0.06]">
                        {group.items.length} 个分档
                      </span>
                    </button>

                    {/* Mother-Level Actions: +二创/多创 & 归档母版 */}
                    {!group.isArchivedGroup && (
                      <div className="flex shrink-0 items-center gap-1.5">
                        {group.hasSourceTranscript && (
                          <button
                            type="button"
                            onClick={() => setDerivTarget(group.anchorRun)}
                            className="flex h-8 cursor-pointer items-center gap-1 rounded-full border border-black/[0.1] bg-white px-3 text-[12px] font-medium text-[#161618] transition hover:border-black/25 hover:bg-[#f2f2f4]"
                          >
                            <CopyPlus className="size-3.5" />
                            二创 / 多创
                          </button>
                        )}

                        {isConfirmingArchive ? (
                          <div className="flex items-center gap-1 rounded-full border border-red-200 bg-red-50 px-2 py-0.5 text-[11.5px]">
                            <span className="px-1 font-medium text-red-700">确认归档整组？</span>
                            <button
                              type="button"
                              disabled={archivingBusy === group.key}
                              onClick={() => handleArchiveMotherGroup(group.key, group.motherTitle, activeInGroup)}
                              className="cursor-pointer rounded-full bg-red-600 px-2.5 py-0.5 font-medium text-white hover:bg-red-700 disabled:opacity-50"
                            >
                              {archivingBusy === group.key ? '处理中…' : '归档'}
                            </button>
                            <button
                              type="button"
                              onClick={() => setConfirmArchiveMotherKey(null)}
                              className="cursor-pointer rounded-full px-2 py-0.5 text-[#52525b] hover:bg-white"
                            >
                              取消
                            </button>
                          </div>
                        ) : (
                          <button
                            type="button"
                            onClick={() => setConfirmArchiveMotherKey(group.key)}
                            title="归档该母版及旗下所有分档（移入历史归档，可随时恢复）"
                            className="flex h-8 cursor-pointer items-center gap-1 rounded-full px-2.5 text-[12px] font-medium text-[#71717a] transition hover:bg-red-50 hover:text-red-600"
                          >
                            <Trash2 className="size-3.5" />
                            <span className="hidden sm:inline">归档母版</span>
                          </button>
                        )}
                      </div>
                    )}
                  </div>

                  {/* Child Derivative Branches (v1 / v2 / v3...) */}
                  {!isCollapsed && (
                    <div className="divide-y divide-black/[0.05]">
                      {group.items.map((run, idx) => {
                        const writingNow = isRunWritingScript(run)
                        const progBase = getStageProgress(run.review_status, run.has_cover)
                        const prog = writingNow ? { ...progBase, isRunning: true } : progBase
                        const ctaText = writingNow ? '写稿中…' : primaryCtaLabel(run.review_status)
                        const isVideoStage = run.review_status === 'video_pending' || run.review_status === 'approved'
                        const isExpanded = expandedRunId === run.run_id
                        const isMenuOpen = menuOpenId === run.run_id
                        const openUpward =
                          (motherGroups.length >= 3 && gIdx >= motherGroups.length - 1 && idx >= group.items.length - 2) ||
                          (group.items.length >= 4 && idx >= group.items.length - 2)
                        const videoVerLabel =
                          run.versions.length > 1
                            ? `成片 v1–${run.versions[run.versions.length - 1].version}`
                            : run.versions.length === 1
                              ? `成片 ${run.versions[0].version}`
                              : null
                        const branchNo = run.variant_index || idx + 1
                        const branchCode = branchNo === 1 ? '主线' : `变体${branchNo}`

                        return (
                          <div key={run.run_id} className={`relative ${isMenuOpen ? 'z-30' : 'z-0'}`}>
                            <div className="flex flex-wrap items-center justify-between gap-4 px-4 py-3 sm:flex-nowrap">
                              {/* Left: Branch Tag (v1 / v2) + Thumbnail + Title + Meta */}
                              <button
                                type="button"
                                disabled={writingNow}
                                onClick={() => handleCardPrimary(run)}
                                className={`flex min-w-0 flex-1 items-center gap-3 text-left ${
                                  writingNow ? 'cursor-default' : 'cursor-pointer'
                                }`}
                              >
                                <div className="flex shrink-0 flex-col items-center gap-1">
                                  <span
                                    className={`inline-flex h-6 min-w-[34px] items-center justify-center rounded-md px-1.5 font-mono text-[11px] font-semibold ${
                                      branchNo === 1
                                        ? 'bg-[#efeff2] text-[#27272a]'
                                        : 'bg-[#f3e8ff] text-[#6b21a8]'
                                    }`}
                                  >
                                    {branchCode}
                                  </span>
                                </div>

                                {run.has_cover && run.cover_url ? (
                                  <div className="relative h-[56px] w-[42px] shrink-0 overflow-hidden rounded-[8px] bg-[#161618] ring-1 ring-black/[0.08]">
                                    <img src={run.cover_url} alt="" className="h-full w-full object-cover" />
                                    <div className="absolute right-1 bottom-1 flex size-4 items-center justify-center rounded-full bg-black/65 text-white">
                                      <Play className="size-2.5 fill-current" />
                                    </div>
                                  </div>
                                ) : (
                                  <div className="flex h-[56px] w-[42px] shrink-0 items-center justify-center rounded-[8px] border border-black/[0.06] bg-[#f4f4f6] text-[#8a8a92]">
                                    <FileText className="size-4" />
                                  </div>
                                )}

                                <div className="min-w-0 flex-1">
                                  <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
                                    <h3 className="truncate text-[14px] font-semibold tracking-[-0.015em] text-[#141416]">
                                      {run.title_line1}
                                    </h3>
                                    {run.title_line2 && (
                                      <span className="truncate text-[12.5px] text-[#71717a]">{run.title_line2}</span>
                                    )}
                                  </div>

                                  <div className="mt-1 flex flex-wrap items-center gap-2 text-[11.5px] text-[#71717a]">
                                    <span
                                      className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium ${
                                        run.review_status === 'failed'
                                          ? 'bg-red-50 text-red-700'
                                          : run.review_status === 'approved'
                                            ? 'bg-emerald-50 text-emerald-700'
                                            : prog.isRunning
                                              ? 'bg-[#161618] text-white'
                                              : 'bg-[#f2f2f4] text-[#3f3f46]'
                                      }`}
                                    >
                                      {prog.isRunning && <Loader2 className="size-2.5 animate-spin" />}
                                      {statusMetaLabel(run)}
                                    </span>

                                    <span className="text-[#52525b]">
                                      {branchNo === 1
                                        ? '一创·主线'
                                        : `第 ${branchNo} 创${run.variant_angle ? `·${run.variant_angle}` : ''}`}
                                    </span>

                                    {run.duration_sec > 0 ? (
                                      <>
                                        <span className="text-black/15">·</span>
                                        <span className="font-mono">{Math.round(run.duration_sec)}秒</span>
                                      </>
                                    ) : run.spoken_chars > 0 ? (
                                      <>
                                        <span className="text-black/15">·</span>
                                        <span className="font-mono">{run.spoken_chars}字</span>
                                      </>
                                    ) : null}

                                    {videoVerLabel && (
                                      <>
                                        <span className="text-black/15">·</span>
                                        <span className="font-mono text-[#52525b]">{videoVerLabel}</span>
                                      </>
                                    )}

                                    {run.is_archived && (
                                      <span className="inline-flex items-center gap-1 rounded-full border border-black/[0.08] px-1.5 py-0.5 text-[10.5px] text-[#8a8a92]">
                                        {run.can_unarchive ? '已归档' : '历史只读'}
                                      </span>
                                    )}
                                  </div>
                                </div>
                              </button>

                              {/* Middle: Lightweight 4-Stage Lifecycle Track */}
                              <div className="hidden items-center gap-1 lg:flex">
                                {STAGE_STEPS.map((label, sIdx) => {
                                  const done = sIdx < prog.completed
                                  const active = sIdx === prog.activeIdx && !done
                                  const failedHere = active && prog.isFailed
                                  return (
                                    <div key={label} className="flex items-center">
                                      <div className="flex flex-col items-center gap-1">
                                        <div
                                          className={`flex size-[18px] items-center justify-center rounded-full transition-colors ${
                                            done
                                              ? 'bg-[#161618] text-white'
                                              : failedHere
                                                ? 'border-[1.5px] border-red-600 bg-red-50 text-red-600'
                                                : active
                                                  ? 'border-[1.5px] border-[#161618] bg-white'
                                                  : 'border border-black/[0.15] bg-white'
                                          }`}
                                        >
                                          {done ? (
                                            <Check className="size-2.5 stroke-[2.8]" />
                                          ) : failedHere ? (
                                            <span className="text-[9px] font-bold">!</span>
                                          ) : active ? (
                                            <span
                                              className={`size-1.5 rounded-full bg-[#161618] ${
                                                prog.isRunning ? 'animate-pulse' : ''
                                              }`}
                                            />
                                          ) : null}
                                        </div>
                                        <span
                                          className={`text-[10.5px] ${
                                            failedHere
                                              ? 'font-medium text-red-600'
                                              : done || active
                                                ? 'font-medium text-[#161618]'
                                                : 'text-[#a1a1aa]'
                                          }`}
                                        >
                                          {label}
                                        </span>
                                      </div>
                                      {sIdx < STAGE_STEPS.length - 1 && (
                                        <div className="relative -mt-4 mx-1.5 h-[1.5px] w-7 overflow-hidden rounded-full bg-black/[0.09]">
                                          {sIdx < prog.completed - 1 && <div className="h-full w-full bg-[#161618]" />}
                                          {sIdx === prog.activeIdx - 1 && prog.isRunning && (
                                            <div className="xm-progress-shimmer h-full w-full" />
                                          )}
                                        </div>
                                      )}
                                    </div>
                                  )
                                })}
                              </div>

                              {/* Right: Stage CTA + Unarchive (if user-archived) + Overflow Menu */}
                              <div className="relative flex shrink-0 items-center gap-1.5">
                                {run.review_status === 'failed' && !run.is_archived && (
                                  <button
                                    type="button"
                                    disabled={retryingId === run.run_id}
                                    onClick={() => handleRetry(run.run_id)}
                                    className="flex h-[32px] cursor-pointer items-center gap-1 rounded-full bg-[#161618] px-3 text-[12px] font-medium text-white hover:bg-[#2c2c30] disabled:opacity-50"
                                  >
                                    {retryingId === run.run_id ? (
                                      <Loader2 className="size-3.5 animate-spin" />
                                    ) : (
                                      <RefreshCw className="size-3.5" />
                                    )}
                                    重试
                                  </button>
                                )}

                                {run.is_archived && run.can_unarchive && (
                                  <button
                                    type="button"
                                    disabled={archivingBusy === run.run_id}
                                    onClick={() => handleUnarchiveRun(run)}
                                    className="flex h-[32px] cursor-pointer items-center gap-1 rounded-full border border-black/[0.12] bg-white px-3 text-[12px] font-medium text-[#161618] hover:bg-[#f2f2f4] disabled:opacity-45"
                                  >
                                    <RotateCcw className="size-3" />
                                    恢复
                                  </button>
                                )}

                                <button
                                  type="button"
                                  disabled={writingNow}
                                  onClick={() => handleCardPrimary(run)}
                                  className={`flex h-[32px] items-center gap-1 rounded-full px-3.5 text-[12px] font-medium transition ${
                                    writingNow
                                      ? 'cursor-default border border-black/[0.07] bg-[#f4f4f5] text-[#71717a]'
                                      : isVideoStage
                                        ? 'cursor-pointer bg-[#161618] text-white hover:bg-[#2c2c30] active:scale-[0.98]'
                                        : 'cursor-pointer border border-black/[0.11] bg-white text-[#161618] hover:border-black/30 hover:bg-[#f6f6f7] active:scale-[0.98]'
                                  }`}
                                >
                                  {writingNow && <Loader2 className="size-3 animate-spin" />}
                                  {ctaText}
                                  {!writingNow && <ChevronRight className="size-3.5 opacity-65" />}
                                </button>

                                <button
                                  type="button"
                                  aria-label="更多操作"
                                  onClick={() => setMenuOpenId((cur) => (cur === run.run_id ? null : run.run_id))}
                                  className="flex size-[32px] cursor-pointer items-center justify-center rounded-full text-[#71717a] transition hover:bg-black/[0.045] hover:text-[#161618]"
                                >
                                  <MoreHorizontal className="size-4" />
                                </button>

                                <AnimatePresence>
                                  {isMenuOpen && (
                                    <>
                                      <div
                                        className="fixed inset-0 z-20"
                                        onClick={() => setMenuOpenId(null)}
                                      />
                                      <motion.div
                                        initial={{ opacity: 0, scale: 0.96, y: openUpward ? 4 : -4 }}
                                        animate={{ opacity: 1, scale: 1, y: 0 }}
                                        exit={{ opacity: 0, scale: 0.96, y: openUpward ? 4 : -4 }}
                                        transition={{ duration: 0.14 }}
                                        className={`absolute right-0 z-30 w-44 rounded-2xl border border-black/[0.08] bg-white/98 p-1.5 shadow-[0_14px_34px_-8px_rgba(0,0,0,0.2)] backdrop-blur-md ${
                                          openUpward ? 'bottom-9' : 'top-9'
                                        }`}
                                      >
                                        <button
                                          type="button"
                                          onClick={() => {
                                            setMenuOpenId(null)
                                            onOpenScript(run.run_id)
                                          }}
                                          className="flex w-full cursor-pointer items-center gap-2 rounded-xl px-3 py-2 text-left text-[12.5px] text-[#27272a] hover:bg-[#f2f2f4]"
                                        >
                                          <FileText className="size-3.5 text-[#71717a]" />
                                          查看文案
                                        </button>
                                        {run.has_cover && (
                                          <button
                                            type="button"
                                            onClick={() => {
                                              setMenuOpenId(null)
                                              onOpenVideo(run.run_id)
                                            }}
                                            className="flex w-full cursor-pointer items-center gap-2 rounded-xl px-3 py-2 text-left text-[12.5px] text-[#27272a] hover:bg-[#f2f2f4]"
                                          >
                                            <Play className="size-3.5 text-[#71717a]" />
                                            查看成片
                                          </button>
                                        )}
                                        {run.review_status === 'approved' && (
                                          <>
                                            <button
                                              type="button"
                                              onClick={() => handleExportUtility(run, 'reveal_finder')}
                                              className="flex w-full cursor-pointer items-center gap-2 rounded-xl px-3 py-2 text-left text-[12.5px] text-[#27272a] hover:bg-[#f2f2f4]"
                                            >
                                              <FolderOpen className="size-3.5 text-[#71717a]" />
                                              在访达中显示
                                            </button>
                                            <button
                                              type="button"
                                              onClick={() => handleExportUtility(run, 'copy_clipboard')}
                                              className="flex w-full cursor-pointer items-center gap-2 rounded-xl px-3 py-2 text-left text-[12.5px] text-[#27272a] hover:bg-[#f2f2f4]"
                                            >
                                              <Copy className="size-3.5 text-[#71717a]" />
                                              复制成品文件
                                            </button>
                                          </>
                                        )}
                                        {!run.is_archived && !writingNow && (
                                          <>
                                            <div className="my-1 h-px bg-black/[0.06]" />
                                            <button
                                              type="button"
                                              disabled={archivingBusy === run.run_id}
                                              onClick={() => handleArchiveRun(run)}
                                              className="flex w-full cursor-pointer items-center gap-2 rounded-xl px-3 py-2 text-left text-[12.5px] text-red-600 hover:bg-red-50 disabled:opacity-45"
                                            >
                                              <Trash2 className="size-3.5" />
                                              归档此分档
                                            </button>
                                          </>
                                        )}
                                      </motion.div>
                                    </>
                                  )}
                                </AnimatePresence>
                              </div>
                            </div>

                            {/* Subtle Shimmer Bottom Rail When Producing / Reworking */}
                            {prog.isRunning && <div className="xm-progress-shimmer h-[2px] w-full" />}

                            {/* Expandable Live Progress / Error Detail Panel */}
                            <AnimatePresence>
                              {isExpanded && (
                                <motion.div
                                  initial={{ opacity: 0, height: 0 }}
                                  animate={{ opacity: 1, height: 'auto' }}
                                  exit={{ opacity: 0, height: 0 }}
                                  className="overflow-hidden border-t border-black/[0.055] bg-[#fafafa]"
                                >
                                  <div className="flex flex-wrap items-center justify-between gap-3 px-5 py-3 text-[12.5px]">
                                    {run.review_status === 'failed' ? (
                                      <>
                                        <div className="flex min-w-0 items-start gap-2.5 text-red-700">
                                          <AlertCircle className="mt-0.5 size-4 shrink-0" />
                                          <div>
                                            <div className="font-medium">
                                              {run.error_info?.message_zh || '制作过程出现异常，已安全暂停'}
                                            </div>
                                            <div className="mt-0.5 text-[11.5px] text-[#71717a]">
                                              已完成的步骤结果均已保留，可直接从断点重试或查看文案调整。
                                            </div>
                                          </div>
                                        </div>
                                        <div className="flex items-center gap-2">
                                          <button
                                            type="button"
                                            onClick={() => onOpenScript(run.run_id)}
                                            className="h-8 cursor-pointer rounded-full border border-black/[0.1] bg-white px-3 text-[12px] text-[#3f3f46] hover:text-[#161618]"
                                          >
                                            查看文案
                                          </button>
                                          {!run.is_archived && (
                                            <button
                                              type="button"
                                              disabled={retryingId === run.run_id}
                                              onClick={() => handleRetry(run.run_id)}
                                              className="h-8 cursor-pointer rounded-full bg-[#161618] px-3.5 text-[12px] font-medium text-white hover:bg-[#2c2c30]"
                                            >
                                              从断点继续
                                            </button>
                                          )}
                                        </div>
                                      </>
                                    ) : (
                                      <>
                                        <div className="flex items-center gap-2.5 text-[#27272a]">
                                          <Loader2 className="size-4 animate-spin text-[#161618]" />
                                          <span>
                                            {run.active_job?.progress_label || '后台正在依次完成配音、画面与成片合成'}
                                          </span>
                                        </div>
                                        <div className="flex items-center gap-2 text-[11.5px] text-[#71717a]">
                                          <span>
                                            配音：
                                            {run.nodes.audio.status === 'done'
                                              ? '完成'
                                              : run.nodes.audio.status === 'running'
                                                ? '进行中'
                                                : '等待'}
                                          </span>
                                          <span>·</span>
                                          <span>
                                            画面：
                                            {run.nodes.broll.status === 'done'
                                              ? '完成'
                                              : run.nodes.broll.status === 'running'
                                                ? '进行中'
                                                : '等待'}
                                          </span>
                                          <span>·</span>
                                          <span>
                                            口型：
                                            {run.nodes.lipsync.status === 'done'
                                              ? '完成'
                                              : run.nodes.lipsync.status === 'running'
                                                ? '进行中'
                                                : '等待'}
                                          </span>
                                          <span>·</span>
                                          <span>
                                            合成：
                                            {run.nodes.render.status === 'done'
                                              ? '完成'
                                              : run.nodes.render.status === 'running'
                                                ? '进行中'
                                                : '等待'}
                                          </span>
                                        </div>
                                      </>
                                    )}
                                  </div>
                                </motion.div>
                              )}
                            </AnimatePresence>
                          </div>
                        )
                      })}
                    </div>
                  )}
                </motion.div>
              )
            })
          )}
        </div>
      </div>

      {/* Create From Livestream Modal */}
      <AnimatePresence>
        {createOpen && (
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            onClick={() => setCreateOpen(false)}
            className="fixed inset-0 z-50 flex items-center justify-center bg-black/25 p-4 backdrop-blur-[2px]"
          >
            <motion.div
              initial={{ opacity: 0, scale: 0.96, y: 8 }}
              animate={{ opacity: 1, scale: 1, y: 0 }}
              exit={{ opacity: 0, scale: 0.96, y: 8 }}
              transition={{ duration: 0.18 }}
              onClick={(e) => e.stopPropagation()}
              className={`w-full rounded-[22px] border border-black/[0.08] bg-white p-6 shadow-[0_24px_60px_-20px_rgba(0,0,0,0.28)] transition-[max-width] duration-200 ${
                modalStep === 'pick_topics' || modalStep === 'analyzing' ? 'max-w-[700px]' : 'max-w-[490px]'
              }`}
            >
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                  {modalStep === 'pick_topics' && (
                    <button
                      type="button"
                      onClick={() => setModalStep('pick_live')}
                      className="flex h-7 cursor-pointer items-center gap-1 rounded-full bg-[#f2f2f4] px-2.5 text-[12px] font-medium text-[#52525b] hover:bg-[#e7e7eb] hover:text-[#141416]"
                    >
                      <ArrowLeft className="size-3.5" />
                      换场次
                    </button>
                  )}
                  <h2 className="text-[16px] font-semibold text-[#141416]">
                    {modalStep === 'pick_topics'
                      ? '审查并挑选原始母料'
                      : modalStep === 'analyzing'
                        ? 'AI 正在拆解直播原始母料'
                        : '从直播创作'}
                  </h2>
                </div>
                <button
                  type="button"
                  onClick={() => setCreateOpen(false)}
                  className="flex size-8 cursor-pointer items-center justify-center rounded-full text-[#71717a] hover:bg-[#f2f2f4] hover:text-[#141416]"
                >
                  <X className="size-4" />
                </button>
              </div>

              {/* STEP 1: Pick or Import Livestream */}
              {modalStep === 'pick_live' && (
                <>
                  <div className="mt-4 grid grid-cols-2 gap-1 rounded-xl bg-[#f2f2f4] p-1">
                    <button
                      type="button"
                      onClick={() => {
                        setCreateTab('select')
                        setModalError(null)
                      }}
                      className={`h-8 cursor-pointer rounded-lg text-[12.5px] font-medium transition ${
                        createTab === 'select' ? 'bg-white text-[#141416] shadow-xs' : 'text-[#71717a] hover:text-[#141416]'
                      }`}
                    >
                      选择已有直播 ({transcripts.length})
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        setCreateTab('import')
                        setModalError(null)
                      }}
                      className={`h-8 cursor-pointer rounded-lg text-[12.5px] font-medium transition ${
                        createTab === 'import' ? 'bg-white text-[#141416] shadow-xs' : 'text-[#71717a] hover:text-[#141416]'
                      }`}
                    >
                      + 添加新直播
                    </button>
                  </div>

                  {modalError && (
                    <div className="mt-3 flex items-start justify-between gap-2 rounded-xl border border-red-200 bg-red-50 px-3.5 py-2.5 text-[12px] text-red-700">
                      <div className="flex items-start gap-2">
                        <AlertCircle className="mt-0.5 size-3.5 shrink-0" />
                        <span>{modalError}</span>
                      </div>
                      <button
                        type="button"
                        onClick={() => setModalError(null)}
                        className="shrink-0 cursor-pointer text-red-500 hover:text-red-700"
                      >
                        <X className="size-3.5" />
                      </button>
                    </div>
                  )}

                  {createTab === 'select' ? (
                    <>
                      <div className="mt-5 space-y-4">
                        <div>
                          <div className="mb-1.5 flex items-center justify-between gap-2">
                            <label className="text-[12px] font-medium text-[#52525b]">选择直播场次</label>
                            {selectedTranscript && (
                              <button
                                type="button"
                                onClick={handleTogglePreview}
                                className="flex cursor-pointer items-center gap-1 rounded-full px-2 py-0.5 text-[11.5px] font-medium text-[#52525b] hover:bg-[#f2f2f4] hover:text-[#141416]"
                              >
                                <FileText className="size-3" />
                                {previewOpen ? '收起原稿' : '查看原稿'}
                              </button>
                            )}
                          </div>
                          {transcripts.length === 0 ? (
                            <div className="rounded-xl border border-black/[0.08] bg-[#f8f8f9] px-3.5 py-3 text-[12.5px] text-[#71717a]">
                              {activeMediaJobs.length > 0
                                ? '正在后台自动转录本地直播视频，转好后将自动出现在这里…'
                                : '暂无直播文稿，请切到「+ 添加新直播」上传文字稿或 MP4 录屏'}
                            </div>
                          ) : (
                            <select
                              value={selectedTranscript}
                              onChange={(e) => setSelectedTranscript(e.target.value)}
                              className="h-10 w-full rounded-xl border border-black/[0.1] bg-[#f8f8f9] px-3 text-[13px] text-[#141416] outline-none focus:border-[#161618] focus:bg-white"
                            >
                              {transcripts.map((t) => (
                                <option key={t.path} value={t.path} disabled={!t.valid}>
                                  {t.label}
                                  {!t.valid ? '（内容不足）' : ''}
                                </option>
                              ))}
                            </select>
                          )}
                        </div>

                        {previewOpen && (
                          <div className="rounded-xl border border-black/[0.08] bg-[#fafafa] p-3">
                            {previewLoading ? (
                              <div className="flex items-center gap-2 text-[12px] text-[#71717a]">
                                <Loader2 className="size-3.5 animate-spin" />
                                正在读取直播原稿…
                              </div>
                            ) : previewData ? (
                              <>
                                <div className="mb-2 flex items-center justify-between text-[11.5px] text-[#71717a]">
                                  <span className="font-medium text-[#3f3f46]">{previewData.live_name}</span>
                                  <span>
                                    共 {previewData.non_empty_lines} 行 · {previewData.total_chars.toLocaleString()} 字
                                    {previewData.truncated ? `（预览前 ${previewData.lines.length} 行）` : ''}
                                  </span>
                                </div>
                                <div className="max-h-44 space-y-1 overflow-y-auto pr-1 text-[12px] leading-relaxed text-[#3f3f46]">
                                  {previewData.lines.map((ln, idx) => (
                                    <p key={idx} className="flex gap-2">
                                      <span className="w-6 shrink-0 text-right font-mono text-[10.5px] text-[#a1a1aa]">
                                        {idx + 1}
                                      </span>
                                      <span className="min-w-0 flex-1">{ln}</span>
                                    </p>
                                  ))}
                                </div>
                              </>
                            ) : null}
                          </div>
                        )}

                        {(activeMediaJobs.length > 0 || failedMediaJobs.length > 0) && (
                          <div className="rounded-xl border border-black/[0.08] bg-[#f8f8f9] px-3.5 py-3">
                            <div className="flex items-center justify-between gap-2">
                              <span className="flex items-center gap-1.5 text-[12px] font-medium text-[#141416]">
                                {activeMediaJobs.length > 0 ? (
                                  <Loader2 className="size-3.5 animate-spin text-[#161618]" />
                                ) : (
                                  <AlertCircle className="size-3.5 text-[#dc2626]" />
                                )}
                                {activeMediaJobs.length > 0
                                  ? `离线自动转录中（剩余 ${activeMediaJobs.length} 个视频，转过自动缓存不重转）`
                                  : `${failedMediaJobs.length} 个视频转录失败`}
                              </span>
                              {failedMediaJobs.length > 0 && (
                                <button
                                  type="button"
                                  onClick={() => handleRetryMediaTranscribe()}
                                  className="cursor-pointer rounded-full px-2 py-0.5 text-[11px] font-medium text-[#141416] hover:bg-black/[0.06]"
                                >
                                  重试失败项
                                </button>
                              )}
                            </div>
                            <div className="mt-2 space-y-2">
                              {[...activeMediaJobs, ...failedMediaJobs].slice(0, 4).map((m) => (
                                <div key={m.media_fp} className="text-[11.5px]">
                                  <div className="flex items-center justify-between gap-2 text-[#52525b]">
                                    <span className="truncate font-medium text-[#141416]">{m.media_name}</span>
                                    <span className="shrink-0 font-mono text-[11px] text-[#71717a]">
                                      {m.status === 'transcribing'
                                        ? `${m.percent}% · ${m.lines} 行`
                                        : m.status === 'queued' || m.status === 'pending'
                                          ? '排队中'
                                          : '失败'}
                                    </span>
                                  </div>
                                  {m.status === 'transcribing' && (
                                    <div className="mt-1 h-1.5 w-full overflow-hidden rounded-full bg-black/[0.08]">
                                      <div
                                        className="h-full rounded-full bg-[#161618] transition-all duration-300"
                                        style={{ width: `${Math.max(4, m.percent)}%` }}
                                      />
                                    </div>
                                  )}
                                  {m.status === 'failed' && m.error && (
                                    <div className="mt-1 flex items-center justify-between gap-2 text-[11px] text-[#dc2626]">
                                      <span className="truncate">{m.error}</span>
                                      <button
                                        type="button"
                                        onClick={() => handleRetryMediaTranscribe(m.media_path)}
                                        className="shrink-0 cursor-pointer underline"
                                      >
                                        重试
                                      </button>
                                    </div>
                                  )}
                                </div>
                              ))}
                            </div>
                          </div>
                        )}

                        {loadingPool ? (
                          <div className="flex items-center gap-2 rounded-xl border border-black/[0.06] bg-[#f8f8f9] px-3.5 py-3 text-[12.5px] text-[#71717a]">
                            <Loader2 className="size-3.5 animate-spin" />
                            正在读取本场直播母料池状态…
                          </div>
                        ) : currentPool ? (
                          <div className="rounded-xl border border-[#16a34a]/20 bg-[#f0fdf4]/70 px-4 py-3">
                            <div className="flex items-center justify-between gap-2">
                              <span className="text-[13px] font-semibold text-[#166534]">
                                已拆出 {currentPool.topics.length} 个独立原始母料
                              </span>
                              <button
                                type="button"
                                onClick={() => handleStartAnalyze(true)}
                                className="flex cursor-pointer items-center gap-1 rounded-full px-2 py-0.5 text-[11.5px] font-medium text-[#15803d] hover:bg-[#dcfce7]"
                              >
                                <RefreshCw className="size-3" />
                                重新分析
                              </button>
                            </div>
                            <p className="mt-1 text-[12px] leading-relaxed text-[#166534]/80">
                              母料已存盘复用，可直接进入审查母料并生成第一版文案；进面板看稿后可随时挑选新角度继续二创。
                            </p>
                          </div>
                        ) : (
                          <div className="rounded-xl border border-black/[0.07] bg-[#f8f8f9] px-4 py-3 text-[12px] leading-relaxed text-[#52525b]">
                            <p className="font-medium text-[#141416]">AI 先拆真实母料，审查后再生成第一版文案</p>
                            <p className="mt-1 text-[#71717a]">
                              AI 会通读整场直播，按真实干货自动拆解独立母料（不硬凑条数、结果永久存盘）；先勾选生成第一版文案，进入面板后可随时针对好母题挑选不同角度持续二创。
                            </p>
                          </div>
                        )}

                        {selectedTranscriptObj &&
                          (selectedTranscriptObj.can_delete_media ||
                            selectedTranscriptObj.can_delete_transcript ||
                            (selectedTranscriptObj.linked_run_count ?? 0) > 0) && (
                            <div className="rounded-xl border border-black/[0.07] bg-[#fafafa] px-3.5 py-2.5 text-[11.5px] text-[#71717a]">
                              <div className="flex flex-wrap items-center justify-between gap-2">
                                <span>
                                  {(selectedTranscriptObj.linked_run_count ?? 0) > 0
                                    ? `已关联 ${selectedTranscriptObj.linked_run_count} 篇文案，文字稿受保护不乱删`
                                    : selectedTranscriptObj.is_managed
                                      ? '本地已归档文字稿，可按需手动清理'
                                      : '历史外部目录文字稿（受保护只读）'}
                                </span>
                                <div className="flex flex-wrap items-center gap-1.5">
                                  {selectedTranscriptObj.can_delete_media &&
                                    (cleanupConfirmMode === 'media_only' ? (
                                      <span className="flex items-center gap-1.5">
                                        <button
                                          type="button"
                                          disabled={cleaningBusy}
                                          onClick={() => handleCleanupSelected('media_only')}
                                          className="cursor-pointer rounded-full bg-[#dc2626] px-2.5 py-0.5 text-[11px] font-medium text-white hover:bg-[#b91c1c] disabled:opacity-50"
                                        >
                                          {cleaningBusy ? '清理中…' : '确认删源视频'}
                                        </button>
                                        <button
                                          type="button"
                                          onClick={() => setCleanupConfirmMode(null)}
                                          className="cursor-pointer rounded-full px-2 py-0.5 text-[11px] text-[#52525b] hover:bg-black/[0.06]"
                                        >
                                          取消
                                        </button>
                                      </span>
                                    ) : (
                                      <button
                                        type="button"
                                        onClick={() => setCleanupConfirmMode('media_only')}
                                        className="flex cursor-pointer items-center gap-1 rounded-full border border-black/[0.1] bg-white px-2.5 py-0.5 text-[11px] font-medium text-[#52525b] hover:border-[#dc2626]/40 hover:text-[#dc2626]"
                                      >
                                        <Trash2 className="size-3" />
                                        清理源视频
                                        {selectedTranscriptObj.source_media_size_bytes
                                          ? ` (${(selectedTranscriptObj.source_media_size_bytes / 1024 ** 3).toFixed(2)} GB)`
                                          : ''}
                                      </button>
                                    ))}
                                  {selectedTranscriptObj.can_delete_transcript &&
                                    (cleanupConfirmMode === 'transcript_and_pool' ? (
                                      <span className="flex items-center gap-1.5">
                                        <button
                                          type="button"
                                          disabled={cleaningBusy}
                                          onClick={() => handleCleanupSelected('transcript_and_pool')}
                                          className="cursor-pointer rounded-full bg-[#dc2626] px-2.5 py-0.5 text-[11px] font-medium text-white hover:bg-[#b91c1c] disabled:opacity-50"
                                        >
                                          {cleaningBusy ? '清理中…' : '确认删文字稿'}
                                        </button>
                                        <button
                                          type="button"
                                          onClick={() => setCleanupConfirmMode(null)}
                                          className="cursor-pointer rounded-full px-2 py-0.5 text-[11px] text-[#52525b] hover:bg-black/[0.06]"
                                        >
                                          取消
                                        </button>
                                      </span>
                                    ) : (
                                      <button
                                        type="button"
                                        onClick={() => setCleanupConfirmMode('transcript_and_pool')}
                                        className="flex cursor-pointer items-center gap-1 rounded-full border border-black/[0.1] bg-white px-2.5 py-0.5 text-[11px] font-medium text-[#52525b] hover:border-[#dc2626]/40 hover:text-[#dc2626]"
                                      >
                                        <Trash2 className="size-3" />
                                        清理文字稿
                                      </button>
                                    ))}
                                </div>
                              </div>
                            </div>
                          )}
                      </div>

                      <div className="mt-6 flex items-center justify-end gap-2">
                        <button
                          type="button"
                          onClick={() => setCreateOpen(false)}
                          className="h-9 cursor-pointer rounded-full px-4 text-[13px] font-medium text-[#52525b] hover:bg-[#f2f2f4]"
                        >
                          取消
                        </button>
                        {currentPool ? (
                          <button
                            type="button"
                            onClick={handleEnterCachedPool}
                            className="flex h-9 cursor-pointer items-center gap-1.5 rounded-full bg-[#161618] px-5 text-[13px] font-medium text-white hover:bg-[#2c2c30]"
                          >
                            挑选母料（{currentPool.topics.length} 个）
                            <ChevronRight className="size-3.5" />
                          </button>
                        ) : (
                          <button
                            type="button"
                            disabled={!selectedTranscript || loadingPool}
                            onClick={() => handleStartAnalyze(false)}
                            className="flex h-9 cursor-pointer items-center gap-1.5 rounded-full bg-[#161618] px-5 text-[13px] font-medium text-white hover:bg-[#2c2c30] disabled:opacity-45"
                          >
                            <Sparkles className="size-3.5" />
                            AI 分析原始母料
                          </button>
                        )}
                      </div>
                    </>
                  ) : (
                    <>
                      <div className="mt-4 space-y-3.5">
                        <div>
                          <label className="mb-1 block text-[12px] font-medium text-[#52525b]">直播场次名称</label>
                          <input
                            value={importName}
                            onChange={(e) => setImportName(e.target.value)}
                            placeholder="如：12月保研专场_机械跨保"
                            className="h-9 w-full rounded-xl border border-black/[0.1] bg-[#f8f8f9] px-3 text-[13px] text-[#141416] outline-none focus:border-[#161618] focus:bg-white"
                          />
                        </div>

                        <div>
                          <label className="mb-1 block text-[12px] font-medium text-[#52525b]">
                            上传直播文字稿或录屏音视频（支持 .txt/.srt/.md 与 .mp4/.mov/.m4a/.mp3 自动离线转录）
                          </label>
                          <label className="flex cursor-pointer items-center justify-between rounded-xl border border-dashed border-black/[0.18] bg-[#f8f8f9] px-3.5 py-2.5 text-[12.5px] text-[#52525b] transition hover:border-[#161618] hover:bg-white">
                            <span className="flex items-center gap-2 truncate">
                              <Upload className="size-4 shrink-0 text-[#71717a]" />
                              {importFile ? importFile.name : '点击选择本地文字稿、SRT 或直播视频/音频文件…'}
                            </span>
                            {importFile && (
                              <span className="ml-2 shrink-0 font-mono text-[11px] text-[#71717a]">
                                {importFile.size >= 1024 * 1024
                                  ? `${(importFile.size / (1024 * 1024)).toFixed(1)} MB`
                                  : `${(importFile.size / 1024).toFixed(1)} KB`}
                              </span>
                            )}
                            <input
                              type="file"
                              accept=".txt,.srt,.md,.vtt,.mp4,.mov,.mkv,.m4a,.mp3,.wav,.aac,.flac,.webm,text/plain,video/*,audio/*"
                              className="hidden"
                              onChange={(e) => {
                                const f = e.target.files?.[0] || null
                                setModalError(null)
                                if (f) {
                                  const m = f.name.toLowerCase().match(/\.[^.]+$/)
                                  const ext = m ? m[0] : ''
                                  if (ext && !ALLOWED_IMPORT_EXTS.has(ext)) {
                                    setImportFile(null)
                                    setModalError(
                                      `暂不支持 ${ext} 格式文件，请选择 .txt/.srt/.md/.vtt 文字稿或 .mp4/.mov/.m4a/.mp3 音视频`
                                    )
                                    e.target.value = ''
                                    return
                                  }
                                }
                                setImportFile(f)
                                if (f && !importName.trim()) {
                                  setImportName(f.name.replace(/\.[^.]+$/, ''))
                                }
                              }}
                            />
                          </label>
                        </div>

                        <div>
                          <label className="mb-1 block text-[12px] font-medium text-[#52525b]">或直接粘贴直播逐字稿</label>
                          <textarea
                            rows={5}
                            value={importText}
                            onChange={(e) => setImportText(e.target.value)}
                            placeholder="粘贴完整直播文字记录（自动清洗 SRT 时间戳与空行）…"
                            className="w-full resize-none rounded-xl border border-black/[0.1] bg-[#f8f8f9] p-3 text-[12.5px] leading-relaxed text-[#141416] outline-none focus:border-[#161618] focus:bg-white"
                          />
                        </div>
                      </div>

                      <div className="mt-5 flex items-center justify-end gap-2">
                        <button
                          type="button"
                          onClick={() => setCreateTab('select')}
                          className="h-9 cursor-pointer rounded-full px-4 text-[13px] font-medium text-[#52525b] hover:bg-[#f2f2f4]"
                        >
                          返回选择
                        </button>
                        <button
                          type="button"
                          disabled={importingLive}
                          onClick={handleImportTranscript}
                          className="flex h-9 cursor-pointer items-center gap-1.5 rounded-full bg-[#161618] px-5 text-[13px] font-medium text-white hover:bg-[#2c2c30] disabled:opacity-45"
                        >
                          {importingLive && <Loader2 className="size-3.5 animate-spin" />}
                          保存并选用该直播
                        </button>
                      </div>
                    </>
                  )}
                </>
              )}

              {/* STEP 1.5 & STEP 2 UNIFIED: Live Streaming Progress + Mother-Topic Pool Selection */}
              {(modalStep === 'analyzing' || (modalStep === 'pick_topics' && currentPool)) && (
                <div className="mt-4">
                  {/* Live Progress Bar Banner (while streaming) OR Completed Pool Header */}
                  {modalStep === 'analyzing' ? (
                    analyzeError ? (
                      <div className="rounded-2xl border border-[#dc2626]/20 bg-[#fef2f2] p-4">
                        <div className="flex items-start gap-2.5 text-[#991b1b]">
                          <AlertCircle className="mt-0.5 size-4 shrink-0" />
                          <div>
                            <p className="text-[13.5px] font-semibold">直播母料分析未完成</p>
                            <p className="mt-1 text-[12.5px] leading-relaxed text-[#b91c1c]">{analyzeError}</p>
                          </div>
                        </div>
                        <div className="mt-3 flex justify-end gap-2">
                          <button
                            type="button"
                            onClick={() => {
                              setAnalyzeError(null)
                              setModalStep('pick_live')
                            }}
                            className="h-8 cursor-pointer rounded-full px-3.5 text-[12.5px] font-medium text-[#52525b] hover:bg-white/80"
                          >
                            返回选择
                          </button>
                          <button
                            type="button"
                            onClick={() => handleStartAnalyze(true)}
                            className="h-8 cursor-pointer rounded-full bg-[#161618] px-4 text-[12.5px] font-medium text-white hover:bg-[#2c2c30]"
                          >
                            重试分析
                          </button>
                        </div>
                      </div>
                    ) : (
                      (() => {
                        const rawPct = analyzeJob?.progress_pct ?? 8
                        // Gentle real-time floor while waiting for Gemini's first token so progress never feels frozen
                        const visualPct = Math.min(96, Math.max(rawPct, Math.min(26, 8 + Math.floor(analyzeElapsed * 1.1))))
                        const elapsedDisplay = Math.max(analyzeElapsed, Math.floor(analyzeJob?.elapsed_sec || 0))
                        return (
                          <div className="rounded-2xl border border-black/[0.07] bg-[#f6f6f8] px-4 py-3.5">
                            <div className="flex items-center justify-between gap-3 text-[12.5px]">
                              <div className="flex min-w-0 items-center gap-2 font-medium text-[#141416]">
                                <Loader2 className="size-3.5 shrink-0 animate-spin text-[#161618]" />
                                <span className="truncate">
                                  {analyzeJob?.progress_label || 'Gemini 正在全文通读整场直播…'}
                                </span>
                              </div>
                              <div className="flex shrink-0 items-center gap-2.5 font-mono text-[11.5px] text-[#52525b]">
                                <span>已耗时 {elapsedDisplay}s</span>
                                <span className="font-semibold text-[#141416]">{visualPct}%</span>
                              </div>
                            </div>
                            <div className="mt-2.5 h-1.5 w-full overflow-hidden rounded-full bg-black/[0.08]">
                              <div
                                className="h-full rounded-full bg-[#161618] transition-all duration-300 ease-out"
                                style={{ width: `${visualPct}%` }}
                              />
                            </div>
                            <div className="mt-2 flex items-center justify-between text-[11px] text-[#71717a]">
                              <span>
                                {liveTopics.length > 0
                                  ? `已实时摆出 ${liveTopics.length} 个母料，边出边看即可提前勾选`
                                  : 'Gemini 正在通读整场直播，拆出第 1 个母料后会立刻显示在下方…'}
                              </span>
                              <span>自动存盘 · 下次秒开</span>
                            </div>
                          </div>
                        )
                      })()
                    )
                  ) : (
                    currentPool && (
                      <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl bg-[#f6f6f8] px-3.5 py-2.5 text-[12px]">
                        <div className="flex items-center gap-2 text-[#52525b]">
                          <span className="font-medium text-[#141416]">{currentPool.live_name}</span>
                          <span>·</span>
                          <span>共拆出 {currentPool.topics.length} 个独立原始母料</span>
                          {currentPool.est_cost_cny > 0 && (
                            <span className="hidden text-[#9a9aa2] sm:inline">
                              （分析费 ¥{currentPool.est_cost_cny.toFixed(3)}）
                            </span>
                          )}
                        </div>
                        <div className="flex items-center gap-1.5">
                          <button
                            type="button"
                            onClick={() => selectAllTopics(true)}
                            className="cursor-pointer rounded-full px-2.5 py-0.5 font-medium text-[#52525b] hover:bg-white hover:text-[#141416]"
                          >
                            全选
                          </button>
                          <button
                            type="button"
                            onClick={() => selectAllTopics(false)}
                            className="cursor-pointer rounded-full px-2.5 py-0.5 font-medium text-[#52525b] hover:bg-white hover:text-[#141416]"
                          >
                            清空
                          </button>
                          <button
                            type="button"
                            onClick={() => handleStartAnalyze(true)}
                            className="flex cursor-pointer items-center gap-1 rounded-full px-2.5 py-0.5 font-medium text-[#71717a] hover:bg-white hover:text-[#141416]"
                          >
                            <RefreshCw className="size-3" />
                            重新分析
                          </button>
                        </div>
                      </div>
                    )
                  )}

                  {/* Live-Streamed / Completed Mother-Topic Cards */}
                  <div className="mt-3 max-h-[50vh] space-y-2.5 overflow-y-auto pr-1">
                    {displayedTopics.map((t, idx) => {
                      const sel = topicSelections[t.topic_id] || { checked: false, count: 1 }
                      const evOpen = expandedEvidenceId === t.topic_id
                      const genCount = t.generated_count ?? 0
                      return (
                        <motion.div
                          key={t.topic_id}
                          initial={{ opacity: 0, y: 8 }}
                          animate={{ opacity: 1, y: 0 }}
                          transition={{ duration: 0.2 }}
                          className={`rounded-2xl border p-3.5 transition ${
                            sel.checked
                              ? 'border-[#161618]/35 bg-[#fafafb] shadow-[0_2px_10px_-6px_rgba(0,0,0,0.12)]'
                              : 'border-black/[0.08] bg-white hover:border-black/[0.16]'
                          }`}
                        >
                          <div className="flex items-start gap-3">
                            {/* Checkbox */}
                            <button
                              type="button"
                              onClick={() => toggleTopicChecked(t.topic_id)}
                              aria-label={`勾选母料 ${t.title_line1}`}
                              className={`mt-0.5 flex size-5 shrink-0 cursor-pointer items-center justify-center rounded-md border transition ${
                                sel.checked
                                  ? 'border-[#161618] bg-[#161618] text-white'
                                  : 'border-black/20 bg-white hover:border-[#161618]'
                              }`}
                            >
                              {sel.checked && <Check className="size-3.5 stroke-[2.5]" />}
                            </button>

                            {/* Topic Body */}
                            <div
                              className="min-w-0 flex-1 cursor-pointer"
                              onClick={() => toggleTopicChecked(t.topic_id)}
                            >
                              <div className="flex flex-wrap items-center gap-1.5">
                                <span className="font-mono text-[11px] font-semibold text-[#9a9aa2]">
                                  {String(idx + 1).padStart(2, '0')}
                                </span>
                                <span className="text-[13.5px] font-semibold text-[#141416]">
                                  {t.topic_name || `${t.title_line1}${t.title_line2 ? ` · ${t.title_line2}` : ''}`}
                                </span>
                                {t.audience && (
                                  <span className="rounded-full bg-[#efeff2] px-2 py-0.5 text-[10.5px] font-medium text-[#52525b]">
                                    {t.audience}
                                  </span>
                                )}
                                {genCount > 0 && (
                                  <span
                                    title={(t.generated_titles || []).join('\n')}
                                    className="rounded-full bg-[#fef3c7] px-2 py-0.5 text-[10.5px] font-medium text-[#92400e]"
                                  >
                                    已产出 {genCount} 条
                                  </span>
                                )}
                              </div>

                              {(t.evidence_summary || t.hook) && (
                                <p className="mt-1 text-[12px] leading-relaxed text-[#52525b]">
                                  {t.evidence_summary || t.hook}
                                </p>
                              )}

                              {t.core_points && t.core_points.length > 0 && (
                                <div className="mt-1.5 flex flex-wrap gap-x-3 gap-y-1 text-[11.5px] text-[#71717a]">
                                  {t.core_points.slice(0, 3).map((pt, pi) => (
                                    <span key={pi} className="inline-flex items-center gap-1">
                                      <span className="size-1 rounded-full bg-[#a1a1aa]" />
                                      {pt}
                                    </span>
                                  ))}
                                </div>
                              )}
                            </div>
                          </div>

                          {/* Per-Topic Independent Duration Switcher + Animated Capacity Tip */}
                          <AnimatePresence initial={false}>
                            {!mergeTopicsMode && sel.checked && modalStep === 'pick_topics' && (
                              <motion.div
                                initial={{ opacity: 0, height: 0, marginTop: 0 }}
                                animate={{ opacity: 1, height: 'auto', marginTop: 10 }}
                                exit={{ opacity: 0, height: 0, marginTop: 0 }}
                                transition={{ duration: 0.18, ease: [0.22, 1, 0.36, 1] }}
                                className="overflow-hidden pl-8"
                                onClick={(e) => e.stopPropagation()}
                              >
                                <div className="flex flex-wrap items-center gap-2">
                                  <span className="text-[11px] font-medium text-[#71717a]">本条时长</span>
                                  <div className="relative inline-flex items-center gap-0.5 rounded-full border border-black/[0.08] bg-[#f4f4f6] p-0.5 text-[11px]">
                                    {(
                                      [
                                        { id: 'short', label: '短 ~75s' },
                                        { id: 'medium', label: '中 2–3分' },
                                        { id: 'long', label: '长 4–6分' },
                                      ] as const
                                    ).map((opt) => {
                                      const active = (sel.tier || 'short') === opt.id
                                      return (
                                        <button
                                          key={opt.id}
                                          type="button"
                                          onClick={() => setTopicTier(t.topic_id, opt.id)}
                                          className={`relative z-10 cursor-pointer rounded-full px-2.5 py-0.5 font-medium transition-colors ${
                                            active ? 'text-white' : 'text-[#52525b] hover:text-[#141416]'
                                          }`}
                                        >
                                          {active && (
                                            <motion.span
                                              layoutId={`topic-tier-pill-${t.topic_id}`}
                                              transition={{ type: 'spring', stiffness: 520, damping: 36 }}
                                              className="absolute inset-0 -z-10 rounded-full bg-[#161618] shadow-xs"
                                            />
                                          )}
                                          {opt.label}
                                        </button>
                                      )
                                    })}
                                  </div>
                                </div>

                                <AnimatePresence mode="wait">
                                  {(sel.tier || 'short') !== 'short' && perTopicCapacity[t.topic_id] && (
                                    <motion.div
                                      key={`${t.topic_id}-${sel.tier}-${perTopicCapacity[t.topic_id].status}`}
                                      initial={{ opacity: 0, y: -4, scale: 0.985 }}
                                      animate={{ opacity: 1, y: 0, scale: 1 }}
                                      exit={{ opacity: 0, y: -4, scale: 0.985 }}
                                      transition={{ duration: 0.18, ease: [0.22, 1, 0.36, 1] }}
                                      className={`mt-2 flex flex-wrap items-center justify-between gap-2 rounded-xl px-2.5 py-1.5 text-[11.5px] ${
                                        perTopicCapacity[t.topic_id].status === 'sufficient'
                                          ? 'border border-emerald-200/70 bg-emerald-50/90 text-emerald-800'
                                          : perTopicCapacity[t.topic_id].status === 'tight'
                                            ? 'border border-amber-200/80 bg-amber-50/90 text-amber-900'
                                            : 'border border-red-200/80 bg-red-50/90 text-red-700'
                                      }`}
                                    >
                                      <span className="flex min-w-0 items-center gap-1.5">
                                        <span className="relative flex size-2 shrink-0">
                                          {perTopicCapacity[t.topic_id].status !== 'sufficient' && (
                                            <span
                                              className={`absolute inline-flex h-full w-full animate-ping rounded-full opacity-60 ${
                                                perTopicCapacity[t.topic_id].status === 'tight'
                                                  ? 'bg-amber-500'
                                                  : 'bg-red-500'
                                              }`}
                                            />
                                          )}
                                          <span
                                            className={`relative inline-flex size-2 rounded-full ${
                                              perTopicCapacity[t.topic_id].status === 'sufficient'
                                                ? 'bg-emerald-500'
                                                : perTopicCapacity[t.topic_id].status === 'tight'
                                                  ? 'bg-amber-500'
                                                  : 'bg-red-500'
                                            }`}
                                          />
                                        </span>
                                        <span className="leading-snug">{perTopicCapacity[t.topic_id].message}</span>
                                      </span>
                                      {perTopicCapacity[t.topic_id].status !== 'sufficient' &&
                                        perTopicCapacity[t.topic_id].recommended_tier !== (sel.tier || 'short') && (
                                          <button
                                            type="button"
                                            onClick={() =>
                                              setTopicTier(t.topic_id, perTopicCapacity[t.topic_id].recommended_tier)
                                            }
                                            className="shrink-0 cursor-pointer rounded-full bg-white px-2.5 py-0.5 text-[11px] font-medium text-[#161618] shadow-xs transition hover:scale-[1.02] hover:bg-white"
                                          >
                                            改选{perTopicCapacity[t.topic_id].recommended_label}
                                          </button>
                                        )}
                                    </motion.div>
                                  )}
                                </AnimatePresence>
                              </motion.div>
                            )}
                          </AnimatePresence>

                          {/* Expandable verbatim transcript evidence */}
                          {t.evidence_preview && (
                            <div className="mt-2 pl-8">
                              <button
                                type="button"
                                onClick={() => setExpandedEvidenceId(evOpen ? null : t.topic_id)}
                                className="flex cursor-pointer items-center gap-1 text-[11px] font-medium text-[#71717a] hover:text-[#141416]"
                              >
                                <ChevronDown
                                  className={`size-3 transition-transform ${evOpen ? 'rotate-180' : ''}`}
                                />
                                查看直播原话依据{t.source_line_count ? `（约 ${t.source_line_count} 行）` : ''}
                              </button>
                              {evOpen && (
                                <div className="mt-1.5 rounded-xl bg-[#f3f3f5] px-3 py-2 text-[11.5px] leading-relaxed text-[#52525b]">
                                  “{t.evidence_preview}”
                                </div>
                              )}
                            </div>
                          )}
                        </motion.div>
                      )
                    })}

                    {/* Streaming Skeleton Placeholders while still analyzing */}
                    {modalStep === 'analyzing' && !analyzeError && (
                      <>
                        {Array.from({ length: displayedTopics.length === 0 ? 2 : 1 }).map((_, si) => (
                          <div
                            key={`skel-${si}`}
                            className="animate-pulse rounded-2xl border border-dashed border-black/[0.08] bg-[#fafafa] p-3.5"
                          >
                            <div className="flex items-start gap-3">
                              <div className="mt-0.5 size-5 rounded-md bg-black/[0.07]" />
                              <div className="flex-1 space-y-2">
                                <div className="h-3.5 w-3/5 rounded bg-black/[0.08]" />
                                <div className="h-3 w-11/12 rounded bg-black/[0.05]" />
                                <div className="h-2.5 w-2/3 rounded bg-black/[0.04]" />
                              </div>
                              <div className="h-7 w-24 rounded-lg bg-black/[0.06]" />
                            </div>
                          </div>
                        ))}
                      </>
                    )}
                  </div>

                  {/* Multi-Mother Merge Bar (separate topics pick their own duration right on each card) */}
                  <AnimatePresence initial={false}>
                    {selectedSummary.motherCount >= 2 && (
                      <motion.div
                        initial={{ opacity: 0, height: 0, marginTop: 0 }}
                        animate={{ opacity: 1, height: 'auto', marginTop: 12 }}
                        exit={{ opacity: 0, height: 0, marginTop: 0 }}
                        transition={{ duration: 0.18, ease: [0.22, 1, 0.36, 1] }}
                        className="overflow-hidden"
                      >
                        <div className="space-y-2.5 rounded-2xl border border-black/[0.07] bg-[#f8f8fa] px-4 py-3">
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <label className="flex cursor-pointer items-center gap-2 text-[12px] font-medium text-[#141416]">
                              <input
                                type="checkbox"
                                checked={mergeTopicsMode}
                                onChange={(e) => setMergeTopicsMode(e.target.checked)}
                                className="size-3.5 accent-[#161618]"
                              />
                              <span>合并已选 {selectedSummary.motherCount} 个母料写 1 篇深度专题</span>
                            </label>

                            <AnimatePresence>
                              {mergeTopicsMode && (
                                <motion.div
                                  initial={{ opacity: 0, x: 8 }}
                                  animate={{ opacity: 1, x: 0 }}
                                  exit={{ opacity: 0, x: 8 }}
                                  transition={{ duration: 0.16 }}
                                  className="flex items-center gap-2"
                                >
                                  <span className="text-[11.5px] text-[#52525b]">合写时长</span>
                                  <div className="relative inline-flex items-center gap-0.5 rounded-full border border-black/[0.08] bg-white p-0.5 text-[11.5px]">
                                    {(
                                      [
                                        { id: 'short', label: '短片 ~75s' },
                                        { id: 'medium', label: '中视频 2–3分' },
                                        { id: 'long', label: '长口播 4–6分' },
                                      ] as const
                                    ).map((opt) => {
                                      const active = selectedTier === opt.id
                                      return (
                                        <button
                                          key={opt.id}
                                          type="button"
                                          onClick={() => setSelectedTier(opt.id)}
                                          className={`relative z-10 cursor-pointer rounded-full px-2.5 py-0.5 font-medium transition-colors ${
                                            active ? 'text-white' : 'text-[#52525b] hover:text-[#141416]'
                                          }`}
                                        >
                                          {active && (
                                            <motion.span
                                              layoutId="merged-tier-pill"
                                              transition={{ type: 'spring', stiffness: 520, damping: 36 }}
                                              className="absolute inset-0 -z-10 rounded-full bg-[#161618]"
                                            />
                                          )}
                                          {opt.label}
                                        </button>
                                      )
                                    })}
                                  </div>
                                </motion.div>
                              )}
                            </AnimatePresence>
                          </div>

                          <AnimatePresence mode="wait">
                            {mergeTopicsMode && capacityCheck && (
                              <motion.div
                                key={`merged-${selectedTier}-${capacityCheck.status}-${capacityCheck.evidence_chars}`}
                                initial={{ opacity: 0, y: -4, scale: 0.985 }}
                                animate={{ opacity: 1, y: 0, scale: 1 }}
                                exit={{ opacity: 0, y: -4, scale: 0.985 }}
                                transition={{ duration: 0.18, ease: [0.22, 1, 0.36, 1] }}
                                className={`flex flex-wrap items-center justify-between gap-2 rounded-xl px-3 py-2 text-[11.5px] ${
                                  capacityCheck.status === 'sufficient'
                                    ? 'border border-emerald-200/70 bg-emerald-50 text-emerald-800'
                                    : capacityCheck.status === 'tight'
                                      ? 'border border-amber-200/80 bg-amber-50 text-amber-900'
                                      : 'border border-red-200/80 bg-red-50 text-red-700'
                                }`}
                              >
                                <span className="flex min-w-0 items-center gap-1.5">
                                  <span className="relative flex size-2 shrink-0">
                                    {capacityCheck.status !== 'sufficient' && (
                                      <span
                                        className={`absolute inline-flex h-full w-full animate-ping rounded-full opacity-60 ${
                                          capacityCheck.status === 'tight' ? 'bg-amber-500' : 'bg-red-500'
                                        }`}
                                      />
                                    )}
                                    <span
                                      className={`relative inline-flex size-2 rounded-full ${
                                        capacityCheck.status === 'sufficient'
                                          ? 'bg-emerald-500'
                                          : capacityCheck.status === 'tight'
                                            ? 'bg-amber-500'
                                            : 'bg-red-500'
                                      }`}
                                    />
                                  </span>
                                  <span>
                                    <strong className="font-semibold">
                                      合并母料（
                                      {selectedTopicsList
                                        .slice(0, 5)
                                        .map((t) => topicDisplayNumMap[t.topic_id] || t.topic_id)
                                        .join('、')}
                                      {selectedTopicsList.length > 5 ? '…' : ''}）：
                                    </strong>
                                    {capacityCheck.message}
                                  </span>
                                </span>
                                {capacityCheck.status !== 'sufficient' &&
                                  capacityCheck.recommended_tier !== selectedTier && (
                                    <button
                                      type="button"
                                      onClick={() => setSelectedTier(capacityCheck.recommended_tier)}
                                      className="shrink-0 cursor-pointer rounded-full bg-white px-2.5 py-0.5 font-medium text-[#161618] shadow-xs hover:scale-[1.02]"
                                    >
                                      改选{capacityCheck.recommended_label}
                                    </button>
                                  )}
                              </motion.div>
                            )}
                          </AnimatePresence>
                        </div>
                      </motion.div>
                    )}
                  </AnimatePresence>

                  {/* Sticky Modal Footer */}
                  {modalError && (
                    <div className="mt-3 flex items-start justify-between gap-2 rounded-xl border border-red-200 bg-red-50 px-3.5 py-2 text-[12px] text-red-700">
                      <div className="flex items-start gap-2">
                        <AlertCircle className="mt-0.5 size-3.5 shrink-0" />
                        <span>{modalError}</span>
                      </div>
                      <button
                        type="button"
                        onClick={() => setModalError(null)}
                        className="shrink-0 cursor-pointer text-red-500 hover:text-red-700"
                      >
                        <X className="size-3.5" />
                      </button>
                    </div>
                  )}
                  <div className="mt-4 flex flex-wrap items-center justify-between gap-3 border-t border-black/[0.06] pt-4">
                    <div className="text-[12.5px] text-[#52525b]">
                      {mergeTopicsMode && selectedSummary.motherCount >= 2 ? (
                        <>
                          合并 <span className="font-semibold text-[#141416]">{selectedSummary.motherCount}</span> 个母料 → 生成{' '}
                          <span className="font-semibold text-[#141416]">
                            1 篇{selectedTier === 'long' ? '长口播' : selectedTier === 'medium' ? '中视频' : '短片'}专题
                          </span>
                        </>
                      ) : (
                        <>
                          已选 <span className="font-semibold text-[#141416]">{selectedSummary.motherCount}</span> 个母料
                          {selectedSummary.motherCount > 0 && (
                            <span className="ml-1.5 text-[11.5px] text-[#71717a]">
                              （
                              {[
                                selectedTierCounts.short > 0 ? `${selectedTierCounts.short} 短片` : '',
                                selectedTierCounts.medium > 0 ? `${selectedTierCounts.medium} 中视频` : '',
                                selectedTierCounts.long > 0 ? `${selectedTierCounts.long} 长口播` : '',
                              ]
                                .filter(Boolean)
                                .join(' · ')}
                              ）
                            </span>
                          )}
                        </>
                      )}
                    </div>
                    <div className="flex items-center gap-2">
                      <button
                        type="button"
                        onClick={() => setCreateOpen(false)}
                        className="h-9 cursor-pointer rounded-full px-4 text-[13px] font-medium text-[#52525b] hover:bg-[#f2f2f4]"
                      >
                        取消
                      </button>
                      <button
                        type="button"
                        disabled={modalStep === 'analyzing' || submittingBatch || selectedSummary.motherCount === 0}
                        onClick={handleCreateBatchFromPool}
                        className="flex h-9 cursor-pointer items-center gap-1.5 rounded-full bg-[#161618] px-5 text-[13px] font-medium text-white hover:bg-[#2c2c30] disabled:opacity-45"
                      >
                        {(modalStep === 'analyzing' || submittingBatch) && <Loader2 className="size-3.5 animate-spin" />}
                        {modalStep === 'analyzing'
                          ? `拆解中（已出 ${liveTopics.length} 个）`
                          : mergeTopicsMode && selectedSummary.motherCount >= 2
                            ? `合并生成 1 篇专题稿`
                            : `生成第一版文案（${selectedSummary.motherCount} 篇）`}
                      </button>
                    </div>
                  </div>
                </div>
              )}
            </motion.div>
          </motion.div>
        )}
      </AnimatePresence>

      {/* Derivative / Up to 10x Multi-Creation Modal from Main Panel */}
      <DerivativeModal
        open={Boolean(derivTarget)}
        runId={derivTarget?.run_id || ''}
        title={
          derivTarget
            ? `${derivTarget.mother_title || derivTarget.title_line1}`
            : ''
        }
        liveName={derivTarget?.live_name || ''}
        existingCount={derivTarget?.mother_existing_count || 1}
        onClose={() => setDerivTarget(null)}
        onSubmitted={(n) => {
          flash(`已开始基于该母题创作 ${n} 篇不同角度衍生文案，完成后将自动出现在待审文案中`)
          onRefresh()
        }}
      />
    </div>
  )
}
