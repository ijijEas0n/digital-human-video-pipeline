import { useEffect, useState } from 'react'
import {
  Check,
  ClipboardCopy,
  FolderOpen,
  Image as ImageIcon,
  Loader2,
  Play,
  RefreshCw,
  Save,
  Sparkles,
  Star,
  Terminal,
  X,
} from 'lucide-react'
import { api } from '../api'
import type { BrollItem, NodeKey, RunDetail, ScriptDoc } from '../types'

const NODE_TITLES: Record<NodeKey, string> = {
  topic: '01 选题',
  script: '02 稿件',
  audio: '03 配音',
  broll: '04 空镜',
  lipsync: '05 对口型',
  render: '06 成片',
}

interface Props {
  detail: RunDetail
  node: NodeKey
  onClose: () => void
  onSelectNode: (node: NodeKey) => void
  onRefresh: () => void
}

export function NodeDrawer({ detail, node, onClose, onSelectNode, onRefresh }: Props) {
  const [busy, setBusy] = useState(false)
  const [toast, setToast] = useState<string | null>(null)
  const [showLogs, setShowLogs] = useState(false)

  // Topic form
  const [tL1, setTL1] = useState('')
  const [tL2, setTL2] = useState('')
  const [tBrief, setTBrief] = useState('')
  const [tTranscript, setTTranscript] = useState('')
  const [tRanges, setTRanges] = useState('')

  // Script draft
  const [scriptDraft, setScriptDraft] = useState<ScriptDoc | null>(null)

  // B-roll swap modal state
  const [swapIdx, setSwapIdx] = useState<number | null>(null)
  const [brollPool, setBrollPool] = useState<BrollItem[]>([])
  const [brollQ, setBrollQ] = useState('')

  // Render preview tab
  const [renderTab, setRenderTab] = useState<'video' | 'contact'>('video')

  useEffect(() => {
    setTL1(detail.topic?.title_line1 || detail.title_line1 || '')
    setTL2(detail.topic?.title_line2 || detail.title_line2 || '')
    setTBrief(detail.topic?.topic_brief || '')
    setTTranscript(detail.topic?.transcript || '')
    setTRanges(detail.topic?.line_ranges?.length ? JSON.stringify(detail.topic.line_ranges) : '')
    setScriptDraft(detail.script ? structuredClone(detail.script) : null)
    setSwapIdx(null)
  }, [detail.run_id, detail.updated_at])

  useEffect(() => {
    if (swapIdx !== null) {
      api.listBroll('all', brollQ).then((r) => setBrollPool(r.items)).catch(() => {})
    }
  }, [swapIdx, brollQ])

  const flash = (msg: string) => {
    setToast(msg)
    setTimeout(() => setToast(null), 2200)
  }

  const exec = async (fn: () => Promise<unknown>, okMsg?: string) => {
    setBusy(true)
    try {
      await fn()
      if (okMsg) flash(okMsg)
      onRefresh()
    } catch (e) {
      flash(e instanceof Error ? e.message.slice(0, 80) : '操作失败')
    } finally {
      setBusy(false)
    }
  }

  const isRunning = detail.job?.status === 'running'
  const bust = detail.updated_at || Date.now()

  return (
    <aside className="xm-drawer flex h-full w-[520px] shrink-0 flex-col rounded-r-[21px]">
      {/* Header */}
      <div className="flex items-center justify-between border-b border-black/[0.06] px-5 py-3.5">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <span className="rounded-md bg-[#161618] px-2 py-0.5 text-[11px] font-semibold text-white">
              {NODE_TITLES[node]}
            </span>
            <span className="truncate text-[14px] font-semibold text-[#161618]">
              {detail.title_line1}
            </span>
          </div>
          {detail.title_line2 && (
            <div className="mt-0.5 truncate text-[12px] text-[#71717a]">{detail.title_line2}</div>
          )}
        </div>
        <div className="flex items-center gap-1.5">
          {detail.job && (
            <button
              type="button"
              onClick={() => setShowLogs((v) => !v)}
              className="flex h-7 items-center gap-1 rounded-lg border border-black/[0.08] bg-white px-2 text-[11.5px] text-[#3f3f46] hover:bg-[#f4f4f6]"
            >
              <Terminal className="size-3.5" />
              日志
            </button>
          )}
          <button
            type="button"
            onClick={onClose}
            className="flex size-7 items-center justify-center rounded-lg text-[#71717a] hover:bg-black/[0.05] hover:text-[#161618]"
          >
            <X className="size-4" />
          </button>
        </div>
      </div>

      {/* Node Switcher Pills */}
      <div className="flex items-center gap-1 border-b border-black/[0.05] bg-[#f8f8f9] px-4 py-2">
        {(Object.keys(NODE_TITLES) as NodeKey[]).map((k) => (
          <button
            key={k}
            type="button"
            onClick={() => onSelectNode(k)}
            className={`rounded-full px-2.5 py-1 text-[11.5px] font-medium transition ${
              node === k
                ? 'bg-[#161618] text-white'
                : 'text-[#62626a] hover:bg-black/[0.05] hover:text-[#161618]'
            }`}
          >
            {NODE_TITLES[k].slice(3)}
          </button>
        ))}
      </div>

      {/* Toast */}
      {toast && (
        <div className="mx-5 mt-3 rounded-lg bg-[#161618] px-3 py-1.5 text-[12px] text-white">
          {toast}
        </div>
      )}

      {/* Main Scroll Body */}
      <div className="flex-1 overflow-y-auto px-5 py-4">
        {/* 01 TOPIC */}
        {node === 'topic' && (
          <div className="flex flex-col gap-3">
            <div className="grid grid-cols-2 gap-2.5">
              <label className="flex flex-col gap-1">
                <span className="text-[11.5px] font-medium text-[#71717a]">主标题</span>
                <input
                  value={tL1}
                  onChange={(e) => setTL1(e.target.value)}
                  className="h-9 rounded-lg border border-black/[0.1] bg-white px-2.5 text-[13px] outline-none focus:border-[#161618]"
                />
              </label>
              <label className="flex flex-col gap-1">
                <span className="text-[11.5px] font-medium text-[#71717a]">副标题</span>
                <input
                  value={tL2}
                  onChange={(e) => setTL2(e.target.value)}
                  className="h-9 rounded-lg border border-black/[0.1] bg-white px-2.5 text-[13px] outline-none focus:border-[#161618]"
                />
              </label>
            </div>
            <label className="flex flex-col gap-1">
              <span className="text-[11.5px] font-medium text-[#71717a]">选题要点</span>
              <textarea
                rows={4}
                value={tBrief}
                onChange={(e) => setTBrief(e.target.value)}
                className="rounded-lg border border-black/[0.1] bg-white p-2.5 text-[13px] leading-relaxed outline-none focus:border-[#161618]"
              />
            </label>
            <label className="flex flex-col gap-1">
              <span className="text-[11.5px] font-medium text-[#71717a]">转写路径</span>
              <input
                value={tTranscript}
                onChange={(e) => setTTranscript(e.target.value)}
                className="h-9 rounded-lg border border-black/[0.1] bg-white px-2.5 font-mono text-[11.5px] outline-none focus:border-[#161618]"
              />
            </label>
            <label className="flex flex-col gap-1">
              <span className="text-[11.5px] font-medium text-[#71717a]">原话行号 JSON</span>
              <input
                value={tRanges}
                onChange={(e) => setTRanges(e.target.value)}
                placeholder="[[110,130],[1705,1770]]"
                className="h-9 rounded-lg border border-black/[0.1] bg-white px-2.5 font-mono text-[12px] outline-none focus:border-[#161618]"
              />
            </label>
            <div className="mt-1 flex items-center gap-2">
              <button
                type="button"
                disabled={busy}
                onClick={() =>
                  exec(async () => {
                    let parsedRanges: number[][] = []
                    if (tRanges.trim()) parsedRanges = JSON.parse(tRanges)
                    await api.updateTopic(detail.run_id, {
                      title_line1: tL1,
                      title_line2: tL2,
                      topic_brief: tBrief,
                      transcript: tTranscript,
                      line_ranges: parsedRanges,
                    })
                  }, '已保存')
                }
                className="flex h-9 items-center gap-1.5 rounded-full border border-black/[0.12] bg-white px-4 text-[12.5px] font-medium text-[#161618] hover:bg-[#f4f4f6]"
              >
                <Save className="size-3.5" />
                保存
              </button>
              <button
                type="button"
                disabled={busy || isRunning}
                onClick={() =>
                  exec(async () => {
                    let parsedRanges: number[][] = []
                    if (tRanges.trim()) parsedRanges = JSON.parse(tRanges)
                    await api.updateTopic(detail.run_id, {
                      title_line1: tL1,
                      title_line2: tL2,
                      topic_brief: tBrief,
                      transcript: tTranscript,
                      line_ranges: parsedRanges,
                    })
                    await api.runAction(detail.run_id, 'generate_script')
                  }, '已启动生成')
                }
                className="flex h-9 items-center gap-1.5 rounded-full bg-[#161618] px-4 text-[12.5px] font-medium text-white hover:bg-[#2c2c30] disabled:opacity-50"
              >
                {isRunning ? <Loader2 className="size-3.5 animate-spin" /> : <Sparkles className="size-3.5" />}
                生成稿件
              </button>
            </div>
          </div>
        )}

        {/* 02 SCRIPT */}
        {node === 'script' && (
          <div className="flex flex-col gap-3">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  disabled={busy || !scriptDraft}
                  onClick={() => scriptDraft && exec(() => api.saveScript(detail.run_id, scriptDraft), '已保存')}
                  className="flex h-8 items-center gap-1.5 rounded-full bg-[#161618] px-3.5 text-[12px] font-medium text-white hover:bg-[#2c2c30] disabled:opacity-50"
                >
                  <Save className="size-3.5" />
                  保存
                </button>
                <button
                  type="button"
                  disabled={busy || isRunning}
                  onClick={() => exec(() => api.runAction(detail.run_id, 'generate_script'), '已启动重写')}
                  className="flex h-8 items-center gap-1.5 rounded-full border border-black/[0.12] bg-white px-3.5 text-[12px] font-medium text-[#161618] hover:bg-[#f4f4f6] disabled:opacity-50"
                >
                  <RefreshCw className="size-3.5" />
                  重写
                </button>
                <button
                  type="button"
                  disabled={busy || !scriptDraft}
                  onClick={() => exec(() => api.runAction(detail.run_id, 'save_gold_example'), '已存入范文库')}
                  className="flex h-8 items-center gap-1.5 rounded-full border border-black/[0.12] bg-white px-3 text-[12px] font-medium text-[#161618] hover:bg-[#f4f4f6] disabled:opacity-50"
                >
                  <Star className="size-3.5" />
                  存范文
                </button>
              </div>
              <span className="font-mono text-[12px] text-[#71717a]">
                {detail.nodes.script.metric}
              </span>
            </div>

            {scriptDraft ? (
              <>
                <div className="grid grid-cols-2 gap-2">
                  <input
                    value={scriptDraft.title_recommended.line1}
                    onChange={(e) =>
                      setScriptDraft({
                        ...scriptDraft,
                        title_recommended: { ...scriptDraft.title_recommended, line1: e.target.value },
                      })
                    }
                    className="h-8 rounded-lg border border-black/[0.1] bg-white px-2.5 text-[12.5px] font-medium"
                  />
                  <input
                    value={scriptDraft.title_recommended.line2}
                    onChange={(e) =>
                      setScriptDraft({
                        ...scriptDraft,
                        title_recommended: { ...scriptDraft.title_recommended, line2: e.target.value },
                      })
                    }
                    className="h-8 rounded-lg border border-black/[0.1] bg-white px-2.5 text-[12.5px]"
                  />
                </div>
                <div className="flex flex-col gap-2">
                  {scriptDraft.segments.map((seg, i) => (
                    <div
                      key={seg.id}
                      className="rounded-xl border border-black/[0.07] bg-[#f8f8f9] p-2.5"
                    >
                      <div className="mb-1.5 flex items-center justify-between">
                        <div className="flex items-center gap-1.5">
                          <span className="font-mono text-[11px] font-semibold text-[#71717a]">{seg.id}</span>
                          <span
                            className={`rounded-full px-2 py-0.5 text-[10.5px] font-medium ${
                              seg.visual_type === 'avatar'
                                ? 'bg-[#161618] text-white'
                                : 'bg-black/[0.07] text-[#3f3f46]'
                            }`}
                          >
                            {seg.visual_type === 'avatar' ? '露脸' : '空镜'}
                          </span>
                        </div>
                        <span className="font-mono text-[11px] text-[#9c9ca5]">{seg.text.length}字</span>
                      </div>
                      <textarea
                        rows={2}
                        value={seg.text}
                        onChange={(e) => {
                          const next = [...scriptDraft.segments]
                          next[i] = { ...seg, text: e.target.value }
                          setScriptDraft({ ...scriptDraft, segments: next })
                        }}
                        className="w-full resize-none rounded-lg border border-black/[0.07] bg-white px-2.5 py-1.5 text-[12.5px] leading-relaxed outline-none focus:border-[#161618]"
                      />
                    </div>
                  ))}
                </div>
              </>
            ) : (
              <div className="rounded-xl border border-dashed border-black/[0.12] py-10 text-center text-[13px] text-[#71717a]">
                暂无稿件
              </div>
            )}
          </div>
        )}

        {/* 03 AUDIO */}
        {node === 'audio' && (
          <div className="flex flex-col gap-3">
            <div className="flex items-center justify-between">
              <button
                type="button"
                disabled={busy || isRunning || !detail.script}
                onClick={() => exec(() => api.runAction(detail.run_id, 'run_audio', { force: true }), '已启动配音')}
                className="flex h-8 items-center gap-1.5 rounded-full bg-[#161618] px-4 text-[12px] font-medium text-white hover:bg-[#2c2c30] disabled:opacity-50"
              >
                {isRunning ? <Loader2 className="size-3.5 animate-spin" /> : <Play className="size-3.5" />}
                生成全片配音
              </button>
              {detail.audio_qa && (
                <span
                  className={`rounded-full px-2.5 py-0.5 font-mono text-[11.5px] font-semibold ${
                    detail.audio_qa.overall === 'pass'
                      ? 'bg-emerald-50 text-emerald-700'
                      : 'bg-amber-50 text-amber-700'
                  }`}
                >
                  {detail.audio_qa.overall === 'pass' ? 'PASS' : `WARN (${detail.audio_qa.warnings.length})`}
                </span>
              )}
            </div>

            {detail.files.voice_wav && (
              <div className="rounded-xl border border-black/[0.08] bg-white p-3">
                <div className="mb-1.5 flex items-center justify-between text-[11.5px] text-[#71717a]">
                  <span className="font-medium text-[#161618]">全片 voice.wav</span>
                  {detail.audio_qa && (
                    <span className="font-mono">
                      {detail.audio_qa.voice_metrics.duration_sec}s · RMS {detail.audio_qa.voice_metrics.rms_db}dB · Peak{' '}
                      {detail.audio_qa.voice_metrics.peak_db}dB
                    </span>
                  )}
                </div>
                <audio controls className="h-8 w-full" src={api.mediaUrl(detail.run_id, 'voice.wav', bust)} />
              </div>
            )}

            {detail.audio_qa?.paragraphs?.map((p, idx) => (
              <div
                key={p.para_id}
                className={`rounded-xl border p-3 ${
                  p.status === 'warn' ? 'border-amber-300 bg-amber-50/40' : 'border-black/[0.07] bg-[#f8f8f9]'
                }`}
              >
                <div className="mb-1.5 flex items-center justify-between">
                  <div className="flex items-center gap-2">
                    <span className="font-mono text-[12px] font-semibold text-[#161618]">{p.para_id}</span>
                    <span className="font-mono text-[11px] text-[#71717a]">
                      {p.metrics.duration_sec}s · RMS {p.metrics.rms_db} · 低频 {p.metrics.bands_db.low_80_250} · 尖峰{' '}
                      {p.metrics.max_hf_spike}
                    </span>
                  </div>
                  <button
                    type="button"
                    disabled={busy || isRunning}
                    onClick={() =>
                      exec(
                        () => api.runAction(detail.run_id, 'run_audio', { reroll_para: idx + 1 }),
                        `重抽 ${p.para_id}`
                      )
                    }
                    className="flex h-6 items-center gap-1 rounded-full border border-black/[0.12] bg-white px-2.5 text-[11px] font-medium text-[#161618] hover:bg-[#161618] hover:text-white disabled:opacity-40"
                  >
                    <RefreshCw className="size-3" />
                    重抽
                  </button>
                </div>
                {p.warnings.length > 0 && (
                  <div className="mb-1.5 text-[11.5px] text-amber-700">{p.warnings.join(' / ')}</div>
                )}
                <audio
                  controls
                  preload="none"
                  className="h-8 w-full"
                  src={api.mediaUrl(detail.run_id, `tts_paras/${p.para_id}.wav`, bust)}
                />
              </div>
            ))}
          </div>
        )}

        {/* 04 BROLL */}
        {node === 'broll' && (
          <div className="flex flex-col gap-3">
            <div className="flex items-center justify-between">
              <button
                type="button"
                disabled={busy || isRunning || !detail.script}
                onClick={() => exec(() => api.runAction(detail.run_id, 'run_broll', { force: true }), '已重新排片')}
                className="flex h-8 items-center gap-1.5 rounded-full bg-[#161618] px-4 text-[12px] font-medium text-white hover:bg-[#2c2c30] disabled:opacity-50"
              >
                <RefreshCw className="size-3.5" />
                自动排片
              </button>
              {detail.broll_plan && (
                <span className="font-mono text-[12px] text-[#71717a]">
                  {detail.broll_plan.video_shots}视频 + {detail.broll_plan.photo_shots}图
                </span>
              )}
            </div>

            {swapIdx !== null && (
              <div className="rounded-xl border border-[#161618] bg-white p-3">
                <div className="mb-2 flex items-center justify-between gap-2">
                  <span className="text-[12px] font-semibold">
                    替换镜头 #{swapIdx + 1} ({detail.broll_plan?.details[swapIdx]?.seg_id})
                  </span>
                  <button
                    type="button"
                    onClick={() => setSwapIdx(null)}
                    className="text-[11.5px] text-[#71717a] hover:text-[#161618]"
                  >
                    取消
                  </button>
                </div>
                <input
                  value={brollQ}
                  onChange={(e) => setBrollQ(e.target.value)}
                  placeholder="搜索标签 / 场景..."
                  className="mb-2.5 h-8 w-full rounded-lg border border-black/[0.1] px-2.5 text-[12px] outline-none focus:border-[#161618]"
                />
                <div className="grid max-h-[260px] grid-cols-3 gap-2 overflow-y-auto">
                  {brollPool.slice(0, 36).map((item) => (
                    <button
                      key={item.id}
                      type="button"
                      onClick={() =>
                        exec(async () => {
                          await api.swapBroll(detail.run_id, swapIdx, item.id)
                          setSwapIdx(null)
                        }, '已换镜')
                      }
                      className="group overflow-hidden rounded-lg border border-black/[0.08] bg-[#f8f8f9] text-left hover:border-[#161618]"
                    >
                      <img src={item.thumb_url} loading="lazy" className="h-20 w-full object-cover" />
                      <div className="truncate px-1.5 py-1 text-[10.5px] text-[#3f3f46]">{item.id}</div>
                    </button>
                  ))}
                </div>
              </div>
            )}

            {detail.broll_plan ? (
              <div className="grid grid-cols-2 gap-2.5">
                {detail.broll_plan.details.map((d, idx) => (
                  <button
                    key={`${d.seg_id}-${idx}`}
                    type="button"
                    onClick={() => setSwapIdx(idx)}
                    className={`group overflow-hidden rounded-xl border text-left transition ${
                      swapIdx === idx ? 'border-[#161618] ring-1 ring-[#161618]' : 'border-black/[0.08] hover:border-black/30'
                    }`}
                  >
                    <div className="relative h-28 w-full bg-[#efeff2]">
                      <img
                        src={`/api/video/broll/${encodeURIComponent(d.asset_id)}/thumb`}
                        loading="lazy"
                        className="h-full w-full object-cover"
                      />
                      <span className="absolute top-1.5 left-1.5 rounded bg-black/75 px-1.5 py-0.5 font-mono text-[10px] text-white">
                        {d.seg_id} · {d.start.toFixed(1)}s
                      </span>
                      <span className="absolute top-1.5 right-1.5 rounded bg-white/90 px-1.5 py-0.5 text-[10px] font-medium text-[#161618]">
                        {d.asset_type === 'video' ? '视频' : d.motion}
                      </span>
                    </div>
                    <div className="bg-white px-2.5 py-1.5">
                      <div className="truncate font-mono text-[11px] font-medium text-[#161618]">{d.asset_id}</div>
                      <div className="truncate text-[10.5px] text-[#71717a]">{d.description}</div>
                    </div>
                  </button>
                ))}
              </div>
            ) : (
              <div className="rounded-xl border border-dashed border-black/[0.12] py-10 text-center text-[13px] text-[#71717a]">
                未排片
              </div>
            )}
          </div>
        )}

        {/* 05 LIPSYNC */}
        {node === 'lipsync' && (
          <div className="flex flex-col gap-3">
            <div className="flex items-center justify-between">
              <button
                type="button"
                disabled={busy || isRunning || !detail.files.voice_wav}
                onClick={() => exec(() => api.runAction(detail.run_id, 'run_lipsync', { force: true }), '已启动对口型')}
                className="flex h-8 items-center gap-1.5 rounded-full bg-[#161618] px-4 text-[12px] font-medium text-white hover:bg-[#2c2c30] disabled:opacity-50"
              >
                {isRunning ? <Loader2 className="size-3.5 animate-spin" /> : <Play className="size-3.5" />}
                运行 5 锚点对口型
              </button>
              {detail.rh_summary && (
                <span className="font-mono text-[12px] text-[#71717a]">
                  ¥{Number(detail.rh_summary.total_consumeMoney || 0).toFixed(3)} · 余额 ¥{detail.rh_summary.balance_after}
                </span>
              )}
            </div>

            <div className="flex flex-col gap-2">
              {(['seg_01', 'seg_04', 'seg_07', 'seg_10', 'seg_13'] as const).map((sid, idx) => {
                const tm = detail.subtitles_aligned?.seg_timings?.[sid]
                return (
                  <div
                    key={sid}
                    className="flex items-center justify-between rounded-xl border border-black/[0.07] bg-[#f8f8f9] px-3 py-2.5"
                  >
                    <div>
                      <div className="flex items-center gap-2">
                        <span className="font-mono text-[12px] font-semibold text-[#161618]">{sid}</span>
                        <span className="font-mono text-[11px] text-[#71717a]">
                          {tm ? `${tm.start.toFixed(2)}s → ${tm.end.toFixed(2)}s (${tm.duration.toFixed(2)}s)` : '—'}
                        </span>
                      </div>
                      <div className="mt-0.5 line-clamp-1 text-[11.5px] text-[#62626a]">
                        {detail.script?.segments.find((s) => s.id === sid)?.text || ''}
                      </div>
                    </div>
                    <button
                      type="button"
                      disabled={busy || isRunning || !detail.files.voice_wav}
                      onClick={() =>
                        exec(
                          () => api.runAction(detail.run_id, 'patch_para', { patch_para: idx + 1 }),
                          `单段重算 para_0${idx + 1}`
                        )
                      }
                      className="ml-2 shrink-0 rounded-full border border-black/[0.12] bg-white px-2.5 py-1 text-[11px] font-medium text-[#161618] hover:bg-[#161618] hover:text-white disabled:opacity-40"
                    >
                      单段补丁
                    </button>
                  </div>
                )
              })}
            </div>
          </div>
        )}

        {/* 06 RENDER */}
        {node === 'render' && (
          <div className="flex flex-col gap-3">
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                disabled={busy || isRunning || !detail.files.voice_wav}
                onClick={() => exec(() => api.runAction(detail.run_id, 'run_render', { force: true }), '已启动渲染')}
                className="flex h-8 items-center gap-1.5 rounded-full bg-[#161618] px-4 text-[12px] font-medium text-white hover:bg-[#2c2c30] disabled:opacity-50"
              >
                {isRunning ? <Loader2 className="size-3.5 animate-spin" /> : <Play className="size-3.5" />}
                渲染成片
              </button>
              {detail.files.final_mp4 && (
                <>
                  <button
                    type="button"
                    onClick={() => exec(() => api.runAction(detail.run_id, 'copy_clipboard'), '已复制到剪贴板')}
                    className="flex h-8 items-center gap-1.5 rounded-full border border-black/[0.12] bg-white px-3.5 text-[12px] font-medium text-[#161618] hover:bg-[#f4f4f6]"
                  >
                    <ClipboardCopy className="size-3.5" />
                    复制文件
                  </button>
                  <button
                    type="button"
                    onClick={() => exec(() => api.runAction(detail.run_id, 'reveal_finder'))}
                    className="flex h-8 items-center gap-1.5 rounded-full border border-black/[0.12] bg-white px-3.5 text-[12px] font-medium text-[#161618] hover:bg-[#f4f4f6]"
                  >
                    <FolderOpen className="size-3.5" />
                    访达打开
                  </button>
                </>
              )}
            </div>

            {detail.verify_result && (
              <div className="flex flex-wrap gap-1.5">
                {[
                  `${detail.verify_result.final_dur}s`,
                  `${detail.verify_result.final_size_mb}MB`,
                  `RMS ${detail.verify_result.final_audio.rms_db}dB`,
                  `Peak ${detail.verify_result.final_audio.peak_db}dB`,
                  `Clips ${detail.verify_result.final_audio.clips}`,
                  `同步差 ${detail.verify_result.av_diff}s`,
                  `人像 ${detail.verify_result.avatar_body_pct}%`,
                ].map((tag) => (
                  <span
                    key={tag}
                    className="rounded-md bg-[#f2f2f4] px-2 py-1 font-mono text-[11px] font-medium text-[#3f3f46]"
                  >
                    {tag}
                  </span>
                ))}
              </div>
            )}

            {(detail.files.final_mp4 || detail.files.contact_jpg) && (
              <>
                <div className="flex gap-1 rounded-lg bg-[#efeff2] p-1">
                  <button
                    type="button"
                    onClick={() => setRenderTab('video')}
                    className={`flex-1 rounded-md py-1 text-[12px] font-medium ${
                      renderTab === 'video' ? 'bg-white text-[#161618] shadow-xs' : 'text-[#71717a]'
                    }`}
                  >
                    成片播放
                  </button>
                  <button
                    type="button"
                    onClick={() => setRenderTab('contact')}
                    className={`flex flex-1 items-center justify-center gap-1 rounded-md py-1 text-[12px] font-medium ${
                      renderTab === 'contact' ? 'bg-white text-[#161618] shadow-xs' : 'text-[#71717a]'
                    }`}
                  >
                    <ImageIcon className="size-3.5" />
                    12 帧
                  </button>
                </div>

                {renderTab === 'video' && detail.files.final_mp4 && (
                  <div className="flex justify-center rounded-2xl bg-[#111113] p-3">
                    <video
                      controls
                      className="max-h-[480px] rounded-xl"
                      src={api.mediaUrl(detail.run_id, 'final.mp4', bust)}
                    />
                  </div>
                )}
                {renderTab === 'contact' && detail.files.contact_jpg && (
                  <img
                    src={api.mediaUrl(detail.run_id, 'contact.jpg', bust)}
                    className="w-full rounded-xl border border-black/[0.08]"
                  />
                )}
              </>
            )}
          </div>
        )}
      </div>

      {/* Collapsible Live Log Footer */}
      {(showLogs || isRunning) && detail.job && (
        <div className="border-t border-black/[0.08] bg-[#161618] px-4 py-2.5 text-[#e4e4e7]">
          <div className="mb-1 flex items-center justify-between font-mono text-[11px]">
            <span className="flex items-center gap-1.5">
              {isRunning ? <Loader2 className="size-3 animate-spin" /> : <Check className="size-3 text-emerald-400" />}
              {detail.job.action} · {detail.job.status}
            </span>
            <button type="button" onClick={() => setShowLogs(false)} className="text-[#a1a1aa] hover:text-white">
              收起
            </button>
          </div>
          <pre className="max-h-36 overflow-y-auto font-mono text-[10.5px] leading-relaxed whitespace-pre-wrap text-[#d4d4d8]">
            {detail.job.logs.slice(-24).join('\n')}
          </pre>
        </div>
      )}
    </aside>
  )
}
