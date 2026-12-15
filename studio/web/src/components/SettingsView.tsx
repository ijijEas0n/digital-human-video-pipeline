import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  AlertCircle,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Cpu,
  ExternalLink,
  Eye,
  EyeOff,
  KeyRound,
  Loader2,
  RefreshCw,
  Save,
  ShieldCheck,
  Sliders,
  Sparkles,
  Trash2,
  Wrench,
  X,
  XCircle,
} from 'lucide-react'
import { api } from '../api'
import type {
  ApiProviderStatus,
  EnvDoctorReport,
  MiniMaxVoiceItem,
  StudioConfigOverview,
  VerifyAndSaveResult,
} from '../types'

interface Props {
  focusProvider?: string | null
  onClearFocus?: () => void
  onConfigChanged?: () => void
}

const ENV_KEY_OWNER: Record<string, { pid: string; name: string }> = {
  ATLASCLOUD_API_KEY: { pid: 'atlascloud', name: 'Atlas Cloud' },
  DEEPSEEK_API_KEY: { pid: 'deepseek', name: 'DeepSeek 官方' },
  MINIMAX_API_KEY: { pid: 'minimax', name: 'MiniMax 语音合成' },
  WAVESPEED_API_KEY: { pid: 'wavespeed', name: 'WaveSpeedAI' },
  RUNNINGHUB_API_KEY: { pid: 'runninghub', name: 'RunningHub' },
}

