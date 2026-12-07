import { useCallback, useEffect, useMemo, useState } from 'react'
import { Clapperboard, Film, Image as ImageIcon, PanelLeftClose, PanelLeftOpen } from 'lucide-react'
import { AnimatePresence, MotionConfig, motion } from 'motion/react'
import { api } from './api'
import { BrollLibraryView } from './components/BrollLibraryView'
import { OverviewPage } from './components/OverviewPage'
import { ScriptReviewPage } from './components/ScriptReviewPage'
import { VideoReviewPage } from './components/VideoReviewPage'
import type { BatchJob, RunDetail, RunSummary } from './types'

type NavTab = 'production' | 'broll'
type ViewMode =
  | { kind: 'overview' }
  | { kind: 'script'; runId: string }
  | { kind: 'video'; runId: string; version?: string | null }

export function App() {
  const [navTab, setNavTab] = useState<NavTab>('production')
  const [railExpanded, setRailExpanded] = useState(false)
  const [view, setView] = useState<ViewMode>({ kind: 'overview' })
  const [runs, setRuns] = useState<RunSummary[]>([])
  const [archivedRuns, setArchivedRuns] = useState<RunSummary[]>([])
  const [batchJobs, setBatchJobs] = useState<BatchJob[]>([])
  const [loading, setLoading] = useState(true)
  const [activeDetail, setActiveDetail] = useState<RunDetail | null>(null)
  const [globalBanner, setGlobalBanner] = useState<{ text: string; actionLabel?: string; onAction?: () => void } | null>(null)

  const refreshRuns = useCallback(async () => {
    try {
      const res = await api.listRuns()
      setRuns(res.runs || [])
      setArchivedRuns(res.archived_runs || [])
      setBatchJobs(res.batch_jobs || [])
    } finally {
      setLoading(false)
    }
  }, [])

  const loadDetail = useCallback(async (runId: string, version?: string | null) => {
    const d = await api.getRun(runId, version)
    setActiveDetail(d)
  }, [])

  useEffect(() => {
    refreshRuns()
  }, [refreshRuns])

  // Auto-poll while any batch job or video production/rework is running
  const hasRunningJob = useMemo(
    () =>
      runs.some((r) => r.review_status === 'producing' || r.review_status === 'reworking') ||
      batchJobs.some((b) => b.status === 'queued' || b.status === 'running'),
    [runs, batchJobs]
  )

  useEffect(() => {
    if (!hasRunningJob) return
    const timer = window.setInterval(() => {
      refreshRuns()
      if (view.kind === 'video' || view.kind === 'script') {
        loadDetail(view.runId, view.kind === 'video' ? view.version : undefined).catch(() => {})
      }
    }, 3500)
    return () => window.clearInterval(timer)
  }, [hasRunningJob, refreshRuns, view, loadDetail])

  useEffect(() => {
    if (view.kind === 'script') {
      loadDetail(view.runId).catch(() => {})
    } else if (view.kind === 'video') {
      loadDetail(view.runId, view.version).catch(() => {})
    } else {
      setActiveDetail(null)
    }
  }, [view, loadDetail])

  // Same-batch, same-status sibling queue (archived runs ONLY switch within archived context!)
  const scriptSiblings = useMemo(() => {
    if (view.kind !== 'script') return []
    const all = [...runs, ...archivedRuns]
    const cur = all.find((r) => r.run_id === view.runId)
    if (!cur) return [view.runId]
    const pool = cur.is_archived ? archivedRuns : runs
    const sameBatchStatus = pool.filter(
      (r) => r.batch === cur.batch && r.review_status === cur.review_status
    )
    if (sameBatchStatus.length > 1) return sameBatchStatus.map((r) => r.run_id)
    const sameStatus = pool.filter((r) => r.review_status === cur.review_status)
    return sameStatus.length ? sameStatus.map((r) => r.run_id) : [cur.run_id]
  }, [view, runs, archivedRuns])

  const videoSiblings = useMemo(() => {
    if (view.kind !== 'video') return []
    const all = [...runs, ...archivedRuns]
    const cur = all.find((r) => r.run_id === view.runId)
    if (!cur) return [view.runId]
    const pool = cur.is_archived ? archivedRuns : runs
    const sameBatch = pool.filter(
      (r) => r.has_cover && r.batch === cur.batch && r.review_status === cur.review_status
    )
    if (sameBatch.length > 1) return sameBatch.map((r) => r.run_id)
    const sameStatus = pool.filter((r) => r.has_cover && r.review_status === cur.review_status)
    return sameStatus.length ? sameStatus.map((r) => r.run_id) : [cur.run_id]
  }, [view, runs, archivedRuns])

  return (
    <MotionConfig reducedMotion="user">
      <div className="flex h-screen w-screen overflow-hidden bg-[#f4f4f5] text-[#141416]">
        {/* Xiaomiao-style Compact Expandable Left Navigation Rail */}
        <motion.aside
          animate={{ width: railExpanded ? 204 : 82 }}
          transition={{ type: 'spring', stiffness: 420, damping: 38 }}
          className="relative z-20 flex shrink-0 flex-col justify-between bg-[#f4f4f5] px-3 py-4"
        >
          <div className="flex flex-col items-center gap-5">
            <button
              type="button"
              onClick={() => {
                setNavTab('production')
                setView({ kind: 'overview' })
              }}
              className={`flex cursor-pointer items-center gap-2.5 ${railExpanded ? 'w-full px-2' : 'justify-center'}`}
            >
              <div className="flex size-10 shrink-0 items-center justify-center rounded-[12px] bg-[#161618] text-white shadow-[0_4px_12px_-4px_rgba(0,0,0,0.35)]">
                <Film className="size-5" />
              </div>
              {railExpanded && (
                <span className="truncate text-[14px] font-semibold tracking-[-0.02em] text-[#141416]">
                  口播工作台
                </span>
              )}
            </button>

            <nav className="flex w-full flex-col gap-1.5">
              {[
                { id: 'production' as const, label: '视频制作', icon: Clapperboard },
                { id: 'broll' as const, label: '素材库', icon: ImageIcon },
              ].map((item) => {
                const Icon = item.icon
                const active = navTab === item.id
                return (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => {
                      setNavTab(item.id)
                      if (item.id === 'production') setView({ kind: 'overview' })
                    }}
                    className={`relative flex cursor-pointer items-center rounded-[14px] transition-colors ${
                      railExpanded ? 'h-10 gap-3 px-3' : 'flex-col justify-center gap-1 py-2.5'
                    } ${active ? 'text-[#141416]' : 'text-[#71717a] hover:bg-black/[0.04] hover:text-[#141416]'}`}
                  >
                    {active && (
                      <motion.span
                        layoutId="nav-rail-active"
                        transition={{ type: 'spring', stiffness: 440, damping: 36 }}
                        className="absolute inset-0 rounded-[14px] bg-white shadow-[0_2px_10px_-4px_rgba(0,0,0,0.12)]"
                      />
                    )}
                    <Icon className="relative z-10 size-[18px] shrink-0" />
                    <span className={`relative z-10 font-medium ${railExpanded ? 'text-[13px]' : 'text-[11px]'}`}>
                      {item.label}
                    </span>
                  </button>
                )
              })}
            </nav>
          </div>

          <button
            type="button"
            onClick={() => setRailExpanded((v) => !v)}
            className={`flex h-9 cursor-pointer items-center rounded-[12px] text-[#71717a] transition hover:bg-black/[0.045] hover:text-[#141416] ${
              railExpanded ? 'gap-2 px-3' : 'justify-center'
            }`}
            aria-label={railExpanded ? '收起导航' : '展开导航'}
          >
            {railExpanded ? <PanelLeftClose className="size-4" /> : <PanelLeftOpen className="size-4" />}
            {railExpanded && <span className="text-[12px]">收起导航</span>}
          </button>
        </motion.aside>

        {/* Floating Inner Canvas */}
        <main className="relative m-2 ml-0 flex flex-1 flex-col overflow-hidden rounded-[22px] border border-black/[0.055] bg-[#f8f8f9] shadow-[0_2px_20px_-10px_rgba(0,0,0,0.08)]">
          <AnimatePresence>
            {globalBanner && (
              <motion.div
                initial={{ opacity: 0, y: -10 }}
                animate={{ opacity: 1, y: 0 }}
                exit={{ opacity: 0, y: -10 }}
                className="relative z-40 flex shrink-0 items-center justify-between gap-3 bg-[#161618] px-5 py-2.5 text-[12.5px] text-white"
              >
                <span className="truncate">{globalBanner.text}</span>
                <div className="flex shrink-0 items-center gap-2">
                  {globalBanner.actionLabel && globalBanner.onAction && (
                    <button
                      type="button"
                      onClick={() => {
                        const fn = globalBanner.onAction
                        setGlobalBanner(null)
                        fn?.()
                      }}
                      className="cursor-pointer rounded-full bg-white px-3 py-1 text-[11.5px] font-medium text-[#161618] transition hover:bg-white/90"
                    >
                      {globalBanner.actionLabel}
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={() => setGlobalBanner(null)}
                    className="cursor-pointer px-1 text-white/65 hover:text-white"
                  >
                    ✕
                  </button>
                </div>
              </motion.div>
            )}
          </AnimatePresence>
          <AnimatePresence mode="wait">
            {navTab === 'broll' ? (
              <motion.div
                key="broll"
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                exit={{ opacity: 0 }}
                transition={{ duration: 0.16 }}
                className="h-full w-full"
              >
                <BrollLibraryView />
              </motion.div>
            ) : view.kind === 'overview' ? (
              <motion.div
                key="overview"
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                exit={{ opacity: 0 }}
                transition={{ duration: 0.16 }}
                className="h-full w-full"
              >
                <OverviewPage
                  runs={runs}
                  archivedRuns={archivedRuns}
                  batchJobs={batchJobs}
                  loading={loading}
                  onOpenScript={(runId) => setView({ kind: 'script', runId })}
                  onOpenVideo={(runId) => setView({ kind: 'video', runId, version: null })}
                  onRefresh={refreshRuns}
                />
              </motion.div>
            ) : view.kind === 'script' && activeDetail && activeDetail.run_id === view.runId ? (
              <ScriptReviewPage
                key={`script-${activeDetail.run_id}`}
                detail={activeDetail}
                siblingIds={scriptSiblings}
                onBack={() => {
                  setView({ kind: 'overview' })
                  refreshRuns()
                }}
                onSwitchRun={(runId) => setView({ kind: 'script', runId })}
                onApprovedNotice={(title, hasNext) => {
                  setGlobalBanner({
                    text: hasNext
                      ? `《${title}》已锁定并进入后台自动制作（配音 → 配镜 → 对口型 → 合成），已为你切到下一篇待审文案`
                      : `《${title}》已锁定并进入后台自动制作，本批待审文案已全部审完`,
                    actionLabel: '查看制作进度',
                    onAction: () => {
                      setNavTab('production')
                      setView({ kind: 'overview' })
                      refreshRuns()
                    },
                  })
                }}
                onSaved={() => {
                  refreshRuns()
                  loadDetail(activeDetail.run_id).catch(() => {})
                }}
              />
            ) : view.kind === 'video' && activeDetail && activeDetail.run_id === view.runId ? (
              <VideoReviewPage
                key={`video-${activeDetail.run_id}`}
                detail={activeDetail}
                siblingIds={videoSiblings}
                onBack={() => {
                  setView({ kind: 'overview' })
                  refreshRuns()
                }}
                onSwitchRun={(runId) => setView({ kind: 'video', runId, version: null })}
                onSwitchVersion={(ver) => setView({ kind: 'video', runId: view.runId, version: ver })}
                onUpdated={() => {
                  refreshRuns()
                  loadDetail(activeDetail.run_id, view.version).catch(() => {})
                }}
              />
            ) : (
              <div key="loading" className="flex h-full items-center justify-center text-[13px] text-[#9c9ca5]">
                正在加载…
              </div>
            )}
          </AnimatePresence>
        </main>
      </div>
    </MotionConfig>
  )
}

export default App
