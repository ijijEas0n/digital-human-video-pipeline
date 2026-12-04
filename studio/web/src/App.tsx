import { useEffect, useState } from 'react'
import {
  Clapperboard,
  Film,
  Images,
  PanelLeftClose,
  PanelLeftOpen,
} from 'lucide-react'
import { AnimatePresence, MotionConfig, motion, useReducedMotion } from 'motion/react'
import { api } from './api'
import { BrollLibraryView } from './components/BrollLibraryView'
import { OverviewPage } from './components/OverviewPage'
import { ScriptReviewPage } from './components/ScriptReviewPage'
import { VideoReviewPage } from './components/VideoReviewPage'
import type { Phase0Samples, RunDetail, RunSummary } from './types'

type NavSection = 'production' | 'broll'
type ActiveView =
  | { kind: 'overview' }
  | { kind: 'script'; runId: string }
  | { kind: 'video'; runId: string }

const RAIL_SPRING = { type: 'spring' as const, stiffness: 360, damping: 34, mass: 0.85 }

export default function App() {
  const prefersReduced = useReducedMotion()
  const [navSection, setNavSection] = useState<NavSection>('production')
  const [navExpanded, setNavExpanded] = useState(false)
  const [view, setView] = useState<ActiveView>({ kind: 'overview' })
  const [runs, setRuns] = useState<RunSummary[]>([])
  const [transcripts, setTranscripts] = useState<Array<{ path: string; label: string }>>([])
  const [detail, setDetail] = useState<RunDetail | null>(null)
  const [phase0Samples, setPhase0Samples] = useState<Phase0Samples | null>(null)

  const refreshRuns = () => {
    api.listRuns().then((r) => setRuns(r.runs)).catch(() => {})
  }

  useEffect(() => {
    refreshRuns()
    api.listTranscripts().then((r) => setTranscripts(r.transcripts)).catch(() => {})
    api.getPhase0Samples().then(setPhase0Samples).catch(() => {})
  }, [])

  useEffect(() => {
    if (view.kind === 'script' || view.kind === 'video') {
      api.getRun(view.runId).then(setDetail).catch(() => {})
    } else {
      setDetail(null)
    }
  }, [view])

  const scriptSiblingIds = runs.map((r) => r.run_id)
  const videoSiblingIds = runs.filter((r) => r.has_cover).map((r) => r.run_id)

  return (
    <MotionConfig reducedMotion="user">
      <div className="flex h-screen w-screen overflow-hidden p-3 sm:p-4">
        <div className="xm-floating-frame flex h-full w-full overflow-hidden rounded-[21px]">
          {/* Left Compact Expandable Rail (Matches xiaomiao CompactNavRail) */}
          <motion.aside
            initial={false}
            animate={{ width: navExpanded ? 210 : 84 }}
            transition={prefersReduced ? { duration: 0 } : RAIL_SPRING}
            className="xm-sidebar flex h-full shrink-0 flex-col justify-between py-4 select-none"
          >
            <div className="flex flex-col">
              <div className={`mb-5 flex h-10 items-center ${navExpanded ? 'px-4' : 'px-[24px]'}`}>
                <button
                  type="button"
                  onClick={() => {
                    setNavSection('production')
                    setView({ kind: 'overview' })
                  }}
                  className="flex cursor-pointer items-center gap-2.5 text-left outline-none"
                >
                  <div className="flex size-9 shrink-0 items-center justify-center rounded-[11px] bg-[#161618] text-white shadow-xs">
                    <Film className="size-4.5" />
                  </div>
                  {navExpanded && (
                    <span className="truncate text-[14px] font-semibold tracking-[-0.015em] text-[#141416]">
                      数字人口播
                    </span>
                  )}
                </button>
              </div>

              <nav className={`flex flex-col gap-1.5 ${navExpanded ? 'px-3' : 'px-2'}`}>
                {[
                  { id: 'production' as const, label: '视频制作', icon: Clapperboard },
                  { id: 'broll' as const, label: '素材库', icon: Images },
                ].map((item) => {
                  const Icon = item.icon
                  const isActive = navSection === item.id
                  return (
                    <button
                      key={item.id}
                      type="button"
                      onClick={() => {
                        setNavSection(item.id)
                        if (item.id === 'production') setView({ kind: 'overview' })
                      }}
                      className={`relative flex cursor-pointer items-center rounded-[12px] transition-colors ${
                        navExpanded
                          ? 'h-[40px] flex-row gap-2.5 px-3 text-left'
                          : 'flex-col justify-center gap-1 px-1.5 py-2 text-center'
                      } ${isActive ? 'text-[#141416]' : 'text-[#62626a] hover:bg-black/[0.038] hover:text-[#161618]'}`}
                    >
                      {isActive && (
                        <motion.span
                          layoutId="studio-nav-pill"
                          transition={prefersReduced ? { duration: 0 } : { type: 'spring', stiffness: 420, damping: 34 }}
                          className="absolute inset-0 rounded-[12px] bg-white shadow-[0_1px_2px_rgba(0,0,0,0.05)]"
                        />
                      )}
                      <Icon className="relative z-10 size-[18px] shrink-0" />
                      <span className={`relative z-10 font-medium ${navExpanded ? 'text-[13px]' : 'text-[11px]'}`}>
                        {item.label}
                      </span>
                    </button>
                  )
                })}
              </nav>
            </div>

            <div className={`flex ${navExpanded ? 'px-3' : 'justify-center px-2'}`}>
              <button
                type="button"
                onClick={() => setNavExpanded((v) => !v)}
                aria-label={navExpanded ? '收起导航' : '展开导航'}
                className="flex h-9 w-full cursor-pointer items-center justify-center gap-2 rounded-[11px] text-[#71717a] transition hover:bg-black/[0.045] hover:text-[#161618]"
              >
                {navExpanded ? <PanelLeftClose className="size-4" /> : <PanelLeftOpen className="size-4" />}
                {navExpanded && <span className="text-[12px] font-medium">收起</span>}
              </button>
            </div>
          </motion.aside>

          {/* Main Workspace Area */}
          <main className="min-w-0 flex-1 overflow-hidden">
            <AnimatePresence mode="wait">
              {navSection === 'broll' ? (
                <motion.div
                  key="broll"
                  initial={prefersReduced ? false : { opacity: 0 }}
                  animate={{ opacity: 1 }}
                  exit={prefersReduced ? undefined : { opacity: 0 }}
                  className="h-full"
                >
                  <BrollLibraryView />
                </motion.div>
              ) : view.kind === 'overview' ? (
                <OverviewPage
                  key="overview"
                  runs={runs}
                  transcripts={transcripts}
                  onOpenScript={(runId) => setView({ kind: 'script', runId })}
                  onOpenVideo={(runId) => setView({ kind: 'video', runId })}
                />
              ) : view.kind === 'script' && detail ? (
                <ScriptReviewPage
                  key={`script-${detail.run_id}`}
                  detail={detail}
                  siblingIds={scriptSiblingIds}
                  phase0Samples={phase0Samples}
                  onBack={() => setView({ kind: 'overview' })}
                  onSwitchRun={(runId) => setView({ kind: 'script', runId })}
                  onSaved={refreshRuns}
                />
              ) : view.kind === 'video' && detail ? (
                <VideoReviewPage
                  key={`video-${detail.run_id}`}
                  detail={detail}
                  siblingIds={videoSiblingIds}
                  phase0Samples={phase0Samples}
                  onBack={() => setView({ kind: 'overview' })}
                  onSwitchRun={(runId) => setView({ kind: 'video', runId })}
                />
              ) : (
                <div key="loading" className="flex h-full items-center justify-center text-[13px] text-[#9c9ca5]">
                  加载中…
                </div>
              )}
            </AnimatePresence>
          </main>
        </div>
      </div>
    </MotionConfig>
  )
}