function detectClientKeyHint(pid: string, raw: string, knownVoiceId: string): string | null {
  const s = raw.trim()
  if (!s) return null
  if (/[\r\n]/.test(s)) return '检测到多行内容，请只粘贴单独一行 API Key（不要把整段配置或说明一起复制）'
  if (/^https?:\/\//i.test(s)) return '这看起来是网页地址，请复制控制台里生成的密钥字符串'
  if (s.startsWith('{') || s.startsWith('[')) return '这看起来是 JSON 内容，请只复制里面的 API Key 字符串'
  if (/^curl\s+/i.test(s)) return '请不要粘贴整条 curl 命令，只需复制其中的 API Key'
  const envMatch = s.match(/^(?:export\s+)?([A-Z0-9_]{3,40})\s*=/)
  if (envMatch) {
    const owner = ENV_KEY_OWNER[envMatch[1]]
    if (owner && owner.pid !== pid) {
      return `你粘贴的是「${owner.name}」的配置行（${envMatch[1]}），放错了位置，请贴到对应卡片中`
    }
  }
  if (pid === 'atlascloud') {
    if (s.startsWith('AIza')) {
      return 'AIza 开头是 Google Gemini 官方密钥，Atlas Cloud 需要其控制台生成的 Model API Key'
    }
    if (s.startsWith('mgmt-')) {
      return 'mgmt- 开头是 Atlas Cloud 团队管理密钥，不能用于写稿，请在 API Keys 页创建普通 Model API Key'
    }
    if (s.startsWith('ak_')) {
      return 'ak_ 开头是密钥编号 Key ID，请复制创建时显示的完整 API Key 字符串'
    }
  }
  if (pid === 'minimax') {
    if (s.startsWith('sk-cp-')) {
      return 'sk-cp- 是 MiniMax Coding Plan 编程套餐密钥，无法用于语音合成，请创建标准「按量付费接口密钥」'
    }
    if (knownVoiceId && s === knownVoiceId.trim()) {
      return '你粘贴的好像是音色 ID（voice_id），请填写 MiniMax 控制台里的「接口密钥」'
    }
  }
  if (pid === 'runninghub' && s === '1979966169551638530') {
    return '这是内置工作流 ID，请粘贴 RunningHub「API 调用」页的 32 位 API Key'
  }
  return null
}

function statusPillInfo(p: ApiProviderStatus, live?: VerifyAndSaveResult): {
  label: string
  cls: string
} {
  const st = live || p.status
  if (!p.configured && !live?.saved) {
    return {
      label: p.required ? '未配置（必配）' : '未配置（可选）',
      cls: p.required ? 'bg-amber-50 text-amber-800 border border-amber-200/80' : 'bg-[#f2f2f4] text-[#71717a]',
    }
  }
  if (st?.ok) {
    return { label: '已验证可用', cls: 'bg-emerald-50 text-emerald-700 border border-emerald-200/80' }
  }
  if (st?.saved_unverified) {
    return { label: '已暂存未验证（将拦截任务）', cls: 'bg-orange-50 text-orange-800 border border-orange-200/90' }
  }
  if (st?.config_changed) {
    return { label: '配置变更待重验', cls: 'bg-amber-50 text-amber-800 border border-amber-200/80' }
  }
  if (st?.status_code === 'unverified') {
    return { label: '已填待验证', cls: 'bg-amber-50 text-amber-800 border border-amber-200/80' }
  }
  if (st?.status_code === 'insufficient_balance') {
    return { label: '余额不足', cls: 'bg-red-50 text-red-700 border border-red-200/80' }
  }
  if (st?.status_code === 'model_or_resource_unavailable') {
    return { label: p.id === 'minimax' ? '音色不可用' : '模型/工作流不可用', cls: 'bg-red-50 text-red-700 border border-red-200/80' }
  }
  if (st?.status_code === 'network_error') {
    return { label: '网络异常', cls: 'bg-amber-50 text-amber-800 border border-amber-200/80' }
  }
  return { label: '验证未通过', cls: 'bg-red-50 text-red-700 border border-red-200/80' }
}

export function SettingsView({ focusProvider, onClearFocus, onConfigChanged }: Props) {
  const [cfg, setCfg] = useState<StudioConfigOverview | null>(null)
  const [loading, setLoading] = useState(true)

  // Key onboarding state
  const [keyDrafts, setKeyDrafts] = useState<Record<string, string>>({})
  const [visibleKeys, setVisibleKeys] = useState<Record<string, boolean>>({})
  const [guideOpenMap, setGuideOpenMap] = useState<Record<string, boolean>>({})
  const [focusPendingOnly, setFocusPendingOnly] = useState(false)
  const [highlightedProvider, setHighlightedProvider] = useState<string | null>(null)
  const [verifyingId, setVerifyingId] = useState<string | null>(null)
  const [restoringId, setRestoringId] = useState<string | null>(null)
  const [removingId, setRemovingId] = useState<string | null>(null)
  const [confirmRemoveId, setConfirmRemoveId] = useState<string | null>(null)
  const [liveResults, setLiveResults] = useState<Record<string, VerifyAndSaveResult>>({})
  const [minimaxVoices, setMinimaxVoices] = useState<MiniMaxVoiceItem[]>([])
  const providerCardRefs = useRef<Record<string, HTMLDivElement | null>>({})

  // Local runtime readiness state
  const [envReport, setEnvReport] = useState<EnvDoctorReport | null>(null)
  const [envBusy, setEnvBusy] = useState<'check' | 'whisper' | 'broll_paths' | null>(null)
  const [envDetailOpen, setEnvDetailOpen] = useState(false)
  const [envMsg, setEnvMsg] = useState<{ ok: boolean; text: string } | null>(null)

  // Lipsync & Studio preferences state
  const [lipsyncProvider, setLipsyncProvider] = useState<'wavespeed' | 'runninghub'>('wavespeed')
  const [switchingLipsync, setSwitchingLipsync] = useState(false)
  const [writerProvider, setWriterProvider] = useState('atlascloud')
  const [writerModel, setWriterModel] = useState('google/gemini-3.7-flash')
  const [exportDir, setExportDir] = useState('~/Desktop')
  const [voiceId, setVoiceId] = useState('')
  const [singleCap, setSingleCap] = useState(5.0)
  const [maxConc, setMaxConc] = useState(2)
  const [savingStudio, setSavingStudio] = useState(false)

  // Disclaimer state
  const [discEnabled, setDiscEnabled] = useState(true)
  const [discText, setDiscText] = useState('')
  const [savingDisc, setSavingDisc] = useState(false)

  const [toast, setToast] = useState<string | null>(null)
  const toastTimerRef = useRef<number | null>(null)

  const flash = useCallback((msg: string) => {
    setToast(msg)
    if (toastTimerRef.current) window.clearTimeout(toastTimerRef.current)
    toastTimerRef.current = window.setTimeout(() => setToast(null), 4500)
  }, [])

  const applyOverview = useCallback(
    (data: StudioConfigOverview, opts?: { initGuides?: boolean; preserveDrafts?: boolean }) => {
      setCfg(data)
      setLipsyncProvider(data.lipsync_provider === 'runninghub' ? 'runninghub' : 'wavespeed')
      if (!opts?.preserveDrafts) {
        setWriterProvider(data.models?.script_writer?.provider || 'atlascloud')
        setWriterModel(data.models?.script_writer?.model || 'google/gemini-3.7-flash')
        setExportDir(data.export_dir || '~/Desktop')
        setVoiceId(data.voice_id || '')
        setSingleCap(Number(data.budgets?.single_video_cap_cny ?? 5.0))
        setMaxConc(Number(data.concurrency?.max_concurrent_jobs ?? 2))
        setDiscEnabled(data.disclaimer?.enabled ?? true)
        setDiscText((data.disclaimer?.lines || []).join('\n'))
      }

      if (opts?.initGuides) {
        const nextGuides: Record<string, boolean> = {}
        for (const p of data.providers) {
          nextGuides[p.id] = Boolean(
            p.required && (!p.configured || (p.status && !p.status.ok))
          )
        }
        setGuideOpenMap(nextGuides)
        // Enable focused onboarding view by default when setup has pending required items
        const pendingReq =
          (data.onboarding?.missing_required_providers?.length || 0) +
          (data.onboarding?.unverified_required_providers?.length || 0)
        setFocusPendingOnly(pendingReq > 0 && pendingReq < data.providers.length)
      }
    },
    []
  )

  const loadConfig = useCallback(
    async (initGuides = false) => {
      setLoading(true)
      try {
        const data = await api.getConfigOverview()
        applyOverview(data, { initGuides })
      } catch {
        flash('读取配置失败，请检查后端服务状态')
      } finally {
        setLoading(false)
      }
    },
    [applyOverview, flash]
  )

  useEffect(() => {
    loadConfig(true)
    return () => {
      if (toastTimerRef.current) window.clearTimeout(toastTimerRef.current)
    }
  }, [loadConfig])

  // Auto-scroll and expand target provider card when navigated from a preflight blocker
  useEffect(() => {
    if (!focusProvider || loading || !cfg) return
    setFocusPendingOnly(false)
    setGuideOpenMap((prev) => ({ ...prev, [focusProvider]: true }))
    setHighlightedProvider(focusProvider)
    const timer = window.setTimeout(() => {
      providerCardRefs.current[focusProvider]?.scrollIntoView({ behavior: 'smooth', block: 'center' })
    }, 80)
    const clearTimer = window.setTimeout(() => {
      setHighlightedProvider(null)
      onClearFocus?.()
    }, 2800)
    return () => {
      window.clearTimeout(timer)
      window.clearTimeout(clearTimer)
    }
  }, [focusProvider, loading, cfg, onClearFocus])

  // Order providers cleanly: required first, then recommended/optional
  const orderedProviders = useMemo(() => {
    if (!cfg) return []
    return [...cfg.providers].sort((a, b) => {
      const ra = a.required ? 0 : a.id === 'deepseek' ? 1 : 2
      const rb = b.required ? 0 : b.id === 'deepseek' ? 1 : 2
      return ra - rb
    })
  }, [cfg])

  const requiredProviders = useMemo(() => orderedProviders.filter((p) => p.required), [orderedProviders])
  const verifiedRequiredCount = useMemo(
    () =>
      requiredProviders.filter((p) => {
        const st = liveResults[p.id] || p.status
        return p.configured && Boolean(st?.ok)
      }).length,
    [requiredProviders, liveResults]
  )

  const handleRunEnvFullVerify = async () => {
    setEnvBusy('check')
    setEnvMsg(null)
    try {
      const rep = await api.repairEnv('full_verify')
      if (rep.overview) applyOverview(rep.overview)
      const doc = await api.getEnvStatus({ full: false, checkNetwork: false })
      setEnvReport(doc)
      setEnvDetailOpen(true)
      setEnvMsg({ ok: rep.ok, text: rep.message })
      flash(rep.message)
      onConfigChanged?.()
    } catch (e) {
      const msg = e instanceof Error ? e.message : '环境自检失败'
      setEnvMsg({ ok: false, text: msg })
      flash(msg)
    } finally {
      setEnvBusy(null)
    }
  }

  const handleRepairEnv = async (target: 'whisper' | 'broll_paths') => {
    setEnvBusy(target)
    setEnvMsg(null)
    try {
      const rep = await api.repairEnv(target)
      if (rep.overview) applyOverview(rep.overview)
      const doc = await api.getEnvStatus({ full: false, checkNetwork: false })
      setEnvReport(doc)
      setEnvDetailOpen(true)
      setEnvMsg({ ok: rep.ok, text: rep.message })
      flash(rep.message)
      onConfigChanged?.()
    } catch (e) {
      const msg = e instanceof Error ? e.message : '修复失败'
      setEnvMsg({ ok: false, text: msg })
      flash(msg)
    } finally {
      setEnvBusy(null)
    }
  }

  const handleSwitchLipsync = async (nextProvider: 'wavespeed' | 'runninghub') => {
    if (nextProvider === lipsyncProvider || switchingLipsync) return
    setSwitchingLipsync(true)
    try {
      const res = await api.updateStudioConfig({ lipsync_provider: nextProvider })
      applyOverview(res.overview, { preserveDrafts: true })
      // Automatically open guide if newly chosen lipsync provider is not yet configured
      const chosen = res.overview.providers.find((p) => p.id === nextProvider)
      if (chosen && !chosen.configured) {
        setGuideOpenMap((prev) => ({ ...prev, [nextProvider]: true }))
      }
      flash(`已切换人物对口型引擎为 ${nextProvider === 'wavespeed' ? 'WaveSpeedAI（推荐）' : 'RunningHub（低成本兼容）'}`)
      onConfigChanged?.()
    } catch (e) {
      flash(e instanceof Error ? e.message : '切换口型引擎失败')
    } finally {
      setSwitchingLipsync(false)
    }
  }

  const handleVerifyAndSave = async (
    pid: string,
    opts?: { forceSaveUnverified?: boolean; voiceOverride?: string }
  ) => {
    const rawDraft = (keyDrafts[pid] || '').trim()
    const effectiveVoice = pid === 'minimax' ? (opts?.voiceOverride ?? voiceId).trim() : undefined
    setVerifyingId(pid)
    try {
      const res = await api.verifyAndSaveApiKey({
        provider: pid,
        api_key: rawDraft || null,
        voice_id: effectiveVoice || null,
        save_if_valid: true,
        force_save_unverified: Boolean(opts?.forceSaveUnverified),
      })
      setLiveResults((prev) => ({ ...prev, [pid]: res }))
      if (pid === 'minimax' && Array.isArray(res.voices) && res.voices.length > 0) {
        setMinimaxVoices(res.voices)
      }
      if (res.overview) {
        applyOverview(res.overview, { preserveDrafts: true })
        if (pid === 'minimax' && res.ok && res.saved && effectiveVoice) {
          setVoiceId(res.overview.voice_id || effectiveVoice)
        }
      }
      if (res.ok && res.saved) {
        setKeyDrafts((prev) => ({ ...prev, [pid]: '' }))
        setGuideOpenMap((prev) => ({ ...prev, [pid]: false }))
        flash(
          res.normalized_note
            ? `${res.message}（${res.normalized_note}，已安全保存）`
            : `${res.message}，已安全保存到本机`
        )
        onConfigChanged?.()
      } else if (res.ok) {
        setGuideOpenMap((prev) => ({ ...prev, [pid]: false }))
        flash(res.message)
        onConfigChanged?.()
      } else if (res.saved_unverified) {
        setKeyDrafts((prev) => ({ ...prev, [pid]: '' }))
        flash('已按要求先保存到本机，网络恢复后请点击「验证连通」核验')
        onConfigChanged?.()
      } else {
        setGuideOpenMap((prev) => ({ ...prev, [pid]: true }))
        flash(res.previous_preserved ? `${res.message}（原有效密钥已保留未覆盖）` : res.message)
      }
    } catch (e) {
      flash(e instanceof Error ? e.message : '验证失败，请稍后重试')
    } finally {
      setVerifyingId(null)
    }
  }

  const handleRestoreKey = async (pid: string) => {
    setRestoringId(pid)
    try {
      const res = await api.restoreApiKey(pid)
      applyOverview(res.overview, { preserveDrafts: true })
      setLiveResults((prev) => {
        const next = { ...prev }
        delete next[pid]
        return next
      })
      flash(res.message || '已恢复上一有效密钥')
      onConfigChanged?.()
    } catch (e) {
      flash(e instanceof Error ? e.message : '恢复上一密钥失败')
    } finally {
      setRestoringId(null)
    }
  }

  const handleQuickUseDeepSeekWriter = async () => {
    setSavingStudio(true)
    try {
      const res = await api.updateStudioConfig({
        writer_provider: 'deepseek',
        writer_model: 'deepseek-flash',
      })
      applyOverview(res.overview, { preserveDrafts: true })
      setWriterProvider('deepseek')
      setWriterModel('deepseek-flash')
      flash('已切换主写稿模型为 DeepSeek Flash，可跳过 Atlas Cloud 直接开始创作')
      onConfigChanged?.()
    } catch (e) {
      flash(e instanceof Error ? e.message : '切换写稿模型失败')
    } finally {
      setSavingStudio(false)
    }
  }

  const handleDeleteKey = async (pid: string) => {
    setRemovingId(pid)
    try {
      const res = await api.deleteApiKey(pid)
      applyOverview(res.overview, { preserveDrafts: true })
      setLiveResults((prev) => {
        const next = { ...prev }
        delete next[pid]
        return next
      })
      setKeyDrafts((prev) => ({ ...prev, [pid]: '' }))
      setConfirmRemoveId(null)
      flash('已清除本机保存的该项密钥')
      onConfigChanged?.()
    } catch (e) {
      flash(e instanceof Error ? e.message : '清除密钥失败')
    } finally {
      setRemovingId(null)
    }
  }

  const handleSaveStudio = async () => {
    setSavingStudio(true)
    try {
      const res = await api.updateStudioConfig({
        writer_provider: writerProvider,
        writer_model: writerModel,
        lipsync_provider: lipsyncProvider,
        export_dir: exportDir,
        single_video_cap_cny: singleCap,
        max_concurrent_jobs: maxConc,
        voice_id: voiceId.trim() || undefined,
      })
      applyOverview(res.overview)
      if (res.adjustments && res.adjustments.length > 0) {
        flash(`设置已保存（${res.adjustments.join('；')}）`)
      } else {
        flash('工作台模型与生产设置已保存生效')
      }
      onConfigChanged?.()
    } catch (e) {
      flash(e instanceof Error ? e.message : '保存设置失败')
    } finally {
      setSavingStudio(false)
    }
  }

  const handleSaveDisclaimer = async () => {
    setSavingDisc(true)
    try {
      const lines = discText
        .split('\n')
        .map((s) => s.trim())
        .filter(Boolean)
        .slice(0, 3)
      const res = await api.saveDisclaimer({ enabled: discEnabled, lines })
      setDiscEnabled(res.disclaimer.enabled)
      setDiscText(res.disclaimer.lines.join('\n'))
      setCfg((prev) => (prev ? { ...prev, disclaimer: res.disclaimer } : prev))
      flash(res.disclaimer.enabled ? '全局底部声明已更新，新视频自动生效' : '已关闭全局底部声明，新视频底部将保持纯净留白')
    } catch (e) {
      flash(e instanceof Error ? e.message : '保存底部声明失败')
    } finally {
      setSavingDisc(false)
    }
  }

  return (
    <div className="flex h-full flex-col">
      <header className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-black/[0.06] bg-white/85 px-6 py-3.5 backdrop-blur-md">
        <div className="flex flex-wrap items-center gap-2.5">
          <h1 className="text-[16px] font-semibold tracking-[-0.02em] text-[#141416]">设置与制作准备</h1>
          {cfg?.app_version && (
            <span className="rounded-full bg-[#f2f2f4] px-2 py-0.5 font-mono text-[11px] font-medium text-[#52525b]">
              v{cfg.app_version}
            </span>
          )}
          <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2.5 py-0.5 text-[11px] font-medium text-emerald-700">
            <ShieldCheck className="size-3" />
            密钥仅存本机 0600 · 验证后保存
          </span>
        </div>
        <button
          type="button"
          onClick={() => loadConfig(false)}
          className="flex h-8 cursor-pointer items-center gap-1.5 rounded-full border border-black/[0.1] bg-white px-3 text-[12px] text-[#3f3f46] hover:bg-[#f4f4f6]"
        >
          <RefreshCw className="size-3.5" />
          刷新状态
        </button>
      </header>

      {toast && (
        <div className="relative z-[100] mx-6 mt-3 flex items-center justify-between gap-3 rounded-xl bg-[#161618] px-4 py-2.5 text-[12.5px] text-white shadow-sm">
          <span>{toast}</span>
          <button
            type="button"
            onClick={() => setToast(null)}
            aria-label="关闭提示"
            className="shrink-0 cursor-pointer rounded-full p-0.5 text-white/70 hover:bg-white/10 hover:text-white"
          >
            <X className="size-3.5" />
          </button>
        </div>
      )}

      <div className="flex-1 overflow-y-auto px-6 py-6">
        {loading || !cfg ? (
          <div className="flex items-center justify-center py-24 text-[13px] text-[#9c9ca5]">
            <Loader2 className="mr-2 size-4 animate-spin" />
            正在读取配置…
          </div>
        ) : (
          <div className="mx-auto max-w-[960px] space-y-6">
            {/* Step Overview Banner (Lightweight 3-Step Onboarding & Readiness) */}
            <section className="xm-surface-card p-5">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div>
                  <h2 className="text-[14.5px] font-semibold text-[#141416]">
                    {cfg.onboarding?.needs_setup ? '完成以下 3 步准备，即可稳定出片' : '工作台运行准备就绪'}
                  </h2>
                  <p className="mt-0.5 text-[12px] text-[#71717a]">
                    已通过验证的密钥会自动收起说明，所有必配项都会在开始付费前做免费预检，避免跑一半中断。
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    disabled={envBusy !== null}
                    onClick={handleRunEnvFullVerify}
                    className="flex h-8 cursor-pointer items-center gap-1.5 rounded-full border border-black/[0.12] bg-white px-3.5 text-[12px] font-medium text-[#161618] hover:bg-[#f4f4f6] disabled:opacity-50"
                  >
                    {envBusy === 'check' ? <Loader2 className="size-3.5 animate-spin" /> : <Cpu className="size-3.5" />}
                    {envBusy === 'check' ? '实测中（约 5 秒）…' : '本机能力实测'}
                  </button>
                  {!cfg.local_env?.whisper_ok && (
                    <button
                      type="button"
                      disabled={envBusy !== null}
                      onClick={() => handleRepairEnv('whisper')}
                      className="flex h-8 cursor-pointer items-center gap-1.5 rounded-full bg-[#161618] px-3.5 text-[12px] font-medium text-white hover:bg-[#2c2c30] disabled:opacity-50"
                    >
                      {envBusy === 'whisper' ? (
                        <Loader2 className="size-3.5 animate-spin" />
                      ) : (
                        <Wrench className="size-3.5" />
                      )}
                      {envBusy === 'whisper' ? '下载修复中…' : '一键修复语音模型'}
                    </button>
                  )}
                </div>
              </div>

              <div className="mt-4 grid grid-cols-1 gap-3 md:grid-cols-3">
                {/* Step 1: Local Runtime */}
                <div className="rounded-2xl border border-black/[0.07] bg-[#fafafa] p-3.5">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-[12px] font-semibold text-[#141416]">1. 本机语音与渲染环境</span>
                    <span
                      className={`rounded-full px-2 py-0.5 text-[10.5px] font-medium ${
                        cfg.local_env?.verified
                          ? 'bg-emerald-50 text-emerald-700'
                          : cfg.local_env?.whisper_ok
                            ? 'bg-amber-50 text-amber-800'
                            : 'bg-red-50 text-red-700'
                      }`}
                    >
                      {cfg.local_env?.verified
                        ? '已实测就绪'
                        : cfg.local_env?.whisper_ok
                          ? '模型就绪 · 待实测'
                          : '需修复'}
                    </span>
                  </div>
                  <p className="mt-1.5 text-[11.5px] leading-relaxed text-[#52525b]">
                    {cfg.local_env?.whisper_detail || '离线语音识别与本地渲染检查'}
                  </p>
                  {cfg.local_env && cfg.local_env.avatar_base_count === 0 && (
                    <p className="mt-1 text-[11px] text-amber-700">
                      提示：当前尚未导入数字人出镜底片（.mp4），制作前请先导入授权素材包。
                    </p>
                  )}
                </div>

                {/* Step 2: Lipsync Engine */}
                <div className="rounded-2xl border border-black/[0.07] bg-[#fafafa] p-3.5">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-[12px] font-semibold text-[#141416]">2. 人物对口型引擎</span>
                    <span className="rounded-full bg-[#161618] px-2 py-0.5 text-[10.5px] font-medium text-white">
                      {lipsyncProvider === 'wavespeed' ? 'WaveSpeedAI' : 'RunningHub'}
                    </span>
                  </div>
                  <p className="mt-1.5 text-[11.5px] leading-relaxed text-[#52525b]">
                    {lipsyncProvider === 'wavespeed'
                      ? '当前使用 WaveSpeedAI（推荐·几乎免排队），只需配置 WaveSpeedAI 密钥即可。'
                      : '当前使用 RunningHub（低成本/老客兼容），只需配置 RunningHub 密钥即可。'}
                  </p>
                </div>

                {/* Step 3: Required API Keys */}
                <div className="rounded-2xl border border-black/[0.07] bg-[#fafafa] p-3.5">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-[12px] font-semibold text-[#141416]">3. 必配 API 密钥</span>
                    <span
                      className={`rounded-full px-2 py-0.5 font-mono text-[10.5px] font-medium ${
                        verifiedRequiredCount >= requiredProviders.length && requiredProviders.length > 0
                          ? 'bg-emerald-50 text-emerald-700'
                          : 'bg-amber-50 text-amber-800'
                      }`}
                    >
                      {verifiedRequiredCount} / {requiredProviders.length} 已验证
                    </span>
                  </div>
                  <p className="mt-1.5 text-[11.5px] leading-relaxed text-[#52525b]">
                    {(() => {
                      const missN = cfg.onboarding?.missing_required_providers?.length || 0
                      const unvN = cfg.onboarding?.unverified_required_providers?.length || 0
                      if (missN > 0 && unvN > 0) {
                        return `还缺 ${missN} 项必配密钥，另有 ${unvN} 项待验证，请按下方指引逐项核验。`
                      }
                      if (missN > 0) {
                        return `还缺 ${missN} 项必配密钥，请按下方指引点击「验证并保存」。`
                      }
                      if (unvN > 0 || verifiedRequiredCount < requiredProviders.length) {
                        return `必配密钥均已填写，还有 ${Math.max(unvN, requiredProviders.length - verifiedRequiredCount)} 项待验证，请点击卡片右侧验证按钮核验余额与音色权限。`
                      }
                      return '全部必配服务均已验证可用，可直接开始直播创作与自动出片。'
                    })()}
                  </p>
                </div>
              </div>

              {envMsg && (
                <div
                  className={`mt-3 flex items-center justify-between gap-2 rounded-xl px-3.5 py-2 text-[12px] ${
                    envMsg.ok
                      ? 'border border-emerald-200/80 bg-emerald-50 text-emerald-800'
                      : 'border border-red-200/80 bg-red-50 text-red-700'
                  }`}
                >
                  <span className="flex items-center gap-1.5">
                    {envMsg.ok ? <CheckCircle2 className="size-3.5 shrink-0" /> : <AlertCircle className="size-3.5 shrink-0" />}
                    {envMsg.text}
                  </span>
                  {envReport && (
                    <button
                      type="button"
                      onClick={() => setEnvDetailOpen((v) => !v)}
                      className="shrink-0 cursor-pointer text-[11.5px] underline"
                    >
                      {envDetailOpen ? '收起明细' : '查看明细'}
                    </button>
                  )}
                </div>
              )}

              {envDetailOpen && envReport && (
                <div className="mt-3 rounded-2xl border border-black/[0.07] bg-[#fafafa] p-3.5">
                  <div className="mb-2 flex items-center justify-between text-[12px] font-medium text-[#141416]">
                    <span>
                      本机诊断结果（通过 {envReport.summary?.ok ?? 0} / 警告 {envReport.summary?.warn ?? 0} / 阻断{' '}
                      {envReport.summary?.fail ?? 0}）
                    </span>
                    <button
                      type="button"
                      onClick={() => setEnvDetailOpen(false)}
                      className="cursor-pointer text-[11px] text-[#71717a] hover:text-[#141416]"
                    >
                      收起
                    </button>
                  </div>
                  <div className="space-y-1.5">
                    {envReport.checks.map((c) => (
                      <div
                        key={c.name}
                        className="flex flex-wrap items-center justify-between gap-2 rounded-xl bg-white px-3 py-2 text-[11.5px]"
                      >
                        <div className="min-w-0 flex-1">
                          <span className="font-medium text-[#141416]">{c.label || c.name}</span>
                          <span className="ml-2 text-[#52525b]">{c.detail}</span>
                        </div>
                        <div className="flex shrink-0 items-center gap-2">
                          {c.repair_action === 'broll_paths' && (
                            <button
                              type="button"
                              disabled={envBusy !== null}
                              onClick={() => handleRepairEnv('broll_paths')}
                              className="cursor-pointer rounded-full border border-black/[0.12] px-2.5 py-0.5 text-[11px] font-medium text-[#161618] hover:bg-[#f2f2f4]"
                            >
                              修复路径
                            </button>
                          )}
                          {c.repair_action === 'whisper' && (
                            <button
                              type="button"
                              disabled={envBusy !== null}
                              onClick={() => handleRepairEnv('whisper')}
                              className="cursor-pointer rounded-full bg-[#161618] px-2.5 py-0.5 text-[11px] font-medium text-white hover:bg-[#2c2c30]"
                            >
                              修复模型
                            </button>
                          )}
                          <span
                            className={`rounded-full px-2 py-0.5 text-[10.5px] font-medium ${
                              c.status === 'ok'
                                ? 'bg-emerald-50 text-emerald-700'
                                : c.status === 'warn'
                                  ? 'bg-amber-50 text-amber-800'
                                  : 'bg-red-50 text-red-700'
                            }`}
                          >
                            {c.status === 'ok' ? '正常' : c.status === 'warn' ? '提醒' : '未就绪'}
                          </span>
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </section>

            {/* Lipsync Provider Selection Card */}
            <section className="xm-surface-card p-5">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-black/[0.06] pb-3">
                <div>
                  <h2 className="text-[14.5px] font-semibold text-[#141416]">人物对口型引擎（二选一，只需配所用那一家）</h2>
                  <p className="mt-0.5 text-[11.5px] text-[#71717a]">
                    切换后立即生效，下方 API 卡片会自动标注哪一家为「必配」、另一家为「可选备用」。
                  </p>
                </div>
                {switchingLipsync && <Loader2 className="size-4 animate-spin text-[#52525b]" />}
              </div>

              {cfg.onboarding?.migrated_from_runninghub && (
                <div className="mt-3 rounded-xl border border-emerald-200/80 bg-emerald-50/70 px-3.5 py-2 text-[12px] text-emerald-900">
                  检测到你从 V1.0 升级而来，已自动保留 <strong>RunningHub</strong> 对口型引擎，原密钥与工作流继续可用；如需更快出片也可随时切换为 WaveSpeedAI。
                </div>
              )}

              <div className="mt-3.5 grid grid-cols-1 gap-3 md:grid-cols-2">
                {(
                  cfg.lipsync_options || [
                    {
                      id: 'wavespeed' as const,
                      name: 'WaveSpeedAI（推荐 · 速度快）',
                      summary: '官方 Serverless LatentSync，几乎不用排队，支持支付宝充值。',
                      cost_hint: '约 ¥0.0725/出镜秒 · 短片约 ¥2.1–2.4 · 中片约 ¥3.5',
                    },
                    {
                      id: 'runninghub' as const,
                      name: 'RunningHub（低成本 / 老客户兼容）',
                      summary: '经典 ComfyUI 工作流，单条费用较低，高峰期可能需短暂排队。',
                      cost_hint: '约 ¥0.032/出镜秒 · 短片约 ¥0.8–1.1 · 中片约 ¥1.5',
                    },
                  ]
                ).map((opt) => {
                  const active = lipsyncProvider === opt.id
                  return (
                    <button
                      key={opt.id}
                      type="button"
                      disabled={switchingLipsync}
                      onClick={() => handleSwitchLipsync(opt.id)}
                      className={`flex cursor-pointer flex-col justify-between rounded-2xl border p-4 text-left transition ${
                        active
                          ? 'border-[#161618] bg-[#161618] text-white shadow-[0_6px_20px_-10px_rgba(0,0,0,0.35)]'
                          : 'border-black/[0.09] bg-[#fafafa] text-[#141416] hover:border-black/25 hover:bg-white'
                      }`}
                    >
                      <div>
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-[13.5px] font-semibold">{opt.name}</span>
                          <span
                            className={`rounded-full px-2 py-0.5 text-[10.5px] font-medium ${
                              active ? 'bg-white/15 text-white' : 'bg-black/[0.06] text-[#52525b]'
                            }`}
                          >
                            {active ? '当前生效' : '点击切换'}
                          </span>
                        </div>
                        <p className={`mt-1.5 text-[12px] leading-relaxed ${active ? 'text-white/80' : 'text-[#52525b]'}`}>
                          {opt.summary}
                        </p>
                      </div>
                      <div className={`mt-2.5 font-mono text-[11px] ${active ? 'text-white/70' : 'text-[#71717a]'}`}>
                        {opt.cost_hint}
                      </div>
                    </button>
                  )
                })}
              </div>
            </section>

            {/* Section 1: Novice-Friendly API Credentials with Verify-Before-Save */}
            <section className="xm-surface-card p-5">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-black/[0.06] pb-3.5">
                <div className="flex items-center gap-2">
                  <KeyRound className="size-4 text-[#161618]" />
                  <div>
                    <h2 className="text-[14.5px] font-semibold text-[#141416]">API 密钥配置（验证通过后再保存）</h2>
                    <p className="text-[11.5px] text-[#71717a]">
                      每次点击「验证并保存」会先在内存中免费核验密钥、模型与余额，验证失败绝不覆盖你原有的有效密钥。
                    </p>
                  </div>
                </div>
                <div className="inline-flex rounded-full border border-black/[0.08] bg-[#f4f4f6] p-0.5 text-[11.5px]">
                  <button
                    type="button"
                    onClick={() => setFocusPendingOnly(true)}
                    className={`cursor-pointer rounded-full px-3 py-1 font-medium transition ${
                      focusPendingOnly ? 'bg-[#161618] text-white' : 'text-[#52525b] hover:text-[#141416]'
                    }`}
                  >
                    聚焦待处理项
                  </button>
                  <button
                    type="button"
                    onClick={() => setFocusPendingOnly(false)}
                    className={`cursor-pointer rounded-full px-3 py-1 font-medium transition ${
                      !focusPendingOnly ? 'bg-[#161618] text-white' : 'text-[#52525b] hover:text-[#141416]'
                    }`}
                  >
                    全部 5 家服务
                  </button>
                </div>
              </div>

              {focusPendingOnly && orderedProviders.some((p) => p.configured && (liveResults[p.id] || p.status)?.ok) && (
                <div className="mt-3 flex flex-wrap items-center gap-2 rounded-xl border border-emerald-200/70 bg-emerald-50/70 px-3.5 py-2 text-[11.5px] text-emerald-800">
                  <CheckCircle2 className="size-3.5 shrink-0 text-emerald-600" />
                  <span>
                    已自动跳过验证通过的服务：
                    {orderedProviders
                      .filter((p) => p.configured && (liveResults[p.id] || p.status)?.ok)
                      .map((p) => p.name || p.id)
                      .join('、')}
                    （无需重复填写）
                  </span>
                </div>
              )}

              <div className="mt-4 space-y-3.5">
                {orderedProviders
                  .filter((p) => {
                    if (!focusPendingOnly) return true
                    const st = liveResults[p.id] || p.status
                    const isVerifiedOk = p.configured && Boolean(st?.ok)
                    if (isVerifiedOk) return false
                    return Boolean(p.required || !st?.ok && p.configured)
                  })
                  .map((p) => {
                  const live = liveResults[p.id]
                  const statusObj = live || p.status
                  const pill = statusPillInfo(p, live)
                  const draftVal = keyDrafts[p.id] || ''
                  const clientHint = detectClientKeyHint(p.id, draftVal, voiceId)
                  const guideOpen = Boolean(guideOpenMap[p.id])
                  const isBusy = verifyingId === p.id
                  const canForceSave =
                    Boolean(draftVal.trim()) &&
                    Boolean(live) &&
                    !live.ok &&
                    live.status_code === 'network_error'
                  const canRestoreBackup = Boolean(statusObj?.has_previous_backup)

                  return (
                    <div
                      key={p.id}
                      ref={(el) => {
                        providerCardRefs.current[p.id] = el
                      }}
                      className={`rounded-2xl border p-4 transition ${
                        highlightedProvider === p.id
                          ? 'border-[#161618] bg-amber-50/35 ring-2 ring-[#161618]/20'
                          : p.required
                            ? 'border-black/[0.09] bg-[#fafafa]'
                            : 'border-black/[0.06] bg-[#fcfcfd]'
                      }`}
                    >
                      {/* Top Header Row */}
                      <div className="flex flex-wrap items-start justify-between gap-2.5">
                        <div className="min-w-0">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="text-[14px] font-semibold text-[#141416]">{p.name || p.label}</span>
                            {p.requirement_badge && (
                              <span
                                className={`rounded-full px-2 py-0.5 text-[10.5px] font-medium ${
                                  p.required
                                    ? 'bg-[#161618] text-white'
                                    : 'bg-[#efeff2] text-[#52525b]'
                                }`}
                              >
                                {p.requirement_badge}
                              </span>
                            )}
                            <span className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10.5px] font-medium ${pill.cls}`}>
                              {pill.label}
                            </span>
                            {p.configured && p.masked && (
                              <span className="font-mono text-[11px] text-[#71717a]">{p.masked}</span>
                            )}
                          </div>
                          <p className="mt-1 text-[12px] text-[#52525b]">{p.role}</p>
                        </div>

                        <div className="flex flex-wrap items-center gap-1.5">
                          {p.console_url && (
                            <a
                              href={p.console_url}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="inline-flex h-7 items-center gap-1 rounded-full border border-black/[0.1] bg-white px-2.5 text-[11.5px] font-medium text-[#161618] hover:bg-[#f2f2f4]"
                            >
                              前往获取密钥
                              <ExternalLink className="size-3" />
                            </a>
                          )}
                          {p.billing_url && (
                            <a
                              href={p.billing_url}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="inline-flex h-7 items-center gap-1 rounded-full border border-black/[0.08] bg-white px-2.5 text-[11.5px] text-[#52525b] hover:bg-[#f2f2f4] hover:text-[#161618]"
                            >
                              去充值
                              <ExternalLink className="size-3" />
                            </a>
                          )}
                          <button
                            type="button"
                            onClick={() => setGuideOpenMap((prev) => ({ ...prev, [p.id]: !prev[p.id] }))}
                            className="inline-flex h-7 cursor-pointer items-center gap-1 rounded-full px-2.5 text-[11.5px] text-[#52525b] hover:bg-black/[0.05] hover:text-[#161618]"
                          >
                            获取指引
                            {guideOpen ? <ChevronUp className="size-3.5" /> : <ChevronDown className="size-3.5" />}
                          </button>
                        </div>
                      </div>

                      {/* Collapsible Novice Acquisition Guide */}
                      {guideOpen && (
                        <div className="mt-3 rounded-xl border border-black/[0.06] bg-white p-3.5 text-[12px]">
                          {p.click_steps && p.click_steps.length > 0 && (
                            <ol className="space-y-1 text-[#3f3f46]">
                              {p.click_steps.map((step, i) => (
                                <li key={i} className="flex gap-2">
                                  <span className="font-mono text-[11px] font-semibold text-[#71717a]">{i + 1}.</span>
                                  <span>{step}</span>
                                </li>
                              ))}
                            </ol>
                          )}
                          <div className="mt-2.5 space-y-1 border-t border-black/[0.05] pt-2 text-[11.5px]">
                            {p.copy_field && (
                              <div className="text-[#3f3f46]">
                                <span className="font-medium text-[#141416]">请复制：</span>
                                {p.copy_field}
                              </div>
                            )}
                            {p.not_this && (
                              <div className="text-red-700">
                                <span className="font-semibold">注意别填错：</span>
                                {p.not_this}
                              </div>
                            )}
                            {p.region_note && <div className="text-[#71717a]">{p.region_note}</div>}
                          </div>
                        </div>
                      )}

                      {/* Key Input + Eye Toggle + Verify & Save */}
                      <div className="mt-3 flex flex-wrap items-center gap-2">
                        <div className="relative flex min-w-[240px] flex-1 items-center">
                          <input
                            type={visibleKeys[p.id] ? 'text' : 'password'}
                            autoComplete="new-password"
                            value={draftVal}
                            onChange={(e) => setKeyDrafts((prev) => ({ ...prev, [p.id]: e.target.value }))}
                            placeholder={
                              p.configured
                                ? '已保存密钥；如需更换请粘贴新密钥并点「验证并保存」'
                                : p.placeholder || `粘贴 ${p.env_key}`
                            }
                            className="h-9 w-full rounded-xl border border-black/[0.1] bg-white pr-9 pl-3 font-mono text-[12px] outline-none focus:border-[#161618]"
                          />
                          <button
                            type="button"
                            aria-label={visibleKeys[p.id] ? '隐藏密钥' : '显示密钥'}
                            onClick={() => setVisibleKeys((prev) => ({ ...prev, [p.id]: !prev[p.id] }))}
                            className="absolute right-2.5 cursor-pointer text-[#71717a] hover:text-[#161618]"
                          >
                            {visibleKeys[p.id] ? <EyeOff className="size-3.5" /> : <Eye className="size-3.5" />}
                          </button>
                        </div>

                        <button
                          type="button"
                          disabled={isBusy || Boolean(clientHint) || (!p.configured && !draftVal.trim())}
                          onClick={() => handleVerifyAndSave(p.id)}
                          className={`flex h-9 shrink-0 cursor-pointer items-center gap-1.5 rounded-xl px-3.5 text-[12px] font-medium transition disabled:cursor-not-allowed disabled:opacity-45 ${
                            draftVal.trim() || !p.configured
                              ? 'bg-[#161618] text-white hover:bg-[#2c2c30]'
                              : 'border border-black/[0.12] bg-white text-[#161618] hover:bg-[#f2f2f4]'
                          }`}
                        >
                          {isBusy && <Loader2 className="size-3.5 animate-spin" />}
                          {draftVal.trim()
                            ? '验证并保存'
                            : p.configured
                              ? p.id === 'runninghub' || p.id === 'wavespeed' || p.id === 'deepseek'
                                ? '查余额与连通'
                                : '验证连通'
                              : '验证并保存'}
                        </button>

                        {p.configured &&
                          (confirmRemoveId === p.id ? (
                            <div className="flex items-center gap-1 rounded-xl border border-red-200 bg-red-50 px-2 py-1 text-[11px]">
                              <button
                                type="button"
                                disabled={removingId === p.id}
                                onClick={() => handleDeleteKey(p.id)}
                                className="cursor-pointer rounded-md bg-red-600 px-2 py-0.5 font-medium text-white hover:bg-red-700"
                              >
                                确认清空
                              </button>
                              <button
                                type="button"
                                onClick={() => setConfirmRemoveId(null)}
                                className="cursor-pointer px-1.5 text-[#52525b] hover:text-[#141416]"
                              >
                                取消
                              </button>
                            </div>
                          ) : (
                            <button
                              type="button"
                              title="清除本机保存的该项密钥"
                              onClick={() => setConfirmRemoveId(p.id)}
                              className="flex size-9 shrink-0 cursor-pointer items-center justify-center rounded-xl border border-black/[0.08] bg-white text-[#71717a] hover:border-red-200 hover:bg-red-50 hover:text-red-600"
                            >
                              <Trash2 className="size-3.5" />
                            </button>
                          ))}
                      </div>

                      {/* Atlas Cloud shortcut when user already has DeepSeek configured */}
                      {p.id === 'atlascloud' && !p.configured && p.can_switch_to_deepseek && (
                        <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-black/[0.07] bg-white px-3 py-2 text-[11.5px] text-[#3f3f46]">
                          <span>你已配置好 DeepSeek，无需额外申请 Atlas Cloud 即可直接写稿。</span>
                          <button
                            type="button"
                            disabled={savingStudio}
                            onClick={handleQuickUseDeepSeekWriter}
                            className="cursor-pointer rounded-full border border-black/[0.12] bg-[#fafafa] px-2.5 py-0.5 text-[11px] font-medium text-[#141416] hover:bg-[#f0f0f2]"
                          >
                            先用 DeepSeek 写稿（跳过此项）
                          </button>
                        </div>
                      )}

                      {/* MiniMax Voice ID inline selector & account voice list */}
                      {p.id === 'minimax' && (
                        <div className="mt-2.5 flex flex-wrap items-center gap-2 rounded-xl border border-black/[0.06] bg-white px-3 py-2 text-[12px]">
                          <span className="shrink-0 font-medium text-[#52525b]">当前配音音色 ID：</span>
                          <input
                            value={voiceId}
                            onChange={(e) => setVoiceId(e.target.value)}
                            placeholder="填入本账号克隆或系统 voice_id"
                            className="h-7 min-w-[180px] flex-1 rounded-lg border border-black/[0.1] bg-[#fafafa] px-2.5 font-mono text-[11.5px] outline-none focus:border-[#161618] focus:bg-white"
                          />
                          {minimaxVoices.length > 0 && (
                            <select
                              value={minimaxVoices.some((v) => v.voice_id === voiceId) ? voiceId : ''}
                              onChange={(e) => {
                                if (e.target.value) setVoiceId(e.target.value)
                              }}
                              className="h-7 max-w-[230px] rounded-lg border border-black/[0.1] bg-[#fafafa] px-2 text-[11.5px] text-[#141416] outline-none focus:border-[#161618]"
                            >
                              <option value="">从本账号已有音色选择…</option>
                              {minimaxVoices.map((v) => (
                                <option key={v.voice_id} value={v.voice_id}>
                                  [{v.category}] {v.name}
                                </option>
                              ))}
                            </select>
                          )}
                          {p.configured && voiceId.trim() && voiceId.trim() !== (cfg?.voice_id || '') && (
                            <button
                              type="button"
                              disabled={isBusy}
                              onClick={() => handleVerifyAndSave('minimax', { voiceOverride: voiceId.trim() })}
                              className="h-7 shrink-0 cursor-pointer rounded-lg bg-[#161618] px-2.5 text-[11px] font-medium text-white hover:bg-[#2c2c30] disabled:opacity-50"
                            >
                              核验并保存音色
                            </button>
                          )}
                        </div>
                      )}

                      {/* Instant Client-Side Mistake Warning */}
                      {clientHint && (
                        <div className="mt-2 flex items-start gap-1.5 rounded-xl bg-amber-50 px-3 py-2 text-[11.5px] text-amber-900">
                          <AlertCircle className="mt-0.5 size-3.5 shrink-0" />
                          <span>{clientHint}</span>
                        </div>
                      )}

                      {/* Env Shadow Warning */}
                      {p.env_shadow_warning && (
                        <div className="mt-2 text-[11px] text-[#71717a]">
                          注：检测到系统环境变量中存在另一份 {p.env_key}，工作台已优先使用此处保存的本机密钥。
                        </div>
                      )}

                      {/* Structured Live / Cached Verification Result */}
                      {statusObj && statusObj.status_code !== 'unconfigured' && (
                        <div
                          className={`mt-2.5 rounded-xl px-3 py-2 text-[11.5px] ${
                            statusObj.ok
                              ? 'bg-emerald-50 text-emerald-800'
                              : statusObj.status_code === 'unverified'
                                ? 'bg-amber-50 text-amber-900'
                                : 'bg-red-50 text-red-800'
                          }`}
                        >
                          <div className="flex items-start gap-1.5">
                            {statusObj.ok ? (
                              <CheckCircle2 className="mt-0.5 size-3.5 shrink-0" />
                            ) : statusObj.status_code === 'unverified' ? (
                              <AlertCircle className="mt-0.5 size-3.5 shrink-0" />
                            ) : (
                              <XCircle className="mt-0.5 size-3.5 shrink-0" />
                            )}
                            <div className="min-w-0 flex-1 space-y-0.5">
                              <div className="font-medium">{statusObj.message}</div>
                              {statusObj.next_step && (
                                <div className="opacity-85">下一步建议：{statusObj.next_step}</div>
                              )}
                              {live?.previous_preserved && (
                                <div className="text-[11px] font-medium">已保护你原本有效的密钥，未被覆盖。</div>
                              )}
                            </div>
                            <div className="flex shrink-0 flex-wrap items-center gap-1.5">
                              {canForceSave && (
                                <button
                                  type="button"
                                  disabled={isBusy}
                                  onClick={() => handleVerifyAndSave(p.id, { forceSaveUnverified: true })}
                                  className="cursor-pointer rounded-full border border-red-300 bg-white px-2.5 py-0.5 text-[11px] font-medium text-red-700 hover:bg-red-50"
                                >
                                  先保存稍后再验
                                </button>
                              )}
                              {canRestoreBackup && (
                                <button
                                  type="button"
                                  disabled={restoringId === p.id}
                                  onClick={() => handleRestoreKey(p.id)}
                                  className="cursor-pointer rounded-full border border-amber-300 bg-white px-2.5 py-0.5 text-[11px] font-medium text-amber-800 hover:bg-amber-50"
                                >
                                  {restoringId === p.id ? '恢复中…' : '恢复原有效密钥'}
                                </button>
                              )}
                            </div>
                          </div>
                        </div>
                      )}
                    </div>
                  )
                })}
              </div>
            </section>

            {/* Section 2: Script Writer Model & General Preferences */}
            <section className="xm-surface-card p-5">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-black/[0.06] pb-3.5">
                <div className="flex items-center gap-2">
                  <Sparkles className="size-4 text-[#161618]" />
                  <h2 className="text-[14.5px] font-semibold text-[#141416]">写稿模型与生产设置</h2>
                </div>
                <button
                  type="button"
                  disabled={savingStudio}
                  onClick={handleSaveStudio}
                  className="flex h-8 cursor-pointer items-center gap-1.5 rounded-full bg-[#161618] px-4 text-[12px] font-medium text-white hover:bg-[#2c2c30] disabled:opacity-50"
                >
                  {savingStudio ? <Loader2 className="size-3.5 animate-spin" /> : <Save className="size-3.5" />}
                  保存设置
                </button>
              </div>

              <div className="mt-4 space-y-5">
                <div>
                  <label className="mb-2 block text-[12px] font-medium text-[#52525b]">
                    默认口播写稿 / 全文改稿模型（选 DeepSeek 时可不配 Atlas Cloud）
                  </label>
                  <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                    {cfg.writer_presets.map((preset) => {
                      const active = writerProvider === preset.provider && writerModel === preset.model
                      return (
                        <button
                          key={preset.id}
                          type="button"
                          onClick={() => {
                            setWriterProvider(preset.provider)
                            setWriterModel(preset.model)
                          }}
                          className={`flex cursor-pointer items-center justify-between rounded-xl border px-3.5 py-2.5 text-left transition ${
                            active
                              ? 'border-[#161618] bg-[#161618] text-white'
                              : 'border-black/[0.09] bg-white text-[#27272a] hover:border-black/25'
                          }`}
                        >
                          <div className="min-w-0">
                            <div className="truncate text-[12.5px] font-medium">{preset.label}</div>
                            <div className={`mt-0.5 font-mono text-[10.5px] ${active ? 'text-white/70' : 'text-[#8a8a92]'}`}>
                              {preset.provider} : {preset.model}
                            </div>
                          </div>
                        </button>
                      )
                    })}
                  </div>
                </div>

                {/* Widened Export Directory layout (UX-09) + Range Hints (UX-10) */}
                <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-6">
                  <div className="sm:col-span-2 lg:col-span-3">
                    <label className="mb-1 block text-[12px] font-medium text-[#52525b]">审后导出目录</label>
                    <input
                      value={exportDir}
                      onChange={(e) => setExportDir(e.target.value)}
                      className="h-9 w-full rounded-xl border border-black/[0.1] bg-[#fafafa] px-3 font-mono text-[12px] outline-none focus:border-[#161618] focus:bg-white"
                    />
                  </div>
                  <div className="lg:col-span-2">
                    <label className="mb-1 block text-[12px] font-medium text-[#52525b]">单条成本上限（¥1–¥50）</label>
                    <input
                      type="number"
                      step={0.5}
                      min={1}
                      max={50}
                      value={singleCap}
                      onChange={(e) => setSingleCap(Number(e.target.value))}
                      className="h-9 w-full rounded-xl border border-black/[0.1] bg-[#fafafa] px-3 font-mono text-[12.5px] outline-none focus:border-[#161618] focus:bg-white"
                    />
                  </div>
                  <div className="lg:col-span-1">
                    <label className="mb-1 block text-[12px] font-medium text-[#52525b]">并发数（1–4）</label>
                    <input
                      type="number"
                      min={1}
                      max={4}
                      value={maxConc}
                      onChange={(e) => setMaxConc(Number(e.target.value))}
                      className="h-9 w-full rounded-xl border border-black/[0.1] bg-[#fafafa] px-3 font-mono text-[12.5px] outline-none focus:border-[#161618] focus:bg-white"
                    />
                  </div>
                </div>

                {cfg.data_dir && (
                  <div className="rounded-xl border border-black/[0.06] bg-[#fafafa] px-3.5 py-2 text-[11.5px] text-[#71717a]">
                    客户数据目录（更新与回滚均不会覆盖）：<span className="font-mono text-[#3f3f46]">{cfg.data_dir}</span>
                  </div>
                )}
              </div>
            </section>

            {/* Section 3: Bottom Disclaimer & Global Packaging Defaults */}
            <section className="xm-surface-card p-5">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-black/[0.06] pb-3">
                <div className="flex items-center gap-2">
                  <Sliders className="size-4 text-[#161618]" />
                  <h2 className="text-[14.5px] font-semibold text-[#141416]">底部 AI 声明与默认成片参数</h2>
                </div>
                <button
                  type="button"
                  disabled={savingDisc}
                  onClick={handleSaveDisclaimer}
                  className="flex h-8 cursor-pointer items-center gap-1.5 rounded-full bg-[#161618] px-4 text-[12px] font-medium text-white hover:bg-[#2c2c30] disabled:opacity-50"
                >
                  {savingDisc ? <Loader2 className="size-3.5 animate-spin" /> : <Save className="size-3.5" />}
                  保存底部声明
                </button>
              </div>

              <div className="mt-4 rounded-2xl border border-black/[0.07] bg-[#fafafa] p-4">
                <div className="flex items-center justify-between gap-3">
                  <div>
                    <div className="text-[13px] font-semibold text-[#141416]">视频底部 AI 标注 / 免责声明小字</div>
                    <p className="mt-0.5 text-[11.5px] text-[#71717a]">
                      最多 3 行，支持自定义内容；关闭后新出片底部将彻底不显示小字（成片页也可对单条 ¥0 切换）。
                    </p>
                  </div>
                  <button
                    type="button"
                    onClick={() => setDiscEnabled((v) => !v)}
                    className={`flex h-8 shrink-0 cursor-pointer items-center gap-1.5 rounded-full px-3.5 text-[12px] font-medium transition ${
                      discEnabled
                        ? 'bg-[#161618] text-white'
                        : 'border border-black/[0.12] bg-white text-[#52525b] hover:text-[#161618]'
                    }`}
                  >
                    {discEnabled ? '已开启显示' : '已关闭（不显示）'}
                  </button>
                </div>

                <textarea
                  rows={3}
                  disabled={!discEnabled}
                  value={discText}
                  onChange={(e) => setDiscText(e.target.value)}
                  placeholder={'每行一条（最多 3 行），例如：\n本内容为个人经验分享 不构成录取承诺\n具体政策以各院校官方通知为准'}
                  className="mt-3 w-full resize-none rounded-xl border border-black/[0.1] bg-white p-3 text-[12.5px] leading-relaxed text-[#141416] outline-none focus:border-[#161618] disabled:bg-[#f2f2f4] disabled:text-[#9c9ca5]"
                />
              </div>

              <div className="mt-3.5 grid grid-cols-1 gap-3 text-[12.5px] sm:grid-cols-2">
                <div className="rounded-xl border border-black/[0.06] bg-[#fafafa] px-4 py-3">
                  <div className="text-[11.5px] text-[#71717a]">默认字幕样式</div>
                  <div className="mt-1 font-mono font-medium text-[#161618]">
                    {cfg.subtitle_style.font === 'bold'
                      ? '黑体粗'
                      : cfg.subtitle_style.font === 'songti_regular'
                        ? '宋体常规'
                        : '宋体粗'}{' '}
                    · {cfg.subtitle_style.font_size}px · Y = {cfg.subtitle_style.center_y}
                  </div>
                  <div className="mt-1 text-[11px] text-[#8a8a92]">可在任意成片预览页点「字幕/声明」实时拖动并存为默认</div>
                </div>
                <div className="rounded-xl border border-black/[0.06] bg-[#fafafa] px-4 py-3">
                  <div className="text-[11.5px] text-[#71717a]">默认人声与 BGM 混音</div>
                  <div className="mt-1 font-mono font-medium text-[#161618]">
                    人声 {cfg.audio_mix.voice_gain_db >= 0 ? '+' : ''}
                    {cfg.audio_mix.voice_gain_db.toFixed(1)} dB · BGM{' '}
                    {cfg.audio_mix.bgm_muted ? '静音' : `${cfg.audio_mix.bgm_gain_db.toFixed(1)} dB`}
                  </div>
                  <div className="mt-1 text-[11px] text-[#8a8a92]">可在任意成片预览页点「音量」边试听边存为默认</div>
                </div>
              </div>
            </section>
          </div>
        )}
      </div>
    </div>
  )
}
