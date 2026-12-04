import { useMemo, useState } from 'react'
import {
  AlertCircle,
  Archive,
  Check,
  ChevronRight,
  Film,
  MoreHorizontal,
  Play,
  Plus,
  Radio,
  Sparkles,
  X,
} from 'lucide-react'
import { AnimatePresence, motion, useReducedMotion } from 'motion/react'
import type { ReviewStatus, RunSummary } from '../types'

type FilterTab = 'all' | 'script_pending' | 'producing' | 'video_pending' | 'approved' | 'archived'

const FILTER_TABS: Array<{ id: FilterTab; label: string }> = [
  { id: 'all', label: '全部' },
  { id: 'script_pending', label: '待审文案' },
  { id: 'producing', label: '制作中' },
  { id: 'video_pending', label: '待审成片' },
  { id: 'approved', label: '已完成' },
  { id: 'archived', label: '历史归档' },
]

const LIFECYCLE_STAGES = ['文案', '制作', '成片', '完成'] as const

function stageIndexOf(status: ReviewStatus): { activeIdx: number; doneCount: number; isError?: boolean; isSpinning?: boolean } {
  switch (status) {
    case 'script_pending':
      return { activeIdx: 0, doneCount: 0 }
    case 'producing':
      return { activeIdx: 1, doneCount: 1, isSpinning: true }
    case 'video_pending':
      return { activeIdx: 2, doneCount: 2 }
    case 'reworking':
      return { activeIdx: 2, doneCount: 2, isSpinning: true }
    case 'approved':
      return { activeIdx: 3, doneCount: 4 }
    case 'failed':
      return { activeIdx: 1, doneCount: 1, isError: true }
    case 'script_rejected':
      return { activeIdx: 0, doneCount: 0 }
  }
}

function primaryActionLabel(status: ReviewStatus): { label: string; target: 'script' | 'video' } {
  if (status === 'video_pending' || status === 'approved' || status === 'reworking') {
    return { label: status === 'approved' ? '查看成片' : '审核成片', target: 'video' }
  }
  return { label: '审核文案', target: 'script' }
}

function statusPillLabel(status: ReviewStatus): { text: string; tone: string } {
  switch (status) {
    case 'script_pending':
      return { text: '待审文案', tone: 'bg-black/[0.055] text-[#27272a]' }
    case 'producing':
      return { text: '制作中', tone: 'bg-[#161618] text-white' }
    case 'video_pending':
      return { text: '待审成片', tone: 'bg-black/[0.08] text-[#161618]' }
    case 'reworking':
      return { text: '返工中', tone: 'bg-[#161618] text-white' }
    case 'approved':
      return { text: '已完成', tone: 'bg-emerald-50 text-emerald-700' }
    case 'failed':
      return { text: '异常', tone: 'bg-red-50 text-red-700' }
    case 'script_rejected':
      return { text: '不采用', tone: 'bg-black/[0.04] text-[#9c9ca5]' }
  }
}

function LifecycleTrack({ status }: { status: ReviewStatus }) {
  const { activeIdx, doneCount, isError, isSpinning } = stageIndexOf(status)
  return (
    <div className="flex items-center gap-0">
      {LIFECYCLE_STAGES.map((label, idx) => {
        const isDone = idx < doneCount
        const isCurrent = idx === activeIdx && !isDone
        const lineFilled = idx < doneCount
        return (
          <div key={label} className="flex items-center">
            <div className="flex flex-col items-center gap-1">
              <div
                className={`relative flex size-4 items-center justify-center rounded-full transition-colors ${
                  isError && isCurrent
                    ? 'bg-red-600 text-white'
                    : isDone
                      ? 'bg-[#161618] text-white'
                      : isCurrent
                        ? 'border-[1.5px] border-[#161618] bg-white'
                        : 'border border-black/[0.15] bg-[#f4f4f6]'
                }`}
              >
                {isDone ? (
                  <Check className="size-2.5 stroke-[2.8]" />
                ) : isError && isCurrent ? (
                  <AlertCircle className="size-2.5" />
                ) : isCurrent ? (
                  <span
                    className={`size-1.5 rounded-full bg-[#161618] ${isSpinning ? 'animate-pulse' : ''}`}
                  />
                ) : null}
              </div>
              <span
                className={`text-[10.5px] leading-none ${
                  isDone || isCurrent ? 'font-medium text-[#161618]' : 'text-[#a1a1aa]'
                }`}
              >
                {label}
              </span>
            </div>
            {idx < LIFECYCLE_STAGES.length - 1 && (
              <div className="mx-1.5 -mt-3.5 h-[1.5px] w-9 overflow-hidden rounded-full bg-black/[0.08]">
                {lineFilled ? (
                  <div className="h-full w-full bg-[#161618]" />
                ) : isSpinning && idx === activeIdx ? (
                  <div className="xm-progress-shimmer h-full w-full" />
                ) : null}
              </div>
            )}
          </div>
        )
      })}
    </div>
  )
}

