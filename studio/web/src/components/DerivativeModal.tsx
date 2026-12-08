import { useEffect, useMemo, useState } from 'react'
import { CopyPlus, Loader2, Minus, Plus, Sparkles, X } from 'lucide-react'
import { AnimatePresence, motion } from 'motion/react'
import { api } from '../api'

const ANGLE_NAMES = [
  '主线直击',
  '痛点避坑',
  '实操破局',
  '双非逆袭',
  '导师视角',
  '低年级布局',
  '大三急救',
  '对比算账',
  '案例复盘',
  '破除误区',
]

const MAX_TOTAL_DERIVATIVES = 10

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
  const safeExisting = Math.max(1, existingCount || 1)
  const maxAddable = Math.max(0, MAX_TOTAL_DERIVATIVES - safeExisting)
  const [count, setCount] = useState(1)
  const [customAngle, setCustomAngle] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!open) return
    setCount(maxAddable >= 1 ? 1 : 0)
    setCustomAngle('')
    setError(null)
  }, [open, runId, maxAddable])

  const upcomingAngles = useMemo(() => {
    const out: { idx: number; name: string }[] = []
    for (let i = 0; i < count; i++) {
      const globalIdx = safeExisting + i // 0-based index into ANGLE_NAMES
      out.push({
        idx: globalIdx + 1,
        name: ANGLE_NAMES[globalIdx % ANGLE_NAMES.length],
      })
    }
    return out
  }, [count, safeExisting])

  const quickPresets = useMemo(() => {
    const base = [1, 2, 3, 5]
    const list: { value: number; label: string }[] = []
    for (const v of base) {
      if (v <= maxAddable) {
        list.push({ value: v, label: v === 1 ? '二创 (+1)' : `+${v} 篇` })
      }
    }
    if (maxAddable > 1 && !list.some((x) => x.value === maxAddable)) {
      list.push({ value: maxAddable, label: `补满十创 (+${maxAddable})` })
    }
    return list
  }, [maxAddable])

  const handleSubmit = async () => {
    if (count < 1 || count > maxAddable) return
    setSubmitting(true)
    setError(null)
    try {
      await api.createDerivatives(runId, count, customAngle.trim() || undefined)
      onSubmitted(count)
      onClose()
    } catch (e) {
      setError(e instanceof Error ? e.message : '提交衍生创作失败')
    } finally {
      setSubmitting(false)
    }
  }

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
            className="w-full max-w-[490px] rounded-[22px] border border-black/[0.08] bg-white p-6 shadow-[0_24px_60px_-20px_rgba(0,0,0,0.28)]"
          >
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2">
                <CopyPlus className="size-4 text-[#161618]" />
                <h2 className="text-[16px] font-semibold text-[#141416]">基于该母题二创 / 多创</h2>
              </div>
              <button
                type="button"
                onClick={onClose}
                className="flex size-8 cursor-pointer items-center justify-center rounded-full text-[#71717a] hover:bg-[#f2f2f4] hover:text-[#141416]"
              >
                <X className="size-4" />
              </button>
            </div>

            {/* Mother Topic Summary */}
            <div className="mt-4 rounded-2xl border border-black/[0.06] bg-[#f8f8f9] px-4 py-3">
              <div className="flex items-center justify-between gap-2">
                <span className="truncate text-[13.5px] font-semibold text-[#141416]">{title}</span>
                <span className="shrink-0 rounded-full bg-white px-2.5 py-0.5 font-mono text-[11px] font-medium text-[#52525b] shadow-2xs">
                  已有 {safeExisting} / {MAX_TOTAL_DERIVATIVES} 创
                </span>
              </div>
              <p className="mt-1 text-[11.5px] text-[#71717a]">
                来源：{liveName} · 锚定同一份直播原话，自动切换视角与开头钩子，绝不撞稿
              </p>
            </div>

            {maxAddable <= 0 ? (
              <div className="mt-4 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-[12.5px] text-amber-900">
                该母题已累计创作 {safeExisting} 篇，已达到单母题十创上限。
              </div>
            ) : (
              <div className="mt-5 space-y-4">
                {/* Quick Pick + Numeric Stepper (up to 10 total) */}
                <div>
                  <div className="flex items-center justify-between">
                    <label className="text-[12.5px] font-medium text-[#3f3f46]">本次新增创作篇数</label>
                    <span className="text-[11.5px] text-[#71717a]">
                      最高支持十创（当前最多可再加 {maxAddable} 篇）
                    </span>
                  </div>

                  {/* Quick Pills */}
                  <div className="mt-2 flex flex-wrap gap-1.5">
                    {quickPresets.map((p) => {
                      const active = count === p.value
                      return (
                        <button
                          key={p.value}
                          type="button"
                          onClick={() => setCount(p.value)}
                          className={`h-8 cursor-pointer rounded-full border px-3 text-[12px] font-medium transition ${
                            active
                              ? 'border-[#161618] bg-[#161618] text-white'
                              : 'border-black/[0.09] bg-white text-[#52525b] hover:border-black/25 hover:text-[#141416]'
                          }`}
                        >
                          {p.label}
                        </button>
                      )
                    })}
                  </div>

                  {/* Exact Number Stepper */}
                  <div className="mt-3 flex items-center justify-between rounded-xl border border-black/[0.08] bg-[#fafafa] px-3.5 py-2.5">
                    <span className="text-[12.5px] text-[#52525b]">自定义篇数（1 – {maxAddable} 篇）</span>
                    <div className="flex items-center gap-2">
                      <button
                        type="button"
                        disabled={count <= 1}
                        onClick={() => setCount((c) => Math.max(1, c - 1))}
                        aria-label="减少篇数"
                        className="flex size-7 cursor-pointer items-center justify-center rounded-lg border border-black/[0.1] bg-white text-[#141416] hover:bg-[#f2f2f4] disabled:opacity-35"
                      >
                        <Minus className="size-3.5" />
                      </button>
                      <input
                        type="number"
                        min={1}
                        max={maxAddable}
                        value={count}
                        onChange={(e) => {
                          const v = parseInt(e.target.value, 10)
                          if (Number.isNaN(v)) return
                          setCount(Math.max(1, Math.min(maxAddable, v)))
                        }}
                        className="h-7 w-12 rounded-lg border border-black/[0.1] bg-white text-center font-mono text-[13px] font-semibold text-[#141416] outline-none focus:border-[#161618]"
                      />
                      <button
                        type="button"
                        disabled={count >= maxAddable}
                        onClick={() => setCount((c) => Math.min(maxAddable, c + 1))}
                        aria-label="增加篇数"
                        className="flex size-7 cursor-pointer items-center justify-center rounded-lg border border-black/[0.1] bg-white text-[#141416] hover:bg-[#f2f2f4] disabled:opacity-35"
                      >
                        <Plus className="size-3.5" />
                      </button>
                    </div>
                  </div>
                </div>

                {/* Planned Angle Rotation Preview */}
                <div>
                  <div className="text-[11.5px] font-medium text-[#71717a]">
                    即将生成的差异化切入角度（完成后累计 {safeExisting + count} 创）：
                  </div>
                  <div className="mt-1.5 flex flex-wrap gap-1.5">
                    {upcomingAngles.map((a) => (
                      <span
                        key={a.idx}
                        className="inline-flex items-center gap-1 rounded-full bg-[#f2f2f4] px-2.5 py-1 text-[11px] font-medium text-[#3f3f46]"
                      >
                        <span className="font-mono text-[#71717a]">#{a.idx}</span>
                        {a.name}
                      </span>
                    ))}
                  </div>
                </div>

                {/* Optional Custom Angle */}
                <div>
                  <label className="mb-1 block text-[12px] font-medium text-[#52525b]">
                    补充侧重方向（选填）
                  </label>
                  <input
                    value={customAngle}
                    onChange={(e) => setCustomAngle(e.target.value)}
                    placeholder="如：更侧重双非机械同学痛点 / 开头更犀利一点（留空自动轮转角度）"
                    className="h-9 w-full rounded-xl border border-black/[0.1] bg-[#f8f8f9] px-3 text-[12.5px] text-[#141416] outline-none focus:border-[#161618] focus:bg-white"
                  />
                </div>

                {error && (
                  <div className="rounded-xl border border-red-200 bg-red-50 px-3 py-2 text-[12px] text-red-700">
                    {error}
                  </div>
                )}
              </div>
            )}

            <div className="mt-6 flex items-center justify-end gap-2">
              <button
                type="button"
                onClick={onClose}
                className="h-9 cursor-pointer rounded-full px-4 text-[13px] font-medium text-[#52525b] hover:bg-[#f2f2f4]"
              >
                取消
              </button>
              <button
                type="button"
                disabled={submitting || maxAddable <= 0 || count < 1}
                onClick={handleSubmit}
                className="flex h-9 cursor-pointer items-center gap-1.5 rounded-full bg-[#161618] px-5 text-[13px] font-medium text-white hover:bg-[#2c2c30] disabled:opacity-45"
              >
                {submitting ? <Loader2 className="size-3.5 animate-spin" /> : <Sparkles className="size-3.5" />}
                {count === 1 ? '立即生成二创文案' : `批量生成 ${count} 篇衍生文案`}
              </button>
            </div>
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>
  )
}
