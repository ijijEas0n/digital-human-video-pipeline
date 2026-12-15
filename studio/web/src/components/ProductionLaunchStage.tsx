import { useState } from 'react'
import { AlertCircle, ArrowRight, Check, Clapperboard, LayoutList, Loader2, RotateCcw, Settings, Sparkles, Unlock } from 'lucide-react'
import { motion, useReducedMotion } from 'motion/react'
import { api } from '../api'
import type { RunSummary } from '../types'

interface Props {
  runId: string
  title: string
  title2?: string
  liveRun?: RunSummary
  nextRunId: string | null
  remainingPendingCount: number
  onNextScript: (runId: string) => void
  onOpenVideo: (runId: string) => void
  onOpenSettings?: () => void
  onUnlockToScript?: (runId: string) => void
  onBackOverview: () => void
}

const PIPELINE_STEPS = [
  { key: 'script', label: '文案锁定' },
  { key: 'audio', label: '自动配音' },
  { key: 'broll', label: '实拍配镜' },
  { key: 'lipsync', label: '人物口型' },
  { key: 'render', label: '合成校验' },
] as const

function resolveStepIndex(run?: RunSummary): { activeIdx: number; isDone: boolean; isFailed: boolean; isAudioPaused: boolean; label: string } {
  if (!run) {
    return { activeIdx: 1, isDone: false, isFailed: false, isAudioPaused: false, label: '已提交后台制作队列，正在准备配音…' }
  }
  if (run.review_status === 'audio_review_pending') {
    return { activeIdx: 2, isDone: false, isFailed: false, isAudioPaused: true, label: '配音与质检已完成，请试听确认后再继续做口型与成片' }
  }
  if (run.review_status === 'video_pending' || run.review_status === 'approved') {
    return { activeIdx: 5, isDone: true, isFailed: false, isAudioPaused: false, label: '成片已制作完成并通过全片校验' }
  }
  if (run.review_status === 'failed') {
    const errStage = run.error_info?.stage || ''
    const failedIdx =
      errStage === 'render' ? 4 : errStage === 'lipsync' ? 3 : errStage === 'broll' ? 2 : 1
    return {
      activeIdx: failedIdx,
      isDone: false,
      isFailed: true,
      isAudioPaused: false,
      label: run.error_info?.message_zh || '制作出现异常，可点击下方重试继续',
    }
  }
  const stage = run.active_job?.stage || 'audio'
  const progressLabel = run.active_job?.progress_label || '后台正在自动制作中…'
  if (stage === 'queued') return { activeIdx: 1, isDone: false, isFailed: false, isAudioPaused: false, label: '已加入制作队列，排队自动开始…' }
  if (stage === 'audio') return { activeIdx: 1, isDone: false, isFailed: false, isAudioPaused: false, label: progressLabel }
  if (stage === 'broll') return { activeIdx: 2, isDone: false, isFailed: false, isAudioPaused: false, label: progressLabel }
  if (stage === 'lipsync') return { activeIdx: 3, isDone: false, isFailed: false, isAudioPaused: false, label: progressLabel }
  if (stage === 'render') return { activeIdx: 4, isDone: false, isFailed: false, isAudioPaused: false, label: progressLabel }
  return { activeIdx: 1, isDone: false, isFailed: false, isAudioPaused: false, label: progressLabel }
}

