import { useEffect, useMemo, useRef, useState } from 'react'
import {
  ArrowLeft,
  Check,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Download,
  Headphones,
  MessageSquarePlus,
  Send,
  Sparkles,
  Trash2,
  X,
} from 'lucide-react'
import { AnimatePresence, motion, useReducedMotion } from 'motion/react'
import { api } from '../api'
import type { BrollItem, Phase0Samples, RunDetail } from '../types'

interface ReworkItem {
  id: string
  timeSec: number
  kind: 'broll' | 'audio' | 'subtitle' | 'lipsync' | 'clarify' | 'unsupported'
  label: string
  detailText?: string
  // Optional advanced fields (collapsed by default!)
  selectedAssetId?: string
  speedPreset?: '偏慢' | '标准' | '偏快'
  subtitleText?: string
  // For clarify / unsupported
  quickChoices?: Array<{ label: string; hint?: string }>
  reason?: string
  alternatives?: Array<{ label: string }>
}

function fmtTime(sec: number): string {
  const s = Math.max(0, Math.floor(sec))
  const m = Math.floor(s / 60)
  const r = s % 60
  return `${String(m).padStart(2, '0')}:${String(r).padStart(2, '0')}`
}

interface Props {
  detail: RunDetail
  siblingIds: string[]
  phase0Samples: Phase0Samples | null
  onBack: () => void
  onSwitchRun: (runId: string) => void
}

