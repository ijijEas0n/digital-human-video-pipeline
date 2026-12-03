import { useEffect, useState } from 'react'
import {
  AlertTriangle,
  CheckCircle2,
  ChevronRight,
  Circle,
  Clapperboard,
  FileDown,
  FileText,
  Film,
  FolderKanban,
  Images,
  Loader2,
  Mic,
  Pickaxe,
  Plus,
  RefreshCw,
  ScanFace,
  Sparkles,
  X,
} from 'lucide-react'
import { api } from './api'
import { BrollLibraryView } from './components/BrollLibraryView'
import { NodeDrawer } from './components/NodeDrawer'
import { TopicMinerView } from './components/TopicMinerView'
import type { NodeKey, RunDetail, RunSummary, StepStatus } from './types'

type NavTab = 'pipeline' | 'broll' | 'miner'

const STAGE_COLS: Array<{ key: NodeKey; code: string; label: string; icon: typeof Sparkles }> = [
  { key: 'topic', code: '01', label: '选题', icon: Sparkles },
  { key: 'script', code: '02', label: '稿件', icon: FileText },
  { key: 'audio', code: '03', label: '配音', icon: Mic },
  { key: 'broll', code: '04', label: '空镜', icon: Images },
  { key: 'lipsync', code: '05', label: '对口型', icon: ScanFace },
  { key: 'render', code: '06', label: '成片', icon: Clapperboard },
]

function StatusIcon({ status }: { status: StepStatus }) {
  if (status === 'running') return <Loader2 className="size-3.5 animate-spin text-[#161618]" />
  if (status === 'done') return <CheckCircle2 className="size-3.5 text-emerald-600" />
  if (status === 'waiting_review') return <AlertTriangle className="size-3.5 text-amber-600" />
  if (status === 'failed') return <AlertTriangle className="size-3.5 text-red-600" />
  return <Circle className="size-3 text-[#c4c4cc]" />
}

