import { useEffect, useMemo, useState } from 'react'
import { Check, CopyPlus, Loader2, Plus, RefreshCw, Sparkles, X } from 'lucide-react'
import { AnimatePresence, motion } from 'motion/react'
import { api } from '../api'
import type { DerivativeAngleOption, DurationTier, ExistingBranchBrief, MaterialCapacityCheck } from '../types'

interface Props {
  open: boolean
  runId: string
  title: string
  liveName: string
  existingCount: number
  onClose: () => void
  onSubmitted: (creatingCount: number) => void
}

export function DerivativeModal({
  open,
  runId,
  title,
  liveName,
  existingCount,
  onClose,
  onSubmitted,
}: Props) {
  const [loadingAngles, setLoadingAngles] = useState(false)
  const [miningMore, setMiningMore] = useState(false)
  const [angles, setAngles] = useState<DerivativeAngleOption[]>([])
  const [customAngles, setCustomAngles] = useState<DerivativeAngleOption[]>([])
  const [existingBranches, setExistingBranches] = useState<ExistingBranchBrief[]>([])
  const [selectedIds, setSelectedIds] = useState<Record<string, boolean>>({})
  const [selectedTier, setSelectedTier] = useState<DurationTier>('short')
  const [capacityByTier, setCapacityByTier] = useState<Partial<Record<DurationTier, MaterialCapacityCheck>>>({})
  const [customInput, setCustomInput] = useState('')
  const [warning, setWarning] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!open || !runId) return
    let cancelled = false
    setLoadingAngles(true)
    setError(null)
    setWarning(null)
    setAngles([])
    setCustomAngles([])
    setExistingBranches([])
    setSelectedIds({})
    setSelectedTier('short')
    setCapacityByTier({})
    setCustomInput('')

    api
      .getDerivativeAngles(runId)
      .then((res) => {
        if (cancelled) return
        setAngles(res.angles || [])
        setExistingBranches(res.existing_branches || [])
        setWarning(res.warning || null)
        setCapacityByTier(res.capacity_by_tier || {})
        // Auto-select the first available angle so single-click generation is effortless
        const firstAvail = (res.angles || []).find((a) => !a.used)
        if (firstAvail) {
          setSelectedIds({ [firstAvail.id]: true })
        }
      })
      .catch((e) => {
        if (cancelled) return
        setError(e instanceof Error ? e.message : '加载可选差异化角度失败')
      })
      .finally(() => {
        if (!cancelled) setLoadingAngles(false)
      })

    return () => {
      cancelled = true
    }
  }, [open, runId])

  useEffect(() => {
    if (!open) return
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !submitting) onClose()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [open, submitting, onClose])

  const allDisplayAngles = useMemo(() => {
    const unusedFromServer = angles.filter((a) => !a.used)
    const usedFromServer = angles.filter((a) => a.used)
    return {
      available: [...customAngles, ...unusedFromServer],
      used: usedFromServer,
    }
  }, [angles, customAngles])

  const selectedAngles = useMemo(
    () => allDisplayAngles.available.filter((a) => selectedIds[a.id]),
    [allDisplayAngles.available, selectedIds]
  )

  const toggleSelect = (id: string) => {
    setSelectedIds((prev) => ({ ...prev, [id]: !prev[id] }))
  }

  const handleToggleAll = () => {
    const avail = allDisplayAngles.available
    if (avail.length === 0) return
    const allSelected = avail.every((a) => selectedIds[a.id])
    if (allSelected) {
      setSelectedIds({})
    } else {
      const next: Record<string, boolean> = {}
      for (const a of avail) next[a.id] = true
      setSelectedIds(next)
    }
  }

  const handleMineMore = async () => {
    if (!runId || miningMore || loadingAngles) return
    setMiningMore(true)
    setError(null)
    try {
      const res = await api.getDerivativeAngles(runId, { append: true })
      setAngles(res.angles || [])
      setExistingBranches(res.existing_branches || [])
      setWarning(res.warning || null)
    } catch (e) {
      setError(e instanceof Error ? e.message : '继续挖掘角度失败')
    } finally {
      setMiningMore(false)
    }
  }

  const handleAddCustomAngle = () => {
    const raw = customInput.trim()
    if (!raw) return
    const name = raw.length > 16 ? raw.slice(0, 16) : raw
    const desc =
      raw.length > 16
        ? `严格围绕用户指定角度「${raw}」展开，锚定直播原话里的具体事实，更换全新标题与开场钩子。`
        : `围绕「${raw}」这一指定角度切入并重组直播原话事实，更换全新标题与开场钩子，严禁与已有分档撞稿。`
    const id = `custom_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`
    const newItem: DerivativeAngleOption = {
      id,
      name,
      target_audience: '自定义角度',
      hook_preview: raw.length > 16 ? raw : `围绕「${raw}」重新切入本篇直播原话`,
      description: desc,
      source: 'custom',
      used: false,
    }
    setCustomAngles((prev) => [newItem, ...prev])
    setSelectedIds((prev) => ({ ...prev, [id]: true }))
    setCustomInput('')
  }

  const handleRemoveCustom = (id: string) => {
    setCustomAngles((prev) => prev.filter((a) => a.id !== id))
    setSelectedIds((prev) => {
      const next = { ...prev }
      delete next[id]
      return next
    })
  }

  const handleSubmit = async () => {
    if (selectedAngles.length === 0 || submitting) return
    setSubmitting(true)
    setError(null)
    try {
      await api.createDerivatives(runId, {
        angles: selectedAngles.map((a) => ({
          name: a.name,
          description: a.description,
          hook_preview: a.hook_preview,
        })),
        durationTier: selectedTier,
      })
      onSubmitted(selectedAngles.length)
      onClose()
    } catch (e) {
      setError(e instanceof Error ? e.message : '提交衍生创作失败')
    } finally {
      setSubmitting(false)
    }
  }

  const totalBranchCount = Math.max(existingCount || 1, existingBranches.length)
  const availCount = allDisplayAngles.available.length
  const allAvailSelected = availCount > 0 && selectedAngles.length === availCount

  return (
    <AnimatePresence>
      {open && (
        <motion.div
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          onClick={onClose}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/25 p-4 backdrop-blur-[2px]"
        >
          <motion.div
            initial={{ opacity: 0, scale: 0.96, y: 8 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.96, y: 8 }}
            transition={{ duration: 0.16 }}
            onClick={(e) => e.stopPropagation()}
            className="flex max-h-[88vh] w-full max-w-[580px] flex-col rounded-[22px] border border-black/[0.08] bg-white p-6 shadow-[0_24px_60px_-20px_rgba(0,0,0,0.28)]"
          >
            {/* Header */}
            <div className="flex shrink-0 items-center justify-between">
              <div className="flex items-center gap-2">
                <CopyPlus className="size-4 text-[#161618]" />
                <h2 className="text-[16px] font-semibold text-[#141416]">选择衍生切入角度</h2>
              </div>
              <button
                type="button"
                onClick={onClose}
                className="flex size-8 cursor-pointer items-center justify-center rounded-full text-[#71717a] hover:bg-[#f2f2f4] hover:text-[#141416]"
              >
                <X className="size-4" />
              </button>
            </div>

            {/* Mother Topic Summary + Existing Written Branches */}
            <div className="mt-4 shrink-0 rounded-2xl border border-black/[0.06] bg-[#f8f8f9] px-4 py-3">
              <div className="flex items-center justify-between gap-2">
                <span className="truncate text-[13.5px] font-semibold text-[#141416]">{title}</span>
                <span className="shrink-0 rounded-full bg-white px-2.5 py-0.5 font-mono text-[11px] font-medium text-[#52525b] shadow-2xs">
                  已有 {totalBranchCount} 个分档
                </span>
              </div>
              <p className="mt-1 text-[11.5px] text-[#71717a]">
                来源：{liveName} · 基于同一份直播原话提炼可选角度，勾几个就生成几篇
              </p>

              {existingBranches.length > 0 && (
                <div className="mt-2.5 flex flex-wrap items-center gap-1.5 border-t border-black/[0.05] pt-2">
                  <span className="text-[11px] text-[#8a8a92]">已有版本：</span>
                  {existingBranches.map((b) => (
                    <span
                      key={b.run_id}
                      title={b.title}
                      className="inline-flex items-center gap-1 rounded-full bg-white px-2 py-0.5 text-[11px] text-[#52525b] ring-1 ring-black/[0.06]"
                    >
                      <span className="font-mono text-[10px] font-semibold text-[#71717a]">v{b.variant_index}</span>
                      <span>{b.variant_angle || '主线'}</span>
                    </span>
                  ))}
                </div>
              )}
            </div>

            {/* Section Toolbar */}
            <div className="mt-4 flex shrink-0 items-center justify-between gap-2">
              <div className="text-[12.5px] font-medium text-[#3f3f46]">
                还能选择的角度
                {!loadingAngles && (
                  <span className="ml-1.5 font-mono text-[11.5px] font-normal text-[#71717a]">
                    ({availCount} 个)
                  </span>
                )}
              </div>
              <div className="flex items-center gap-2">
                {!loadingAngles && availCount > 1 && (
                  <button
                    type="button"
                    onClick={handleToggleAll}
                    className="cursor-pointer rounded-full px-2.5 py-1 text-[11.5px] font-medium text-[#52525b] hover:bg-[#f2f2f4] hover:text-[#141416]"
                  >
                    {allAvailSelected ? '清空已选' : '全选'}
                  </button>
                )}
                <button
                  type="button"
                  disabled={loadingAngles || miningMore}
                  onClick={handleMineMore}
                  className="flex cursor-pointer items-center gap-1 rounded-full border border-black/[0.1] bg-white px-3 py-1 text-[11.5px] font-medium text-[#161618] transition hover:border-black/25 hover:bg-[#f4f4f6] disabled:opacity-45"
                >
                  <RefreshCw className={`size-3 ${miningMore ? 'animate-spin' : ''}`} />
                  {miningMore ? '正在挖掘…' : '再挖一批角度'}
                </button>
              </div>
            </div>

            {/* Scrollable Angles List */}
            <div className="mt-2.5 min-h-[160px] flex-1 space-y-2 overflow-y-auto pr-1">
              {loadingAngles ? (
                <div className="flex flex-col items-center justify-center rounded-2xl border border-dashed border-black/[0.1] bg-[#fafafa] px-4 py-10 text-center">
                  <Loader2 className="size-5 animate-spin text-[#161618]" />
                  <div className="mt-2.5 text-[13px] font-medium text-[#141416]">
                    正在结合本篇直播原话提炼可选角度…
                  </div>
                  <p className="mt-1 text-[11.5px] text-[#71717a]">
                    自动避开已有分档的标题与开头，提炼后会存盘缓存，下次打开秒出
                  </p>
                </div>
              ) : (
                <>
                  {warning && (
                    <div className="rounded-xl border border-amber-200 bg-amber-50 px-3 py-2 text-[11.5px] text-amber-800">
                      {warning}
                    </div>
                  )}

                  {allDisplayAngles.available.length === 0 ? (
                    <div className="rounded-2xl border border-dashed border-black/[0.1] bg-[#fafafa] px-4 py-8 text-center text-[12.5px] text-[#71717a]">
                      当前备选角度都已写过，点击右上角「再挖一批角度」或在下方自己加一个角度。
                    </div>
                  ) : (
                    allDisplayAngles.available.map((ang) => {
                      const checked = Boolean(selectedIds[ang.id])
                      return (
                        <div
                          key={ang.id}
                          role="button"
                          tabIndex={0}
                          onClick={() => toggleSelect(ang.id)}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter' || e.key === ' ') {
                              e.preventDefault()
                              toggleSelect(ang.id)
                            }
                          }}
                          className={`group flex cursor-pointer items-start gap-3 rounded-2xl border px-3.5 py-3 transition ${
                            checked
                              ? 'border-[#161618] bg-[#fafafa] ring-1 ring-[#161618]/10'
                              : 'border-black/[0.08] bg-white hover:border-black/20 hover:bg-[#fcfcfd]'
                          }`}
                        >
                          <div
                            className={`mt-0.5 flex size-[18px] shrink-0 items-center justify-center rounded-[6px] border transition ${
                              checked
                                ? 'border-[#161618] bg-[#161618] text-white'
                                : 'border-black/20 bg-white group-hover:border-black/40'
                            }`}
                          >
                            {checked && <Check className="size-3 stroke-[2.8]" />}
                          </div>

                          <div className="min-w-0 flex-1">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <span className="text-[13.5px] font-semibold text-[#141416]">{ang.name}</span>
                              {ang.target_audience && (
                                <span
                                  className={`rounded-full px-2 py-0.5 text-[10.5px] font-medium ${
                                    ang.source === 'custom'
                                      ? 'bg-violet-50 text-violet-700'
                                      : 'bg-[#f2f2f4] text-[#52525b]'
                                  }`}
                                >
                                  {ang.target_audience}
                                </span>
                              )}
                            </div>
                            {ang.hook_preview && (
                              <p className="mt-1 text-[12px] leading-relaxed text-[#52525b]">
                                {ang.hook_preview}
                              </p>
                            )}
                          </div>

                          {ang.source === 'custom' && (
                            <button
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation()
                                handleRemoveCustom(ang.id)
                              }}
                              aria-label="移除自定义角度"
                              className="flex size-6 shrink-0 cursor-pointer items-center justify-center rounded-full text-[#a1a1aa] hover:bg-black/[0.06] hover:text-[#141416]"
                            >
                              <X className="size-3.5" />
                            </button>
                          )}
                        </div>
                      )
                    })
                  )}

                  {allDisplayAngles.used.length > 0 && (
                    <div className="pt-2">
                      <div className="mb-1.5 text-[11px] font-medium text-[#9c9ca5]">已生成过的角度</div>
                      <div className="flex flex-wrap gap-1.5">
                        {allDisplayAngles.used.map((ang) => (
                          <span
                            key={ang.id}
                            className="inline-flex items-center gap-1 rounded-full border border-black/[0.06] bg-[#f8f8f9] px-2.5 py-1 text-[11px] text-[#8a8a92]"
                          >
                            <Check className="size-3 text-emerald-600" />
                            <span>{ang.name}</span>
                            {ang.used_by_variant && (
                              <span className="font-mono text-[10px] text-[#a1a1aa]">v{ang.used_by_variant}</span>
                            )}
                          </span>
                        ))}
                      </div>
                    </div>
                  )}
                </>
              )}
            </div>

            {/* Quick Add Custom Angle */}
            <div className="mt-3.5 shrink-0 border-t border-black/[0.06] pt-3.5">
              <div className="flex items-center gap-2">
                <input
                  value={customInput}
                  onChange={(e) => setCustomInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') {
                      e.preventDefault()
                      handleAddCustomAngle()
                    }
                  }}
                  placeholder="没有想要的？自己输入一个切入角度，回车直接加入勾选…"
                  className="h-9 flex-1 rounded-xl border border-black/[0.1] bg-[#f8f8f9] px-3 text-[12.5px] text-[#141416] outline-none focus:border-[#161618] focus:bg-white"
                />
                <button
                  type="button"
                  disabled={!customInput.trim()}
                  onClick={handleAddCustomAngle}
                  className="flex h-9 shrink-0 cursor-pointer items-center gap-1 rounded-xl border border-black/[0.1] bg-white px-3 text-[12px] font-medium text-[#161618] hover:border-black/25 hover:bg-[#f4f4f6] disabled:opacity-40"
                >
                  <Plus className="size-3.5" />
                  添加角度
                </button>
              </div>

              {error && (
                <div className="mt-2.5 rounded-xl border border-red-200 bg-red-50 px-3 py-2 text-[12px] text-red-700">
                  {error}
                </div>
              )}

              {/* Duration Tier Selector + Zero-Cost Material Capacity Hint */}
              <div className="mt-3 space-y-2 rounded-2xl border border-black/[0.06] bg-[#f8f8fa] px-3.5 py-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-[12px] font-medium text-[#52525b]">目标时长档位</span>
                  <div className="flex items-center gap-0.5 rounded-full border border-black/[0.08] bg-white p-0.5 text-[11.5px]">
                    {(
                      [
                        { id: 'short', label: '短片 ~75s' },
                        { id: 'medium', label: '中视频 2–3分' },
                        { id: 'long', label: '长口播 4–6分' },
                      ] as const
                    ).map((opt) => (
                      <button
                        key={opt.id}
                        type="button"
                        onClick={() => setSelectedTier(opt.id)}
                        className={`cursor-pointer rounded-full px-2.5 py-0.5 font-medium transition ${
                          selectedTier === opt.id
                            ? 'bg-[#161618] text-white'
                            : 'text-[#52525b] hover:text-[#141416]'
                        }`}
                      >
                        {opt.label}
                      </button>
                    ))}
                  </div>
                </div>
                {selectedTier !== 'short' && capacityByTier[selectedTier] && (
                  <div
                    className={`rounded-xl px-2.5 py-1.5 text-[11.5px] leading-snug ${
                      capacityByTier[selectedTier]!.status === 'sufficient'
                        ? 'bg-emerald-50 text-emerald-800'
                        : capacityByTier[selectedTier]!.status === 'tight'
                          ? 'bg-amber-50 text-amber-800'
                          : 'bg-red-50 text-red-700'
                    }`}
                  >
                    {capacityByTier[selectedTier]!.message}
                    {capacityByTier[selectedTier]!.status === 'insufficient' && (
                      <span className="ml-1 opacity-85">（如需写长口播，可在「从直播创作」合并 2–3 个相关母料）</span>
                    )}
                  </div>
                )}
              </div>
            </div>

            {/* Footer */}
            <div className="mt-4 flex shrink-0 items-center justify-between gap-3">
              <div className="text-[12px] text-[#71717a]">
                {selectedAngles.length > 0 ? (
                  <>
                    已选 <span className="font-mono font-semibold text-[#141416]">{selectedAngles.length}</span> 个角度 · 生成{' '}
                    <span className="font-mono font-semibold text-[#141416]">{selectedAngles.length}</span> 篇
                    {selectedTier === 'long' ? '长口播' : selectedTier === 'medium' ? '中视频' : '短片'}文案
                  </>
                ) : (
                  '勾选想要的角度，勾几个生成几篇'
                )}
              </div>

              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={onClose}
                  className="h-9 cursor-pointer rounded-full px-4 text-[13px] font-medium text-[#52525b] hover:bg-[#f2f2f4]"
                >
                  取消
                </button>
                <button
                  type="button"
                  disabled={submitting || loadingAngles || selectedAngles.length === 0}
                  onClick={handleSubmit}
                  className="flex h-9 cursor-pointer items-center gap-1.5 rounded-full bg-[#161618] px-5 text-[13px] font-medium text-white hover:bg-[#2c2c30] disabled:opacity-45"
                >
                  {submitting ? <Loader2 className="size-3.5 animate-spin" /> : <Sparkles className="size-3.5" />}
                  {selectedAngles.length === 0
                    ? '请先勾选角度'
                    : selectedAngles.length === 1
                      ? '生成该角度文案'
                      : `生成选中的 ${selectedAngles.length} 篇文案`}
                </button>
              </div>
            </div>
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>
  )
}