export function VideoReviewPage({
  detail,
  siblingIds,
  phase0Samples,
  onBack,
  onSwitchRun,
}: Props) {
  const prefersReduced = useReducedMotion()
  const videoRef = useRef<HTMLVideoElement>(null)
  const audioRef = useRef<HTMLAudioElement>(null)

  const versions = detail.versions?.length
    ? detail.versions
    : [{ version: 'v1', file: 'final.mp4', size_mb: detail.verify_result?.final_size_mb || 0 }]
  const [activeVer, setActiveVer] = useState(versions[versions.length - 1].version)
  const [audioOnly, setAudioOnly] = useState(false)
  const [currentTime, setCurrentTime] = useState(0)
  const [toast, setToast] = useState<string | null>(null)

  // Minimal Rework Composer & Queue
  const [composerOpen, setComposerOpen] = useState(false)
  const [composerTime, setComposerTime] = useState(0)
  const [noteInput, setNoteInput] = useState('')
  const [reworkItems, setReworkItems] = useState<ReworkItem[]>([])
  const [expandedItemId, setExpandedItemId] = useState<string | null>(null)
  const [brollChoices, setBrollChoices] = useState<BrollItem[]>([])
  const [showPhase0Menu, setShowPhase0Menu] = useState(false)

  useEffect(() => {
    const vs = detail.versions?.length
      ? detail.versions
      : [{ version: 'v1', file: 'final.mp4', size_mb: detail.verify_result?.final_size_mb || 0 }]
    setActiveVer(vs[vs.length - 1].version)
    setAudioOnly(false)
    setCurrentTime(0)
    setComposerOpen(false)
    setReworkItems([])
    setExpandedItemId(null)
  }, [detail.run_id])

  // Lazy load reusable B-roll pool ONLY when user opens advanced tweak on a broll item
  useEffect(() => {
    const target = reworkItems.find((x) => x.id === expandedItemId)
    if (target?.kind === 'broll' && brollChoices.length === 0) {
      api.listBroll('all', '').then((r) => setBrollChoices(r.items.slice(0, 12))).catch(() => {})
    }
  }, [expandedItemId, reworkItems, brollChoices.length])

  const flash = (msg: string) => {
    setToast(msg)
    setTimeout(() => setToast(null), 2800)
  }

  const activeFile = versions.find((v) => v.version === activeVer)?.file || 'final.mp4'
  const segTimings = detail.subtitles_aligned?.seg_timings || {}

  // Determine which segment is playing at currentTime
  const activeSegId = useMemo(() => {
    for (const seg of detail.script?.segments || []) {
      const tm = segTimings[seg.id]
      if (tm && currentTime >= tm.start - 0.05 && currentTime < tm.end) {
        return seg.id
      }
    }
    return detail.script?.segments?.[0]?.id || null
  }, [currentTime, detail.script, segTimings])

  const segAt = (t: number) => {
    for (const seg of detail.script?.segments || []) {
      const tm = segTimings[seg.id]
      if (tm && t >= tm.start - 0.05 && t <= tm.end) return seg
    }
    return detail.script?.segments?.[0] || null
  }

  const seekTo = (t: number) => {
    setCurrentTime(t)
    if (videoRef.current) {
      videoRef.current.currentTime = t
      videoRef.current.play().catch(() => {})
    }
    if (audioRef.current) {
      audioRef.current.currentTime = t
      if (audioOnly) audioRef.current.play().catch(() => {})
    }
  }

  const openComposerAt = (t: number) => {
    if (videoRef.current) videoRef.current.pause()
    if (audioRef.current) audioRef.current.pause()
    setComposerTime(t)
    setComposerOpen(true)
    setNoteInput('')
  }

  const addQuickRework = (kind: 'broll' | 'audio' | 'subtitle' | 'lipsync') => {
    const seg = segAt(composerTime)
    const labelMap = {
      broll: '画面不搭 · AI 自动换镜',
      audio: '声音不对 · 重新配音',
      subtitle: '字幕错字 · 修改文字',
      lipsync: '口型不对 · 重算此段人物画面',
    }
    const item: ReworkItem = {
      id: `${Date.now()}_${Math.random().toString(36).slice(2, 6)}`,
      timeSec: composerTime,
      kind,
      label: labelMap[kind],
      detailText: seg?.text || '',
      speedPreset: '标准',
      subtitleText: seg?.text || '',
    }
    setReworkItems((prev) => [...prev, item])
    setComposerOpen(false)
    if (kind === 'subtitle') setExpandedItemId(item.id)
  }

  const handleSubmitNote = () => {
    const txt = noteInput.trim()
    if (!txt) return
    // Honest Phase 1 behavior: do not fake live DeepSeek parsing, keep note queued clearly
    setReworkItems((prev) => [
      ...prev,
      {
        id: `${Date.now()}_note`,
        timeSec: composerTime,
        kind: 'clarify',
        label: `文字意见：${txt}`,
        reason: 'Phase 2 接入后将由 DeepSeek 自动拆解为具体动作',
      },
    ])
    setNoteInput('')
    setComposerOpen(false)
  }

  const loadPhase0IntentSample = (caseId: string) => {
    const found = phase0Samples?.rework_intent_samples?.find((c) => c.case === caseId)
    if (!found) return
    const nextItems: ReworkItem[] = found.parsed.actions.map((act, idx) => {
      const t = String(act.type || '')
      if (t === 'swap_broll') {
        return {
          id: `p0_${caseId}_${idx}`,
          timeSec: found.t_sec,
          kind: 'broll',
          label: `换画面 → ${(act.query_tags as string[])?.[0] || 'AI 自动匹配'}`,
          detailText: String(act.reason || ''),
        }
      }
      if (t === 'reroll_audio') {
        return {
          id: `p0_${caseId}_${idx}`,
          timeSec: found.t_sec,
          kind: 'audio',
          label: `重新配音 · ${String(act.para_id || '')}`,
          speedPreset: '偏慢',
        }
      }
      if (t === 'edit_subtitle') {
        return {
          id: `p0_${caseId}_${idx}`,
          timeSec: found.t_sec,
          kind: 'subtitle',
          label: `改字幕：「${act.find_text}」→「${act.replace_text}」`,
          subtitleText: `${act.find_text} → ${act.replace_text}`,
        }
      }
      if (t === 'need_clarification') {
        return {
          id: `p0_${caseId}_${idx}`,
          timeSec: found.t_sec,
          kind: 'clarify',
          label: String(act.question || '请补充具体要改哪里'),
          quickChoices: ((act.quick_choices as Array<{ label: string }>) || []).slice(0, 3),
        }
      }
      return {
        id: `p0_${caseId}_${idx}`,
        timeSec: found.t_sec,
        kind: 'unsupported',
        label: `暂不支持：${String(act.request_excerpt || '')}`,
        reason: String(act.reason || ''),
        alternatives: ((act.alternatives as Array<{ label: string }>) || []).slice(0, 2),
      }
    })
    setReworkItems(nextItems)
    setComposerOpen(false)
    setShowPhase0Menu(false)
    flash(`已载入 Phase 0 实测解析结果（原话：“${found.feedback}”）`)
  }

  const composerSeg = segAt(composerTime)
  const composerIsAvatar = composerSeg?.visual_type === 'avatar'
  const curIdx = siblingIds.indexOf(detail.run_id)

  return (
    <motion.div
      initial={prefersReduced ? false : { opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      exit={prefersReduced ? undefined : { opacity: 0, y: -6 }}
      transition={{ duration: 0.22, ease: [0.22, 1, 0.36, 1] }}
      className="flex h-full flex-col overflow-hidden"
    >
      {/* Top Action Bar */}
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-black/[0.055] bg-white/80 px-6 py-3.5 backdrop-blur-md">
        <div className="flex items-center gap-3">
          <button type="button" onClick={onBack} className="xm-back-pill">
            <ArrowLeft className="size-3.5" />
            返回列表
          </button>

          {siblingIds.length > 1 && curIdx >= 0 && (
            <div className="flex items-center gap-1 rounded-full border border-black/[0.07] bg-white px-2 py-1 text-[12px] text-[#52525b]">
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

          <div className="hidden min-w-0 sm:block">
            <span className="text-[14px] font-semibold text-[#161618]">{detail.title_line1}</span>
          </div>
        </div>

        <div className="flex items-center gap-2">
          {/* Real Version Switcher (v1 / v2) */}
          {versions.length > 1 && (
            <div className="flex items-center gap-0.5 rounded-full bg-[#efeff2] p-0.5">
              {versions.map((v) => (
                <button
                  key={v.version}
                  type="button"
                  onClick={() => setActiveVer(v.version)}
                  className={`cursor-pointer rounded-full px-3 py-1 font-mono text-[11.5px] font-medium transition ${
                    activeVer === v.version ? 'bg-white text-[#161618] shadow-xs' : 'text-[#71717a] hover:text-[#161618]'
                  }`}
                >
                  {v.version}
                </button>
              ))}
            </div>
          )}

          <button
            type="button"
            onClick={() => flash('Phase 2 接入后点击将标记为「已完成」并导出成片到桌面（当前未自动导出）')}
            className="flex h-[34px] cursor-pointer items-center gap-1.5 rounded-full bg-[#161618] px-4 text-[12.5px] font-medium text-white shadow-[0_2px_8px_-2px_rgba(0,0,0,0.22)] transition hover:bg-[#2c2c30] active:scale-[0.98]"
          >
            <Download className="size-3.5" />
            通过并导出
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
            className="mx-6 mt-3 flex items-center justify-between rounded-xl bg-[#161618] px-4 py-2 text-[12.5px] text-white"
          >
            <span>{toast}</span>
            <button type="button" onClick={() => setToast(null)} className="text-white/60 hover:text-white">
              <X className="size-3.5" />
            </button>
          </motion.div>
        )}
      </AnimatePresence>

      {/* Main Two-Column Review Stage */}
      <div className="flex-1 overflow-y-auto px-6 py-5 md:overflow-hidden">
        <div className="mx-auto grid h-full max-w-[1180px] grid-cols-1 gap-5 md:grid-cols-[316px_minmax(0,1fr)] lg:grid-cols-[348px_minmax(0,1fr)]">
          {/* Left: Vertical Real Video Stage */}
          <section className="xm-surface-card flex min-h-0 flex-col items-center justify-between p-4">
            <div className="relative flex min-h-0 w-full flex-1 items-center justify-center">
              <div className="relative flex aspect-[9/16] h-full max-h-[600px] max-w-full items-center justify-center overflow-hidden rounded-[16px] bg-[#111113] shadow-[0_10px_28px_-12px_rgba(0,0,0,0.35)]">
                {detail.files.final_mp4 ? (
                  <video
                    ref={videoRef}
                    key={activeFile}
                    controls
                    onTimeUpdate={(e) => setCurrentTime(e.currentTarget.currentTime)}
                    className={`h-full w-full object-contain ${audioOnly ? 'opacity-25' : ''}`}
                    src={api.mediaUrl(detail.run_id, activeFile)}
                  />
                ) : (
                  <div className="py-20 text-[13px] text-white/50">暂无成片</div>
                )}

                {audioOnly && detail.files.voice_wav && (
                  <div className="absolute inset-x-3 flex flex-col items-center gap-3 rounded-2xl bg-black/80 p-4 text-white backdrop-blur-md">
                    <Headphones className="size-5" />
                    <span className="text-[12.5px]">完整配音试听</span>
                    <audio
                      ref={audioRef}
                      controls
                      autoPlay
                      onTimeUpdate={(e) => setCurrentTime(e.currentTarget.currentTime)}
                      className="h-9 w-full"
                      src={api.mediaUrl(detail.run_id, 'voice.wav')}
                    />
                  </div>
                )}
              </div>
            </div>

            {/* Clean Player Footer Controls */}
            <div className="mt-3.5 flex w-full items-center justify-between gap-2">
              <button
                type="button"
                onClick={() => openComposerAt(currentTime)}
                className="flex h-9 flex-1 cursor-pointer items-center justify-center gap-1.5 rounded-full bg-[#161618] px-4 text-[12.5px] font-medium text-white transition hover:bg-[#2c2c30] active:scale-[0.98]"
              >
                <MessageSquarePlus className="size-3.5" />
                修改此处 · {fmtTime(currentTime)}
              </button>

              {detail.files.voice_wav && (
                <button
                  type="button"
                  onClick={() => {
                    if (!audioOnly && videoRef.current) videoRef.current.pause()
                    setAudioOnly((v) => !v)
                  }}
                  className={`flex h-9 cursor-pointer items-center gap-1.5 rounded-full border px-3.5 text-[12px] font-medium transition ${
                    audioOnly
                      ? 'border-[#161618] bg-[#161618] text-white'
                      : 'border-black/[0.1] bg-white text-[#3f3f46] hover:border-black/25 hover:text-[#161618]'
                  }`}
                >
                  <Headphones className="size-3.5" />
                  仅听配音
                </button>
              )}
            </div>
          </section>

          {/* Right: Synced Script + Minimal Rework Panel */}
          <section className="xm-surface-card flex min-h-0 flex-col overflow-hidden">
            {/* Synced Script Header */}
            <div className="flex items-center justify-between border-b border-black/[0.055] px-5 py-3">
              <span className="text-[13.5px] font-semibold text-[#161618]">成片文稿</span>
              <div className="relative flex items-center gap-2">
                {phase0Samples?.rework_intent_samples?.length ? (
                  <>
                    <button
                      type="button"
                      onClick={() => setShowPhase0Menu((v) => !v)}
                      className="flex h-7 cursor-pointer items-center gap-1 rounded-full border border-black/[0.1] bg-white px-2.5 text-[11.5px] text-[#52525b] hover:border-black/25 hover:text-[#161618]"
                    >
                      <Sparkles className="size-3" />
                      Phase 0 返工样本
                      <ChevronDown className="size-3" />
                    </button>
                    <AnimatePresence>
                      {showPhase0Menu && (
                        <motion.div
                          initial={{ opacity: 0, y: -4 }}
                          animate={{ opacity: 1, y: 0 }}
                          exit={{ opacity: 0, y: -4 }}
                          className="absolute top-9 right-0 z-30 w-64 rounded-2xl border border-black/[0.08] bg-white/95 p-1.5 shadow-xl backdrop-blur-md"
                        >
                          {[
                            { id: 'case4_compound', label: '多问题组合（画面+配音+字幕）' },
                            { id: 'case5_vague', label: '模糊意见追问（“这里怪怪的”）' },
                            { id: 'case6_mixed_unsupported', label: '含不支持项 + 替代方案' },
                          ].map((opt) => (
                            <button
                              key={opt.id}
                              type="button"
                              onClick={() => loadPhase0IntentSample(opt.id)}
                              className="flex w-full cursor-pointer rounded-xl px-3 py-2 text-left text-[12px] text-[#27272a] hover:bg-[#f4f4f6]"
                            >
                              {opt.label}
                            </button>
                          ))}
                        </motion.div>
                      )}
                    </AnimatePresence>
                  </>
                ) : null}
              </div>
            </div>

            {/* Minimal Inline "Modify Here" Bar */}
            <AnimatePresence>
              {composerOpen && (
                <motion.div
                  initial={{ opacity: 0, height: 0 }}
                  animate={{ opacity: 1, height: 'auto' }}
                  exit={{ opacity: 0, height: 0 }}
                  className="overflow-hidden border-b border-black/[0.07] bg-[#f8f8f9]"
                >
                  <div className="space-y-2.5 px-5 py-3.5">
                    <div className="flex items-center justify-between">
                      <span className="font-mono text-[12px] font-semibold text-[#161618]">
                        {fmtTime(composerTime)} · 标记问题
                      </span>
                      <button
                        type="button"
                        onClick={() => setComposerOpen(false)}
                        className="cursor-pointer text-[#71717a] hover:text-[#161618]"
                      >
                        <X className="size-4" />
                      </button>
                    </div>

                    {/* 1-Click Ultra-Minimal Issue Chips (AI handles details by default!) */}
                    <div className="flex flex-wrap gap-2">
                      {!composerIsAvatar && (
                        <button
                          type="button"
                          onClick={() => addQuickRework('broll')}
                          className="h-8 cursor-pointer rounded-full border border-black/[0.1] bg-white px-3.5 text-[12px] font-medium text-[#161618] hover:border-[#161618] hover:bg-[#161618] hover:text-white"
                        >
                          画面不搭
                        </button>
                      )}
                      <button
                        type="button"
                        onClick={() => addQuickRework('audio')}
                        className="h-8 cursor-pointer rounded-full border border-black/[0.1] bg-white px-3.5 text-[12px] font-medium text-[#161618] hover:border-[#161618] hover:bg-[#161618] hover:text-white"
                      >
                        声音不对
                      </button>
                      <button
                        type="button"
                        onClick={() => addQuickRework('subtitle')}
                        className="h-8 cursor-pointer rounded-full border border-black/[0.1] bg-white px-3.5 text-[12px] font-medium text-[#161618] hover:border-[#161618] hover:bg-[#161618] hover:text-white"
                      >
                        字幕错字
                      </button>
                      {composerIsAvatar && (
                        <button
                          type="button"
                          onClick={() => addQuickRework('lipsync')}
                          className="h-8 cursor-pointer rounded-full border border-black/[0.1] bg-white px-3.5 text-[12px] font-medium text-[#161618] hover:border-[#161618] hover:bg-[#161618] hover:text-white"
                        >
                          口型不对
                        </button>
                      )}
                    </div>

                    {/* Natural Language Input */}
                    <div className="flex items-center gap-2">
                      <input
                        value={noteInput}
                        onChange={(e) => setNoteInput(e.target.value)}
                        onKeyDown={(e) => e.key === 'Enter' && handleSubmitNote()}
                        placeholder="或直接说这里怎么改，例如：换成校园实拍、读慢一点…"
                        className="h-9 flex-1 rounded-full border border-black/[0.1] bg-white px-3.5 text-[12.5px] outline-none focus:border-[#161618]"
                      />
                      <button
                        type="button"
                        onClick={handleSubmitNote}
                        className="flex size-9 cursor-pointer items-center justify-center rounded-full bg-[#161618] text-white hover:bg-[#2c2c30]"
                      >
                        <Send className="size-3.5" />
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
                        <div className="min-w-0 flex-1">
                          <p
                            className={`text-[13.5px] leading-[1.7] ${
                              isActive ? 'font-medium text-[#161618]' : 'text-[#3f3f46]'
                            }`}
                          >
                            {seg.text}
                          </p>
                        </div>
                      </div>

                      <div className="flex shrink-0 items-center gap-1.5">
                        {isAvatar && (
                          <span className="rounded bg-black/[0.06] px-1.5 py-0.5 text-[10px] text-[#52525b]">
                            出镜
                          </span>
                        )}
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation()
                            openComposerAt(tm ? tm.start : currentTime)
                          }}
                          className="cursor-pointer rounded-full border border-black/[0.1] bg-white px-2.5 py-0.5 text-[11px] font-medium text-[#161618] opacity-0 transition group-hover:opacity-100 hover:bg-[#161618] hover:text-white"
                        >
                          改此处
                        </button>
                      </div>
                    </div>
                  )
                })}
              </div>
            </div>

            {/* Bottom Consolidated Rework Tray (Only visible when items exist) */}
            <AnimatePresence>
              {reworkItems.length > 0 && (
                <motion.div
                  initial={{ opacity: 0, y: 12 }}
                  animate={{ opacity: 1, y: 0 }}
                  exit={{ opacity: 0, y: 12 }}
                  className="border-t border-black/[0.08] bg-[#f8f8f9] px-5 py-3.5"
                >
                  <div className="mb-2 flex items-center justify-between">
                    <span className="text-[12.5px] font-semibold text-[#161618]">
                      待返工（{reworkItems.length}）
                    </span>
                    <button
                      type="button"
                      onClick={() => setReworkItems([])}
                      className="cursor-pointer text-[11.5px] text-[#71717a] hover:text-[#161618]"
                    >
                      清空
                    </button>
                  </div>

                  <div className="max-h-48 space-y-2 overflow-y-auto">
                    {reworkItems.map((it) => {
                      const isExpanded = expandedItemId === it.id
                      const canExpand = it.kind === 'broll' || it.kind === 'audio' || it.kind === 'subtitle'
                      return (
                        <div
                          key={it.id}
                          className={`rounded-xl border px-3 py-2 text-[12px] ${
                            it.kind === 'unsupported'
                              ? 'border-black/[0.06] bg-[#f2f2f4] text-[#71717a]'
                              : 'border-black/[0.08] bg-white text-[#161618]'
                          }`}
                        >
                          <div className="flex items-center justify-between gap-2">
                            <div className="flex min-w-0 items-center gap-2">
                              <span className="shrink-0 font-mono text-[11px] text-[#9c9ca5]">
                                {fmtTime(it.timeSec)}
                              </span>
                              <span className="truncate font-medium">{it.label}</span>
                            </div>
                            <div className="flex shrink-0 items-center gap-1.5">
                              {canExpand && (
                                <button
                                  type="button"
                                  onClick={() => setExpandedItemId(isExpanded ? null : it.id)}
                                  className="cursor-pointer rounded-full px-2 py-0.5 text-[11px] text-[#71717a] hover:bg-[#f2f2f4] hover:text-[#161618]"
                                >
                                  {isExpanded ? '收起' : '微调'}
                                </button>
                              )}
                              <button
                                type="button"
                                onClick={() => setReworkItems((prev) => prev.filter((x) => x.id !== it.id))}
                                className="cursor-pointer text-[#a1a1aa] hover:text-[#161618]"
                              >
                                <Trash2 className="size-3.5" />
                              </button>
                            </div>
                          </div>

                          {/* Reason + Actionable Alternatives for Unsupported / Clarify */}
                          {it.reason && (
                            <div className="mt-1 text-[11.5px] text-[#71717a]">{it.reason}</div>
                          )}
                          {it.quickChoices && (
                            <div className="mt-2 flex flex-wrap gap-1.5">
                              {it.quickChoices.map((qc) => (
                                <button
                                  key={qc.label}
                                  type="button"
                                  onClick={() =>
                                    setReworkItems((prev) =>
                                      prev.map((x) =>
                                        x.id === it.id
                                          ? {
                                              ...x,
                                              kind: qc.label.includes('画面') ? 'broll' : qc.label.includes('字幕') ? 'subtitle' : 'audio',
                                              label: `${qc.label} · 已确认`,
                                              quickChoices: undefined,
                                            }
                                          : x
                                      )
                                    )
                                  }
                                  className="cursor-pointer rounded-full border border-black/[0.12] bg-[#f8f8f9] px-2.5 py-0.5 text-[11px] font-medium text-[#161618] hover:bg-[#161618] hover:text-white"
                                >
                                  {qc.label}
                                </button>
                              ))}
                            </div>
                          )}
                          {it.alternatives && (
                            <div className="mt-2 flex flex-wrap gap-1.5">
                              {it.alternatives.map((alt) => (
                                <button
                                  key={alt.label}
                                  type="button"
                                  onClick={() => flash(`已选择替代方案「${alt.label}」（Phase 2 接入执行）`)}
                                  className="cursor-pointer rounded-full border border-black/[0.12] bg-white px-2.5 py-0.5 text-[11px] font-medium text-[#161618] hover:bg-[#161618] hover:text-white"
                                >
                                  替代：{alt.label}
                                </button>
                              ))}
                            </div>
                          )}

                          {/* On-demand Advanced Controls (hidden unless clicked!) */}
                          {isExpanded && it.kind === 'broll' && (
                            <div className="mt-2.5 grid grid-cols-4 gap-1.5 border-t border-black/[0.05] pt-2">
                              {brollChoices.slice(0, 8).map((b) => (
                                <button
                                  key={b.id}
                                  type="button"
                                  onClick={() => {
                                    setReworkItems((prev) =>
                                      prev.map((x) =>
                                        x.id === it.id
                                          ? { ...x, selectedAssetId: b.id, label: `换画面 → ${b.description.slice(0, 10)}` }
                                          : x
                                      )
                                    )
                                    setExpandedItemId(null)
                                  }}
                                  className="overflow-hidden rounded-lg border border-black/[0.08] hover:border-[#161618]"
                                >
                                  <img src={b.thumb_url} className="h-14 w-full object-cover" />
                                </button>
                              ))}
                            </div>
                          )}

                          {isExpanded && it.kind === 'audio' && (
                            <div className="mt-2.5 flex items-center gap-2 border-t border-black/[0.05] pt-2">
                              <span className="text-[11px] text-[#71717a]">语速</span>
                              {(['偏慢', '标准', '偏快'] as const).map((sp) => (
                                <button
                                  key={sp}
                                  type="button"
                                  onClick={() =>
                                    setReworkItems((prev) =>
                                      prev.map((x) => (x.id === it.id ? { ...x, speedPreset: sp } : x))
                                    )
                                  }
                                  className={`cursor-pointer rounded-full px-2.5 py-0.5 text-[11px] ${
                                    it.speedPreset === sp
                                      ? 'bg-[#161618] text-white'
                                      : 'bg-[#f2f2f4] text-[#52525b]'
                                  }`}
                                >
                                  {sp}
                                </button>
                              ))}
                            </div>
                          )}

                          {isExpanded && it.kind === 'subtitle' && (
                            <div className="mt-2 border-t border-black/[0.05] pt-2">
                              <input
                                value={it.subtitleText || ''}
                                onChange={(e) =>
                                  setReworkItems((prev) =>
                                    prev.map((x) => (x.id === it.id ? { ...x, subtitleText: e.target.value } : x))
                                  )
                                }
                                className="h-8 w-full rounded-lg border border-black/[0.1] px-2.5 text-[12px] outline-none focus:border-[#161618]"
                              />
                            </div>
                          )}
                        </div>
                      )
                    })}
                  </div>

                  <div className="mt-3 flex items-center justify-between">
                    <span className="text-[11.5px] text-[#71717a]">
                      Phase 2 接入集中返工 · 当前仅交互验证
                    </span>
                    <button
                      type="button"
                      onClick={() =>
                        flash(`已汇总 ${reworkItems.filter((x) => x.kind !== 'unsupported').length} 项可执行返工（Phase 2 接入后端后统一一次合成，当前未扣费）`)
                      }
                      className="flex h-8 cursor-pointer items-center gap-1.5 rounded-full bg-[#161618] px-4 text-[12px] font-medium text-white hover:bg-[#2c2c30]"
                    >
                      <Check className="size-3.5" />
                      统一提交返工
                    </button>
                  </div>
                </motion.div>
              )}
            </AnimatePresence>
          </section>
        </div>
      </div>
    </motion.div>
  )
}
