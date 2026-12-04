import { useEffect, useMemo, useRef, useState } from 'react'
import {
  ArrowLeft,
  Check,
  ChevronLeft,
  ChevronRight,
  RotateCcw,
  Sparkles,
  Undo2,
  X,
} from 'lucide-react'
import { AnimatePresence, motion, useReducedMotion } from 'motion/react'
import { api } from '../api'
import type { Phase0Samples, RunDetail, ScriptDoc } from '../types'

const PARA_GROUPS = [
  [0, 1, 2],
  [3, 4, 5],
  [6, 7, 8],
  [9, 10, 11],
  [12, 13],
]

function AutoTextarea({
  value,
  onChange,
  onSelect,
  className,
}: {
  value: string
  onChange: (val: string) => void
  onSelect: (e: React.SyntheticEvent<HTMLTextAreaElement>) => void
  className?: string
}) {
  const ref = useRef<HTMLTextAreaElement>(null)
  useEffect(() => {
    const el = ref.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${el.scrollHeight}px`
  }, [value])
  return (
    <textarea
      ref={ref}
      rows={1}
      value={value}
      onSelect={onSelect}
      onChange={(e) => onChange(e.target.value)}
      className={className}
    />
  )
}

interface Props {
  detail: RunDetail
  siblingIds: string[]
  phase0Samples: Phase0Samples | null
  onBack: () => void
  onSwitchRun: (runId: string) => void
  onSaved: () => void
}

export function ScriptReviewPage({
  detail,
  siblingIds,
  phase0Samples,
  onBack,
  onSwitchRun,
  onSaved,
}: Props) {
  const prefersReduced = useReducedMotion()
  const [draft, setDraft] = useState<ScriptDoc | null>(null)
  const [undoStack, setUndoStack] = useState<ScriptDoc[]>([])
  const [saveState, setSaveState] = useState<'idle' | 'saving' | 'saved' | 'error'>('idle')
  const [rightTab, setRightTab] = useState<'quotes' | 'history'>('quotes')
  const [toast, setToast] = useState<string | null>(null)

  // Full-script AI rewrite bar + Diff state
  const [aiBarOpen, setAiBarOpen] = useState(false)
  const [aiPrompt, setAiPrompt] = useState('')
  const [fullDiff, setFullDiff] = useState<{
    sourceLabel: string
    newTitle: { line1: string; line2: string }
    segmentsById: Record<string, string>
  } | null>(null)

  // Selection-only AI rewrite state
  const [selection, setSelection] = useState<{
    segIndex: number
    span: string
    customPrompt: string
  } | null>(null)
  const [selDiff, setSelDiff] = useState<{
    segIndex: number
    span: string
    replacement: string
    sourceLabel: string
  } | null>(null)

  const saveTimerRef = useRef<number | null>(null)
  const mountedRunRef = useRef<string>('')

  useEffect(() => {
    mountedRunRef.current = detail.run_id
    setDraft(detail.script ? structuredClone(detail.script) : null)
    setUndoStack([])
    setSaveState('idle')
    setAiBarOpen(false)
    setFullDiff(null)
    setSelection(null)
    setSelDiff(null)
  }, [detail.run_id])

  const flash = (msg: string) => {
    setToast(msg)
    setTimeout(() => setToast(null), 2600)
  }

  const scheduleAutoSave = (nextDoc: ScriptDoc) => {
    setSaveState('saving')
    if (saveTimerRef.current) window.clearTimeout(saveTimerRef.current)
    const runIdAtEdit = detail.run_id
    saveTimerRef.current = window.setTimeout(async () => {
      try {
        await api.saveScript(runIdAtEdit, nextDoc)
        if (mountedRunRef.current === runIdAtEdit) {
          setSaveState('saved')
          onSaved()
        }
      } catch {
        if (mountedRunRef.current === runIdAtEdit) setSaveState('error')
      }
    }, 650)
  }

  const mutateDraft = (updater: (cur: ScriptDoc) => ScriptDoc) => {
    if (!draft) return
    setUndoStack((s) => [...s.slice(-15), structuredClone(draft)])
    const next = updater(structuredClone(draft))
    setDraft(next)
    scheduleAutoSave(next)
  }

  const handleUndo = () => {
    if (!undoStack.length) return
    const prev = undoStack[undoStack.length - 1]
    setUndoStack((s) => s.slice(0, -1))
    setDraft(prev)
    scheduleAutoSave(prev)
  }

  const handleTextSelect = (segIndex: number, e: React.SyntheticEvent<HTMLTextAreaElement>) => {
    const el = e.currentTarget
    const s = el.selectionStart
    const en = el.selectionEnd
    if (en - s >= 2) {
      const span = el.value.slice(s, en).trim()
      if (span.length >= 2) {
        setSelection({ segIndex, span, customPrompt: '' })
        return
      }
    }
    if (selection?.segIndex === segIndex) setSelection(null)
  }

  const previewPhase0Selection = () => {
    const sample = phase0Samples?.selection_sample
    if (!draft) return
    if (selection) {
      // If current selection matches Phase 0 sample text, show real Phase 0 result; else honestly mark Phase 2
      if (sample && selection.span === sample.span) {
        setSelDiff({
          segIndex: selection.segIndex,
          span: sample.span,
          replacement: sample.replacement,
          sourceLabel: 'Phase 0 实测结果',
        })
        setSelection(null)
        return
      }
      flash('划词实时改写将在 Phase 2 接通（当前可点顶部「Phase 0 样本」体验真实 Diff 交互）')
      return
    }
    if (sample) {
      const idx = draft.segments.findIndex((s) => s.text.includes(sample.span))
      if (idx >= 0) {
        setSelDiff({
          segIndex: idx,
          span: sample.span,
          replacement: sample.replacement,
          sourceLabel: 'Phase 0 实测样本',
        })
      } else {
        flash('当前稿件不含 Phase 0 划词样本原句，请切换至 t05 任务体验')
      }
    }
  }

  const previewPhase0FullRewrite = () => {
    const sample = phase0Samples?.full_rewrite_sample
    if (!sample || !draft) {
      flash('暂无 Phase 0 全文改写样本')
      return
    }
    const map: Record<string, string> = {}
    sample.full_segments.forEach((s) => {
      map[s.id] = s.text
    })
    setFullDiff({
      sourceLabel: 'Phase 0 实测样本 · 家长视角',
      newTitle: sample.new_title,
      segmentsById: map,
    })
    setAiBarOpen(false)
  }

  const applyAllFullDiff = () => {
    if (!fullDiff || !draft) return
    mutateDraft((cur) => ({
      ...cur,
      title_recommended: { ...cur.title_recommended, ...fullDiff.newTitle },
      segments: cur.segments.map((s) => ({
        ...s,
        text: fullDiff.segmentsById[s.id] ?? s.text,
      })),
    }))
    setFullDiff(null)
    flash('已采用全文修改并自动保存')
  }

  const curIdx = siblingIds.indexOf(detail.run_id)
  const totalChars = useMemo(() => {
    if (!draft) return 0
    return draft.segments.reduce((acc, s) => acc + s.text.replace(/[^\u4e00-\u9fff0-9A-Za-z]/g, '').length, 0)
  }, [draft])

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

          {undoStack.length > 0 && (
            <button
              type="button"
              onClick={handleUndo}
              className="flex h-8 cursor-pointer items-center gap-1 rounded-full border border-black/[0.08] bg-white px-3 text-[12px] text-[#52525b] hover:text-[#161618]"
            >
              <Undo2 className="size-3.5" />
              撤销
            </button>
          )}
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => flash('「不采用」归档状态将在 Phase 2 写入状态机')}
            className="h-[34px] cursor-pointer rounded-full px-3.5 text-[12.5px] font-medium text-[#71717a] transition hover:bg-black/[0.045] hover:text-[#161618]"
          >
            不采用
          </button>

          <button
            type="button"
            onClick={() => setAiBarOpen((v) => !v)}
            className={`flex h-[34px] cursor-pointer items-center gap-1.5 rounded-full border px-3.5 text-[12.5px] font-medium transition ${
              aiBarOpen
                ? 'border-[#161618] bg-[#161618] text-white'
                : 'border-black/[0.1] bg-white text-[#161618] hover:border-black/25'
            }`}
          >
            <Sparkles className="size-3.5" />
            AI 改全文
          </button>

          <button
            type="button"
            onClick={() => flash('Phase 2 接入后点击将锁定当前稿件并自动制作成片（当前未触发收费生成）')}
            className="flex h-[34px] cursor-pointer items-center gap-1.5 rounded-full bg-[#161618] px-4 text-[12.5px] font-medium text-white shadow-[0_2px_8px_-2px_rgba(0,0,0,0.22)] transition hover:bg-[#2c2c30] active:scale-[0.98]"
          >
            <Check className="size-3.5" />
            通过并制作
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

      {/* Slide-down Full-Script AI Rewrite Bar */}
      <AnimatePresence>
        {aiBarOpen && (
          <motion.div
            initial={{ opacity: 0, height: 0 }}
            animate={{ opacity: 1, height: 'auto' }}
            exit={{ opacity: 0, height: 0 }}
            className="overflow-hidden border-b border-black/[0.06] bg-white/95"
          >
            <div className="mx-auto flex max-w-[1160px] flex-wrap items-center gap-2 px-6 py-3">
              <input
                value={aiPrompt}
                onChange={(e) => setAiPrompt(e.target.value)}
                placeholder="输入修改方向，如：更偏家长视角、开头更有冲击力…"
                className="h-9 min-w-[260px] flex-1 rounded-full border border-black/[0.1] bg-[#f8f8f9] px-4 text-[13px] outline-none focus:border-[#161618] focus:bg-white"
              />
              <button
                type="button"
                onClick={() => flash('全文实时 AI 改稿将在 Phase 2 接通（可点右侧「Phase 0 实测样本」预览真实 Diff）')}
                className="h-9 cursor-pointer rounded-full bg-[#161618] px-4 text-[12.5px] font-medium text-white hover:bg-[#2c2c30]"
              >
                生成修改
              </button>
              {phase0Samples?.full_rewrite_sample && (
                <button
                  type="button"
                  onClick={previewPhase0FullRewrite}
                  className="h-9 cursor-pointer rounded-full border border-black/[0.12] bg-white px-3.5 text-[12px] font-medium text-[#3f3f46] hover:border-black/30 hover:text-[#161618]"
                >
                  Phase 0 实测样本
                </button>
              )}
            </div>
          </motion.div>
        )}
      </AnimatePresence>

      {/* Full Diff Action Banner */}
      <AnimatePresence>
        {fullDiff && (
          <motion.div
            initial={{ opacity: 0, y: -6 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -6 }}
            className="border-b border-black/[0.07] bg-[#f2f2f4] px-6 py-2.5"
          >
            <div className="mx-auto flex max-w-[1160px] items-center justify-between gap-3">
              <div className="flex items-center gap-2 text-[12.5px] font-medium text-[#161618]">
                <span className="rounded-full bg-[#161618] px-2.5 py-0.5 text-[11px] text-white">
                  {fullDiff.sourceLabel}
                </span>
                <span>
                  新标题：{fullDiff.newTitle.line1} / {fullDiff.newTitle.line2}
                </span>
              </div>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => setFullDiff(null)}
                  className="h-8 cursor-pointer rounded-full border border-black/[0.1] bg-white px-3 text-[12px] text-[#52525b] hover:text-[#161618]"
                >
                  放弃
                </button>
                <button
                  type="button"
                  onClick={applyAllFullDiff}
                  className="h-8 cursor-pointer rounded-full bg-[#161618] px-3.5 text-[12px] font-medium text-white hover:bg-[#2c2c30]"
                >
                  全部采用
                </button>
              </div>
            </div>
          </motion.div>
        )}
      </AnimatePresence>

      {/* Main Two-Column Review Workspace */}
      <div className="flex-1 overflow-y-auto px-6 py-5">
        <div className="mx-auto grid max-w-[1180px] grid-cols-1 gap-5 md:grid-cols-[minmax(0,1fr)_300px] lg:grid-cols-[minmax(0,1fr)_336px]">
          {/* Left: Clean Craft Manuscript Surface */}
          <section className="xm-surface-card relative flex flex-col p-6 sm:p-7">
            {draft ? (
              <>
                {/* Editable Title Block */}
                <div className="border-b border-black/[0.055] pb-5">
                  <input
                    value={draft.title_recommended.line1}
                    onChange={(e) =>
                      mutateDraft((cur) => ({
                        ...cur,
                        title_recommended: { ...cur.title_recommended, line1: e.target.value },
                      }))
                    }
                    placeholder="主标题"
                    className="w-full bg-transparent text-[22px] font-semibold tracking-[-0.02em] text-[#161618] outline-none"
                  />
                  <input
                    value={draft.title_recommended.line2}
                    onChange={(e) =>
                      mutateDraft((cur) => ({
                        ...cur,
                        title_recommended: { ...cur.title_recommended, line2: e.target.value },
                      }))
                    }
                    placeholder="副标题"
                    className="mt-1.5 w-full bg-transparent text-[15px] text-[#71717a] outline-none focus:text-[#3f3f46]"
                  />
                </div>

                {/* Floating Selection AI Bar */}
                <AnimatePresence>
                  {selection && (
                    <motion.div
                      initial={{ opacity: 0, y: 6 }}
                      animate={{ opacity: 1, y: 0 }}
                      exit={{ opacity: 0, y: 4 }}
                      className="sticky top-2 z-20 mt-4 flex flex-wrap items-center justify-between gap-2 rounded-2xl bg-[#161618] px-3.5 py-2 text-white shadow-[0_12px_28px_-10px_rgba(0,0,0,0.35)]"
                    >
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="max-w-[160px] truncate rounded bg-white/15 px-2 py-0.5 text-[11.5px]">
                          「{selection.span}」
                        </span>
                        {['更口语', '更精简', '更有冲击力'].map((chip) => (
                          <button
                            key={chip}
                            type="button"
                            onClick={previewPhase0Selection}
                            className="cursor-pointer rounded-full bg-white/12 px-2.5 py-0.5 text-[11.5px] hover:bg-white/22"
                          >
                            {chip}
                          </button>
                        ))}
                      </div>
                      <div className="flex items-center gap-1.5">
                        <input
                          value={selection.customPrompt}
                          onChange={(e) => setSelection({ ...selection, customPrompt: e.target.value })}
                          placeholder="自定义要求…"
                          className="h-7 w-36 rounded-full bg-white/12 px-2.5 text-[11.5px] text-white placeholder:text-white/50 outline-none"
                        />
                        <button
                          type="button"
                          onClick={previewPhase0Selection}
                          className="h-7 cursor-pointer rounded-full bg-white px-3 text-[11.5px] font-medium text-[#161618]"
                        >
                          AI 改写
                        </button>
                        <button
                          type="button"
                          onClick={() => setSelection(null)}
                          className="p-1 text-white/60 hover:text-white"
                        >
                          <X className="size-3.5" />
                        </button>
                      </div>
                    </motion.div>
                  )}
                </AnimatePresence>

                {/* Cohesive 5-Paragraph Document Flow */}
                <div className="mt-5 space-y-4">
                  {PARA_GROUPS.map((indices, pIdx) => (
                    <div key={pIdx} className="space-y-0.5">
                      {indices.map((segIdx) => {
                        const seg = draft.segments[segIdx]
                        if (!seg) return null
                        const proposed = fullDiff?.segmentsById[seg.id]
                        const hasFullChange = Boolean(proposed && proposed !== seg.text)
                        const hasSelDiff = selDiff?.segIndex === segIdx
                        const isAvatar = seg.visual_type === 'avatar'

                        return (
                          <div key={seg.id} className="group relative flex items-start gap-3 rounded-xl px-2 py-1 transition hover:bg-[#f8f8f9]">
                            {/* Subtle Role Indicator Bar (No technical seg_01 ID!) */}
                            <div className="mt-2 flex w-8 shrink-0 items-center justify-end">
                              <span
                                className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${
                                  isAvatar ? 'bg-[#161618] text-white' : 'bg-[#efeff2] text-[#71717a]'
                                }`}
                              >
                                {isAvatar ? '出镜' : '画面'}
                              </span>
                            </div>

                            <div className="min-w-0 flex-1">
                              {hasSelDiff && selDiff ? (
                                <div className="rounded-xl border border-black/[0.1] bg-[#f8f8f9] p-3 text-[14.5px] leading-[1.8]">
                                  <div className="mb-1.5 flex items-center justify-between">
                                    <span className="rounded-full bg-[#161618] px-2 py-0.5 text-[10.5px] text-white">
                                      {selDiff.sourceLabel}
                                    </span>
                                    <div className="flex items-center gap-1.5">
                                      <button
                                        type="button"
                                        onClick={() => setSelDiff(null)}
                                        className="cursor-pointer rounded-full border border-black/[0.1] bg-white px-2.5 py-0.5 text-[11px] text-[#52525b]"
                                      >
                                        取消
                                      </button>
                                      <button
                                        type="button"
                                        onClick={() => {
                                          mutateDraft((cur) => {
                                            cur.segments[segIdx].text = cur.segments[segIdx].text.replace(
                                              selDiff.span,
                                              selDiff.replacement
                                            )
                                            return cur
                                          })
                                          setSelDiff(null)
                                        }}
                                        className="cursor-pointer rounded-full bg-[#161618] px-2.5 py-0.5 text-[11px] text-white"
                                      >
                                        采用
                                      </button>
                                    </div>
                                  </div>
                                  <p>
                                    {seg.text.split(selDiff.span)[0]}
                                    <span className="rounded bg-red-100 px-1 text-red-700 line-through">
                                      {selDiff.span}
                                    </span>{' '}
                                    <span className="rounded bg-emerald-100 px-1 font-medium text-emerald-800">
                                      {selDiff.replacement}
                                    </span>
                                    {seg.text.split(selDiff.span).slice(1).join(selDiff.span)}
                                  </p>
                                </div>
                              ) : hasFullChange && proposed ? (
                                <div className="rounded-xl border border-black/[0.1] bg-[#f8f8f9] p-3 text-[14px] leading-[1.75]">
                                  <div className="text-[#9c9ca5] line-through">{seg.text}</div>
                                  <div className="mt-1 font-medium text-[#161618]">{proposed}</div>
                                  <div className="mt-2 flex items-center gap-2">
                                    <button
                                      type="button"
                                      onClick={() => {
                                        if (!fullDiff) return
                                        const nextMap = { ...fullDiff.segmentsById }
                                        delete nextMap[seg.id]
                                        setFullDiff({ ...fullDiff, segmentsById: nextMap })
                                      }}
                                      className="inline-flex cursor-pointer items-center gap-1 rounded-full border border-black/[0.1] bg-white px-2.5 py-0.5 text-[11px] text-[#52525b] hover:text-[#161618]"
                                    >
                                      <RotateCcw className="size-3" />
                                      保留原句
                                    </button>
                                  </div>
                                </div>
                              ) : (
                                <AutoTextarea
                                  value={seg.text}
                                  onSelect={(e) => handleTextSelect(segIdx, e)}
                                  onChange={(val) => {
                                    mutateDraft((cur) => {
                                      cur.segments[segIdx].text = val
                                      return cur
                                    })
                                  }}
                                  className="block w-full resize-none overflow-hidden bg-transparent py-0.5 text-[14.5px] leading-[1.75] text-[#161618] outline-none"
                                />
                              )}
                            </div>
                          </div>
                        )
                      })}
                    </div>
                  ))}
                </div>

                {/* Quiet Document Footer */}
                <div className="mt-6 flex flex-wrap items-center justify-between gap-2 border-t border-black/[0.055] pt-4 text-[12px] text-[#71717a]">
                  <div className="flex items-center gap-3">
                    <span>{totalChars} 字</span>
                    <span className="text-black/20">·</span>
                    <span>约 {Math.round(totalChars / 5.7)} 秒</span>
                    {phase0Samples?.selection_sample && (
                      <button
                        type="button"
                        onClick={previewPhase0Selection}
                        className="cursor-pointer rounded-full border border-black/[0.09] bg-[#f8f8f9] px-2.5 py-0.5 text-[11px] text-[#52525b] hover:border-black/25 hover:text-[#161618]"
                      >
                        体验划词 Diff 样本
                      </button>
                    )}
                  </div>
                  <span>
                    {saveState === 'saving'
                      ? '保存中…'
                      : saveState === 'saved'
                        ? '已自动保存'
                        : saveState === 'error'
                          ? '保存失败'
                          : '划选文字可局部改写'}
                  </span>
                </div>
              </>
            ) : (
              <div className="py-16 text-center text-[13px] text-[#9c9ca5]">暂无文案</div>
            )}
          </section>

          {/* Right: Topic Brief + Source Livestream Quotes */}
          <aside className="flex flex-col gap-3.5 self-start">
            {/* Compact Topic Card */}
            {(detail.topic?.topic_brief || detail.topic?.title_line1) && (
              <div className="xm-surface-card p-4">
                <div className="text-[11.5px] font-medium text-[#71717a]">选题方向</div>
                <div className="mt-1.5 text-[13.5px] font-semibold leading-[1.5] text-[#161618]">
                  {detail.topic.title_line1 || detail.title_line1}
                </div>
                {detail.topic.topic_brief && (
                  <p className="mt-1.5 text-[12.5px] leading-[1.65] text-[#52525b]">{detail.topic.topic_brief}</p>
                )}
              </div>
            )}

            <div className="xm-surface-card flex flex-col p-4">
            <div className="flex items-center gap-1 rounded-full bg-[#efeff2] p-1">
              {[
                { id: 'quotes' as const, label: '原文依据' },
                { id: 'history' as const, label: '修改记录' },
              ].map((t) => (
                <button
                  key={t.id}
                  type="button"
                  onClick={() => setRightTab(t.id)}
                  className={`flex-1 cursor-pointer rounded-full py-1 text-[12px] font-medium transition ${
                    rightTab === t.id ? 'bg-white text-[#161618] shadow-xs' : 'text-[#71717a]'
                  }`}
                >
                  {t.label}
                </button>
              ))}
            </div>

            {rightTab === 'quotes' ? (
              <div className="mt-4 space-y-3">
                <div className="flex items-center justify-between text-[12px] text-[#71717a]">
                  <span className="font-medium text-[#161618]">{detail.source_quotes?.live_name || '主播版7'}</span>
                  <span>{detail.source_quotes?.excerpts?.length || 0} 处摘录</span>
                </div>
                {detail.source_quotes?.excerpts?.length ? (
                  detail.source_quotes.excerpts.map((ex, i) => (
                    <div
                      key={i}
                      className="rounded-xl border border-black/[0.06] bg-[#f8f8f9] p-3 text-[12.5px] leading-[1.7] text-[#3f3f46]"
                    >
                      <div className="mb-1 font-mono text-[10.5px] text-[#9c9ca5]">
                        第 {ex.line_start}–{ex.line_end} 行
                      </div>
                      <p className="line-clamp-5">{ex.text}</p>
                    </div>
                  ))
                ) : (
                  <div className="py-8 text-center text-[12px] text-[#9c9ca5]">暂无关联直播原文</div>
                )}
              </div>
            ) : (
              <div className="mt-4 space-y-2 text-[12px] text-[#71717a]">
                <div className="rounded-xl bg-[#f8f8f9] p-3">
                  <div className="font-medium text-[#161618]">当前版本</div>
                  <div className="mt-0.5 text-[11.5px]">本次会话已撤销栈：{undoStack.length} 步</div>
                </div>
              </div>
            )}
            </div>
          </aside>
        </div>
      </div>
    </motion.div>
  )
}