export default function App() {
  const [nav, setNav] = useState<NavTab>('pipeline')
  const [runs, setRuns] = useState<RunSummary[]>([])
  const [selected, setSelected] = useState<{ runId: string; node: NodeKey } | null>(null)
  const [detail, setDetail] = useState<RunDetail | null>(null)
  const [showNewModal, setShowNewModal] = useState(false)

  // New run form
  const [newL1, setNewL1] = useState('')
  const [newL2, setNewL2] = useState('')
  const [newBrief, setNewBrief] = useState('')

  const refreshRuns = () => {
    api.listRuns().then((r) => setRuns(r.runs)).catch(() => {})
  }

  const refreshDetail = (runId: string) => {
    api.getRun(runId).then(setDetail).catch(() => {})
  }

  useEffect(refreshRuns, [])

  useEffect(() => {
    if (selected) {
      refreshDetail(selected.runId)
    } else {
      setDetail(null)
    }
  }, [selected?.runId])

  // Auto-poll when any run has an active job
  const anyRunning = runs.some((r) => r.active_job?.status === 'running') || detail?.job?.status === 'running'
  useEffect(() => {
    if (!anyRunning) return
    const timer = setInterval(() => {
      refreshRuns()
      if (selected) refreshDetail(selected.runId)
    }, 2500)
    return () => clearInterval(timer)
  }, [anyRunning, selected?.runId])

  const createManualRun = async () => {
    if (!newL1.trim()) return
    const created = await api.createRun({
      title_line1: newL1.trim(),
      title_line2: newL2.trim(),
      topic_brief: newBrief.trim(),
    })
    setNewL1('')
    setNewL2('')
    setNewBrief('')
    setShowNewModal(false)
    refreshRuns()
    setSelected({ runId: created.run_id, node: 'topic' })
  }

  const importReadyBatch = async () => {
    await api.importBatchMd()
    refreshRuns()
  }

  return (
    <div className="flex h-screen w-screen overflow-hidden p-3 sm:p-4">
      <div className="xm-floating-frame flex h-full w-full overflow-hidden rounded-[21px]">
        {/* Left Monochrome Craft Rail */}
        <aside className="xm-sidebar flex w-[84px] shrink-0 flex-col items-center justify-between py-4 select-none">
          <div className="flex w-full flex-col items-center">
            <div className="mb-5 flex size-9 items-center justify-center rounded-[11px] bg-[#161618] text-white">
              <Film className="size-4.5" />
            </div>
            <nav className="flex w-full flex-col gap-1.5 px-2">
              {[
                { id: 'pipeline' as const, label: '流水线', icon: FolderKanban },
                { id: 'broll' as const, label: '素材库', icon: Images },
                { id: 'miner' as const, label: '选题矿', icon: Pickaxe },
              ].map((item) => {
                const Icon = item.icon
                const active = nav === item.id
                return (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => setNav(item.id)}
                    className={`flex flex-col items-center justify-center gap-1 rounded-[12px] px-1.5 py-2 transition ${
                      active
                        ? 'bg-white text-[#161618] shadow-xs'
                        : 'text-[#62626a] hover:bg-black/[0.04] hover:text-[#161618]'
                    }`}
                  >
                    <Icon className="size-[18px]" />
                    <span className="text-[11px] font-medium">{item.label}</span>
                  </button>
                )
              })}
            </nav>
          </div>
          <button
            type="button"
            onClick={() => {
              refreshRuns()
              if (selected) refreshDetail(selected.runId)
            }}
            className="flex size-8 items-center justify-center rounded-lg text-[#71717a] hover:bg-black/[0.05] hover:text-[#161618]"
            title="刷新"
          >
            <RefreshCw className={`size-4 ${anyRunning ? 'animate-spin text-[#161618]' : ''}`} />
          </button>
        </aside>

        {/* Main Workspace */}
        <main className="relative flex min-w-0 flex-1 overflow-hidden">
          {nav === 'pipeline' && (
            <>
              <div className="xm-dot-grid flex min-w-0 flex-1 flex-col overflow-hidden">
                {/* Minimal Top Bar */}
                <header className="flex items-center justify-between border-b border-black/[0.06] bg-white/80 px-5 py-3 backdrop-blur">
                  <div className="flex items-center gap-3">
                    <h1 className="text-[15px] font-semibold tracking-[-0.015em] text-[#161618]">
                      2D 生产流水线
                    </h1>
                    <span className="rounded-full bg-[#efeff2] px-2.5 py-0.5 font-mono text-[11.5px] font-medium text-[#52525b]">
                      {runs.length}
                    </span>
                  </div>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={importReadyBatch}
                      className="flex h-8 items-center gap-1.5 rounded-full border border-black/[0.1] bg-white px-3 text-[12px] font-medium text-[#161618] hover:bg-[#f4f4f6]"
                    >
                      <FileDown className="size-3.5" />
                      导入首批3条
                    </button>
                    <button
                      type="button"
                      onClick={() => setShowNewModal(true)}
                      className="flex h-8 items-center gap-1.5 rounded-full bg-[#161618] px-3.5 text-[12px] font-medium text-white hover:bg-[#2c2c30]"
                    >
                      <Plus className="size-3.5" />
                      新建
                    </button>
                  </div>
                </header>

                {/* 2D Node Matrix Canvas */}
                <div className="flex-1 overflow-auto p-5">
                  <div className="min-w-[1040px] space-y-3.5">
                    {/* Column Header Rail */}
                    <div className="grid grid-cols-[200px_1fr] items-center gap-4 px-2">
                      <div className="text-[11px] font-semibold tracking-wider text-[#9c9ca5]">任务</div>
                      <div className="grid grid-cols-6 gap-5">
                        {STAGE_COLS.map((c) => (
                          <div key={c.key} className="flex items-center gap-1.5 text-[11px] font-semibold text-[#71717a]">
                            <span className="font-mono text-[#a1a1aa]">{c.code}</span>
                            <span>{c.label}</span>
                          </div>
                        ))}
                      </div>
                    </div>

                    {/* Video Rows */}
                    {runs.map((run) => (
                      <div
                        key={run.run_id}
                        className="grid grid-cols-[200px_1fr] items-center gap-4 rounded-[18px] border border-black/[0.06] bg-white/70 p-2.5 backdrop-blur-xs"
                      >
                        {/* Row Label */}
                        <button
                          type="button"
                          onClick={() => setSelected({ runId: run.run_id, node: 'topic' })}
                          className="min-w-0 rounded-xl px-2 py-1.5 text-left hover:bg-black/[0.03]"
                        >
                          <div className="truncate text-[13px] font-semibold text-[#161618]">{run.title_line1}</div>
                          <div className="mt-0.5 truncate text-[11px] text-[#71717a]">
                            {run.title_line2 || run.name}
                          </div>
                          <div className="mt-1.5 flex items-center gap-2 font-mono text-[10.5px] text-[#71717a]">
                            <span className="rounded bg-[#f2f2f4] px-1.5 py-0.5 text-[#3f3f46]">
                              ¥{run.cost_total.toFixed(2)}
                            </span>
                            <span className="truncate text-[#9c9ca5]">{run.batch}</span>
                          </div>
                        </button>

                        {/* 6 Connected 2D Nodes */}
                        <div className="grid grid-cols-6 items-center gap-5">
                          {STAGE_COLS.map((col, idx) => {
                            const Icon = col.icon
                            const ns = run.nodes[col.key]
                            const isActive = selected?.runId === run.run_id && selected?.node === col.key
                            return (
                              <div key={col.key} className="relative flex items-center">
                                <button
                                  type="button"
                                  onClick={() => setSelected({ runId: run.run_id, node: col.key })}
                                  className={`xm-node-card flex h-[74px] w-full flex-col justify-between rounded-[14px] px-3 py-2.5 text-left ${
                                    isActive ? 'xm-node-card-active' : ''
                                  }`}
                                >
                                  <div className="flex items-center justify-between">
                                    <span className="flex items-center gap-1.5 text-[12px] font-semibold text-[#161618]">
                                      <Icon className="size-3.5 text-[#52525b]" />
                                      {col.label}
                                    </span>
                                    <StatusIcon status={ns.status} />
                                  </div>
                                  <div className="flex items-center justify-between gap-1">
                                    <span className="truncate font-mono text-[11px] text-[#71717a]">{ns.metric}</span>
                                    {ns.warn_count ? (
                                      <span className="rounded-full bg-amber-100 px-1.5 text-[10px] font-semibold text-amber-800">
                                        {ns.warn_count}
                                      </span>
                                    ) : null}
                                  </div>
                                </button>
                                {/* Connector Arrow to next node */}
                                {idx < STAGE_COLS.length - 1 && (
                                  <div className="pointer-events-none absolute -right-5 flex w-5 items-center justify-center text-[#b4b4bd]">
                                    <div className="h-[1.5px] w-2.5 bg-black/[0.15]" />
                                    <ChevronRight className="-ml-1 size-3.5" />
                                  </div>
                                )}
                              </div>
                            )
                          })}
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              </div>

              {/* Right Interactive Node Drawer */}
              {selected && detail && (
                <NodeDrawer
                  detail={detail}
                  node={selected.node}
                  onClose={() => setSelected(null)}
                  onSelectNode={(n) => setSelected({ runId: selected.runId, node: n })}
                  onRefresh={() => {
                    refreshRuns()
                    refreshDetail(selected.runId)
                  }}
                />
              )}
            </>
          )}

          {nav === 'broll' && (
            <div className="flex-1 overflow-hidden">
              <BrollLibraryView />
            </div>
          )}

          {nav === 'miner' && (
            <div className="flex-1 overflow-hidden">
              <TopicMinerView
                onPushed={(runId) => {
                  refreshRuns()
                  setNav('pipeline')
                  setSelected({ runId, node: 'topic' })
                }}
              />
            </div>
          )}
        </main>
      </div>

      {/* Minimal Create Modal */}
      {showNewModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/20 backdrop-blur-xs">
          <div className="w-[420px] rounded-[18px] border border-black/[0.08] bg-white p-5 shadow-2xl">
            <div className="mb-3 flex items-center justify-between">
              <span className="text-[14px] font-semibold">新建任务</span>
              <button type="button" onClick={() => setShowNewModal(false)} className="text-[#71717a] hover:text-[#161618]">
                <X className="size-4" />
              </button>
            </div>
            <div className="flex flex-col gap-2.5">
              <input
                value={newL1}
                onChange={(e) => setNewL1(e.target.value)}
                placeholder="主标题"
                className="h-9 rounded-lg border border-black/[0.1] px-3 text-[13px] outline-none focus:border-[#161618]"
              />
              <input
                value={newL2}
                onChange={(e) => setNewL2(e.target.value)}
                placeholder="副标题"
                className="h-9 rounded-lg border border-black/[0.1] px-3 text-[13px] outline-none focus:border-[#161618]"
              />
              <textarea
                rows={3}
                value={newBrief}
                onChange={(e) => setNewBrief(e.target.value)}
                placeholder="选题要点 / 原话摘录"
                className="rounded-lg border border-black/[0.1] p-3 text-[13px] outline-none focus:border-[#161618]"
              />
              <button
                type="button"
                onClick={createManualRun}
                className="mt-1 h-9 rounded-full bg-[#161618] text-[13px] font-medium text-white hover:bg-[#2c2c30]"
              >
                创建
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
