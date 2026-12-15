import { useEffect, useMemo, useRef, useState } from 'react'
import {
  AlertCircle,
  ArrowLeft,
  Check,
  ChevronLeft,
  ChevronRight,
  Copy,
  Download,
  FolderOpen,
  Headphones,
  Loader2,
  MessageSquarePlus,
  PenLine,
  RotateCcw,
  Send,
  SlidersHorizontal,
  Trash2,
  Type,
  Volume2,
  VolumeX,
  X,
} from 'lucide-react'
import { AnimatePresence, motion, useReducedMotion } from 'motion/react'
import { ApiError, api } from '../api'
import type {
  AudioMixSettings,
  BrollCategory,
  BrollItem,
  LocateResult,
  ReworkItem,
  ReworkPlan,
  RunDetail,
  SubtitleStyle,
  TextEditScope,
} from '../types'

interface Props {
  detail: RunDetail
  siblingIds: string[]
  nextPendingVideoId?: string | null
  onBack: () => void
  onOpenSettings?: (providerId?: string) => void
  onSwitchRun: (runId: string) => void
  onSwitchVersion: (ver: string) => void
  onUpdated: () => void
}

function humanizeAudioHint(raw: string): { label: string; paraIdx: number | null } {
  const pm = raw.match(/para_0*(\d+)/i)
  const paraIdx = pm ? Number(pm[1]) : null
  const prefix = paraIdx ? `第 ${paraIdx} 段：` : ''
  if (/low=/i.test(raw) || /rms/i.test(raw) || /偏轻|偏弱|低频/.test(raw)) {
    return { label: `${prefix}声音低频略轻，建议点此试听确认`, paraIdx }
  }
  if (/clip|peak|爆音|削波/i.test(raw)) {
    return { label: `${prefix}音量峰值偏高，建议点此试听确认`, paraIdx }
  }
  if (/pace|speed|语速|偏快|偏慢/i.test(raw)) {
    return { label: `${prefix}语速节奏略有波动，建议试听确认`, paraIdx }
  }
  if (/pause|silence|停顿/i.test(raw)) {
    return { label: `${prefix}句间停顿略长，建议试听确认`, paraIdx }
  }
  const clean = raw.replace(/\bpara_0*(\d+)\s*[:：]?\s*/i, '')
  return { label: `${prefix}${clean}`, paraIdx }
}

function fmtTime(sec: number): string {
  const s = Math.max(0, Math.floor(sec))
  const m = Math.floor(s / 60)
  const r = s % 60
  return `${String(m).padStart(2, '0')}:${String(r).padStart(2, '0')}`
}