interface Props {
  runs: RunSummary[]
  transcripts: Array<{ path: string; label: string }>
  onOpenScript: (runId: string) => void
  onOpenVideo: (runId: string) => void
}

export function OverviewPage({ runs, transcripts, onOpenScript, onOpenVideo }: Props) {
  const prefersReduced = useReducedMotion()
  const [tab, setTab] = useState<FilterTab>('all')
  const [menuOpenId, setMenuOpenId] = useState<string | null>(null)
  const [advancedId, setAdvancedId] = useState<string | null>(null)
  const [createOpen, setCreateOpen] = useState(false)
  const [selectedLive, setSelectedLive] = useState(transcripts[0]?.path || '')
  const [batchCount, setBatchCount] = useState<3 | 5 | 8>(5)
  const [phase2Toast, setPhase2Toast] = useState<string | null>(null)

  const counts = useMemo(() => {
    const map: Record<FilterTab, number> = {
      all: runs.length,
      script_pending: runs.filter((r) => r.review_status === 'script_pending').length,
      producing: runs.filter((r) => r.review_status === 'producing' || r.review_status === 'reworking').length,
      video_pending: runs.filter((r) => r.review_status === 'video_pending').length,
      approved: runs.filter((r) => r.review_status === 'approved').length,
      archived: runs.filter((r) => r.is_archived).length,
    }
    return map
  }, [runs])

  const visibleRuns = useMemo(() => {
    if (tab === 'all') return runs
    if (tab === 'archived') return runs.filter((r) => r.is_archived)
    if (tab === 'producing') return runs.filter((r) => r.review_status === 'producing' || r.review_status === 'reworking')
    return runs.filter((r) => r.review_status === tab)
  }, [runs, tab])

  const notifyPhase2 = (msg: string) => {
    setPhase2Toast(msg)
    setTimeout(() => setPhase2Toast(null), 2600)
  }

  return (
    <motion.div
      initial={prefersReduced ? false : { opacity: 0, y: 8 }}
      animate={{ opacity: 1, y: 0 }}
      exit={prefersReduced ? undefined : { opacity: 0, y: -6 }}
      transition={{ duration: 0.2, ease: [0.22, 1, 0.36, 1] }}
      className="flex h-full flex-col overflow-hidden"
    >
      {/* Top Bar */}
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-black/[0.055] bg-white/75 px-7 py-4 backdrop-blur-md">
        <div className="flex items-center gap-4">
          <h1 className="text-[19px] font-semibold tracking-[-0.02em] text-[#161618]">
            数字人口播
          </h1>

          {/* Animated Segmented Filter Pills */}
          <div className="flex items-center gap-0.5 rounded-full bg-[#efeff2] p-1">
            {FILTER_TABS.map((t) => {
              const active = tab === t.id
              return (
                <button
                  key={t.id}
                  type="button"
                  onClick={() => setTab(t.id)}
                  className={`relative flex h-7 cursor-pointer items-center gap-1.5 rounded-full px-3 text-[12px] font-medium transition-colors ${
                    active ? 'text-[#161618]' : 'text-[#71717a] hover:text-[#161618]'
                  }`}
                >
                  {active && (
                    <motion.span
                      layoutId="overview-filter-pill"
                      transition={prefersReduced ? { duration: 0 } : { type: 'spring', stiffness: 420, damping: 34 }}
                      className="absolute inset-0 rounded-full bg-white shadow-[0_1px_2px_rgba(0,0,0,0.06)]"
                    />
                  )}
                  <span className="relative z-10">{t.label}</span>
                  {counts[t.id] > 0 && (
                    <span className={`relative z-10 font-mono text-[10.5px] ${active ? 'text-[#52525b]' : 'text-[#a1a1aa]'}`}>
                      {counts[t.id]}
                    </span>
                  )}
                </button>
              )
            })}
          </div>
        </div>

        <button
          type="button"
          onClick={() => {
            if (!selectedLive && transcripts[0]) setSelectedLive(transcripts[0].path)
            setCreateOpen(true)
          }}
          className="flex h-9 cursor-pointer items-center gap-1.5 rounded-full bg-[#161618] px-4 text-[13px] font-medium text-white shadow-[0_2px_8px_-2px_rgba(0,0,0,0.22)] transition hover:bg-[#2c2c30] active:scale-[0.98]"
        >
          <Plus className="size-4" />
          从直播创作
        </button>
      </header>

      {/* Honest Phase 2 Notice Toast */}
      <AnimatePresence>
        {phase2Toast && (
          <motion.div
            initial={{ opacity: 0, y: -8 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -8 }}
            className="mx-7 mt-3 flex items-center justify-between rounded-xl border border-black/[0.08] bg-[#161618] px-4 py-2 text-[12.5px] text-white"
          >
            <span>{phase2Toast}</span>
            <button type="button" onClick={() => setPhase2Toast(null)} className="text-white/60 hover:text-white">
              <X className="size-3.5" />
            </button>
          </motion.div>
        )}
      </AnimatePresence>

      {/* Horizontal Long Cards List */}
      <div className="flex-1 overflow-y-auto px-7 py-5">
        <div className="mx-auto flex max-w-[1180px] flex-col gap-3">
          {visibleRuns.map((run, idx) => {
            const cta = primaryActionLabel(run.review_status)
            const pill = statusPillLabel(run.review_status)
            const latestVer = run.versions[run.versions.length - 1]?.version
            const isMenuOpen = menuOpenId === run.run_id
            const showAdvanced = advancedId === run.run_id

            return (
              <motion.article
                key={run.run_id}
                initial={prefersReduced ? false : { opacity: 0, y: 8 }}
                animate={{ opacity: 1, y: 0 }}
                transition={{ duration: 0.22, delay: Math.min(idx * 0.03, 0.18), ease: [0.22, 1, 0.36, 1] }}
                className="xm-card-outer"
              >
                <div className="xm-card-inner px-4 py-3.5">
                  <div className="flex flex-wrap items-center justify-between gap-4 lg:flex-nowrap">
                    {/* Left: Vertical 3:4 Cover + Title + Meta */}
                    <div
                      role="button"
                      tabIndex={0}
                      onClick={() => (cta.target === 'video' ? onOpenVideo(run.run_id) : onOpenScript(run.run_id))}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter') cta.target === 'video' ? onOpenVideo(run.run_id) : onOpenScript(run.run_id)
                      }}
                      className="group flex min-w-0 flex-1 cursor-pointer items-center gap-4 outline-none"
                    >
                      {/* Cover */}
                      <div className="relative h-[72px] w-[54px] shrink-0 overflow-hidden rounded-[10px] border border-black/[0.07] bg-[#f1f1f3]">
                        {run.cover_url ? (
                          <>
                            <img src={run.cover_url} alt="" className="h-full w-full object-cover transition duration-300 group-hover:scale-[1.04]" />
                            <span className="absolute right-1 bottom-1 flex size-4.5 items-center justify-center rounded-full bg-black/65 text-white backdrop-blur-xs">
                              <Play className="ml-0.5 size-2.5 fill-current" />
                            </span>
                          </>
                        ) : (
                          <div className="flex h-full w-full flex-col justify-between p-2">
                            <div className="flex items-center justify-between">
                              <span className="size-1.5 rounded-full bg-[#161618]/30" />
                              <Film className="size-2.5 text-[#a1a1aa]" />
                            </div>
                            <div className="space-y-1">
                              <div className="h-1 w-full rounded-full bg-black/[0.12]" />
                              <div className="h-1 w-4/5 rounded-full bg-black/[0.08]" />
                              <div className="h-1 w-3/5 rounded-full bg-black/[0.06]" />
                            </div>
                          </div>
                        )}
                      </div>

                      {/* Title & Compact Metadata */}
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <h2 className="truncate text-[15px] font-semibold tracking-[-0.015em] text-[#161618] group-hover:text-black">
                            {run.title_line1}
                          </h2>
                          {run.title_line2 && (
                            <span className="truncate text-[13px] font-normal text-[#71717a]">
                              {run.title_line2}
                            </span>
                          )}
                        </div>

                        <div className="mt-1.5 flex flex-wrap items-center gap-2 text-[12px] text-[#71717a]">
                          <span className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${pill.tone}`}>
                            {pill.text}
                          </span>
                          <span>{run.live_name}</span>
                          {run.duration_sec > 0 ? (
                            <>
                              <span className="text-black/20">·</span>
                              <span className="font-mono text-[11.5px]">{Math.round(run.duration_sec)}秒</span>
                            </>
                          ) : run.spoken_chars > 0 ? (
                            <>
                              <span className="text-black/20">·</span>
                              <span className="font-mono text-[11.5px]">{run.spoken_chars}字</span>
                            </>
                          ) : null}
                          {latestVer && (
                            <>
                              <span className="text-black/20">·</span>
                              <span className="rounded bg-[#f2f2f4] px-1.5 py-0.5 font-mono text-[10.5px] font-medium text-[#3f3f46]">
                                {run.versions.length > 1 ? `v1–${latestVer}` : latestVer}
                              </span>
                            </>
                          )}
                          {run.is_archived && (
                            <span className="inline-flex items-center gap-1 rounded-full border border-black/[0.08] bg-[#f8f8f9] px-2 py-0.5 text-[10.5px] text-[#71717a]">
                              <Archive className="size-2.5" />
                              历史样本
                            </span>
                          )}
                        </div>
                      </div>
                    </div>

                    {/* Middle: Lightweight 4-Stage Lifecycle Track */}
                    <div className="hidden shrink-0 xl:block">
                      <LifecycleTrack status={run.review_status} />
                    </div>

                    {/* Right: Primary Action + Quiet Overflow Menu */}
                    <div className="relative flex shrink-0 items-center gap-2">
                      <button
                        type="button"
                        onClick={() => (cta.target === 'video' ? onOpenVideo(run.run_id) : onOpenScript(run.run_id))}
                        className={`flex h-9 cursor-pointer items-center gap-1 rounded-full px-4 text-[12.5px] font-medium transition active:scale-[0.98] ${
                          cta.target === 'video'
                            ? 'bg-[#161618] text-white hover:bg-[#2c2c30]'
                            : 'border border-black/[0.12] bg-white text-[#161618] hover:border-black/25 hover:bg-[#f8f8f9]'
                        }`}
                      >
                        {cta.label}
                        <ChevronRight className="size-3.5 opacity-70" />
                      </button>

                      <button
                        type="button"
                        aria-label="更多操作"
                        onClick={() => setMenuOpenId(isMenuOpen ? null : run.run_id)}
                        className="flex size-9 cursor-pointer items-center justify-center rounded-full border border-black/[0.07] bg-white text-[#71717a] transition hover:border-black/20 hover:text-[#161618]"
                      >
                        <MoreHorizontal className="size-4" />
                      </button>

                      {/* Quiet Overflow Popover */}
                      <AnimatePresence>
                        {isMenuOpen && (
                          <motion.div
                            initial={{ opacity: 0, scale: 0.96, y: -4 }}
                            animate={{ opacity: 1, scale: 1, y: 0 }}
                            exit={{ opacity: 0, scale: 0.96, y: -4 }}
                            transition={{ duration: 0.14 }}
                            className="absolute top-11 right-0 z-30 w-40 rounded-2xl border border-black/[0.08] bg-white/95 p-1.5 shadow-[0_12px_32px_-12px_rgba(0,0,0,0.18)] backdrop-blur-md"
                          >
                            <button
                              type="button"
                              onClick={() => {
                                setMenuOpenId(null)
                                onOpenScript(run.run_id)
                              }}
                              className="flex w-full cursor-pointer items-center rounded-xl px-3 py-2 text-left text-[12.5px] text-[#27272a] hover:bg-[#f4f4f6]"
                            >
                              查看文案
                            </button>
                            {run.has_cover && (
                              <button
                                type="button"
                                onClick={() => {
                                  setMenuOpenId(null)
                                  onOpenVideo(run.run_id)
                                }}
                                className="flex w-full cursor-pointer items-center rounded-xl px-3 py-2 text-left text-[12.5px] text-[#27272a] hover:bg-[#f4f4f6]"
                              >
                                查看成片
                              </button>
                            )}
                            <button
                              type="button"
                              onClick={() => {
                                setMenuOpenId(null)
                                setAdvancedId(showAdvanced ? null : run.run_id)
                              }}
                              className="flex w-full cursor-pointer items-center rounded-xl px-3 py-2 text-left text-[12.5px] text-[#71717a] hover:bg-[#f4f4f6] hover:text-[#161618]"
                            >
                              {showAdvanced ? '收起高级详情' : '高级详情'}
                            </button>
                          </motion.div>
                        )}
                      </AnimatePresence>
                    </div>
                  </div>

                  {/* Optional Folded Technical Details (hidden by default!) */}
                  <AnimatePresence>
                    {showAdvanced && (
                      <motion.div
                        initial={{ opacity: 0, height: 0 }}
                        animate={{ opacity: 1, height: 'auto' }}
                        exit={{ opacity: 0, height: 0 }}
                        className="overflow-hidden"
                      >
                        <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-black/[0.05] pt-2.5 font-mono text-[11px] text-[#71717a]">
                          <div className="flex flex-wrap items-center gap-3">
                            <span>ID: {run.name}</span>
                            <span>配音: {run.nodes.audio.metric}</span>
                            <span>画面: {run.nodes.broll.metric}</span>
                            <span>成片: {run.nodes.render.metric}</span>
                            <span>累计费用: ¥{run.cost_total.toFixed(2)}</span>
                          </div>
                          <button
                            type="button"
                            onClick={() => setAdvancedId(null)}
                            className="cursor-pointer font-sans text-[#71717a] hover:text-[#161618]"
                          >
                            收起
                          </button>
                        </div>
                      </motion.div>
                    )}
                  </AnimatePresence>
                </div>
              </motion.article>
            )
          })}

          {visibleRuns.length === 0 && (
            <div className="xm-surface-card py-16 text-center text-[13px] text-[#9c9ca5]">
              暂无匹配视频
            </div>
          )}
        </div>
      </div>

      {/* Create from Livestream Modal */}
      <AnimatePresence>
        {createOpen && (
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            className="fixed inset-0 z-50 flex items-center justify-center bg-black/20 p-4 backdrop-blur-xs"
            onClick={() => setCreateOpen(false)}
          >
            <motion.div
              initial={prefersReduced ? false : { opacity: 0, scale: 0.96, y: 8 }}
              animate={{ opacity: 1, scale: 1, y: 0 }}
              exit={prefersReduced ? undefined : { opacity: 0, scale: 0.96, y: 6 }}
              transition={{ duration: 0.18 }}
              onClick={(e) => e.stopPropagation()}
              className="w-full max-w-[440px] rounded-[20px] border border-black/[0.08] bg-white p-6 shadow-[0_24px_64px_-24px_rgba(0,0,0,0.24)]"
            >
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <span className="flex size-8 items-center justify-center rounded-xl bg-[#f2f2f4] text-[#161618]">
                    <Radio className="size-4" />
                  </span>
                  <h2 className="text-[15.5px] font-semibold text-[#161618]">从直播创作</h2>
                </div>
                <button
                  type="button"
                  onClick={() => setCreateOpen(false)}
                  className="flex size-7 cursor-pointer items-center justify-center rounded-full text-[#71717a] hover:bg-black/[0.05] hover:text-[#161618]"
                >
                  <X className="size-4" />
                </button>
              </div>

              <div className="mt-5 space-y-4">
                <label className="block space-y-1.5">
                  <span className="text-[12px] font-medium text-[#52525b]">原始直播</span>
                  <select
                    value={selectedLive}
                    onChange={(e) => setSelectedLive(e.target.value)}
                    className="h-10 w-full rounded-xl border border-black/[0.1] bg-[#f8f8f9] px-3 text-[13px] text-[#161618] outline-none focus:border-[#161618] focus:bg-white"
                  >
                    {transcripts.map((t) => (
                      <option key={t.path} value={t.path}>
                        {t.label}
                      </option>
                    ))}
                  </select>
                </label>

                <div className="space-y-1.5">
                  <span className="text-[12px] font-medium text-[#52525b]">生成条数</span>
                  <div className="grid grid-cols-3 gap-2">
                    {([3, 5, 8] as const).map((n) => (
                      <button
                        key={n}
                        type="button"
                        onClick={() => setBatchCount(n)}
                        className={`h-9 cursor-pointer rounded-xl border text-[13px] font-medium transition ${
                          batchCount === n
                            ? 'border-[#161618] bg-[#161618] text-white'
                            : 'border-black/[0.09] bg-white text-[#3f3f46] hover:border-black/25'
                        }`}
                      >
                        {n} 条
                      </button>
                    ))}
                  </div>
                </div>

                <div className="flex items-center justify-between pt-2">
                  <span className="rounded-full bg-[#f2f2f4] px-2.5 py-1 text-[11px] text-[#71717a]">
                    Phase 2 接入自动批量出稿
                  </span>
                  <button
                    type="button"
                    onClick={() => {
                      setCreateOpen(false)
                      notifyPhase2(`已记录「${batchCount}条」创作意图（Phase 2 接入后端后自动批量提炼并写稿，当前未触发扣费）`)
                    }}
                    className="flex h-9 cursor-pointer items-center gap-1.5 rounded-full bg-[#161618] px-5 text-[13px] font-medium text-white hover:bg-[#2c2c30]"
                  >
                    <Sparkles className="size-3.5" />
                    开始生成
                  </button>
                </div>
              </div>
            </motion.div>
          </motion.div>
        )}
      </AnimatePresence>
    </motion.div>
  )
}
