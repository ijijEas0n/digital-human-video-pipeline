import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { AlertCircle, Clapperboard, Film, Image as ImageIcon, PanelLeftClose, PanelLeftOpen, RefreshCw, Settings } from 'lucide-react'
import { MotionConfig, motion } from 'motion/react'
import { api } from './api'
import { BrollLibraryView } from './components/BrollLibraryView'
import { OverviewPage } from './components/OverviewPage'
import { ProductionLaunchStage } from './components/ProductionLaunchStage'
import { ScriptReviewPage } from './components/ScriptReviewPage'
import { SettingsView } from './components/SettingsView'
import { VideoReviewPage } from './components/VideoReviewPage'
import type { BatchJob, RunDetail, RunSummary } from './types'

type NavTab = 'production' | 'broll' | 'settings'
type ViewMode =
  | { kind: 'overview' }
  | { kind: 'script'; runId: string }
  | { kind: 'launched'; runId: string; title: string; title2?: string; nextRunId: string | null }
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
  const [detailError, setDetailError] = useState<string | null>(null)
  const detailReqSeqRef = useRef(0)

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

  const loadDetail = useCallback(async (runId: string, version?: string | null, silent = false) => {
    const seq = ++detailReqSeqRef.current
    if (!silent) setDetailError(null)
    try {
      const d = await api.getRun(runId, version)
      if (detailReqSeqRef.current === seq) {
        setActiveDetail(d)
        setDetailError(null)
      }
    } catch (e) {
      if (detailReqSeqRef.current === seq && !silent) {
        setDetailError(e instanceof Error ? e.message : '加载任务详情失败，请稍后重试')
      }
    }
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

  const scriptStillGenerating =
    view.kind === 'script' &&
    (!activeDetail || activeDetail.run_id !== view.runId || !activeDetail.script)

  useEffect(() => {
    if (!hasRunningJob && view.kind !== 'launched') return
    const timer = window.setInterval(() => {
      refreshRuns()
      if (view.kind === 'video') {
        loadDetail(view.runId, view.version, true).catch(() => {})
      } else if (view.kind === 'script' && scriptStillGenerating) {
        loadDetail(view.runId, undefined, true).catch(() => {})
      }
    }, 1500)
    return () => window.clearInterval(timer)
  }, [hasRunningJob, refreshRuns, view, loadDetail, scriptStillGenerating])

  useEffect(() => {
    if (view.kind === 'script') {
      loadDetail(view.runId, undefined, false)
    } else if (view.kind === 'video') {
      loadDetail(view.runId, view.version, false)
    } else {
      detailReqSeqRef.current++
      setActiveDetail(null)
      setDetailError(null)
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
                { id: 'settings' as const, label: '设置', icon: Settings },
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
          {navTab === 'broll' ? (
            <motion.div
              key="broll"
              initial={{ opacity: 0 }}
              animate={{ opacity: 1 }}
              transition={{ duration: 0.14 }}
              className="h-full w-full"
            >
              <BrollLibraryView />
            </motion.div>
          ) : navTab === 'settings' ? (
            <motion.div
              key="settings"
              initial={{ opacity: 0 }}
              animate={{ opacity: 1 }}
              transition={{ duration: 0.14 }}
              className="h-full w-full"
            >
              <SettingsView />
            </motion.div>
          ) : view.kind === 'overview' ? (
            <motion.div
              key="overview"
              initial={{ opacity: 0 }}
              animate={{ opacity: 1 }}
              transition={{ duration: 0.14 }}
              className="h-full w-full"
            >
              <OverviewPage
                runs={runs}
                archivedRuns={archivedRuns}
                batchJobs={batchJobs}
                loading={loading}
                onOpenScript={(runId) => setView({ kind: 'script', runId })}
                onOpenVideo={(runId) => setView({ kind: 'video', runId, version: null })}
                onOpenLaunched={(run) => {
                  const nextPending = runs.find((r) => r.review_status === 'script_pending' && r.run_id !== run.run_id)
                  setView({
                    kind: 'launched',
                    runId: run.run_id,
                    title: run.title_line1,
                    title2: run.title_line2,
                    nextRunId: nextPending ? nextPending.run_id : null,
                  })
                }}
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
              onApprovedLaunch={(payload) => {
                refreshRuns()
                setView({
                  kind: 'launched',
                  runId: payload.runId,
                  title: payload.title,
                  title2: payload.title2,
                  nextRunId: payload.nextRunId,
                })
              }}
              onSaved={() => {
                refreshRuns()
                loadDetail(activeDetail.run_id, undefined, true).catch(() => {})
              }}
            />
          ) : view.kind === 'launched' ? (
            <ProductionLaunchStage
              key={`launched-${view.runId}`}
              runId={view.runId}
              title={view.title}
              title2={view.title2}
              liveRun={runs.find((r) => r.run_id === view.runId)}
              nextRunId={view.nextRunId}
              remainingPendingCount={runs.filter((r) => r.review_status === 'script_pending' && r.run_id !== view.runId).length}
              onNextScript={(nextId) => setView({ kind: 'script', runId: nextId })}
              onOpenVideo={(rid) => setView({ kind: 'video', runId: rid, version: null })}
              onBackOverview={() => {
                setView({ kind: 'overview' })
                refreshRuns()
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
                loadDetail(activeDetail.run_id, view.version, true).catch(() => {})
              }}
            />
          ) : detailError ? (
            <div className="flex h-full flex-col items-center justify-center gap-3 px-6 text-center">
              <div className="flex size-10 items-center justify-center rounded-2xl bg-red-50 text-red-600">
                <AlertCircle className="size-5" />
              </div>
              <div className="text-[14px] font-medium text-[#18181b]">无法打开该任务详情</div>
              <div className="max-w-md text-[12.5px] text-[#71717a]">{detailError}</div>
              <div className="mt-1 flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => {
                    if (view.kind === 'script') loadDetail(view.runId, undefined, false)
                    else if (view.kind === 'video') loadDetail(view.runId, view.version, false)
                  }}
                  className="inline-flex h-8 cursor-pointer items-center gap-1.5 rounded-full bg-[#161618] px-3.5 text-[12px] font-medium text-white hover:bg-[#2c2c30]"
                >
                  <RefreshCw className="size-3.5" />
                  重试加载
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setView({ kind: 'overview' })
                    refreshRuns()
                  }}
                  className="inline-flex h-8 cursor-pointer items-center rounded-full border border-black/[0.1] bg-white px-3.5 text-[12px] font-medium text-[#3f3f46] hover:bg-[#f4f4f5]"
                >
                  返回列表
                </button>
              </div>
            </div>
          ) : (
            <div className="flex h-full items-center justify-center text-[13px] text-[#9c9ca5]">
              正在加载…
            </div>
          )}
        </main>
      </div>
    </MotionConfig>
  )
}

export default App