export function VideoReviewPage({
  detail,
  siblingIds,
  nextPendingVideoId,
  onBack,
  onOpenSettings,
  onSwitchRun,
  onSwitchVersion,
  onUpdated,
}: Props) {
  const [continuingAudio, setContinuingAudio] = useState(false)
  const [rerollingParaIdx, setRerollingParaIdx] = useState<number | null>(null)
  const [preflightBlock, setPreflightBlock] = useState<{ message: string; providerId?: string } | null>(null)
  const isAudioReviewPending = detail.review_status === 'audio_review_pending'

  const chapterJumps = useMemo(() => {
    const chs = detail.script?.chapters || []
    const segTimings = detail.subtitles_aligned?.seg_timings || {}
    const paras = detail.script?.paragraphs || []
    const paraMap = new Map(paras.map((p) => [p.para_id, p.seg_ids || []]))
    return chs
      .map((ch) => {
        const sids: string[] = []
        for (const pid of ch.para_ids || []) {
          sids.push(...(paraMap.get(pid) || []))
        }
        const firstSid = sids.find((sid) => segTimings[sid])
        if (!firstSid) return null
        return {
          chapter_id: ch.chapter_id,
          label: ch.label,
          title: ch.title || ch.label,
          start: segTimings[firstSid].start,
        }
      })
      .filter((x): x is { chapter_id: string; label: string; title: string; start: number } => Boolean(x))
  }, [detail.script?.chapters, detail.script?.paragraphs, detail.subtitles_aligned?.seg_timings])

  const handleConfirmAudioContinue = async () => {
    setContinuingAudio(true)
    try {
      await api.confirmAudioContinue(detail.run_id)
      flash('配音已确认，后台已开始匹配画面、生成口型与合成成片')
      onUpdated()
    } catch (e) {
      flash(e instanceof Error ? e.message : '继续制作失败')
    } finally {
      setContinuingAudio(false)
    }
  }

  const handleRerollAudioDuringReview = async (paraIdx: number) => {
    setRerollingParaIdx(paraIdx)
    try {
      await api.rerollAudioPara(detail.run_id, { para_idx: paraIdx, speed_tier: 'normal' })
      flash(`第 ${paraIdx} 段已重新配音，可直接回听核对`)
      onUpdated()
    } catch (e) {
      flash(e instanceof Error ? e.message : '重配失败')
    } finally {
      setRerollingParaIdx(null)
    }
  }

  const prefersReduced = useReducedMotion()
  const videoRef = useRef<HTMLVideoElement>(null)
  const audioRef = useRef<HTMLAudioElement>(null)
  const previewBoxRef = useRef<HTMLDivElement>(null)
  const [previewBoxW, setPreviewBoxW] = useState(290)

  // Web Audio real-time dual-track (voice.wav + looping BGM) mixer refs
  const mixVoiceRef = useRef<HTMLAudioElement>(null)
  const mixBgmRef = useRef<HTMLAudioElement>(null)
  const audioCtxRef = useRef<AudioContext | null>(null)
  const voiceGainNodeRef = useRef<GainNode | null>(null)
  const bgmGainNodeRef = useRef<GainNode | null>(null)
  const connectedMediaElsRef = useRef<WeakSet<HTMLMediaElement>>(new WeakSet())

  const versions = detail.versions || []
  const activeVer = detail.active_version || versions[versions.length - 1]?.version || 'v1'
  const latestVer = versions[versions.length - 1]?.version || activeVer
  const isLatestVer = activeVer === latestVer
  const isReadOnlyArchive = detail.is_archived
  const isApproved = detail.review_status === 'approved'
  const isWorking = detail.review_status === 'producing' || detail.review_status === 'reworking'

  const [audioOnly, setAudioOnly] = useState(false)
  const [currentTime, setCurrentTime] = useState(0)
  const [toast, setToast] = useState<string | null>(null)

  // Live subtitle style tuner (position / font / size) on preview canvas
  const initialSubStyle: SubtitleStyle = {
    font: detail.subtitle_style?.font || detail.default_subtitle_style?.font || 'songti_bold',
    font_size: detail.subtitle_style?.font_size ?? detail.default_subtitle_style?.font_size ?? 67,
    center_y: detail.subtitle_style?.center_y ?? detail.default_subtitle_style?.center_y ?? 1495,
  }
  const [styleOpen, setStyleOpen] = useState(false)
  const [styleTab, setStyleTab] = useState<'subtitle' | 'disclaimer'>('subtitle')
  const [subStyle, setSubStyle] = useState<SubtitleStyle>(initialSubStyle)
  const [savingDefaultStyle, setSavingDefaultStyle] = useState(false)
  const [rerenderingStyle, setRerenderingStyle] = useState(false)

  // Live bottom AI disclaimer editor (show/hide + custom 1-3 lines)
  const initDisc = detail.disclaimer || detail.default_disclaimer || {
    enabled: true,
    lines: ['本内容为个人经验分享 不构成录取承诺', '具体政策以各院校官方通知为准', '本视频部分采用AI技术'],
  }
  const [discEnabled, setDiscEnabled] = useState<boolean>(initDisc.enabled)
  const [discText, setDiscText] = useState<string>((initDisc.lines || []).join('\n'))
  const [savingDefaultDisc, setSavingDefaultDisc] = useState(false)
  const [rerenderingDisc, setRerenderingDisc] = useState(false)

  // Live audio mix tuner (voice / BGM volume)
  const initialAudioMix: AudioMixSettings = {
    voice_gain_db: detail.audio_mix?.voice_gain_db ?? detail.default_audio_mix?.voice_gain_db ?? 0.0,
    bgm_gain_db: detail.audio_mix?.bgm_gain_db ?? detail.default_audio_mix?.bgm_gain_db ?? -32.0,
    bgm_muted: detail.audio_mix?.bgm_muted ?? detail.default_audio_mix?.bgm_muted ?? false,
  }
  const [mixOpen, setMixOpen] = useState(false)
  const [audioMix, setAudioMix] = useState<AudioMixSettings>(initialAudioMix)
  const [savingDefaultMix, setSavingDefaultMix] = useState(false)
  const [rerenderingMix, setRerenderingMix] = useState(false)
  const tunerOpen = styleOpen || mixOpen
  const liveMixActive = mixOpen && !audioOnly && Boolean(detail.active_voice_file)

  // Minimal "Modify Here" composer state (strictly localized; NEVER defaults to seg_01)
  const [composerOpen, setComposerOpen] = useState(false)
  const [composerLoc, setComposerLoc] = useState<LocateResult | null>(null)
  const [noteInput, setNoteInput] = useState('')
  const [compiling, setCompiling] = useState(false)
  // In-composer @ phrase/character picker + mandatory scope choice
  const noteInputRef = useRef<HTMLInputElement | null>(null)
  const [atPickerOpen, setAtPickerOpen] = useState(false)
  const [brollPickerOpen, setBrollPickerOpen] = useState(false)
  const [brollPickerCategory, setBrollPickerCategory] = useState<string>('recommended')
  const [brollPickerKind, setBrollPickerKind] = useState<'all' | 'video' | 'photo'>('all')
  const [brollPickerQuery, setBrollPickerQuery] = useState('')
  const [brollPickerLoading, setBrollPickerLoading] = useState(false)
  const [brollCategories, setBrollCategories] = useState<BrollCategory[]>([])
  const [atTriggerIndex, setAtTriggerIndex] = useState<number | null>(null)
  const [charSelStart, setCharSelStart] = useState<number | null>(null)
  const [charSelEnd, setCharSelEnd] = useState<number | null>(null)
  const [isCharDragging, setIsCharDragging] = useState(false)
  const [lockedMention, setLockedMention] = useState<{ text: string; edit_scope: TextEditScope } | null>(null)

  // Consolidated rework draft isolated per (run_id, activeVer)
  const [reworkItems, setReworkItems] = useState<ReworkItem[]>(detail.rework_draft || [])
  const [plan, setPlan] = useState<ReworkPlan | null>(null)
  const [expandedDetailId, setExpandedDetailId] = useState<string | null>(null)
  const [brollChoices, setBrollChoices] = useState<BrollItem[]>([])

  // Confirmations & submit states
  const [submittingRework, setSubmittingRework] = useState(false)
  const [confirmModal, setConfirmModal] = useState<{
    kind: 'unsupported' | 'budget' | 'overflow'
    message: string
    extra?: string
  } | null>(null)
  const [approvingExport, setApprovingExport] = useState(false)
  const [exportDraftConfirmOpen, setExportDraftConfirmOpen] = useState(false)
  const [reopening, setReopening] = useState(false)
  const [hintsOpen, setHintsOpen] = useState(false)

  useEffect(() => {
    if (!exportDraftConfirmOpen && !hintsOpen && !composerOpen) return
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        if (exportDraftConfirmOpen && !approvingExport) setExportDraftConfirmOpen(false)
        else if (hintsOpen) setHintsOpen(false)
        else if (composerOpen && !atPickerOpen) setComposerOpen(false)
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [exportDraftConfirmOpen, approvingExport, hintsOpen, composerOpen, atPickerOpen])

  const draftSyncTimerRef = useRef<number | null>(null)

  useEffect(() => {
    setReworkItems(detail.rework_draft || [])
    setComposerOpen(false)
    setComposerLoc(null)
    setAtPickerOpen(false)
    setBrollPickerOpen(false)
    setBrollPickerCategory('recommended')
    setBrollPickerKind('all')
    setBrollPickerQuery('')
    setAtTriggerIndex(null)
    setCharSelStart(null)
    setCharSelEnd(null)
    setIsCharDragging(false)
    setLockedMention(null)
    setExpandedDetailId(null)
    setConfirmModal(null)
    setCurrentTime(0)
    setSubStyle({
      font: detail.subtitle_style?.font || detail.default_subtitle_style?.font || 'songti_bold',
      font_size: detail.subtitle_style?.font_size ?? detail.default_subtitle_style?.font_size ?? 67,
      center_y: detail.subtitle_style?.center_y ?? detail.default_subtitle_style?.center_y ?? 1495,
    })
    setAudioMix({
      voice_gain_db: detail.audio_mix?.voice_gain_db ?? detail.default_audio_mix?.voice_gain_db ?? 0.0,
      bgm_gain_db: detail.audio_mix?.bgm_gain_db ?? detail.default_audio_mix?.bgm_gain_db ?? -32.0,
      bgm_muted: detail.audio_mix?.bgm_muted ?? detail.default_audio_mix?.bgm_muted ?? false,
    })
    const d = detail.disclaimer || detail.default_disclaimer
    if (d) {
      setDiscEnabled(d.enabled)
      setDiscText((d.lines || []).join('\n'))
    }
  }, [detail.run_id, activeVer])

  useEffect(() => {
    const el = previewBoxRef.current
    if (!el) return
    const update = () => {
      if (el.clientWidth > 0) setPreviewBoxW(el.clientWidth)
    }
    update()
    const ro = new ResizeObserver(update)
    ro.observe(el)
    return () => ro.disconnect()
  }, [])

  // Ensure Web Audio graph is wired for live voice + BGM preview
  const ensureLiveMixGraph = () => {
    const vEl = mixVoiceRef.current
    const bEl = mixBgmRef.current
    if (!vEl || !bEl) return null
    if (!audioCtxRef.current) {
      const AudioCtx = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext
      const ctx = new AudioCtx()
      const limiter = ctx.createDynamicsCompressor()
      limiter.threshold.value = -1.5
      limiter.knee.value = 3
      limiter.ratio.value = 12
      limiter.attack.value = 0.002
      limiter.release.value = 0.05
      limiter.connect(ctx.destination)

      const vGain = ctx.createGain()
      const bGain = ctx.createGain()
      vGain.connect(limiter)
      bGain.connect(limiter)

      audioCtxRef.current = ctx
      voiceGainNodeRef.current = vGain
      bgmGainNodeRef.current = bGain
    }
    const ctx = audioCtxRef.current
    if (!connectedMediaElsRef.current.has(vEl) && voiceGainNodeRef.current) {
      const src = ctx.createMediaElementSource(vEl)
      src.connect(voiceGainNodeRef.current)
      connectedMediaElsRef.current.add(vEl)
    }
    if (!connectedMediaElsRef.current.has(bEl) && bgmGainNodeRef.current) {
      const src = ctx.createMediaElementSource(bEl)
      src.connect(bgmGainNodeRef.current)
      connectedMediaElsRef.current.add(bEl)
    }
    return ctx
  }

  // Smoothly update GainNodes on every slider drag with 0ms latency
  useEffect(() => {
    const ctx = audioCtxRef.current
    const vg = voiceGainNodeRef.current
    const bg = bgmGainNodeRef.current
    if (!ctx || !vg || !bg) return
    const now = ctx.currentTime
    const voiceLin = Math.pow(10, audioMix.voice_gain_db / 20)
    // Approximate -4dB ducking offset so live preview closely matches sidechain-ducked final mix
    const bgmLin = audioMix.bgm_muted ? 0 : Math.pow(10, (audioMix.bgm_gain_db - 4) / 20)
    vg.gain.setTargetAtTime(voiceLin, now, 0.015)
    bg.gain.setTargetAtTime(bgmLin, now, 0.015)
  }, [audioMix])

  // Sync dual-track audio elements whenever liveMixActive toggles on/off or video plays/pauses
  const syncLiveMixTracks = (forcePlay = false) => {
    const vid = videoRef.current
    const vEl = mixVoiceRef.current
    const bEl = mixBgmRef.current
    if (!liveMixActive || !vid || !vEl || !bEl) {
      vEl?.pause()
      bEl?.pause()
      return
    }
    const ctx = ensureLiveMixGraph()
    if (ctx && ctx.state === 'suspended') {
      ctx.resume().catch(() => {})
    }
    // Apply current gains immediately on graph init
    if (ctx && voiceGainNodeRef.current && bgmGainNodeRef.current) {
      voiceGainNodeRef.current.gain.setValueAtTime(Math.pow(10, audioMix.voice_gain_db / 20), ctx.currentTime)
      bgmGainNodeRef.current.gain.setValueAtTime(
        audioMix.bgm_muted ? 0 : Math.pow(10, (audioMix.bgm_gain_db - 4) / 20),
        ctx.currentTime
      )
    }
    const shouldPlay = forcePlay || !vid.paused
    if (Math.abs(vEl.currentTime - vid.currentTime) > 0.22) {
      vEl.currentTime = vid.currentTime
    }
    if (shouldPlay) {
      vEl.play().catch(() => {})
      bEl.play().catch(() => {})
    } else {
      vEl.pause()
      bEl.pause()
    }
  }

  useEffect(() => {
    if (liveMixActive) {
      syncLiveMixTracks(false)
    } else {
      mixVoiceRef.current?.pause()
      mixBgmRef.current?.pause()
    }
    return () => {
      mixVoiceRef.current?.pause()
      mixBgmRef.current?.pause()
    }
  }, [liveMixActive, detail.run_id, activeVer])

  // Auto-persist rework draft per (run_id, activeVer) and refresh consolidated plan preview
  useEffect(() => {
    if (draftSyncTimerRef.current) window.clearTimeout(draftSyncTimerRef.current)
    draftSyncTimerRef.current = window.setTimeout(() => {
      if (!isReadOnlyArchive) {
        api.saveReworkDraft(detail.run_id, activeVer, reworkItems).catch(() => {})
      }
      if (reworkItems.length > 0) {
        api
          .planRework(detail.run_id, { version: activeVer, items: reworkItems })
          .then(setPlan)
          .catch(() => {})
      } else {
        setPlan(null)
      }
    }, 350)
    return () => {
      if (draftSyncTimerRef.current) window.clearTimeout(draftSyncTimerRef.current)
    }
  }, [reworkItems, detail.run_id, activeVer, isReadOnlyArchive])

  // Load real B-roll candidates on demand for either the composer "换画面" picker or tray "微调"
  useEffect(() => {
    if (!expandedDetailId && !brollPickerOpen) return
    let cancelled = false
    setBrollPickerLoading(true)
    const reqCat = brollPickerOpen && brollPickerCategory !== 'recommended' ? brollPickerCategory : 'all'
    const reqKind = brollPickerOpen ? brollPickerKind : 'all'
    const reqQ = brollPickerOpen ? brollPickerQuery.trim() : ''
    api
      .listBroll(reqKind, reqQ, reqCat)
      .then((r) => {
        if (!cancelled) {
          setBrollChoices(r.items)
          if (r.categories?.length) setBrollCategories(r.categories)
        }
      })
      .catch(() => {})
      .finally(() => {
        if (!cancelled) setBrollPickerLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [expandedDetailId, brollPickerOpen, brollPickerCategory, brollPickerKind, brollPickerQuery])

  // Scoped candidates for composer "换画面": never dump the entire library at once;
  // default to top 4 sentence-matched recommendations, or narrow strictly by chosen scene category.
  const scopedBrollChoices = useMemo(() => {
    const curAssetId = composerLoc?.shot_detail?.asset_id
    const filtered = brollChoices.filter((b) => b.id !== curAssetId)
    if (brollPickerCategory !== 'recommended' || brollPickerQuery.trim()) {
      return filtered.slice(0, 8)
    }
    const segText = (composerLoc?.seg_text || '').toLowerCase()
    const curTags = (composerLoc?.shot_detail?.tags || []).map((t) => t.toLowerCase())
    const scored = filtered.map((b) => {
      const hay = `${(b.tags || []).join(' ')} ${b.description || ''} ${b.school || ''}`.toLowerCase()
      let score = b.type === 'video' ? 1 : 0
      for (const tg of b.tags || []) {
        const tl = tg.toLowerCase()
        if (tl && segText.includes(tl)) score += 4
        if (tl && curTags.includes(tl)) score += 2
      }
      // 2-char Chinese keyword overlap with sentence text
      for (let i = 0; i < segText.length - 1; i++) {
        const bi = segText.slice(i, i + 2)
        if (/^[\u4e00-\u9fff]{2}$/.test(bi) && hay.includes(bi)) score += 1
      }
      return { item: b, score }
    })
    scored.sort((a, b) => b.score - a.score)
    return scored.slice(0, 4).map((x) => x.item)
  }, [brollChoices, brollPickerCategory, brollPickerQuery, composerLoc])

  const flash = (msg: string) => {
    setToast(msg)
    setTimeout(() => setToast(null), 3400)
  }

  const activeVersionMeta = useMemo(() => {
    const verObj = versions.find((v) => v.version === activeVer)
    const histEntry = (detail.rework_history || []).find((h) => h.version === activeVer)
    const rawItems =
      (histEntry?.items as ReworkItem[] | undefined) ||
      ((verObj?.rework_summary as { items?: ReworkItem[] } | null | undefined)?.items ?? [])
    const labels = rawItems.map((it) => it.label).filter(Boolean)
    const cost = histEntry?.est_cost_cny ?? (verObj?.rework_summary as { est_cost_cny?: number } | null | undefined)?.est_cost_cny
    return {
      isInitial: activeVer === 'v1' && labels.length === 0,
      labels,
      cost: typeof cost === 'number' ? cost : null,
      createdAt: histEntry?.created_at || verObj?.created_at || null,
    }
  }, [versions, activeVer, detail.rework_history])

  const getVersionTooltip = (ver: string) => {
    if (ver === 'v1') return 'v1：初始自动出片版本'
    const hist = (detail.rework_history || []).find((h) => h.version === ver)
    const verObj = versions.find((v) => v.version === ver)
    const rawItems =
      (hist?.items as ReworkItem[] | undefined) ||
      ((verObj?.rework_summary as { items?: ReworkItem[] } | null | undefined)?.items ?? [])
    const labels = rawItems.map((it) => it.label).filter(Boolean)
    return labels.length > 0 ? `${ver} 改动：${labels.join('；')}` : `${ver} 返工版本`
  }

  const totalDur = useMemo(() => {
    if (detail.voice_meta?.total_duration) return detail.voice_meta.total_duration
    const subs = detail.subtitles_aligned?.subtitles || []
    if (subs.length) return subs[subs.length - 1].end
    return 1
  }, [detail.voice_meta, detail.subtitles_aligned])

  const segTimings = detail.subtitles_aligned?.seg_timings || {}
  const orderedSegTimings = useMemo(
    () =>
      Object.entries(segTimings).sort((a, b) =>
        a[1].start !== b[1].start ? a[1].start - b[1].start : a[1].end - b[1].end
      ),
    [segTimings]
  )

  const segSeekTime = (tm: { start: number; end: number }) => {
    const dur = Math.max(0, tm.end - tm.start)
    return tm.start + Math.min(0.04, dur * 0.25)
  }

  const activeSegId = useMemo(() => {
    let matched: string | null = null
    // Pass 1: strict [start, end) interior; later segment wins on touching boundaries
    for (let i = 0; i < orderedSegTimings.length; i++) {
      const [sid, tm] = orderedSegTimings[i]
      const isLast = i === orderedSegTimings.length - 1
      if ((currentTime >= tm.start && currentTime < tm.end) || (isLast && currentTime >= tm.start && currentTime <= tm.end + 0.05)) {
        matched = sid
      }
    }
    if (matched) return matched
    // Pass 2: slight browser seek rounding just before a segment start (-0.02s)
    for (const [sid, tm] of orderedSegTimings) {
      if (currentTime >= tm.start - 0.02 && currentTime < tm.end) {
        matched = sid
      }
    }
    if (matched) return matched
    // Pass 3: brief trailing pause (+0.05s) only when no subsequent segment has started
    for (const [sid, tm] of orderedSegTimings) {
      if (currentTime >= tm.start && currentTime <= tm.end + 0.05) return sid
    }
    return null
  }, [orderedSegTimings, currentTime])

  const activeSubtitleText = useMemo(() => {
    const subs = detail.subtitles_aligned?.subtitles || []
    let cur = null as (typeof subs)[number] | null
    for (const s of subs) {
      if (currentTime >= s.start && currentTime < s.end) cur = s
    }
    if (!cur) {
      cur = subs.find((s) => currentTime >= s.start - 0.02 && currentTime < s.end) || null
    }
    if (!cur) {
      cur = subs.find((s) => currentTime >= s.start && currentTime <= s.end + 0.08) || null
    }
    return cur?.text || subs[0]?.text || '扣除专项后真实保研率仅两三成'
  }, [detail.subtitles_aligned, currentTime])

  const handleSaveDefaultSubtitleStyle = async () => {
    setSavingDefaultStyle(true)
    try {
      const res = await api.saveSubtitleStyle(subStyle)
      setSubStyle(res.subtitle_style)
      flash('已保存为全局默认字幕样式，新视频自动生效')
    } catch (e) {
      flash(e instanceof ApiError ? e.message : '保存默认样式失败')
    } finally {
      setSavingDefaultStyle(false)
    }
  }

  const parseDiscLines = () =>
    discText
      .split('\n')
      .map((s) => s.trim())
      .filter(Boolean)
      .slice(0, 3)

  const handleSaveDefaultDisclaimer = async () => {
    setSavingDefaultDisc(true)
    try {
      const res = await api.saveDisclaimer({ enabled: discEnabled, lines: parseDiscLines() })
      setDiscEnabled(res.disclaimer.enabled)
      setDiscText(res.disclaimer.lines.join('\n'))
      flash(res.disclaimer.enabled ? '已存为全局默认底部声明' : '已全局关闭底部 AI 声明，新视频底部将保持纯净')
    } catch (e) {
      flash(e instanceof ApiError ? e.message : '保存默认声明失败')
    } finally {
      setSavingDefaultDisc(false)
    }
  }

  const handleRerenderDisclaimerNow = async () => {
    if (isReadOnlyArchive || isWorking) return
    if (!isLatestVer) {
      flash(`请先切回最新版本 ${latestVer} 再重渲底部声明`)
      return
    }
    setRerenderingDisc(true)
    try {
      const lines = parseDiscLines()
      const item: ReworkItem = {
        id: `rw_disc_${Date.now()}`,
        kind: 'executable',
        action: 'edit_disclaimer',
        time_sec: 0,
        label: discEnabled ? `改底部声明 → ${lines.join(' / ') || '空'}` : '隐藏底部声明小字',
        params: { enabled: discEnabled, lines },
        scope_desc: '仅重渲染画面底部声明（不重配音、不重做口型）',
        est_cost_cny: 0,
        warnings: [],
      }
      await api.submitRework(detail.run_id, {
        version: activeVer,
        items: [item],
        confirm_executable_only: true,
        budget_confirmed: true,
      })
      flash(discEnabled ? '已开始 ¥0 重渲新版底部声明（零扣费）' : '已开始 ¥0 重渲移除底部 AI 声明（零扣费）')
      setStyleOpen(false)
      onUpdated()
    } catch (e) {
      flash(e instanceof ApiError ? e.message : '发起重渲失败')
    } finally {
      setRerenderingDisc(false)
    }
  }

  const handleSaveDefaultAudioMix = async () => {
    setSavingDefaultMix(true)
    try {
      const res = await api.saveAudioMix(audioMix)
      setAudioMix(res.audio_mix)
      flash('已保存为全局默认音量，后续新视频自动生效')
    } catch (e) {
      flash(e instanceof ApiError ? e.message : '保存默认音量失败')
    } finally {
      setSavingDefaultMix(false)
    }
  }

  const handleRerenderAudioMixNow = async () => {
    if (isReadOnlyArchive || isWorking) return
    if (!isLatestVer) {
      flash(`请先切回最新版本 ${latestVer} 再重混音量`)
      return
    }
    setRerenderingMix(true)
    try {
      const vStr = `${audioMix.voice_gain_db >= 0 ? '+' : ''}${audioMix.voice_gain_db.toFixed(1)}dB`
      const bStr = audioMix.bgm_muted ? '静音' : `${audioMix.bgm_gain_db.toFixed(1)}dB`
      const item: ReworkItem = {
        id: `rw_audiomix_${Date.now()}`,
        kind: 'executable',
        action: 'edit_audio_mix',
        time_sec: 0,
        label: `调混音音量 → 人声 ${vStr} · BGM ${bStr}`,
        params: { ...audioMix },
        scope_desc: '仅按新音量重新混音封装（不重配音、不重做口型）',
        est_cost_cny: 0,
        warnings: [],
      }
      await api.submitRework(detail.run_id, {
        version: activeVer,
        items: [item],
        confirm_executable_only: true,
        budget_confirmed: true,
      })
      flash('已开始 ¥0 重混音量生成新版（不重做口型，零扣费）')
      setMixOpen(false)
      onUpdated()
    } catch (e) {
      flash(e instanceof ApiError ? e.message : '发起重混音量失败')
    } finally {
      setRerenderingMix(false)
    }
  }

  const handleRerenderSubtitleStyleNow = async () => {
    if (isReadOnlyArchive || isWorking) return
    if (!isLatestVer) {
      flash(`请先切回最新版本 ${latestVer} 再重渲字幕样式`)
      return
    }
    setRerenderingStyle(true)
    try {
      const fontLabels: Record<SubtitleStyle['font'], string> = {
        songti_bold: '宋体粗',
        songti_regular: '宋体',
        bold: '黑体粗',
      }
      const item: ReworkItem = {
        id: `rw_substyle_${Date.now()}`,
        kind: 'executable',
        action: 'edit_subtitle_style',
        time_sec: 0,
        label: `调字幕样式 → ${fontLabels[subStyle.font]} · ${subStyle.font_size}px · Y=${subStyle.center_y}`,
        params: { ...subStyle },
        scope_desc: '仅重渲染画面字幕样式与位置（不重配音、不重做口型）',
        est_cost_cny: 0,
        warnings: [],
      }
      await api.submitRework(detail.run_id, {
        version: activeVer,
        items: [item],
        confirm_executable_only: true,
        budget_confirmed: true,
      })
      flash('已开始 ¥0 重渲新版本字幕（约 2 分钟完成，完成后将自动替换画面原字幕）')
      setStyleOpen(false)
      onUpdated()
    } catch (e) {
      flash(e instanceof ApiError ? e.message : '发起重渲失败')
    } finally {
      setRerenderingStyle(false)
    }
  }

  const seekTo = (sec: number) => {
    setCurrentTime(sec)
    if (audioOnly && audioRef.current) {
      audioRef.current.currentTime = sec
      audioRef.current.play().catch(() => {})
    } else if (videoRef.current) {
      videoRef.current.currentTime = sec
    }
  }

  const openComposerAt = async (sec: number) => {
    if (videoRef.current && !videoRef.current.paused) videoRef.current.pause()
    if (audioRef.current && !audioRef.current.paused) audioRef.current.pause()
    try {
      const loc = await api.locateRework(detail.run_id, sec, activeVer)
      if (!loc.valid) {
        flash(loc.error || '当前位置无法定位，请点击右侧具体句子后再标记')
        return
      }
      const hasSegText = Boolean((loc.seg_text || '').trim())
      setComposerLoc(loc)
      setNoteInput(hasSegText ? '@' : '')
      setAtPickerOpen(hasSegText)
      setBrollPickerOpen(false)
      setBrollPickerCategory('recommended')
      setBrollPickerKind('all')
      setBrollPickerQuery('')
      setAtTriggerIndex(hasSegText ? 0 : null)
      setCharSelStart(null)
      setCharSelEnd(null)
      setIsCharDragging(false)
      setLockedMention(null)
      setComposerOpen(true)
    } catch {
      flash('无法定位当前时间点，请点击右侧具体句子后再标记')
    }
  }

  const handlePickBrollInComposer = (asset: BrollItem) => {
    if (!composerLoc?.valid) return
    const t = composerLoc.time_sec ?? currentTime
    const desc = asset.description || asset.school || asset.id
    const draftItem: ReworkItem = {
      id: `rw_${Date.now()}`,
      kind: 'executable',
      action: 'swap_broll',
      time_sec: t,
      seg_id: composerLoc.seg_id,
      label: `换画面 → ${desc}`,
      scope_desc: `仅替换当前画面并重合成（¥0，保留其他片段）`,
      est_cost_cny: 0,
      params: {
        shot_idx: composerLoc.shot_idx,
        asset_id: asset.id,
        asset_desc: desc,
      },
    }
    setReworkItems((prev) => [...prev, draftItem])
    setBrollPickerOpen(false)
    setAtPickerOpen(false)
    setComposerOpen(false)
  }

  const addQuickItem = async (action: 'delete_segment') => {
    if (!composerLoc?.valid) return
    const t = composerLoc.time_sec ?? currentTime
    const segTxt = composerLoc.seg_text || ''
    const snippet = segTxt.slice(0, 18) + (segTxt.length > 18 ? '…' : '')
    const draftItem: ReworkItem = {
      id: `rw_${Date.now()}`,
      kind: 'executable',
      action: 'delete_segment',
      time_sec: t,
      seg_id: composerLoc.seg_id,
      label: `删整句：「${snippet}」`,
      scope_desc: '从成片裁掉本句并自动前移后续时间轴，¥0 不重做后面口型',
      est_cost_cny: 0,
      params: { seg_id: composerLoc.seg_id, seg_text: segTxt },
    }
    setReworkItems((prev) => [...prev, draftItem])
    setComposerOpen(false)
  }

  const handleCompileNaturalLanguage = async (forceDeleteSelected = false) => {
    const txt = forceDeleteSelected ? '' : noteInput.trim()
    if (!forceDeleteSelected && !txt) return
    const targetSegId = composerLoc?.valid ? composerLoc.seg_id : null
    const t = composerLoc?.valid ? (composerLoc.time_sec ?? currentTime) : currentTime

    // Deterministic fast path when user picked exact @span + mandatory scope and typed final text (or clicked 直接删除)
    if (lockedMention && composerLoc?.valid) {
      const replaceText = txt
      const isAvatar = Boolean(composerLoc.is_lipsync_anchor ?? composerLoc.is_avatar)
      const estCost =
        lockedMention.edit_scope === 'subtitle_only'
          ? 0
          : lockedMention.edit_scope === 'subtitle_audio'
            ? 0.03
            : 0.48
      const newItem: ReworkItem = {
        id: `rw_${Date.now()}`,
        kind: 'executable',
        action: 'edit_subtitle',
        time_sec: t,
        seg_id: composerLoc.seg_id,
        scope_missing: false,
        label: replaceText
          ? `改文字：「${lockedMention.text}」→「${replaceText}」`
          : `删文字：「${lockedMention.text}」`,
        est_cost_cny: estCost,
        params: {
          seg_id: composerLoc.seg_id,
          para_idx: composerLoc.para_idx,
          find_text: lockedMention.text,
          replace_text: replaceText,
          edit_scope: lockedMention.edit_scope,
          scope_required: true,
          is_avatar: isAvatar,
        },
      }
      setReworkItems((prev) => [...prev, newItem])
      setNoteInput('')
      setLockedMention(null)
      setAtPickerOpen(false)
      setComposerOpen(false)
      return
    }

    setCompiling(true)
    setPreflightBlock(null)
    try {
      const res = await api.compileRework(detail.run_id, {
        note: txt,
        time_sec: t,
        seg_id: targetSegId,
        version: activeVer,
        require_scope: true,
      })
      setReworkItems((prev) => [...prev, ...res.items])
      setNoteInput('')
      setLockedMention(null)
      setAtPickerOpen(false)
      setComposerOpen(false)
    } catch (e) {
      if (e instanceof ApiError && e.status === 422 && e.detail && typeof e.detail === 'object') {
        const d = e.detail as {
          code?: string
          message?: string
          preflight?: { blocking?: Array<{ provider_id?: string }> }
        }
        if (d.code === 'PREFLIGHT_BLOCKED') {
          const firstPid = d.preflight?.blocking?.find((b) => b.provider_id)?.provider_id
          setPreflightBlock({
            message: d.message || '智能返工解析前检查未通过，请先在设置中完成必要配置',
            providerId: firstPid,
          })
          return
        }
      }
      flash(e instanceof Error ? e.message : '解析失败，请直接点选快捷标签')
    } finally {
      setCompiling(false)
    }
  }

  const composerChars = useMemo(() => Array.from(composerLoc?.seg_text || ''), [composerLoc?.seg_text])

  const pickedCharRange = useMemo(() => {
    if (charSelStart === null || charSelEnd === null) return null
    const lo = Math.min(charSelStart, charSelEnd)
    const hi = Math.max(charSelStart, charSelEnd)
    const text = composerChars.slice(lo, hi + 1).join('')
    return text ? { lo, hi, text } : null
  }, [charSelStart, charSelEnd, composerChars])

  useEffect(() => {
    if (!isCharDragging) return
    const onUp = () => setIsCharDragging(false)
    window.addEventListener('mouseup', onUp)
    return () => window.removeEventListener('mouseup', onUp)
  }, [isCharDragging])

  useEffect(() => {
    if (!atPickerOpen) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault()
        handleCancelAtPicker()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [atPickerOpen, atTriggerIndex])

  const handleNoteInputChange = (val: string, cursorPos: number | null) => {
    if (atPickerOpen) return
    const prev = noteInput
    setNoteInput(val)
    if (val.length > prev.length && composerChars.length > 0) {
      const idx = cursorPos !== null ? cursorPos - 1 : val.length - 1
      const ch = val[idx]
      if (ch === '@' || ch === '＠') {
        setAtTriggerIndex(idx)
        setCharSelStart(null)
        setCharSelEnd(null)
        setIsCharDragging(false)
        setAtPickerOpen(true)
        noteInputRef.current?.blur()
      }
    }
  }

  const handleCancelAtPicker = () => {
    setNoteInput((prev) => {
      if (atTriggerIndex !== null && (prev[atTriggerIndex] === '@' || prev[atTriggerIndex] === '＠')) {
        return prev.slice(0, atTriggerIndex) + prev.slice(atTriggerIndex + 1)
      }
      return prev
    })
    setAtPickerOpen(false)
    setAtTriggerIndex(null)
    setCharSelStart(null)
    setCharSelEnd(null)
    setIsCharDragging(false)
    window.setTimeout(() => noteInputRef.current?.focus(), 0)
  }

  const handleConfirmAtPickWithScope = (scope: TextEditScope) => {
    if (!pickedCharRange) return
    const pickedText = pickedCharRange.text
    setLockedMention({ text: pickedText, edit_scope: scope })
    // Clear the input so the fixed "改成：" prefix + light placeholder appear cleanly right away
    setNoteInput('')
    setAtPickerOpen(false)
    setAtTriggerIndex(null)
    setCharSelStart(null)
    setCharSelEnd(null)
    window.setTimeout(() => noteInputRef.current?.focus(), 0)
  }

  const handlePickTextEditScope = (itemId: string, scope: TextEditScope) => {
    setReworkItems((prev) =>
      prev.map((it) => {
        if (it.id !== itemId) return it
        const p: Record<string, unknown> = { ...(it.params || {}), edit_scope: scope, scope_required: true }
        const lipsyncCost = Number(p.lipsync_est_cost_cny ?? 0.45)
        const estCost = scope === 'subtitle_only' ? 0 : scope === 'subtitle_audio' ? 0.03 : Number((0.03 + lipsyncCost).toFixed(2))
        const scopeDesc =
          scope === 'subtitle_only'
            ? '仅修正画面显示字幕（¥0，不重配音、不重做口型）'
            : scope === 'subtitle_audio'
              ? `改文稿 + 仅重配本段声音并重对齐字幕（不重做口型）`
              : `改文稿 + 重配本段声音并重对齐 + 重做本句露脸口型`
        return {
          ...it,
          scope_missing: false,
          est_cost_cny: estCost,
          scope_desc: scopeDesc,
          params: p,
        }
      })
    )
  }

  const updateItemParams = (id: string, patch: Record<string, unknown>, newLabel?: string) => {
    setReworkItems((prev) =>
      prev.map((it) =>
        it.id === id
          ? {
              ...it,
              label: newLabel ?? it.label,
              params: { ...(it.params || {}), ...patch },
            }
          : it
      )
    )
  }

  const applyAlternative = (origId: string, alt: NonNullable<ReworkItem['alternatives']>[number], timeSec?: number | null) => {
    if (!alt.action) {
      flash(`提示：${alt.label}`)
      return
    }
    const replacement: ReworkItem = {
      id: `rw_${Date.now()}`,
      kind: 'executable',
      action: alt.action,
      time_sec: alt.time_sec ?? timeSec ?? currentTime,
      label: alt.label,
      params: alt.params || {},
    }
    setReworkItems((prev) => [...prev.filter((x) => x.id !== origId), replacement])
  }

  const resolveClarification = (orig: ReworkItem, option: string) => {
    const t = orig.time_sec ?? currentTime
    let action: string | undefined
    if (option.includes('画面')) action = 'swap_broll'
    else if (option.includes('声') || option.includes('配音')) action = 'reroll_audio'
    else if (option.includes('字幕')) action = 'edit_subtitle'
    else if (option.includes('口型')) action = 'patch_lipsync'
    if (!action) {
      setReworkItems((prev) => prev.filter((x) => x.id !== orig.id))
      openComposerAt(t)
      return
    }
    const resolved: ReworkItem = {
      id: `rw_${Date.now()}`,
      kind: 'executable',
      action,
      time_sec: t,
      label: option,
      params: action === 'swap_broll' ? { query_tags: ['校园', '教学楼'] } : {},
    }
    setReworkItems((prev) => [...prev.filter((x) => x.id !== orig.id), resolved])
  }

  const doSubmitRework = async (opts?: {
    confirmExecutableOnly?: boolean
    budgetConfirmed?: boolean
    allowOverflowRecompute?: boolean
  }) => {
    if (isReadOnlyArchive) {
      flash('历史归档样本仅支持只读体验，不能提交正式返工')
      return
    }
    setSubmittingRework(true)
    setConfirmModal(null)
    setPreflightBlock(null)
    try {
      await api.submitRework(detail.run_id, {
        version: activeVer,
        items: reworkItems,
        confirm_executable_only: Boolean(opts?.confirmExecutableOnly),
        budget_confirmed: Boolean(opts?.budgetConfirmed),
        allow_overflow_recompute: Boolean(opts?.allowOverflowRecompute),
      })
      flash('已提交集中返工，完成后将生成新版本供审核对比')
      onUpdated()
    } catch (e) {
      if (e instanceof ApiError && e.status === 422 && e.detail && typeof e.detail === 'object') {
        const d = e.detail as { code?: string; message?: string; preflight?: { blocking?: Array<{ provider_id?: string }> } }
        if (d.code === 'PREFLIGHT_BLOCKED') {
          const firstPid = d.preflight?.blocking?.find((b) => b.provider_id)?.provider_id
          setPreflightBlock({ message: d.message || '返工前检查未通过，请先在设置中完成必要配置', providerId: firstPid })
          return
        }
      }
      if (e instanceof ApiError && e.status === 409 && e.detail && typeof e.detail === 'object') {
        const d = e.detail as { code?: string; message?: string }
        if (d.code === 'HAS_UNSUPPORTED_ITEMS') {
          setConfirmModal({
            kind: 'unsupported',
            message: d.message || '清单含暂不支持项，不支持项不会被自动处理。是否仅执行可执行项？',
          })
          return
        }
        if (d.code === 'BUDGET_CONFIRM_REQUIRED') {
          setConfirmModal({
            kind: 'budget',
            message: d.message || '本次返工费用超过确认阈值，请二次确认是否继续？',
          })
          return
        }
      }
      flash(e instanceof Error ? e.message : '提交返工失败')
    } finally {
      setSubmittingRework(false)
    }
  }

  const executeApproveAndExport = async (clearPendingDrafts = false) => {
    if (isReadOnlyArchive) {
      flash('历史归档样本不可执行正式审批导出')
      return
    }
    setApprovingExport(true)
    try {
      const res = await api.approveExportVideo(detail.run_id, activeVer, clearPendingDrafts)
      setExportDraftConfirmOpen(false)
      if (clearPendingDrafts) setReworkItems([])
      flash(`已通过 ${res.approved_version} 并导出到：${res.exported_path}`)
      onUpdated()
    } catch (e) {
      flash(e instanceof Error ? e.message : '导出失败')
    } finally {
      setApprovingExport(false)
    }
  }

  const handleApproveAndExport = () => {
    if (isReadOnlyArchive) {
      flash('历史归档样本不可执行正式审批导出')
      return
    }
    if (reworkItems.length > 0) {
      setExportDraftConfirmOpen(true)
      return
    }
    void executeApproveAndExport(false)
  }

  const handleReopenVideo = async () => {
    setReopening(true)
    try {
      await api.reopenVideo(detail.run_id)
      flash('已撤回通过状态，现在可以继续标记返工或重新导出')
      onUpdated()
    } catch (e) {
      flash(e instanceof Error ? e.message : '撤回通过失败')
    } finally {
      setReopening(false)
    }
  }

  const handleApprovedUtil = async (action: 'copy_clipboard' | 'reveal_finder') => {
    try {
      const res = await api.runApprovedAction(detail.run_id, action, activeVer)
      const fname = res.path.split('/').pop() || res.path
      flash(
        action === 'copy_clipboard'
          ? `已复制文件到剪贴板：${fname}（可直接 Cmd+V 粘贴到微信或 Finder）`
          : `已在 Finder 中定位：${fname}`
      )
    } catch (e) {
      flash(e instanceof Error ? e.message : '操作未允许')
    }
  }

  const curIdx = siblingIds.indexOf(detail.run_id)
  const softHints = [
    ...(detail.audio_qa?.soft_hints || []),
    ...(detail.verify_result?.soft_warnings || []),
  ]
  const displayItems = useMemo(() => {
    if (!plan) return reworkItems
    const execVisible = plan.executable_items.filter((it) => !it.params?.from_text_edit)
    const pendingScope = plan.pending_scope_items || []
    return [...pendingScope, ...execVisible, ...plan.clarification_items, ...plan.unsupported_items]
  }, [plan, reworkItems])

  const missingScopeCount = useMemo(() => {
    if (plan && typeof plan.missing_scope_count === 'number') return plan.missing_scope_count
    return reworkItems.filter(
      (it) => it.kind === 'executable' && it.action === 'edit_subtitle' && it.params?.scope_required && !it.params?.edit_scope
    ).length
  }, [plan, reworkItems])

  const markerTimes = useMemo(
    () =>
      displayItems
        .filter((it) => typeof it.time_sec === 'number' && it.time_sec >= 0)
        .map((it) => ({
          id: it.id,
          time: it.time_sec as number,
          pct: Math.min(98, Math.max(2, ((it.time_sec as number) / Math.max(1, totalDur)) * 100)),
          kind: it.kind,
          label: it.label,
        })),
    [displayItems, totalDur]
  )

  return (
    <motion.div
      initial={prefersReduced ? false : { opacity: 0, y: 6 }}
      animate={{ opacity: 1, y: 0 }}
      exit={prefersReduced ? undefined : { opacity: 0 }}
      transition={{ duration: 0.18 }}
      className="flex h-full flex-col"
    >
      {/* Top Bar */}
      {preflightBlock && (
        <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-red-200 bg-red-50 px-6 py-2.5 text-[12.5px] text-red-800">
          <div className="flex items-center gap-2">
            <AlertCircle className="size-4 shrink-0 text-red-600" />
            <span>{preflightBlock.message}</span>
          </div>
          <div className="flex items-center gap-2">
            {onOpenSettings && (
              <button
                type="button"
                onClick={() => onOpenSettings(preflightBlock.providerId)}
                className="cursor-pointer rounded-full bg-[#161618] px-3 py-1 text-[11.5px] font-medium text-white hover:bg-[#2c2c30]"
              >
                前往设置补齐 →
              </button>
            )}
            <button
              type="button"
              onClick={() => setPreflightBlock(null)}
              className="cursor-pointer rounded-full border border-red-200 bg-white px-2.5 py-1 text-[11.5px] text-red-700 hover:bg-red-100"
            >
              关闭
            </button>
          </div>
        </div>
      )}
      <header className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-black/[0.055] bg-white/85 px-6 py-3 backdrop-blur-md">
        <div className="flex items-center gap-3">
          <button
            type="button"
            onClick={onBack}
            className="xm-back-pill flex h-8 cursor-pointer items-center gap-1.5 rounded-full px-3 text-[12.5px] font-medium text-[#3f3f46]"
          >
            <ArrowLeft className="size-3.5" />
            返回列表
          </button>

          {siblingIds.length > 1 && (
            <div className="flex items-center gap-1 rounded-full border border-black/[0.08] bg-white px-1.5 py-0.5 text-[12px] text-[#52525b]">
              <button
                type="button"
                disabled={curIdx <= 0}
                onClick={() => onSwitchRun(siblingIds[curIdx - 1])}
                className="flex size-6 cursor-pointer items-center justify-center rounded-full hover:bg-[#f2f2f4] disabled:opacity-30"
              >
                <ChevronLeft className="size-3.5" />
              </button>
              <span className="px-1 font-mono text-[11.5px]">
                {curIdx + 1} / {siblingIds.length}
              </span>
              <button
                type="button"
                disabled={curIdx >= siblingIds.length - 1}
                onClick={() => onSwitchRun(siblingIds[curIdx + 1])}
                className="flex size-6 cursor-pointer items-center justify-center rounded-full hover:bg-[#f2f2f4] disabled:opacity-30"
              >
                <ChevronRight className="size-3.5" />
              </button>
            </div>
          )}

          <div className="hidden min-w-0 items-center gap-2 sm:flex">
            <span className="truncate text-[14px] font-semibold text-[#161618]">{detail.title_line1}</span>
            {isReadOnlyArchive && (
              <span className="rounded-full bg-[#efeff2] px-2 py-0.5 text-[11px] text-[#71717a]">只读归档</span>
            )}
          </div>
        </div>

        <div className="flex items-center gap-2">
          {/* Version Switcher (synchronizes video, audio, subtitles, timings & draft!) */}
          {versions.length > 1 && (
            <div className="flex items-center gap-0.5 rounded-full bg-[#efeff2] p-0.5">
              {versions.map((v) => (
                <button
                  key={v.version}
                  type="button"
                  title={getVersionTooltip(v.version)}
                  onClick={() => onSwitchVersion(v.version)}
                  className={`flex cursor-pointer items-center gap-1 rounded-full px-3 py-1 font-mono text-[11.5px] font-medium transition ${
                    activeVer === v.version ? 'bg-white text-[#161618] shadow-xs' : 'text-[#71717a] hover:text-[#161618]'
                  }`}
                >
                  <span>{v.version}</span>
                  {v.version !== 'v1' && (
                    <span className={`size-1.5 rounded-full ${activeVer === v.version ? 'bg-emerald-500' : 'bg-black/25'}`} />
                  )}
                </button>
              ))}
            </div>
          )}

          {isApproved ? (
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="inline-flex h-[34px] items-center gap-1 rounded-full bg-emerald-50 px-3 text-[12px] font-medium text-emerald-700">
                <Check className="size-3.5" />
                已通过 v{detail.approved_video_version || 1}
              </span>
              {!isReadOnlyArchive && (
                <button
                  type="button"
                  disabled={reopening}
                  onClick={handleReopenVideo}
                  className="flex h-[34px] cursor-pointer items-center gap-1 rounded-full border border-black/[0.1] bg-white px-3 text-[12px] text-[#52525b] hover:bg-[#f4f4f6] hover:text-[#161618] disabled:opacity-45"
                >
                  {reopening ? <Loader2 className="size-3.5 animate-spin" /> : <RotateCcw className="size-3.5" />}
                  撤回通过继续返工
                </button>
              )}
              <button
                type="button"
                onClick={() => handleApprovedUtil('reveal_finder')}
                className="flex h-[34px] cursor-pointer items-center gap-1 rounded-full border border-black/[0.1] bg-white px-3 text-[12px] text-[#161618] hover:bg-[#f4f4f6]"
              >
                <FolderOpen className="size-3.5" />
                打开 Finder
              </button>
              <button
                type="button"
                onClick={() => handleApprovedUtil('copy_clipboard')}
                className="flex h-[34px] cursor-pointer items-center gap-1 rounded-full bg-[#161618] px-3.5 text-[12px] font-medium text-white hover:bg-[#2c2c30]"
              >
                <Copy className="size-3.5" />
                复制到剪贴板
              </button>
              {nextPendingVideoId && (
                <button
                  type="button"
                  onClick={() => onSwitchRun(nextPendingVideoId)}
                  className="flex h-[34px] cursor-pointer items-center gap-1 rounded-full border border-[#161618] bg-white px-3 text-[12px] font-medium text-[#161618] hover:bg-[#161618] hover:text-white"
                >
                  继续审下一条
                  <ChevronRight className="size-3.5" />
                </button>
              )}
            </div>
          ) : (
            <button
              type="button"
              disabled={approvingExport || isReadOnlyArchive || isWorking}
              onClick={handleApproveAndExport}
              title={isReadOnlyArchive ? '历史归档样本不可正式导出' : `确认并导出当前 ${activeVer}`}
              className="flex h-[34px] cursor-pointer items-center gap-1.5 rounded-full bg-[#161618] px-4 text-[12.5px] font-medium text-white shadow-[0_2px_8px_-2px_rgba(0,0,0,0.22)] transition hover:bg-[#2c2c30] active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-45"
            >
              {approvingExport ? <Loader2 className="size-3.5 animate-spin" /> : <Download className="size-3.5" />}
              通过 {activeVer} 并导出
            </button>
          )}
        </div>
      </header>

      {/* Toast */}
      <AnimatePresence>
        {toast && (
          <motion.div
            initial={{ opacity: 0, y: -8 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -8 }}
            className="mx-6 mt-3 flex items-center justify-between rounded-xl bg-[#161618] px-4 py-2 text-[12.5px] text-white"
          >
            <span>{toast}</span>
            <button type="button" onClick={() => setToast(null)} className="text-white/60 hover:text-white">
              <X className="size-3.5" />
            </button>
          </motion.div>
        )}
      </AnimatePresence>

      {/* Phase A Audio Review Gate Banner (only shown when paused before paid lipsync) */}
      {isAudioReviewPending && (
        <div className="mx-6 mt-3 rounded-2xl border border-amber-200 bg-amber-50/85 px-4 py-3 text-[12.5px] text-amber-950">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="space-y-0.5">
              <div className="font-semibold">Phase A 配音已完成（尚未进入付费对口型）</div>
              <div className="text-[11.5px] text-amber-800">
                请先试听下方完整配音；若某段听感不满意，可点击对应段落低成本重配，确认无误后再继续生成人物口型与成片。
              </div>
            </div>
            <button
              type="button"
              disabled={continuingAudio || rerollingParaIdx !== null}
              onClick={handleConfirmAudioContinue}
              className="flex h-9 cursor-pointer items-center gap-1.5 rounded-full bg-[#161618] px-4 text-[12.5px] font-medium text-white hover:bg-[#2c2c30] disabled:opacity-50"
            >
              {continuingAudio ? <Loader2 className="size-3.5 animate-spin" /> : <Check className="size-3.5" />}
              确认音质，继续做口型与成片
            </button>
          </div>
          {detail.active_voice_file && (
            <div className="mt-2.5 flex flex-wrap items-center gap-3">
              <audio
                controls
                className="h-9 min-w-[260px] flex-1"
                src={api.mediaUrl(detail.run_id, detail.active_voice_file, detail.updated_at || undefined)}
              />
              {detail.voice_meta?.paragraphs && detail.voice_meta.paragraphs.length > 0 && (
                <div className="flex flex-wrap items-center gap-1.5">
                  {detail.voice_meta.paragraphs.map((p, idx) => (
                    <button
                      key={p.para_id}
                      type="button"
                      disabled={rerollingParaIdx !== null}
                      onClick={() => handleRerollAudioDuringReview(idx + 1)}
                      className="cursor-pointer rounded-full border border-amber-300 bg-white px-2.5 py-1 text-[11px] font-medium text-amber-900 hover:bg-amber-100 disabled:opacity-50"
                    >
                      {rerollingParaIdx === idx + 1 ? '重配中…' : `重配第 ${idx + 1} 段`}
                    </button>
                  ))}
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {/* Live Reworking Status Bar */}
      {isWorking && (
        <div className="mx-6 mt-3 flex items-center justify-between rounded-xl border border-black/[0.08] bg-white px-4 py-2.5 text-[12.5px] text-[#161618]">
          <div className="flex items-center gap-2">
            <Loader2 className="size-4 animate-spin" />
            <span>{detail.active_job?.progress_label || '后台正在处理返工，完成后将自动生成新版本'}</span>
          </div>
          <span className="text-[11.5px] text-[#71717a]">当前仍可回看旧版</span>
        </div>
      )}

      {/* Main Two-Column Review Stage */}
      <div className="flex-1 overflow-y-auto px-6 py-5 md:overflow-hidden">
        <div className="mx-auto grid h-full max-w-[1180px] grid-cols-1 gap-5 md:grid-cols-[316px_minmax(0,1fr)] lg:grid-cols-[348px_minmax(0,1fr)]">
          {/* Left: Vertical 9:16 Video Player + Lightweight Issue Marker Strip */}
          <section
            className={`xm-surface-card flex min-h-0 flex-col items-center overflow-y-auto p-4 ${
              tunerOpen ? 'justify-start' : 'justify-between'
            }`}
          >
            <div
              className={`relative flex w-full items-center justify-center transition-all ${
                tunerOpen ? 'shrink-0' : 'min-h-0 flex-1'
              }`}
            >
              <div
                ref={previewBoxRef}
                className={`relative flex aspect-[9/16] max-w-full items-center justify-center overflow-hidden rounded-[16px] bg-[#111113] shadow-[0_10px_28px_-12px_rgba(0,0,0,0.35)] transition-all ${
                  tunerOpen ? 'h-[min(286px,36vh)]' : 'h-full max-h-[580px]'
                }`}
              >
                {detail.active_video_file ? (
                  <video
                    ref={videoRef}
                    key={`${detail.run_id}-${detail.active_video_file}`}
                    controls
                    muted={liveMixActive}
                    onPlay={() => syncLiveMixTracks(true)}
                    onPause={() => {
                      mixVoiceRef.current?.pause()
                      mixBgmRef.current?.pause()
                    }}
                    onSeeked={() => syncLiveMixTracks(false)}
                    onTimeUpdate={(e) => {
                      const t = e.currentTarget.currentTime
                      setCurrentTime(t)
                      if (liveMixActive && mixVoiceRef.current && !e.currentTarget.paused) {
                        if (Math.abs(mixVoiceRef.current.currentTime - t) > 0.35) {
                          mixVoiceRef.current.currentTime = t
                        }
                      }
                    }}
                    className={`h-full w-full object-contain ${audioOnly ? 'opacity-25' : ''}`}
                    src={api.mediaUrl(detail.run_id, detail.active_video_file)}
                  />
                ) : (
                  <div className="py-20 text-[13px] text-white/50">暂无成片</div>
                )}

                {/* Hidden dual-track audio elements for 0-latency Web Audio live volume preview */}
                {detail.active_voice_file && (
                  <>
                    <audio
                      ref={mixVoiceRef}
                      crossOrigin="anonymous"
                      preload="auto"
                      src={api.mediaUrl(detail.run_id, detail.active_voice_file)}
                      className="hidden"
                    />
                    <audio
                      ref={mixBgmRef}
                      crossOrigin="anonymous"
                      preload="auto"
                      loop
                      src={detail.bgm_url || api.bgmUrl(detail.run_id)}
                      className="hidden"
                    />
                  </>
                )}

                {/* 1:1 WYSIWYG Subtitle Position / Font / Size Preview Overlay */}
                {styleOpen && !audioOnly && (
                  <div className="pointer-events-none absolute inset-0 overflow-hidden">
                    <div
                      className="absolute inset-x-0 border-t border-dashed border-amber-300/60"
                      style={{ top: `${(1624 / 1920) * 100}%` }}
                    >
                      {styleTab === 'disclaimer' ? (
                        <div className="mt-0.5 px-2 text-center leading-tight">
                          {discEnabled ? (
                            parseDiscLines().map((ln, idx) => (
                              <div
                                key={idx}
                                style={{ fontSize: `${Math.max(7, 27 * (previewBoxW / 1080))}px` }}
                                className="truncate text-amber-200/95 drop-shadow-[0_1px_2px_rgba(0,0,0,0.95)]"
                              >
                                {ln}
                              </div>
                            ))
                          ) : (
                            <span className="inline-block rounded bg-black/75 px-1.5 py-0.5 text-[9px] text-emerald-300">
                              底部声明已关闭 · 重渲后彻底去掉
                            </span>
                          )}
                        </div>
                      ) : (
                        <div className="flex justify-end pr-1.5">
                          <span className="-mt-3.5 rounded bg-black/60 px-1 text-[8.5px] text-amber-200/90">
                            底部声明线
                          </span>
                        </div>
                      )}
                    </div>
                    <div
                      className="absolute inset-x-2 -translate-y-1/2 text-center leading-[1.18]"
                      style={{
                        top: `${(subStyle.center_y / 1920) * 100}%`,
                        fontFamily:
                          subStyle.font === 'bold'
                            ? "'PingFang SC', 'Noto Sans CJK SC', sans-serif"
                            : "'Songti SC', 'STSong', 'Noto Serif CJK SC', serif",
                        fontWeight: subStyle.font === 'songti_regular' ? 400 : 700,
                        fontSize: `${Math.max(10, subStyle.font_size * (previewBoxW / 1080))}px`,
                        color: '#fef08a',
                        textShadow:
                          '0 1px 4px rgba(0,0,0,0.98), -1px -1px 0 #000, 1px -1px 0 #000, -1px 1px 0 #000, 1px 1px 0 #000',
                      }}
                    >
                      <span className="inline-block rounded border border-dashed border-amber-300/80 bg-black/45 px-1.5 py-0.5">
                        {activeSubtitleText}
                      </span>
                    </div>
                  </div>
                )}

                {audioOnly && detail.active_voice_file && (
                  <div className="absolute inset-x-3 flex flex-col items-center gap-3 rounded-2xl bg-black/80 p-4 text-white backdrop-blur-md">
                    <Headphones className="size-5" />
                    <span className="text-[12.5px]">当前版本完整配音</span>
                    <audio
                      ref={audioRef}
                      key={`${detail.run_id}-${detail.active_voice_file}`}
                      controls
                      autoPlay
                      onTimeUpdate={(e) => setCurrentTime(e.currentTarget.currentTime)}
                      className="h-9 w-full"
                      src={api.mediaUrl(detail.run_id, detail.active_voice_file)}
                    />
                  </div>
                )}
              </div>
            </div>

            {/* Quick Chapter Jump Strip for Medium / Long Videos */}
            {chapterJumps.length >= 2 && (
              <div className="mt-2 flex w-full flex-wrap items-center gap-1 px-1">
                {chapterJumps.map((ch, idx) => {
                  const nextStart = chapterJumps[idx + 1]?.start ?? totalDur + 1
                  const active = currentTime >= ch.start - 0.1 && currentTime < nextStart - 0.1
                  return (
                    <button
                      key={ch.chapter_id}
                      type="button"
                      title={`${ch.title} (${fmtTime(ch.start)})`}
                      onClick={() => seekTo(ch.start)}
                      className={`cursor-pointer rounded-full px-2.5 py-0.5 text-[11px] font-medium transition ${
                        active
                          ? 'bg-[#161618] text-white'
                          : 'bg-[#efeff2] text-[#52525b] hover:bg-[#e4e4e7] hover:text-[#161618]'
                      }`}
                    >
                      {idx + 1}.{ch.label}
                    </button>
                  )
                })}
              </div>
            )}

            {/* Lightweight Marked-Issue Dot Strip (no complex timeline!) */}
            {markerTimes.length > 0 && (
              <div className="mt-2.5 w-full px-1">
                <div className="relative h-4 w-full rounded-full bg-[#efeff2]">
                  <div
                    className="absolute top-1.5 bottom-1.5 left-0 rounded-full bg-[#161618]/20"
                    style={{ width: `${Math.min(100, (currentTime / Math.max(1, totalDur)) * 100)}%` }}
                  />
                  {markerTimes.map((m) => (
                    <button
                      key={m.id}
                      type="button"
                      title={`${fmtTime(m.time)} · ${m.label}`}
                      onClick={() => seekTo(m.time)}
                      style={{ left: `${m.pct}%` }}
                      className={`absolute top-1/2 size-2.5 -translate-x-1/2 -translate-y-1/2 cursor-pointer rounded-full ring-2 ring-white transition hover:scale-125 ${
                        m.kind === 'unsupported'
                          ? 'bg-[#a1a1aa]'
                          : m.kind === 'need_clarification'
                            ? 'bg-amber-500'
                            : 'bg-[#161618]'
                      }`}
                    />
                  ))}
                </div>
              </div>
            )}

            {/* Player Action Footer */}
            <div className="mt-3 flex w-full items-center justify-between gap-1">
              <button
                type="button"
                disabled={isApproved || isWorking}
                onClick={() => openComposerAt(currentTime)}
                className="flex h-9 min-w-0 flex-1 cursor-pointer items-center justify-center gap-1 rounded-full bg-[#161618] px-2.5 text-[11.5px] font-medium text-white transition hover:bg-[#2c2c30] active:scale-[0.98] disabled:opacity-45"
              >
                <MessageSquarePlus className="size-3.5 shrink-0" />
                <span className="whitespace-nowrap">标记 {fmtTime(currentTime)}</span>
              </button>

              {detail.active_voice_file && (
                <button
                  type="button"
                  onClick={() => {
                    if (!audioOnly && videoRef.current) videoRef.current.pause()
                    setAudioOnly((v) => !v)
                  }}
                  title="仅听配音"
                  className={`flex h-9 shrink-0 cursor-pointer items-center gap-1 rounded-full border px-2 text-[11.5px] font-medium transition ${
                    audioOnly
                      ? 'border-[#161618] bg-[#161618] text-white'
                      : 'border-black/[0.1] bg-white text-[#3f3f46] hover:border-black/25 hover:text-[#161618]'
                  }`}
                >
                  <Headphones className="size-3.5" />
                  听音
                </button>
              )}

              <button
                type="button"
                onClick={() => {
                  setStyleOpen((v) => !v)
                  setMixOpen(false)
                }}
                title="调整字幕上下位置、字体与底部 AI 声明小字"
                className={`flex h-9 shrink-0 cursor-pointer items-center gap-1 rounded-full border px-2 text-[11.5px] font-medium transition ${
                  styleOpen
                    ? 'border-[#161618] bg-[#161618] text-white'
                    : 'border-black/[0.1] bg-white text-[#3f3f46] hover:border-black/25 hover:text-[#161618]'
                }`}
              >
                <Type className="size-3.5" />
                字幕/声明
              </button>

              <button
                type="button"
                onClick={() => {
                  setMixOpen((v) => !v)
                  setStyleOpen(false)
                }}
                title="调整人声与背景音乐音量"
                className={`flex h-9 shrink-0 cursor-pointer items-center gap-1 rounded-full border px-2 text-[11.5px] font-medium transition ${
                  mixOpen
                    ? 'border-[#161618] bg-[#161618] text-white'
                    : 'border-black/[0.1] bg-white text-[#3f3f46] hover:border-black/25 hover:text-[#161618]'
                }`}
              >
                <Volume2 className="size-3.5" />
                音量
              </button>
            </div>

            {/* Live Subtitle Style Tuner Panel (Font / Y-Position / Size) */}
            <AnimatePresence>
              {styleOpen && (
                <motion.div
                  initial={{ opacity: 0, height: 0 }}
                  animate={{ opacity: 1, height: 'auto' }}
                  exit={{ opacity: 0, height: 0 }}
                  className="mt-2.5 w-full shrink-0 overflow-hidden rounded-xl border border-black/[0.08] bg-[#f8f8f9]"
                >
                  <div className="space-y-2.5 p-3 text-[11.5px]">
                    <div className="flex items-center justify-between gap-2">
                      <div className="grid grid-cols-2 gap-1 rounded-lg bg-black/[0.06] p-0.5">
                        <button
                          type="button"
                          onClick={() => setStyleTab('subtitle')}
                          className={`h-6 cursor-pointer rounded-md px-2.5 text-[11px] font-medium transition ${
                            styleTab === 'subtitle' ? 'bg-white text-[#161618] shadow-xs' : 'text-[#52525b]'
                          }`}
                        >
                          字幕样式
                        </button>
                        <button
                          type="button"
                          onClick={() => setStyleTab('disclaimer')}
                          className={`h-6 cursor-pointer rounded-md px-2.5 text-[11px] font-medium transition ${
                            styleTab === 'disclaimer' ? 'bg-white text-[#161618] shadow-xs' : 'text-[#52525b]'
                          }`}
                        >
                          底部声明
                        </button>
                      </div>
                      {styleTab === 'subtitle' ? (
                        <button
                          type="button"
                          onClick={() => setSubStyle({ font: 'songti_bold', font_size: 67, center_y: 1495 })}
                          className="cursor-pointer text-[11px] text-[#71717a] hover:text-[#161618]"
                        >
                          恢复推荐
                        </button>
                      ) : (
                        <button
                          type="button"
                          onClick={() => setDiscEnabled((v) => !v)}
                          className={`h-6 cursor-pointer rounded-full px-2.5 text-[10.5px] font-medium transition ${
                            discEnabled
                              ? 'bg-[#161618] text-white'
                              : 'border border-black/[0.12] bg-white text-[#52525b]'
                          }`}
                        >
                          {discEnabled ? '显示中 · 点此去掉' : '已隐藏 · 点此开启'}
                        </button>
                      )}
                    </div>

                    {styleTab === 'subtitle' ? (
                      <>
                    {/* Font selector */}
                    <div className="grid grid-cols-3 gap-1 rounded-lg bg-black/[0.05] p-0.5">
                      {(
                        [
                          { id: 'songti_bold', label: '宋体粗' },
                          { id: 'songti_regular', label: '宋体' },
                          { id: 'bold', label: '黑体粗' },
                        ] as const
                      ).map((opt) => (
                        <button
                          key={opt.id}
                          type="button"
                          onClick={() => setSubStyle((s) => ({ ...s, font: opt.id }))}
                          className={`h-7 cursor-pointer rounded-md text-[11.5px] font-medium transition ${
                            subStyle.font === opt.id
                              ? 'bg-white text-[#161618] shadow-xs'
                              : 'text-[#52525b] hover:text-[#161618]'
                          }`}
                        >
                          {opt.label}
                        </button>
                      ))}
                    </div>

                    {/* Y position slider */}
                    <label className="block space-y-1">
                      <div className="flex items-center justify-between text-[11px] text-[#52525b]">
                        <span>上下位置（避开嘴巴）</span>
                        <span className="font-mono text-[#161618]">Y = {subStyle.center_y}</span>
                      </div>
                      <input
                        type="range"
                        min={1100}
                        max={1555}
                        step={5}
                        value={subStyle.center_y}
                        onChange={(e) => setSubStyle((s) => ({ ...s, center_y: Number(e.target.value) }))}
                        className="h-1.5 w-full cursor-pointer accent-[#161618]"
                      />
                    </label>

                    {/* Font size slider */}
                    <label className="block space-y-1">
                      <div className="flex items-center justify-between text-[11px] text-[#52525b]">
                        <span>字号大小</span>
                        <span className="font-mono text-[#161618]">{subStyle.font_size} px</span>
                      </div>
                      <input
                        type="range"
                        min={52}
                        max={82}
                        step={1}
                        value={subStyle.font_size}
                        onChange={(e) => setSubStyle((s) => ({ ...s, font_size: Number(e.target.value) }))}
                        className="h-1.5 w-full cursor-pointer accent-[#161618]"
                      />
                    </label>

                    {/* Actions */}
                    <div className="flex items-center gap-1.5 pt-0.5">
                      <button
                        type="button"
                        disabled={savingDefaultStyle}
                        onClick={handleSaveDefaultSubtitleStyle}
                        className="flex h-7 flex-1 cursor-pointer items-center justify-center rounded-lg border border-black/[0.12] bg-white px-2 text-[11.5px] font-medium text-[#161618] transition hover:bg-[#f1f1f4] disabled:opacity-50"
                      >
                        {savingDefaultStyle ? '保存中…' : '存为全局默认'}
                      </button>
                      {!isReadOnlyArchive && !isWorking && (
                        <button
                          type="button"
                          disabled={rerenderingStyle}
                          onClick={handleRerenderSubtitleStyleNow}
                          className="flex h-7 flex-1 cursor-pointer items-center justify-center gap-1 rounded-lg bg-[#161618] px-2 text-[11.5px] font-medium text-white transition hover:bg-[#2c2c30] disabled:opacity-50"
                        >
                          {rerenderingStyle ? <Loader2 className="size-3 animate-spin" /> : null}
                          {rerenderingStyle ? '提交中…' : '¥0 重渲本条'}
                        </button>
                      )}
                    </div>
                    <p className="text-[10.5px] leading-snug text-[#71717a]">
                      旧版画面原字幕已压进视频；点「¥0 重渲本条」将按上方位置与字体生成新版替换（零扣费）。
                    </p>
                      </>
                    ) : (
                      <>
                        <textarea
                          rows={3}
                          disabled={!discEnabled}
                          value={discText}
                          onChange={(e) => setDiscText(e.target.value)}
                          placeholder="每行一条（最多 3 行）；点右上角按钮可彻底去掉底部声明"
                          className="w-full resize-none rounded-lg border border-black/[0.1] bg-white p-2 text-[11.5px] leading-snug text-[#141416] outline-none focus:border-[#161618] disabled:bg-[#efeff2] disabled:text-[#9c9ca5]"
                        />
                        <div className="flex items-center gap-1.5 pt-0.5">
                          <button
                            type="button"
                            disabled={savingDefaultDisc}
                            onClick={handleSaveDefaultDisclaimer}
                            className="flex h-7 flex-1 cursor-pointer items-center justify-center rounded-lg border border-black/[0.12] bg-white px-2 text-[11.5px] font-medium text-[#161618] transition hover:bg-[#f1f1f4] disabled:opacity-50"
                          >
                            {savingDefaultDisc ? '保存中…' : '存为全局默认'}
                          </button>
                          {!isReadOnlyArchive && !isWorking && (
                            <button
                              type="button"
                              disabled={rerenderingDisc}
                              onClick={handleRerenderDisclaimerNow}
                              className="flex h-7 flex-1 cursor-pointer items-center justify-center gap-1 rounded-lg bg-[#161618] px-2 text-[11.5px] font-medium text-white transition hover:bg-[#2c2c30] disabled:opacity-50"
                            >
                              {rerenderingDisc ? <Loader2 className="size-3 animate-spin" /> : null}
                              {rerenderingDisc ? '提交中…' : discEnabled ? '¥0 重渲声明' : '¥0 去掉声明'}
                            </button>
                          )}
                        </div>
                      </>
                    )}
                  </div>
                </motion.div>
              )}
            </AnimatePresence>

            {/* Live Audio Mix Tuner Panel (Voice & BGM Volume) */}
            <AnimatePresence>
              {mixOpen && (
                <motion.div
                  initial={{ opacity: 0, height: 0 }}
                  animate={{ opacity: 1, height: 'auto' }}
                  exit={{ opacity: 0, height: 0 }}
                  className="mt-2.5 w-full shrink-0 overflow-hidden rounded-xl border border-black/[0.08] bg-[#f8f8f9]"
                >
                  <div className="space-y-2.5 p-3 text-[11.5px]">
                    <div className="flex items-center justify-between">
                      <div className="flex items-center gap-1.5">
                        <span className="font-medium text-[#161618]">人声与 BGM 音量</span>
                        {liveMixActive && (
                          <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-1.5 py-0.5 text-[10px] font-medium text-emerald-700">
                            <span className="size-1.5 animate-pulse rounded-full bg-emerald-500" />
                            实时试听
                          </span>
                        )}
                      </div>
                      <button
                        type="button"
                        onClick={() => setAudioMix({ voice_gain_db: 0.0, bgm_gain_db: -32.0, bgm_muted: false })}
                        className="cursor-pointer text-[11px] text-[#71717a] hover:text-[#161618]"
                      >
                        恢复推荐
                      </button>
                    </div>

                    {/* Voice gain slider */}
                    <label className="block space-y-1">
                      <div className="flex items-center justify-between text-[11px] text-[#52525b]">
                        <span>人声音量（标准 0 dB）</span>
                        <span className="font-mono text-[#161618]">
                          {audioMix.voice_gain_db >= 0 ? '+' : ''}
                          {audioMix.voice_gain_db.toFixed(1)} dB
                        </span>
                      </div>
                      <input
                        type="range"
                        min={-6}
                        max={4}
                        step={0.5}
                        value={audioMix.voice_gain_db}
                        onChange={(e) => {
                          setAudioMix((m) => ({ ...m, voice_gain_db: Number(e.target.value) }))
                          if (liveMixActive && videoRef.current?.paused) {
                            videoRef.current.play().catch(() => {})
                          }
                        }}
                        className="h-1.5 w-full cursor-pointer accent-[#161618]"
                      />
                    </label>

                    {/* BGM gain slider + mute toggle */}
                    <div className="space-y-1">
                      <div className="flex items-center justify-between text-[11px] text-[#52525b]">
                        <span>背景音乐 BGM（推荐 -32 dB）</span>
                        <div className="flex items-center gap-2">
                          <span className="font-mono text-[#161618]">
                            {audioMix.bgm_muted ? '已静音' : `${audioMix.bgm_gain_db.toFixed(1)} dB`}
                          </span>
                          <button
                            type="button"
                            onClick={() => setAudioMix((m) => ({ ...m, bgm_muted: !m.bgm_muted }))}
                            className={`inline-flex h-5 cursor-pointer items-center gap-0.5 rounded px-1.5 text-[10.5px] font-medium transition ${
                              audioMix.bgm_muted
                                ? 'bg-[#161618] text-white'
                                : 'border border-black/[0.12] bg-white text-[#52525b] hover:text-[#161618]'
                            }`}
                          >
                            {audioMix.bgm_muted ? <VolumeX className="size-3" /> : <Volume2 className="size-3" />}
                            {audioMix.bgm_muted ? '恢复' : '静音'}
                          </button>
                        </div>
                      </div>
                      <input
                        type="range"
                        min={-50}
                        max={-16}
                        step={1}
                        disabled={audioMix.bgm_muted}
                        value={audioMix.bgm_gain_db}
                        onChange={(e) => {
                          setAudioMix((m) => ({ ...m, bgm_gain_db: Number(e.target.value), bgm_muted: false }))
                          if (liveMixActive && videoRef.current?.paused) {
                            videoRef.current.play().catch(() => {})
                          }
                        }}
                        className="h-1.5 w-full cursor-pointer accent-[#161618] disabled:opacity-40"
                      />
                    </div>

                    {/* Actions */}
                    <div className="flex items-center gap-1.5 pt-0.5">
                      <button
                        type="button"
                        disabled={savingDefaultMix}
                        onClick={handleSaveDefaultAudioMix}
                        className="flex h-7 flex-1 cursor-pointer items-center justify-center rounded-lg border border-black/[0.12] bg-white px-2 text-[11.5px] font-medium text-[#161618] transition hover:bg-[#f1f1f4] disabled:opacity-50"
                      >
                        {savingDefaultMix ? '保存中…' : '存为全局默认'}
                      </button>
                      {!isReadOnlyArchive && !isWorking && (
                        <button
                          type="button"
                          disabled={rerenderingMix}
                          onClick={handleRerenderAudioMixNow}
                          className="flex h-7 flex-1 cursor-pointer items-center justify-center gap-1 rounded-lg bg-[#161618] px-2 text-[11.5px] font-medium text-white transition hover:bg-[#2c2c30] disabled:opacity-50"
                        >
                          {rerenderingMix ? <Loader2 className="size-3 animate-spin" /> : null}
                          {rerenderingMix ? '提交中…' : '¥0 重混本条'}
                        </button>
                      )}
                    </div>
                    <p className="text-[10.5px] leading-snug text-[#71717a]">
                      打开本面板即自动切换为纯人声+BGM双轨实时试听，边拖滑块边听效果；满意后点「¥0 重混本条」固化进成品。
                    </p>
                  </div>
                </motion.div>
              )}
            </AnimatePresence>
          </section>

          {/* Right: Synced Script + Minimal Quick-Mark + Consolidated Rework Tray */}
          <section className="xm-surface-card flex min-h-0 flex-col overflow-hidden">
            <div className="flex items-center justify-between border-b border-black/[0.055] px-5 py-3">
              <div className="flex items-center gap-2">
                <span className="text-[13.5px] font-semibold text-[#161618]">成片文稿</span>
                <span className="font-mono text-[11px] text-[#9c9ca5]">{activeVer}</span>
              </div>
              {softHints.length > 0 && (
                <div className="relative">
                  <button
                    type="button"
                    onClick={() => setHintsOpen((v) => !v)}
                    className="inline-flex cursor-pointer items-center gap-1 rounded-full bg-amber-50 px-2.5 py-0.5 text-[11px] font-medium text-amber-800 hover:bg-amber-100"
                  >
                    <AlertCircle className="size-3" />
                    {softHints.length} 处听感提醒
                  </button>
                  {hintsOpen && (
                    <div className="absolute top-7 right-0 z-30 w-72 rounded-2xl border border-black/[0.08] bg-white p-3 shadow-xl">
                      <div className="mb-1.5 flex items-center justify-between text-[11.5px] font-semibold text-[#141416]">
                        <span>听感自检提醒（点击可跳转试听）</span>
                        <button
                          type="button"
                          onClick={() => setHintsOpen(false)}
                          className="cursor-pointer text-[#71717a] hover:text-[#141416]"
                        >
                          <X className="size-3.5" />
                        </button>
                      </div>
                      <div className="space-y-1">
                        {softHints.map((raw, idx) => {
                          const h = humanizeAudioHint(raw)
                          const paraObj =
                            h.paraIdx && detail.voice_meta?.paragraphs
                              ? detail.voice_meta.paragraphs[h.paraIdx - 1]
                              : null
                          return (
                            <button
                              key={idx}
                              type="button"
                              onClick={() => {
                                if (paraObj) seekTo(paraObj.start)
                                setHintsOpen(false)
                              }}
                              className="flex w-full cursor-pointer items-start justify-between gap-2 rounded-xl bg-[#fafafa] px-2.5 py-1.5 text-left text-[11.5px] text-[#3f3f46] hover:bg-amber-50 hover:text-amber-950"
                            >
                              <span>{h.label}</span>
                              {paraObj && (
                                <span className="shrink-0 font-mono text-[10.5px] text-[#71717a]">
                                  {fmtTime(paraObj.start)}
                                </span>
                              )}
                            </button>
                          )
                        })}
                      </div>
                    </div>
                  )}
                </div>
              )}
            </div>

            {/* Version Change Summary Strip (shows exact delta of v1 / v2 / vN at a glance) */}
            {(versions.length > 1 || activeVersionMeta.labels.length > 0) && (
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-black/[0.055] bg-[#f8f8f9] px-5 py-2.5 text-[11.5px]">
                <div className="flex min-w-0 flex-wrap items-center gap-1.5">
                  <span className="shrink-0 rounded-md bg-[#161618] px-1.5 py-0.5 font-mono text-[10.5px] font-medium text-white">
                    {activeVer}
                  </span>
                  {activeVersionMeta.labels.length > 0 ? (
                    activeVersionMeta.labels.map((lb, idx) => (
                      <span
                        key={idx}
                        className="inline-flex items-center rounded-md border border-black/[0.08] bg-white px-2 py-0.5 text-[11px] text-[#27272a]"
                      >
                        {lb}
                      </span>
                    ))
                  ) : (
                    <span className="text-[#52525b]">初始自动出片版本（配音 + 实拍配镜 + 5 锚点对口型）</span>
                  )}
                </div>
                <div className="flex shrink-0 items-center gap-2 font-mono text-[11px] text-[#71717a]">
                  {detail.subtitle_style && (
                    <span>
                      {detail.subtitle_style.font === 'bold'
                        ? '黑体'
                        : detail.subtitle_style.font === 'songti_regular'
                          ? '宋体'
                          : '宋体粗'}
                      ·Y{detail.subtitle_style.center_y}
                    </span>
                  )}
                  {detail.audio_mix && (
                    <span>
                      人声{detail.audio_mix.voice_gain_db >= 0 ? '+' : ''}
                      {detail.audio_mix.voice_gain_db.toFixed(1)}/BGM
                      {detail.audio_mix.bgm_muted ? '静音' : `${detail.audio_mix.bgm_gain_db.toFixed(0)}dB`}
                    </span>
                  )}
                  {activeVersionMeta.cost !== null && (
                    <span className="rounded bg-emerald-50 px-1.5 py-0.5 font-medium text-emerald-700">
                      {activeVersionMeta.cost === 0 ? '¥0' : `~¥${activeVersionMeta.cost.toFixed(2)}`}
                    </span>
                  )}
                </div>
              </div>
            )}

            {/* Minimal Inline "Modify Here" Composer */}
            <AnimatePresence>
              {composerOpen && composerLoc?.valid && (
                <motion.div
                  initial={{ opacity: 0, height: 0 }}
                  animate={{ opacity: 1, height: 'auto' }}
                  exit={{ opacity: 0, height: 0 }}
                  className="overflow-hidden border-b border-black/[0.07] bg-[#f8f8f9]"
                >
                  <div className="space-y-2.5 px-5 py-3.5">
                    <div className="flex items-center justify-between">
                      <span className="font-mono text-[12px] font-semibold text-[#161618]">
                        {fmtTime(composerLoc.time_sec ?? currentTime)} · 标记问题
                      </span>
                      <button
                        type="button"
                        onClick={() => {
                          setAtPickerOpen(false)
                          setComposerOpen(false)
                        }}
                        className="cursor-pointer text-[#71717a] hover:text-[#161618]"
                      >
                        <X className="size-4" />
                      </button>
                    </div>

                    {/* Focused Action Chips: only 换画面 (with visual picker) and 删整句 */}
                    {(composerLoc.applicable_quick_actions?.includes('swap_broll') ||
                      composerLoc.applicable_quick_actions?.includes('delete_segment')) && (
                      <div className="flex flex-wrap gap-2">
                        {composerLoc.applicable_quick_actions?.includes('swap_broll') && (
                          <button
                            type="button"
                            onClick={() => {
                              setBrollPickerOpen((open) => {
                                const next = !open
                                if (next) {
                                  setAtPickerOpen(false)
                                } else if (composerChars.length > 0 && !lockedMention) {
                                  setAtPickerOpen(true)
                                }
                                return next
                              })
                            }}
                            className={`h-8 cursor-pointer rounded-full border px-3.5 text-[12px] font-medium transition ${
                              brollPickerOpen
                                ? 'border-[#161618] bg-[#161618] text-white'
                                : 'border-black/[0.1] bg-white text-[#161618] hover:border-[#161618] hover:bg-[#161618] hover:text-white'
                            }`}
                          >
                            {brollPickerOpen ? '收起画面挑选' : '换画面'}
                          </button>
                        )}
                        {composerLoc.applicable_quick_actions?.includes('delete_segment') && (
                          <button
                            type="button"
                            onClick={() => {
                              setAtPickerOpen(false)
                              setBrollPickerOpen(false)
                              addQuickItem('delete_segment')
                            }}
                            className="h-8 cursor-pointer rounded-full border border-red-200 bg-white px-3.5 text-[12px] font-medium text-[#dc2626] hover:border-[#dc2626] hover:bg-[#dc2626] hover:text-white"
                          >
                            删整句
                          </button>
                        )}
                      </div>
                    )}

                    {/* Natural Language Input — inline locked @pill + fixed "改成：" + one-click 直接删除 */}
                    <div className="space-y-2">
                      <div className="flex items-center gap-2">
                        <div
                          className={`flex min-h-9 flex-1 items-center gap-2 rounded-full border px-3 py-1 transition ${
                            atPickerOpen
                              ? 'cursor-not-allowed border-black/[0.08] bg-[#efeff2]'
                              : 'border-black/[0.1] bg-white focus-within:border-[#161618]'
                          }`}
                        >
                          {lockedMention && !atPickerOpen && (
                            <>
                              <span className="inline-flex max-w-[235px] shrink-0 items-center gap-1 rounded-full bg-[#161618] px-2.5 py-0.5 text-[11.5px] text-white">
                                <span className="truncate">@「{lockedMention.text}」</span>
                                <span className="shrink-0 text-white/70">
                                  ·{' '}
                                  {lockedMention.edit_scope === 'subtitle_only'
                                    ? '仅改字幕'
                                    : lockedMention.edit_scope === 'subtitle_audio'
                                      ? '改字+重配音'
                                      : '改字+配音+口型'}
                                </span>
                                <button
                                  type="button"
                                  onClick={() => {
                                    setLockedMention(null)
                                    setNoteInput('')
                                    window.setTimeout(() => noteInputRef.current?.focus(), 0)
                                  }}
                                  className="ml-0.5 shrink-0 cursor-pointer text-white/65 hover:text-white"
                                >
                                  <X className="size-3" />
                                </button>
                              </span>
                              <span className="shrink-0 select-none text-[12.5px] font-medium text-[#161618]">
                                改成：
                              </span>
                            </>
                          )}
                          <input
                            ref={noteInputRef}
                            value={noteInput}
                            disabled={atPickerOpen}
                            onChange={(e) => handleNoteInputChange(e.target.value, e.target.selectionStart)}
                            onKeyDown={(e) => {
                              if (e.key === 'Backspace' && !noteInput && lockedMention && !atPickerOpen) {
                                e.preventDefault()
                                setLockedMention(null)
                                return
                              }
                              if (e.key === 'Enter' && !compiling && !atPickerOpen) {
                                handleCompileNaturalLanguage()
                              }
                            }}
                            placeholder={
                              atPickerOpen
                                ? '先在下方选中字词并选改动类型，完成后继续输入…'
                                : lockedMention
                                  ? '输入最终要改成的完整字词（回车加入待返工）'
                                  : '输入 @ 选中本句字词并选改动类型，或直接说明怎么改…'
                            }
                            className={`h-7 min-w-0 flex-1 bg-transparent text-[12.5px] outline-none placeholder:text-[#a1a1aa] ${
                              atPickerOpen ? 'cursor-not-allowed text-[#71717a]' : 'text-[#161618]'
                            }`}
                          />
                          {lockedMention && !atPickerOpen && !noteInput.trim() && (
                            <button
                              type="button"
                              onClick={() => handleCompileNaturalLanguage(true)}
                              className="shrink-0 cursor-pointer rounded-full border border-black/[0.12] bg-[#f8f8f9] px-2.5 py-0.5 text-[11px] font-medium text-[#52525b] hover:border-[#dc2626]/40 hover:bg-red-50 hover:text-[#dc2626]"
                            >
                              直接删除
                            </button>
                          )}
                        </div>
                        <button
                          type="button"
                          disabled={compiling || !noteInput.trim() || atPickerOpen}
                          onClick={() => handleCompileNaturalLanguage()}
                          className="flex size-9 shrink-0 cursor-pointer items-center justify-center rounded-full bg-[#161618] text-white hover:bg-[#2c2c30] disabled:cursor-not-allowed disabled:opacity-40"
                        >
                          {compiling ? <Loader2 className="size-3.5 animate-spin" /> : <Send className="size-3.5" />}
                        </button>
                      </div>

                      {/* Scoped Visual B-roll Selector when user clicks "换画面" */}
                      <AnimatePresence>
                        {brollPickerOpen && (
                          <motion.div
                            initial={{ opacity: 0, y: -4 }}
                            animate={{ opacity: 1, y: 0 }}
                            exit={{ opacity: 0, y: -4 }}
                            transition={{ duration: 0.14 }}
                            className="space-y-2.5 rounded-2xl border border-black/[0.1] bg-white p-3.5 shadow-sm"
                          >
                            <div className="flex items-center justify-between gap-2">
                              <div className="min-w-0 text-[12px]">
                                <span className="font-medium text-[#161618]">
                                  先选画面范围
                                  {composerLoc?.shot_detail && (
                                    <span className="ml-1.5 font-mono text-[11px] font-normal text-[#71717a]">
                                      {fmtTime(composerLoc.shot_detail.start)}–{fmtTime(composerLoc.shot_detail.end)}
                                    </span>
                                  )}
                                </span>
                                {composerLoc?.shot_detail?.description && (
                                  <span className="ml-2 text-[11px] text-[#71717a]">
                                    当前：{composerLoc.shot_detail.description}
                                  </span>
                                )}
                              </div>
                              <button
                                type="button"
                                onClick={() => setBrollPickerOpen(false)}
                                className="shrink-0 cursor-pointer text-[11.5px] text-[#71717a] hover:text-[#161618]"
                              >
                                取消
                              </button>
                            </div>

                            {/* Scene Scope Pills (narrow choice to a focused scope first) */}
                            <div className="flex flex-wrap items-center gap-1.5">
                              <button
                                type="button"
                                onClick={() => {
                                  setBrollPickerCategory('recommended')
                                  setBrollPickerQuery('')
                                }}
                                className={`cursor-pointer rounded-full border px-2.5 py-0.5 text-[11.5px] font-medium transition ${
                                  brollPickerCategory === 'recommended' && !brollPickerQuery.trim()
                                    ? 'border-[#161618] bg-[#161618] text-white'
                                    : 'border-black/[0.1] bg-[#f8f8f9] text-[#52525b] hover:border-[#161618] hover:text-[#161618]'
                                }`}
                              >
                                本句推荐 (4)
                              </button>
                              {brollCategories.map((cat) => {
                                const active = brollPickerCategory === cat.name && !brollPickerQuery.trim()
                                return (
                                  <button
                                    key={cat.name}
                                    type="button"
                                    onClick={() => {
                                      setBrollPickerCategory(cat.name)
                                      setBrollPickerQuery('')
                                    }}
                                    className={`cursor-pointer rounded-full border px-2.5 py-0.5 text-[11.5px] font-medium transition ${
                                      active
                                        ? 'border-[#161618] bg-[#161618] text-white'
                                        : 'border-black/[0.1] bg-[#f8f8f9] text-[#52525b] hover:border-[#161618] hover:text-[#161618]'
                                    }`}
                                  >
                                    {cat.name} ({cat.count})
                                  </button>
                                )
                              })}
                            </div>

                            {/* Compact kind filter + keyword search */}
                            <div className="flex items-center gap-2">
                              <div className="flex shrink-0 items-center rounded-full border border-black/[0.08] bg-[#f8f8f9] p-0.5 text-[11px]">
                                {(
                                  [
                                    { k: 'all' as const, label: '全部' },
                                    { k: 'video' as const, label: '视频' },
                                    { k: 'photo' as const, label: '图片' },
                                  ] as const
                                ).map((opt) => (
                                  <button
                                    key={opt.k}
                                    type="button"
                                    onClick={() => setBrollPickerKind(opt.k)}
                                    className={`cursor-pointer rounded-full px-2 py-0.5 font-medium transition ${
                                      brollPickerKind === opt.k
                                        ? 'bg-white text-[#161618] shadow-xs'
                                        : 'text-[#71717a] hover:text-[#161618]'
                                    }`}
                                  >
                                    {opt.label}
                                  </button>
                                ))}
                              </div>
                              <input
                                value={brollPickerQuery}
                                onChange={(e) => setBrollPickerQuery(e.target.value)}
                                placeholder="或搜具体场景：北航、实验室、图书馆…"
                                className="h-7 flex-1 rounded-full border border-black/[0.1] bg-[#f8f8f9] px-3 text-[11.5px] outline-none focus:border-[#161618] focus:bg-white"
                              />
                            </div>

                            {brollPickerLoading && scopedBrollChoices.length === 0 ? (
                              <div className="flex items-center gap-2 py-4 text-[12px] text-[#71717a]">
                                <Loader2 className="size-3.5 animate-spin" />
                                正在加载该范围素材…
                              </div>
                            ) : scopedBrollChoices.length === 0 ? (
                              <div className="py-4 text-center text-[12px] text-[#a1a1aa]">
                                该范围暂无匹配素材，试试切换上方场景分类
                              </div>
                            ) : (
                              <div className="grid max-h-52 grid-cols-4 gap-2 overflow-y-auto pr-0.5">
                                {scopedBrollChoices.map((b) => (
                                  <button
                                    key={b.id}
                                    type="button"
                                    onClick={() => handlePickBrollInComposer(b)}
                                    className="group relative aspect-[4/5] cursor-pointer overflow-hidden rounded-xl border border-black/[0.08] bg-[#f4f4f6] text-left transition hover:border-[#161618]"
                                  >
                                    <img
                                      src={b.thumb_url}
                                      alt={b.description || b.id}
                                      className="h-full w-full object-cover transition duration-200 group-hover:scale-105"
                                    />
                                    <span className="absolute top-1 right-1 rounded bg-black/55 px-1 py-0.5 text-[9px] text-white">
                                      {b.type === 'video' ? '视频' : '图'}
                                    </span>
                                    <div className="absolute inset-x-0 bottom-0 truncate bg-gradient-to-t from-black/80 via-black/55 to-transparent px-1.5 pt-3 pb-1 text-[10px] text-white">
                                      {b.description || b.school || b.id}
                                    </div>
                                  </button>
                                ))}
                              </div>
                            )}
                          </motion.div>
                        )}
                      </AnimatePresence>

                      {/* Native-Style Seamless @ Picker + Mandatory 3-Column Edit Type Row */}
                      <AnimatePresence>
                        {atPickerOpen && composerChars.length > 0 && (
                          <motion.div
                            initial={{ opacity: 0, y: -4 }}
                            animate={{ opacity: 1, y: 0 }}
                            exit={{ opacity: 0, y: -4 }}
                            transition={{ duration: 0.14 }}
                            className="space-y-3 rounded-2xl border border-black/[0.1] bg-white p-4 shadow-sm"
                          >
                            <div className="flex items-center justify-between text-[12px]">
                              <span className="font-medium text-[#161618]">
                                {pickedCharRange ? (
                                  <>
                                    已选「<span className="font-semibold">{pickedCharRange.text}</span>」，请选改动类型
                                  </>
                                ) : (
                                  '单击或拖选本句中要改的字词'
                                )}
                              </span>
                              <div className="flex items-center gap-3 text-[11.5px] text-[#71717a]">
                                {pickedCharRange && (
                                  <button
                                    type="button"
                                    onClick={() => {
                                      setCharSelStart(null)
                                      setCharSelEnd(null)
                                    }}
                                    className="cursor-pointer hover:text-[#161618]"
                                  >
                                    重选
                                  </button>
                                )}
                                <button
                                  type="button"
                                  onClick={handleCancelAtPicker}
                                  className="cursor-pointer hover:text-[#161618]"
                                >
                                  取消
                                </button>
                              </div>
                            </div>

                            <div
                              className="flex flex-wrap gap-y-1 select-none rounded-xl border border-black/[0.06] bg-[#f8f8f9] px-3 py-2.5 leading-[1.85]"
                              onMouseLeave={() => isCharDragging && setIsCharDragging(false)}
                            >
                              {composerChars.map((ch, idx) => {
                                const selected =
                                  pickedCharRange !== null && idx >= pickedCharRange.lo && idx <= pickedCharRange.hi
                                return (
                                  <span
                                    key={idx}
                                    onMouseDown={(e) => {
                                      e.preventDefault()
                                      setCharSelStart(idx)
                                      setCharSelEnd(idx)
                                      setIsCharDragging(true)
                                    }}
                                    onMouseEnter={() => {
                                      if (isCharDragging) setCharSelEnd(idx)
                                    }}
                                    onMouseUp={() => setIsCharDragging(false)}
                                    className={`cursor-pointer rounded px-0.5 text-[15.5px] transition ${
                                      selected
                                        ? 'bg-[#161618] font-medium text-white'
                                        : 'text-[#161618] hover:bg-black/[0.07]'
                                    }`}
                                  >
                                    {ch}
                                  </span>
                                )
                              })}
                            </div>

                            <div
                              className={`grid grid-cols-3 gap-2 transition ${
                                pickedCharRange ? 'opacity-100' : 'pointer-events-none opacity-40'
                              }`}
                            >
                              <button
                                type="button"
                                disabled={!pickedCharRange}
                                onClick={() => handleConfirmAtPickWithScope('subtitle_only')}
                                className="flex cursor-pointer flex-col items-start rounded-xl border border-black/[0.1] bg-[#fafafa] px-3 py-2.5 text-left transition hover:border-[#161618] hover:bg-white"
                              >
                                <div className="flex w-full items-center justify-between gap-1">
                                  <span className="text-[12.5px] font-semibold text-[#161618]">仅改字幕</span>
                                  <span className="font-mono text-[11px] text-[#71717a]">¥0</span>
                                </div>
                                <span className="mt-1 text-[11px] text-[#71717a]">只改屏幕文字，不动声音</span>
                              </button>

                              <button
                                type="button"
                                disabled={!pickedCharRange}
                                onClick={() => handleConfirmAtPickWithScope('subtitle_audio')}
                                className="flex cursor-pointer flex-col items-start rounded-xl border border-black/[0.1] bg-[#fafafa] px-3 py-2.5 text-left transition hover:border-[#161618] hover:bg-white"
                              >
                                <div className="flex w-full items-center justify-between gap-1">
                                  <span className="text-[12.5px] font-semibold text-[#161618]">改字+重配音</span>
                                  <span className="font-mono text-[11px] text-[#71717a]">¥0.03</span>
                                </div>
                                <span className="mt-1 text-[11px] text-[#71717a]">重配本段声音，不动口型</span>
                              </button>

                              <button
                                type="button"
                                disabled={!pickedCharRange || !composerLoc?.is_lipsync_anchor}
                                onClick={() => handleConfirmAtPickWithScope('subtitle_audio_lipsync')}
                                className={`flex flex-col items-start rounded-xl border px-3 py-2.5 text-left transition ${
                                  composerLoc?.is_lipsync_anchor
                                    ? 'cursor-pointer border-black/[0.1] bg-[#fafafa] hover:border-[#161618] hover:bg-white'
                                    : 'cursor-not-allowed border-black/[0.06] bg-[#f4f4f6] opacity-60'
                                }`}
                              >
                                <div className="flex w-full items-center justify-between gap-1">
                                  <span className="text-[12.5px] font-semibold text-[#161618]">改字+配音+口型</span>
                                  {composerLoc?.is_lipsync_anchor && (
                                    <span className="font-mono text-[11px] text-[#71717a]">~¥0.45</span>
                                  )}
                                </div>
                                <span className="mt-1 text-[11px] text-[#71717a]">
                                  {composerLoc?.is_lipsync_anchor ? '同步重做本句露脸口型' : '本句未出镜，无需改口型'}
                                </span>
                              </button>
                            </div>
                          </motion.div>
                        )}
                      </AnimatePresence>
                    </div>
                  </div>
                </motion.div>
              )}
            </AnimatePresence>

            {/* Synced Scrollable Script List (softly dimmed while @ or B-roll picker is open) */}
            <div
              className={`flex-1 overflow-y-auto px-4 py-3 transition-opacity duration-150 ${
                atPickerOpen || brollPickerOpen ? 'pointer-events-none opacity-35' : 'opacity-100'
              }`}
            >
              <div className="space-y-1">
                {detail.script?.segments.map((seg) => {
                  const tm = segTimings[seg.id]
                  const isActive = activeSegId === seg.id
                  const isAvatar = seg.visual_type === 'avatar'
                  return (
                    <div
                      key={seg.id}
                      onClick={() => tm && seekTo(segSeekTime(tm))}
                      className={`group flex cursor-pointer items-start justify-between gap-3 rounded-xl px-3 py-2.5 transition ${
                        isActive ? 'bg-[#f2f2f4] ring-1 ring-black/[0.06]' : 'hover:bg-[#f8f8f9]'
                      }`}
                    >
                      <div className="flex min-w-0 flex-1 items-start gap-3">
                        <span
                          className={`mt-0.5 shrink-0 font-mono text-[11px] ${
                            isActive ? 'font-semibold text-[#161618]' : 'text-[#a1a1aa]'
                          }`}
                        >
                          {tm ? fmtTime(tm.start) : '—'}
                        </span>
                        <p
                          className={`min-w-0 flex-1 text-[13.5px] leading-[1.7] ${
                            isActive ? 'font-medium text-[#161618]' : 'text-[#3f3f46]'
                          }`}
                        >
                          {seg.text}
                        </p>
                      </div>

                      <div className="flex shrink-0 items-center gap-1.5">
                        {isAvatar && (
                          <span className="rounded bg-[#efeff2] px-1.5 py-0.5 text-[10px] text-[#71717a]">出镜</span>
                        )}
                        {tm && !isApproved && !isWorking && (
                          <motion.button
                            type="button"
                            key={isActive ? `${seg.id}-active` : seg.id}
                            initial={isActive && !prefersReduced ? { opacity: 0, scale: 0.9, x: 4 } : false}
                            animate={{ opacity: 1, scale: 1, x: 0 }}
                            whileHover={prefersReduced ? undefined : { scale: 1.05 }}
                            whileTap={prefersReduced ? undefined : { scale: 0.96 }}
                            transition={{ type: 'spring', stiffness: 520, damping: 28 }}
                            onClick={(e) => {
                              e.stopPropagation()
                              const targetSec = segSeekTime(tm)
                              seekTo(targetSec)
                              openComposerAt(targetSec)
                            }}
                            className={`inline-flex cursor-pointer items-center gap-1.5 rounded-full px-3 py-1 text-[11.5px] font-medium transition ${
                              isActive
                                ? 'bg-[#161618] text-white shadow-[0_6px_16px_-4px_rgba(22,22,24,0.48)] ring-2 ring-amber-400/50 hover:bg-[#27272a]'
                                : 'bg-[#161618] text-white opacity-0 translate-x-1 shadow-sm group-hover:translate-x-0 group-hover:opacity-100 hover:bg-[#27272a]'
                            }`}
                          >
                            {isActive && (
                              <span className="relative flex size-2 shrink-0">
                                {!prefersReduced && (
                                  <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-amber-400 opacity-80" />
                                )}
                                <span className="relative inline-flex size-2 rounded-full bg-amber-400" />
                              </span>
                            )}
                            <PenLine className="size-3 shrink-0" />
                            <span>改此处</span>
                          </motion.button>
                        )}
                      </div>
                    </div>
                  )
                })}
              </div>
            </div>

            {/* Consolidated Rework Tray (persisted per run + version) */}
            {displayItems.length > 0 && (
              <div className="border-t border-black/[0.07] bg-[#fafafa] px-5 py-3.5">
                <div className="mb-2 flex items-center justify-between">
                  <span className="text-[12px] font-semibold text-[#161618]">
                    待返工（{displayItems.length}）
                    {missingScopeCount > 0 && (
                      <span className="ml-2 rounded-full bg-amber-100 px-2 py-0.5 text-[10.5px] font-medium text-amber-800">
                        {missingScopeCount} 处必选改动类型
                      </span>
                    )}
                  </span>
                  <button
                    type="button"
                    onClick={() => setReworkItems([])}
                    className="cursor-pointer text-[11.5px] text-[#71717a] hover:text-[#161618]"
                  >
                    清空
                  </button>
                </div>

                <div className="max-h-60 space-y-2 overflow-y-auto pr-0.5">
                  {displayItems.map((it) => {
                    const isDetailOpen = expandedDetailId === it.id
                    const isTextEdit = it.kind === 'executable' && it.action === 'edit_subtitle'
                    const chosenScope = (it.params?.edit_scope as TextEditScope | null | undefined) || null
                    const isMissingScope = isTextEdit && Boolean(it.scope_missing || (it.params?.scope_required && !chosenScope))
                    const isAvatarEdit = Boolean(it.params?.is_avatar)
                    const lsCost = Number(it.params?.lipsync_est_cost_cny ?? 0.45)
                    return (
                      <div
                        key={it.id}
                        className={`rounded-xl border px-3 py-2 text-[12px] ${
                          it.kind === 'unsupported'
                            ? 'border-black/[0.06] bg-[#f4f4f6] text-[#52525b]'
                            : it.kind === 'need_clarification' || isMissingScope
                              ? 'border-amber-300/80 bg-amber-50/75 text-[#27272a]'
                              : 'border-black/[0.08] bg-white text-[#161618]'
                        }`}
                      >
                        <div className="flex items-start justify-between gap-2">
                          <div className="min-w-0 flex-1">
                            <div className="flex flex-wrap items-center gap-2">
                              {typeof it.time_sec === 'number' && (
                                <button
                                  type="button"
                                  onClick={() => seekTo(it.time_sec!)}
                                  className="cursor-pointer font-mono text-[11px] text-[#71717a] hover:text-[#161618] hover:underline"
                                >
                                  {fmtTime(it.time_sec)}
                                </button>
                              )}
                              <span className="font-medium">
                                {it.kind === 'unsupported' ? `暂不支持：${it.label}` : it.label}
                              </span>
                              {it.kind === 'executable' && !isMissingScope && typeof it.est_cost_cny === 'number' && (
                                <span className="font-mono text-[10.5px] text-[#8a8a92]">
                                  {it.est_cost_cny > 0 ? `约¥${it.est_cost_cny.toFixed(2)}` : '¥0'}
                                </span>
                              )}
                              {isMissingScope && (
                                <span className="rounded bg-amber-200/80 px-1.5 py-0.5 text-[10px] font-semibold text-amber-900">
                                  必选改动类型
                                </span>
                              )}
                            </div>

                            {it.kind === 'executable' && it.scope_desc && !isMissingScope && (
                              <div className="mt-0.5 text-[11px] text-[#71717a]">{it.scope_desc}</div>
                            )}

                            {/* Mandatory 3-level Edit Scope Picker for EVERY wording/subtitle edit */}
                            {isTextEdit && (
                              <div className="mt-2 flex flex-wrap items-center gap-1.5">
                                <span className="text-[11px] font-medium text-[#52525b]">改动类型：</span>
                                {(
                                  [
                                    { key: 'subtitle_only' as const, label: '仅改字幕', cost: '¥0', disabled: false },
                                    { key: 'subtitle_audio' as const, label: '改字+重配音', cost: '¥0.03', disabled: false },
                                    {
                                      key: 'subtitle_audio_lipsync' as const,
                                      label: isAvatarEdit ? '改字+配音+口型' : '改口型（本句未出镜）',
                                      cost: isAvatarEdit ? `~¥${(0.03 + lsCost).toFixed(2)}` : '',
                                      disabled: !isAvatarEdit,
                                    },
                                  ] as const
                                ).map((opt) => {
                                  const active = chosenScope === opt.key
                                  return (
                                    <button
                                      key={opt.key}
                                      type="button"
                                      disabled={opt.disabled}
                                      onClick={() => handlePickTextEditScope(it.id, opt.key)}
                                      className={`flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-[11px] font-medium transition ${
                                        opt.disabled
                                          ? 'cursor-not-allowed border-black/[0.06] bg-[#f4f4f6] text-[#a1a1aa]'
                                          : active
                                            ? 'cursor-pointer border-[#161618] bg-[#161618] text-white'
                                            : 'cursor-pointer border-black/[0.14] bg-white text-[#27272a] hover:border-[#161618]'
                                      }`}
                                    >
                                      <span>{opt.label}</span>
                                      {opt.cost && (
                                        <span className={`font-mono text-[10px] ${active ? 'text-white/75' : 'text-[#71717a]'}`}>
                                          {opt.cost}
                                        </span>
                                      )}
                                    </button>
                                  )
                                })}
                              </div>
                            )}

                            {it.warnings?.length ? (
                              <div className="mt-1 text-[11px] text-amber-700">{it.warnings.join('；')}</div>
                            ) : null}

                            {it.kind === 'need_clarification' && (
                              <div className="mt-1.5 space-y-1.5">
                                <div className="text-[11.5px] text-[#52525b]">{it.question}</div>
                                <div className="flex flex-wrap gap-1.5">
                                  {(it.options || []).map((opt) => (
                                    <button
                                      key={opt}
                                      type="button"
                                      onClick={() => resolveClarification(it, opt)}
                                      className="cursor-pointer rounded-full border border-black/[0.12] bg-white px-2.5 py-0.5 text-[11px] hover:border-[#161618]"
                                    >
                                      {opt}
                                    </button>
                                  ))}
                                </div>
                              </div>
                            )}

                            {it.kind === 'unsupported' && (
                              <div className="mt-1 space-y-1.5">
                                <div className="text-[11.5px] text-[#71717a]">{it.reason}</div>
                                {it.alternatives?.length ? (
                                  <div className="flex flex-wrap gap-1.5">
                                    {it.alternatives.map((alt) => (
                                      <button
                                        key={alt.label}
                                        type="button"
                                        onClick={() => applyAlternative(it.id, alt, it.time_sec)}
                                        className="cursor-pointer rounded-full border border-black/[0.12] bg-white px-2.5 py-0.5 text-[11px] text-[#161618] hover:border-[#161618]"
                                      >
                                        替代：{alt.label}
                                      </button>
                                    ))}
                                  </div>
                                ) : null}
                              </div>
                            )}
                          </div>

                          <div className="flex shrink-0 items-center gap-1">
                            {it.kind === 'executable' &&
                              (it.action === 'swap_broll' || it.action === 'reroll_audio' || it.action === 'edit_subtitle') && (
                                <button
                                  type="button"
                                  onClick={() => setExpandedDetailId(isDetailOpen ? null : it.id)}
                                  className="inline-flex cursor-pointer items-center gap-1 rounded-full px-2 py-0.5 text-[11px] text-[#71717a] hover:bg-[#f2f2f4] hover:text-[#161618]"
                                >
                                  <SlidersHorizontal className="size-3" />
                                  微调
                                </button>
                              )}
                            <button
                              type="button"
                              onClick={() => setReworkItems((prev) => prev.filter((x) => x.id !== it.id))}
                              className="cursor-pointer p-1 text-[#a1a1aa] hover:text-[#161618]"
                            >
                              <Trash2 className="size-3.5" />
                            </button>
                          </div>
                        </div>

                        {/* On-Demand Collapsed Fine-Tuning Controls */}
                        <AnimatePresence>
                          {isDetailOpen && (
                            <motion.div
                              initial={{ opacity: 0, height: 0 }}
                              animate={{ opacity: 1, height: 'auto' }}
                              exit={{ opacity: 0, height: 0 }}
                              className="mt-2 overflow-hidden border-t border-black/[0.06] pt-2"
                            >
                              {it.action === 'swap_broll' && (
                                <div className="grid grid-cols-4 gap-1.5">
                                  {brollChoices.slice(0, 8).map((b) => (
                                    <button
                                      key={b.id}
                                      type="button"
                                      onClick={() => {
                                        updateItemParams(
                                          it.id,
                                          { asset_id: b.id, asset_desc: b.description || b.id },
                                          `换画面 → ${b.description || b.id}`
                                        )
                                        setExpandedDetailId(null)
                                      }}
                                      className="group relative aspect-[4/5] cursor-pointer overflow-hidden rounded-lg border border-black/[0.08]"
                                    >
                                      <img src={b.thumb_url} alt="" className="h-full w-full object-cover" />
                                      <div className="absolute inset-x-0 bottom-0 truncate bg-black/65 px-1 py-0.5 text-[9.5px] text-white">
                                        {b.description || b.school}
                                      </div>
                                    </button>
                                  ))}
                                </div>
                              )}
                              {it.action === 'reroll_audio' && (
                                <div className="flex flex-wrap items-center gap-1.5">
                                  <span className="text-[11px] text-[#71717a]">语速档位：</span>
                                  {[
                                    { key: 'slow', label: '偏慢' },
                                    { key: 'normal', label: '标准' },
                                    { key: 'fast', label: '偏快' },
                                  ].map((tier) => (
                                    <button
                                      key={tier.key}
                                      type="button"
                                      onClick={() =>
                                        updateItemParams(
                                          it.id,
                                          { speed_tier: tier.key },
                                          `重配第 ${it.params?.para_idx || ''} 段配音（语速：${tier.label}）`
                                        )
                                      }
                                      className={`cursor-pointer rounded-full border px-2.5 py-0.5 text-[11px] ${
                                        (it.params?.speed_tier || 'normal') === tier.key
                                          ? 'border-[#161618] bg-[#161618] text-white'
                                          : 'border-black/[0.1] bg-white text-[#52525b]'
                                      }`}
                                    >
                                      {tier.label}
                                    </button>
                                  ))}
                                </div>
                              )}
                              {it.action === 'edit_subtitle' && (
                                <input
                                  value={String(it.params?.new_text || '')}
                                  onChange={(e) =>
                                    updateItemParams(it.id, { new_text: e.target.value }, `改字幕 → ${e.target.value}`)
                                  }
                                  placeholder="输入修正后的字幕文字…"
                                  className="h-8 w-full rounded-lg border border-black/[0.12] bg-white px-2.5 text-[12px] outline-none focus:border-[#161618]"
                                />
                              )}
                            </motion.div>
                          )}
                        </AnimatePresence>
                      </div>
                    )
                  })}
                </div>

                {/* Confirmation Banner (Unsupported / Budget / Overflow) */}
                {confirmModal && (
                  <div className="mt-2.5 rounded-xl border border-amber-300 bg-amber-50 p-3 text-[12px] text-amber-950">
                    <div>{confirmModal.message}</div>
                    <div className="mt-2 flex items-center justify-end gap-2">
                      <button
                        type="button"
                        onClick={() => setConfirmModal(null)}
                        className="cursor-pointer rounded-full border border-black/[0.12] bg-white px-3 py-1 text-[11.5px]"
                      >
                        取消
                      </button>
                      <button
                        type="button"
                        onClick={() =>
                          doSubmitRework({
                            confirmExecutableOnly: confirmModal.kind === 'unsupported',
                            budgetConfirmed: confirmModal.kind === 'budget',
                            allowOverflowRecompute: confirmModal.kind === 'overflow',
                          })
                        }
                        className="cursor-pointer rounded-full bg-[#161618] px-3 py-1 text-[11.5px] font-medium text-white"
                      >
                        确认执行
                      </button>
                    </div>
                  </div>
                )}

                <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
                  <span className="text-[11.5px] text-[#71717a]">
                    {isReadOnlyArchive
                      ? '只读归档样本，不可提交正式返工'
                      : !isLatestVer
                        ? `请先切回最新版本 ${latestVer} 再提交返工`
                        : missingScopeCount > 0
                          ? `请先为上方 ${missingScopeCount} 处文字改动选择「改动类型」`
                          : plan
                            ? `共 ${plan.executable_items.filter((x) => !x.params?.from_text_edit).length} 项可执行 · 单次合成 · 预估 ¥${plan.est_cost_cny.toFixed(2)}`
                            : '多项返工将自动合并并只合成一次'}
                  </span>
                  <button
                    type="button"
                    disabled={submittingRework || isReadOnlyArchive || !isLatestVer || isApproved || isWorking || missingScopeCount > 0}
                    onClick={() => doSubmitRework()}
                    className="flex h-8 cursor-pointer items-center gap-1.5 rounded-full bg-[#161618] px-4 text-[12px] font-medium text-white hover:bg-[#2c2c30] disabled:cursor-not-allowed disabled:opacity-45"
                  >
                    {submittingRework ? <Loader2 className="size-3.5 animate-spin" /> : <Check className="size-3.5" />}
                    {missingScopeCount > 0 ? `请先选改动类型 (${missingScopeCount})` : '统一提交返工'}
                  </button>
                </div>
              </div>
            )}
          </section>
        </div>
      </div>

      {/* Export Gate Modal when Pending Rework Drafts Exist (UX-06) */}
      <AnimatePresence>
        {exportDraftConfirmOpen && (
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            onClick={() => !approvingExport && setExportDraftConfirmOpen(false)}
            className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 p-4 backdrop-blur-[2px]"
          >
            <motion.div
              initial={{ opacity: 0, scale: 0.96, y: 8 }}
              animate={{ opacity: 1, scale: 1, y: 0 }}
              exit={{ opacity: 0, scale: 0.96, y: 8 }}
              transition={{ duration: 0.16 }}
              onClick={(e) => e.stopPropagation()}
              className="w-full max-w-[440px] rounded-[22px] border border-black/[0.08] bg-white p-6 shadow-2xl"
            >
              <div className="flex items-start gap-3">
                <div className="flex size-9 shrink-0 items-center justify-center rounded-xl bg-amber-50 text-amber-700">
                  <AlertCircle className="size-5" />
                </div>
                <div>
                  <h3 className="text-[15px] font-semibold text-[#141416]">
                    还有 {reworkItems.length} 条未提交的返工草稿
                  </h3>
                  <p className="mt-1 text-[12.5px] leading-relaxed text-[#52525b]">
                    直接通过并导出当前 <strong>{activeVer}</strong> 不会包含草稿箱里未提交的修改；确认导出后将自动清空这些未提交草稿。
                  </p>
                </div>
              </div>
              <div className="mt-5 flex items-center justify-end gap-2">
                <button
                  type="button"
                  disabled={approvingExport}
                  onClick={() => setExportDraftConfirmOpen(false)}
                  className="h-9 cursor-pointer rounded-full border border-black/[0.12] bg-white px-4 text-[12.5px] font-medium text-[#161618] hover:bg-[#f2f2f4]"
                >
                  返回提交返工
                </button>
                <button
                  type="button"
                  disabled={approvingExport}
                  onClick={() => executeApproveAndExport(true)}
                  className="flex h-9 cursor-pointer items-center gap-1.5 rounded-full bg-[#161618] px-4 text-[12.5px] font-medium text-white hover:bg-[#2c2c30] disabled:opacity-50"
                >
                  {approvingExport && <Loader2 className="size-3.5 animate-spin" />}
                  忽略草稿，导出 {activeVer}
                </button>
              </div>
            </motion.div>
          </motion.div>
        )}
      </AnimatePresence>
    </motion.div>
  )
}
