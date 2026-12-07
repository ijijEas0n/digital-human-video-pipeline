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
import type { AudioMixSettings, BrollItem, LocateResult, ReworkItem, ReworkPlan, RunDetail, SubtitleStyle } from '../types'

interface Props {
  detail: RunDetail
  siblingIds: string[]
  onBack: () => void
  onSwitchRun: (runId: string) => void
  onSwitchVersion: (ver: string) => void
  onUpdated: () => void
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
  onBack,
  onSwitchRun,
  onSwitchVersion,
  onUpdated,
}: Props) {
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

  const draftSyncTimerRef = useRef<number | null>(null)

  useEffect(() => {
    setReworkItems(detail.rework_draft || [])
    setComposerOpen(false)
    setComposerLoc(null)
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

  // Load real B-roll candidates only on demand when user expands "微调"
  useEffect(() => {
    if (!expandedDetailId || brollChoices.length > 0) return
    api
      .listBroll('all', '')
      .then((r) => setBrollChoices(r.items.slice(0, 18)))
      .catch(() => {})
  }, [expandedDetailId, brollChoices.length])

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
  const activeSegId = useMemo(() => {
    for (const [sid, tm] of Object.entries(segTimings)) {
      if (currentTime >= tm.start && currentTime <= tm.end + 0.05) return sid
    }
    return null
  }, [segTimings, currentTime])

  const activeSubtitleText = useMemo(() => {
    const subs = detail.subtitles_aligned?.subtitles || []
    const cur = subs.find((s) => currentTime >= s.start && currentTime <= s.end + 0.08)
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
      setComposerLoc(loc)
      setNoteInput('')
      setComposerOpen(true)
    } catch {
      flash('无法定位当前时间点，请点击右侧具体句子后再标记')
    }
  }

  const addQuickItem = async (action: 'swap_broll' | 'reroll_audio' | 'edit_subtitle' | 'patch_lipsync') => {
    if (!composerLoc?.valid) return
    const t = composerLoc.time_sec ?? currentTime
    let draftItem: ReworkItem
    if (action === 'swap_broll') {
      draftItem = {
        id: `rw_${Date.now()}`,
        kind: 'executable',
        action: 'swap_broll',
        time_sec: t,
        seg_id: composerLoc.seg_id,
        label: '画面不搭 · 替换实拍素材',
        params: { shot_idx: composerLoc.shot_idx, query_tags: ['校园', '实验室'] },
      }
    } else if (action === 'reroll_audio') {
      draftItem = {
        id: `rw_${Date.now()}`,
        kind: 'executable',
        action: 'reroll_audio',
        time_sec: t,
        seg_id: composerLoc.seg_id,
        label: `第 ${composerLoc.para_idx} 段重配音`,
        params: { para_idx: composerLoc.para_idx, speed_tier: 'normal' },
      }
    } else if (action === 'patch_lipsync') {
      draftItem = {
        id: `rw_${Date.now()}`,
        kind: 'executable',
        action: 'patch_lipsync',
        time_sec: t,
        seg_id: composerLoc.seg_id,
        label: '重做本段露脸口型',
        params: { seg_id: composerLoc.seg_id },
      }
    } else {
      draftItem = {
        id: `rw_${Date.now()}`,
        kind: 'executable',
        action: 'edit_subtitle',
        time_sec: t,
        seg_id: composerLoc.seg_id,
        label: `修正字幕：${composerLoc.sub_text || ''}`,
        params: {
          sub_idx: composerLoc.sub_idx,
          old_text: composerLoc.sub_text || '',
          new_text: composerLoc.sub_text || '',
        },
      }
    }

    setReworkItems((prev) => [...prev, draftItem])
    if (action === 'edit_subtitle') {
      setExpandedDetailId(draftItem.id)
    }
    setComposerOpen(false)
  }

  const handleCompileNaturalLanguage = async () => {
    const txt = noteInput.trim()
    if (!txt) return
    setCompiling(true)
    try {
      const t = composerLoc?.valid ? (composerLoc.time_sec ?? currentTime) : currentTime
      const res = await api.compileRework(detail.run_id, {
        note: txt,
        time_sec: t,
        version: activeVer,
      })
      setReworkItems((prev) => [...prev, ...res.items])
      setNoteInput('')
      setComposerOpen(false)
    } catch (e) {
      flash(e instanceof Error ? e.message : '解析失败，请直接点选快捷标签')
    } finally {
      setCompiling(false)
    }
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

  const handleApproveAndExport = async () => {
    if (isReadOnlyArchive) {
      flash('历史归档样本不可执行正式审批导出')
      return
    }
    setApprovingExport(true)
    try {
      const res = await api.approveExportVideo(detail.run_id, activeVer)
      flash(`已通过 ${res.approved_version} 并导出到：${res.exported_path}`)
      onUpdated()
    } catch (e) {
      flash(e instanceof Error ? e.message : '导出失败')
    } finally {
      setApprovingExport(false)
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
    return [...plan.executable_items, ...plan.clarification_items, ...plan.unsupported_items]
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
            <div className="flex items-center gap-1.5">
              <span className="inline-flex h-[34px] items-center gap-1 rounded-full bg-emerald-50 px-3 text-[12px] font-medium text-emerald-700">
                <Check className="size-3.5" />
                已通过 v{detail.approved_video_version || 1}
              </span>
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
          <section className="xm-surface-card flex min-h-0 flex-col items-center justify-between overflow-y-auto p-4">
            <div className={`relative flex w-full items-center justify-center transition-all ${tunerOpen ? 'min-h-[260px] shrink-0' : 'min-h-0 flex-1'}`}>
              <div
                ref={previewBoxRef}
                className={`relative flex aspect-[9/16] max-w-full items-center justify-center overflow-hidden rounded-[16px] bg-[#111113] shadow-[0_10px_28px_-12px_rgba(0,0,0,0.35)] transition-all ${
                  tunerOpen ? 'h-[370px]' : 'h-full max-h-[580px]'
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
                    <div className="absolute top-2 inset-x-0 flex justify-center">
                      <span className="rounded-full bg-black/75 px-2.5 py-0.5 text-[10px] font-medium text-amber-200 backdrop-blur-sm">
                        新样式位置预览 · 点下方「¥0 重渲本条」后替换画面原字幕
                      </span>
                    </div>
                    <div
                      className="absolute inset-x-0 border-t border-dashed border-amber-300/60"
                      style={{ top: `${(1624 / 1920) * 100}%` }}
                    >
                      {styleTab === 'disclaimer' ? (
                        <div className="mt-1 px-2 text-center leading-tight">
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
                            <span className="inline-block rounded bg-black/75 px-1.5 py-0.5 text-[9.5px] text-emerald-300">
                              底部声明已关闭 · 重渲后彻底去掉
                            </span>
                          )}
                        </div>
                      ) : (
                        <span className="ml-1.5 rounded bg-black/55 px-1 text-[9px] text-amber-200/90">
                          底部声明线
                        </span>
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
                title="调整字幕上下位置、字体与字号"
                className={`flex h-9 shrink-0 cursor-pointer items-center gap-1 rounded-full border px-2 text-[11.5px] font-medium transition ${
                  styleOpen
                    ? 'border-[#161618] bg-[#161618] text-white'
                    : 'border-black/[0.1] bg-white text-[#3f3f46] hover:border-black/25 hover:text-[#161618]'
                }`}
              >
                <Type className="size-3.5" />
                字幕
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
                <span
                  title={softHints.join('\n')}
                  className="inline-flex items-center gap-1 rounded-full bg-amber-50 px-2.5 py-0.5 text-[11px] font-medium text-amber-800"
                >
                  <AlertCircle className="size-3" />
                  {softHints.length} 处听感提醒
                </span>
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
                        onClick={() => setComposerOpen(false)}
                        className="cursor-pointer text-[#71717a] hover:text-[#161618]"
                      >
                        <X className="size-4" />
                      </button>
                    </div>

                    {/* Context-Filtered Quick Issue Chips (only applicable actions!) */}
                    <div className="flex flex-wrap gap-2">
                      {composerLoc.applicable_quick_actions?.includes('swap_broll') && (
                        <button
                          type="button"
                          onClick={() => addQuickItem('swap_broll')}
                          className="h-8 cursor-pointer rounded-full border border-black/[0.1] bg-white px-3.5 text-[12px] font-medium text-[#161618] hover:border-[#161618] hover:bg-[#161618] hover:text-white"
                        >
                          画面不搭
                        </button>
                      )}
                      {composerLoc.applicable_quick_actions?.includes('reroll_audio') && (
                        <button
                          type="button"
                          onClick={() => addQuickItem('reroll_audio')}
                          className="h-8 cursor-pointer rounded-full border border-black/[0.1] bg-white px-3.5 text-[12px] font-medium text-[#161618] hover:border-[#161618] hover:bg-[#161618] hover:text-white"
                        >
                          声音不对
                        </button>
                      )}
                      {composerLoc.applicable_quick_actions?.includes('edit_subtitle') && (
                        <button
                          type="button"
                          onClick={() => addQuickItem('edit_subtitle')}
                          className="h-8 cursor-pointer rounded-full border border-black/[0.1] bg-white px-3.5 text-[12px] font-medium text-[#161618] hover:border-[#161618] hover:bg-[#161618] hover:text-white"
                        >
                          字幕错字
                        </button>
                      )}
                      {composerLoc.applicable_quick_actions?.includes('patch_lipsync') && (
                        <button
                          type="button"
                          onClick={() => addQuickItem('patch_lipsync')}
                          className="h-8 cursor-pointer rounded-full border border-black/[0.1] bg-white px-3.5 text-[12px] font-medium text-[#161618] hover:border-[#161618] hover:bg-[#161618] hover:text-white"
                        >
                          口型不对
                        </button>
                      )}
                    </div>

                    {/* Natural Language Input (direct 1-sentence feedback) */}
                    <div className="flex items-center gap-2">
                      <input
                        value={noteInput}
                        onChange={(e) => setNoteInput(e.target.value)}
                        onKeyDown={(e) => e.key === 'Enter' && !compiling && handleCompileNaturalLanguage()}
                        placeholder="或直接一句话说明怎么改，如：换成校园教学楼实拍、这段读慢一点…"
                        className="h-9 flex-1 rounded-full border border-black/[0.1] bg-white px-3.5 text-[12.5px] outline-none focus:border-[#161618]"
                      />
                      <button
                        type="button"
                        disabled={compiling || !noteInput.trim()}
                        onClick={handleCompileNaturalLanguage}
                        className="flex size-9 cursor-pointer items-center justify-center rounded-full bg-[#161618] text-white hover:bg-[#2c2c30] disabled:opacity-45"
                      >
                        {compiling ? <Loader2 className="size-3.5 animate-spin" /> : <Send className="size-3.5" />}
                      </button>
                    </div>
                  </div>
                </motion.div>
              )}
            </AnimatePresence>

            {/* Synced Scrollable Script List */}
            <div className="flex-1 overflow-y-auto px-4 py-3">
              <div className="space-y-1">
                {detail.script?.segments.map((seg) => {
                  const tm = segTimings[seg.id]
                  const isActive = activeSegId === seg.id
                  const isAvatar = seg.visual_type === 'avatar'
                  return (
                    <div
                      key={seg.id}
                      onClick={() => tm && seekTo(tm.start)}
                      className={`group flex cursor-pointer items-start justify-between gap-3 rounded-xl px-3 py-2.5 transition ${
                        isActive ? 'bg-[#f2f2f4]' : 'hover:bg-[#f8f8f9]'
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
                          <button
                            type="button"
                            onClick={(e) => {
                              e.stopPropagation()
                              seekTo(tm.start)
                              openComposerAt(tm.start)
                            }}
                            className="cursor-pointer rounded-full border border-black/[0.1] bg-white px-2.5 py-0.5 text-[11px] text-[#52525b] opacity-0 transition group-hover:opacity-100 hover:border-[#161618] hover:text-[#161618]"
                          >
                            改此处
                          </button>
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
                  </span>
                  <button
                    type="button"
                    onClick={() => setReworkItems([])}
                    className="cursor-pointer text-[11.5px] text-[#71717a] hover:text-[#161618]"
                  >
                    清空
                  </button>
                </div>

                <div className="max-h-52 space-y-2 overflow-y-auto pr-0.5">
                  {displayItems.map((it) => {
                    const isDetailOpen = expandedDetailId === it.id
                    return (
                      <div
                        key={it.id}
                        className={`rounded-xl border px-3 py-2 text-[12px] ${
                          it.kind === 'unsupported'
                            ? 'border-black/[0.06] bg-[#f4f4f6] text-[#52525b]'
                            : it.kind === 'need_clarification'
                              ? 'border-amber-300/60 bg-amber-50/70 text-[#27272a]'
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
                              {it.kind === 'executable' && typeof it.est_cost_cny === 'number' && (
                                <span className="font-mono text-[10.5px] text-[#8a8a92]">
                                  {it.est_cost_cny > 0 ? `约¥${it.est_cost_cny.toFixed(2)}` : '¥0'}
                                </span>
                              )}
                            </div>

                            {it.kind === 'executable' && it.scope_desc && (
                              <div className="mt-0.5 text-[11px] text-[#71717a]">{it.scope_desc}</div>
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
                        : plan
                          ? `共 ${plan.executable_items.length} 项可执行 · 单次合成 · 预估 ¥${plan.est_cost_cny.toFixed(2)}`
                          : '多项返工将自动合并并只合成一次'}
                  </span>
                  <button
                    type="button"
                    disabled={submittingRework || isReadOnlyArchive || !isLatestVer || isApproved || isWorking}
                    onClick={() => doSubmitRework()}
                    className="flex h-8 cursor-pointer items-center gap-1.5 rounded-full bg-[#161618] px-4 text-[12px] font-medium text-white hover:bg-[#2c2c30] disabled:cursor-not-allowed disabled:opacity-45"
                  >
                    {submittingRework ? <Loader2 className="size-3.5 animate-spin" /> : <Check className="size-3.5" />}
                    统一提交返工
                  </button>
                </div>
              </div>
            )}
          </section>
        </div>
      </div>
    </motion.div>
  )
}