export function ProductionLaunchStage({
  runId,
  title,
  title2,
  liveRun,
  nextRunId,
  remainingPendingCount,
  onNextScript,
  onOpenVideo,
  onOpenSettings,
  onUnlockToScript,
  onBackOverview,
}: Props) {
  const prefersReduced = useReducedMotion()
  const { activeIdx, isDone, isFailed, isAudioPaused, label } = resolveStepIndex(liveRun)
  const [retrying, setRetrying] = useState(false)
  const [unlocking, setUnlocking] = useState(false)
  const [retryErr, setRetryErr] = useState<string | null>(null)

  const handleRetry = async () => {
    setRetrying(true)
    setRetryErr(null)
    try {
      await api.retryRun(runId)
    } catch (e) {
      setRetryErr(e instanceof Error ? e.message : '重试启动失败')
    } finally {
      setRetrying(false)
    }
  }

  const handleUnlockAndEdit = async () => {
    setUnlocking(true)
    setRetryErr(null)
    try {
      await api.unlockScript(runId)
      onUnlockToScript?.(runId)
    } catch (e) {
      setRetryErr(e instanceof Error ? e.message : '解锁文案失败')
    } finally {
      setUnlocking(false)
    }
  }

  return (
    <motion.div
      initial={prefersReduced ? false : { opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={prefersReduced ? undefined : { opacity: 0 }}
      transition={{ duration: 0.25 }}
      className="relative flex h-full w-full flex-col items-center justify-center overflow-hidden bg-gradient-to-b from-white via-[#fafafa] to-[#f1f1f4] px-6 py-10"
    >
      {/* Subtle Ambient Radial Pulse Rings */}
      {!prefersReduced && !isFailed && (
        <div className="pointer-events-none absolute inset-0 flex items-center justify-center">
          <motion.div
            initial={{ scale: 0.65, opacity: 0.28 }}
            animate={{ scale: 2.1, opacity: 0 }}
            transition={{ duration: 2.6, repeat: Infinity, ease: 'easeOut' }}
            className="size-[260px] rounded-full border border-black/[0.08]"
          />
          <motion.div
            initial={{ scale: 0.65, opacity: 0.22 }}
            animate={{ scale: 2.1, opacity: 0 }}
            transition={{ duration: 2.6, delay: 1.3, repeat: Infinity, ease: 'easeOut' }}
            className="absolute size-[260px] rounded-full border border-black/[0.06]"
          />
        </div>
      )}

      {/* Center Stage Card */}
      <motion.div
        initial={prefersReduced ? false : { opacity: 0, y: 20, scale: 0.96 }}
        animate={{ opacity: 1, y: 0, scale: 1 }}
        transition={{ type: 'spring', stiffness: 320, damping: 28 }}
        className="relative z-10 flex w-full max-w-[680px] flex-col items-center text-center"
      >
        {/* Hero Animated Check / Launch Emblem */}
        <motion.div
          initial={prefersReduced ? false : { scale: 0.4, rotate: -12 }}
          animate={{ scale: 1, rotate: 0 }}
          transition={{ type: 'spring', stiffness: 380, damping: 22, delay: 0.06 }}
          className={`relative flex size-[84px] items-center justify-center rounded-[26px] shadow-[0_18px_40px_-14px_rgba(0,0,0,0.35)] ${
            isDone
              ? 'bg-emerald-600 text-white'
              : isFailed
                ? 'bg-red-600 text-white'
                : 'bg-[#161618] text-white'
          }`}
        >
          {isFailed ? (
            <AlertCircle className="size-10 stroke-[2.2]" />
          ) : (
            <svg viewBox="0 0 40 40" className="size-10 fill-none stroke-current" strokeWidth="3.4" strokeLinecap="round" strokeLinejoin="round">
              <motion.path
                d="M10.5 20.5 L17.2 27.2 L30 13.5"
                initial={prefersReduced ? false : { pathLength: 0, opacity: 0 }}
                animate={{ pathLength: 1, opacity: 1 }}
                transition={{ duration: 0.55, delay: 0.18, ease: [0.22, 1, 0.36, 1] }}
              />
            </svg>
          )}
          {!isDone && !isFailed && (
            <span className="absolute -right-1.5 -bottom-1.5 flex size-7 items-center justify-center rounded-full border-2 border-white bg-[#161618] text-white shadow-sm">
              <Sparkles className="size-3.5" />
            </span>
          )}
        </motion.div>

        {/* Big Headline */}
        <motion.h1
          initial={prefersReduced ? false : { opacity: 0, y: 10 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.32, delay: 0.18 }}
          className="mt-7 text-[28px] font-semibold tracking-[-0.03em] text-[#141416]"
        >
          {isDone ? '成片已制作完成' : isFailed ? '制作中断，可重试继续' : '已启动自动制作'}
        </motion.h1>

        {/* Approved Title Pill */}
        <motion.div
          initial={prefersReduced ? false : { opacity: 0, y: 8 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.32, delay: 0.26 }}
          className="mt-3 inline-flex max-w-full flex-wrap items-center justify-center gap-x-2 gap-y-0.5 rounded-full border border-black/[0.08] bg-white px-5 py-2 shadow-[0_4px_16px_-10px_rgba(0,0,0,0.12)]"
        >
          <Clapperboard className="size-3.5 shrink-0 text-[#52525b]" />
          <span className="text-[14px] font-semibold text-[#161618]">{title}</span>
          {title2 && <span className="text-[13px] text-[#71717a]">{title2}</span>}
        </motion.div>

        {/* Live 5-Step Animated Pipeline Rail */}
        <motion.div
          initial={prefersReduced ? false : { opacity: 0, y: 12 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.36, delay: 0.32 }}
          className="mt-8 w-full rounded-[22px] border border-black/[0.07] bg-white/90 px-6 py-5 shadow-[0_10px_30px_-16px_rgba(0,0,0,0.12)] backdrop-blur-md"
        >
          <div className="flex items-center justify-between gap-2">
            {PIPELINE_STEPS.map((step, idx) => {
              const completed = idx < activeIdx
              const active = idx === activeIdx && !isDone
              return (
                <div key={step.key} className="flex flex-1 items-center">
                  <div className="flex flex-col items-center gap-2">
                    <div
                      className={`flex size-8 items-center justify-center rounded-full transition-all duration-300 ${
                        completed
                          ? 'bg-[#161618] text-white'
                          : active
                            ? isFailed
                              ? 'border-2 border-red-600 bg-red-50 text-red-600'
                              : 'border-2 border-[#161618] bg-white text-[#161618] shadow-[0_0_0_5px_rgba(22,22,24,0.08)]'
                            : 'border border-black/[0.12] bg-[#f4f4f6] text-[#a1a1aa]'
                      }`}
                    >
                      {completed ? (
                        <Check className="size-4 stroke-[2.8]" />
                      ) : active && !isFailed ? (
                        <Loader2 className="size-4 animate-spin" />
                      ) : (
                        <span className="font-mono text-[11px] font-semibold">{idx + 1}</span>
                      )}
                    </div>
                    <span
                      className={`whitespace-nowrap text-[12px] ${
                        completed || active ? 'font-semibold text-[#161618]' : 'text-[#9c9ca5]'
                      }`}
                    >
                      {step.label}
                    </span>
                  </div>
                  {idx < PIPELINE_STEPS.length - 1 && (
                    <div className="relative -mt-6 mx-2 h-[2px] flex-1 overflow-hidden rounded-full bg-black/[0.08]">
                      {completed && <div className="h-full w-full bg-[#161618]" />}
                      {active && !isFailed && <div className="xm-progress-shimmer h-full w-full" />}
                    </div>
                  )}
                </div>
              )
            })}
          </div>

          <div className="mt-4 flex items-center justify-center gap-2 border-t border-black/[0.05] pt-3.5 text-[12.5px] text-[#52525b]">
            {!isDone && !isFailed && <span className="size-2 animate-pulse rounded-full bg-[#161618]" />}
            <span>{label}</span>
          </div>
        </motion.div>

        <motion.p
          initial={prefersReduced ? false : { opacity: 0 }}
          animate={{ opacity: 1 }}
          transition={{ duration: 0.3, delay: 0.4 }}
          className="mt-5 text-[12.5px] text-[#71717a]"
        >
          {isFailed
            ? '制作已安全暂停，已完成的步骤结果会自动保留不重复扣费。你可以检查配置、解锁回去改文案，或从断点继续重试。'
            : isAudioPaused
              ? '配音已完成，尚未产生对口型费用。请先试听确认音质与断句，满意后再点击继续生成人物口型与成片。'
              : isDone
                ? '成片与全片音画校验已全部完成，点击下方按钮立即进入成片审核。'
                : '后台会全自动跑完配音、配镜、对口型与合成；你现在就可以继续审下一篇，绝不会打断制作。'}
        </motion.p>

        {/* Big Clear Action Buttons */}
        <motion.div
          initial={prefersReduced ? false : { opacity: 0, y: 10 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.32, delay: 0.44 }}
          className="mt-7 flex flex-wrap items-center justify-center gap-3"
        >
          {isDone ? (
            <button
              type="button"
              onClick={() => onOpenVideo(runId)}
              className="flex h-11 cursor-pointer items-center gap-2 rounded-full bg-[#161618] px-6 text-[14px] font-medium text-white shadow-[0_8px_22px_-8px_rgba(0,0,0,0.38)] transition hover:bg-[#2c2c30] active:scale-[0.98]"
            >
              查看刚生成的成片
              <ArrowRight className="size-4" />
            </button>
          ) : isAudioPaused ? (
            <button
              type="button"
              onClick={() => onOpenVideo(runId)}
              className="flex h-11 cursor-pointer items-center gap-2 rounded-full bg-[#161618] px-6 text-[14px] font-medium text-white shadow-[0_8px_22px_-8px_rgba(0,0,0,0.38)] transition hover:bg-[#2c2c30] active:scale-[0.98]"
            >
              去试听配音并继续制作
              <ArrowRight className="size-4" />
            </button>
          ) : isFailed ? (
            <>
              <button
                type="button"
                disabled={retrying || unlocking}
                onClick={handleRetry}
                className="flex h-11 cursor-pointer items-center gap-2 rounded-full bg-[#161618] px-6 text-[14px] font-medium text-white shadow-[0_8px_22px_-8px_rgba(0,0,0,0.38)] transition hover:bg-[#2c2c30] active:scale-[0.98] disabled:opacity-50"
              >
                {retrying ? <Loader2 className="size-4 animate-spin" /> : <RotateCcw className="size-4" />}
                {retrying ? '正在从断点重启…' : '从断点重试'}
              </button>
              {onOpenSettings && (
                <button
                  type="button"
                  onClick={onOpenSettings}
                  className="flex h-11 cursor-pointer items-center gap-1.5 rounded-full border border-black/[0.12] bg-white px-5 text-[13.5px] font-medium text-[#161618] transition hover:bg-[#f2f2f4]"
                >
                  <Settings className="size-4" />
                  前往设置检查密钥
                </button>
              )}
              {onUnlockToScript && (
                <button
                  type="button"
                  disabled={unlocking || retrying}
                  onClick={handleUnlockAndEdit}
                  className="flex h-11 cursor-pointer items-center gap-1.5 rounded-full border border-black/[0.12] bg-white px-5 text-[13.5px] font-medium text-[#161618] transition hover:bg-[#f2f2f4] disabled:opacity-50"
                >
                  {unlocking ? <Loader2 className="size-4 animate-spin" /> : <Unlock className="size-4" />}
                  解锁回去改文案
                </button>
              )}
            </>
          ) : nextRunId ? (
            <button
              type="button"
              onClick={() => onNextScript(nextRunId)}
              className="flex h-11 cursor-pointer items-center gap-2 rounded-full bg-[#161618] px-6 text-[14px] font-medium text-white shadow-[0_8px_22px_-8px_rgba(0,0,0,0.38)] transition hover:bg-[#2c2c30] active:scale-[0.98]"
            >
              继续审下一篇文案
              {remainingPendingCount > 0 && (
                <span className="rounded-full bg-white/18 px-2 py-0.5 font-mono text-[11.5px]">
                  剩 {remainingPendingCount} 篇
                </span>
              )}
              <ArrowRight className="size-4" />
            </button>
          ) : null}

          <button
            type="button"
            onClick={onBackOverview}
            className={`flex h-11 cursor-pointer items-center gap-2 rounded-full px-5 text-[13.5px] font-medium transition active:scale-[0.98] ${
              !isDone && !isFailed && !nextRunId
                ? 'bg-[#161618] text-white shadow-[0_8px_22px_-8px_rgba(0,0,0,0.38)] hover:bg-[#2c2c30]'
                : 'border border-black/[0.12] bg-white text-[#161618] hover:bg-[#f2f2f4]'
            }`}
          >
            <LayoutList className="size-4" />
            返回总览看全部进度
          </button>
        </motion.div>
        {retryErr && <p className="mt-3 text-[12px] text-red-600">{retryErr}</p>}
      </motion.div>
    </motion.div>
  )
}
