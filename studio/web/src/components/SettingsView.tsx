import { useEffect, useState } from 'react'
import { CheckCircle2, KeyRound, Loader2, RefreshCw, Save, ShieldCheck, Sliders, Sparkles, XCircle } from 'lucide-react'
import { api } from '../api'
import type { StudioConfigOverview } from '../types'

export function SettingsView() {
  const [cfg, setCfg] = useState<StudioConfigOverview | null>(null)
  const [loading, setLoading] = useState(true)
  const [keyDrafts, setKeyDrafts] = useState<Record<string, string>>({})
  const [savingKeys, setSavingKeys] = useState(false)
  const [testingId, setTestingId] = useState<string | null>(null)
  const [testResults, setTestResults] = useState<Record<string, { ok: boolean; message: string }>>({})

  const [writerProvider, setWriterProvider] = useState('atlascloud')
  const [writerModel, setWriterModel] = useState('google/gemini-3.7-flash')
  const [exportDir, setExportDir] = useState('~/Desktop')
  const [singleCap, setSingleCap] = useState(3.0)
  const [maxConc, setMaxConc] = useState(2)
  const [savingStudio, setSavingStudio] = useState(false)
  const [toast, setToast] = useState<string | null>(null)

  const flash = (msg: string) => {
    setToast(msg)
    setTimeout(() => setToast(null), 3500)
  }

  const loadConfig = async () => {
    setLoading(true)
    try {
      const data = await api.getConfigOverview()
      setCfg(data)
      setWriterProvider(data.models?.script_writer?.provider || 'atlascloud')
      setWriterModel(data.models?.script_writer?.model || 'google/gemini-3.7-flash')
      setExportDir(data.export_dir || '~/Desktop')
      setSingleCap(Number(data.budgets?.single_video_cap_cny ?? 3.0))
      setMaxConc(Number(data.concurrency?.max_concurrent_jobs ?? 2))
    } catch {
      flash('读取配置失败，请检查后端服务状态')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    loadConfig()
  }, [])

  const handleTestProvider = async (pid: string) => {
    setTestingId(pid)
    try {
      const res = await api.testApiProvider(pid)
      setTestResults((prev) => ({ ...prev, [pid]: { ok: res.ok, message: res.message } }))
    } catch (e) {
      setTestResults((prev) => ({
        ...prev,
        [pid]: { ok: false, message: e instanceof Error ? e.message : '检测失败' },
      }))
    } finally {
      setTestingId(null)
    }
  }

  const handleSaveKeys = async () => {
    const nonEmpty: Record<string, string> = {}
    for (const [k, v] of Object.entries(keyDrafts)) {
      if (v.trim()) nonEmpty[k] = v.trim()
    }
    if (Object.keys(nonEmpty).length === 0) {
      flash('未输入新的 API Key（留空将保持原密钥不变）')
      return
    }
    setSavingKeys(true)
    try {
      const res = await api.updateApiKeys(nonEmpty)
      setCfg(res.overview)
      setKeyDrafts({})
      flash(`已安全更新 ${res.updated.length} 项 API 密钥（仅保存在本机 ~/.config，不入库）`)
    } catch (e) {
      flash(e instanceof Error ? e.message : '保存密钥失败')
    } finally {
      setSavingKeys(false)
    }
  }

  const handleSaveStudio = async () => {
    setSavingStudio(true)
    try {
      const res = await api.updateStudioConfig({
        writer_provider: writerProvider,
        writer_model: writerModel,
        export_dir: exportDir,
        single_video_cap_cny: singleCap,
        max_concurrent_jobs: maxConc,
      })
      setCfg(res.overview)
      flash('工作台模型与偏好设置已保存生效')
    } catch (e) {
      flash(e instanceof Error ? e.message : '保存设置失败')
    } finally {
      setSavingStudio(false)
    }
  }

  return (
    <div className="flex h-full flex-col">
      <header className="flex shrink-0 items-center justify-between border-b border-black/[0.06] bg-white/85 px-6 py-3.5 backdrop-blur-md">
        <div className="flex items-center gap-2.5">
          <h1 className="text-[16px] font-semibold tracking-[-0.02em] text-[#141416]">设置与 API 配置</h1>
          <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2.5 py-0.5 text-[11px] font-medium text-emerald-700">
            <ShieldCheck className="size-3" />
            密钥仅存本机 · 掩码保护
          </span>
        </div>
        <button
          type="button"
          onClick={loadConfig}
          className="flex h-8 cursor-pointer items-center gap-1.5 rounded-full border border-black/[0.1] bg-white px-3 text-[12px] text-[#3f3f46] hover:bg-[#f4f4f6]"
        >
          <RefreshCw className="size-3.5" />
          刷新状态
        </button>
      </header>

      {toast && (
        <div className="mx-6 mt-3 rounded-xl bg-[#161618] px-4 py-2 text-[12.5px] text-white">{toast}</div>
      )}

      <div className="flex-1 overflow-y-auto px-6 py-6">
        {loading || !cfg ? (
          <div className="flex items-center justify-center py-24 text-[13px] text-[#9c9ca5]">
            <Loader2 className="mr-2 size-4 animate-spin" />
            正在读取配置…
          </div>
        ) : (
          <div className="mx-auto max-w-[920px] space-y-6">
            {/* Section 1: API Credentials & Connectivity / Balance */}
            <section className="xm-surface-card p-5">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-black/[0.06] pb-3.5">
                <div className="flex items-center gap-2">
                  <KeyRound className="size-4 text-[#161618]" />
                  <h2 className="text-[14.5px] font-semibold text-[#141416]">API 密钥与余额检测</h2>
                </div>
                <button
                  type="button"
                  disabled={savingKeys}
                  onClick={handleSaveKeys}
                  className="flex h-8 cursor-pointer items-center gap-1.5 rounded-full bg-[#161618] px-4 text-[12px] font-medium text-white hover:bg-[#2c2c30] disabled:opacity-50"
                >
                  {savingKeys ? <Loader2 className="size-3.5 animate-spin" /> : <Save className="size-3.5" />}
                  保存修改的密钥
                </button>
              </div>

              <div className="mt-4 grid grid-cols-1 gap-3.5 md:grid-cols-2">
                {cfg.providers.map((p) => {
                  const tr = testResults[p.id]
                  return (
                    <div
                      key={p.id}
                      className="flex flex-col justify-between rounded-2xl border border-black/[0.07] bg-[#fafafa] p-4"
                    >
                      <div>
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-[13.5px] font-semibold text-[#141416]">{p.label}</span>
                          <span
                            className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 font-mono text-[10.5px] font-medium ${
                              p.configured ? 'bg-emerald-50 text-emerald-700' : 'bg-amber-50 text-amber-700'
                            }`}
                          >
                            {p.configured ? `已配置 ${p.masked}` : '未配置'}
                          </span>
                        </div>
                        <p className="mt-1 text-[11.5px] text-[#71717a]">{p.role}</p>

                        <div className="mt-3 flex items-center gap-2">
                          <input
                            type="password"
                            autoComplete="new-password"
                            value={keyDrafts[p.id] || ''}
                            onChange={(e) => setKeyDrafts((prev) => ({ ...prev, [p.id]: e.target.value }))}
                            placeholder={p.configured ? '留空保持原密钥，输入新值即覆盖' : `输入 ${p.env_key}`}
                            className="h-8 flex-1 rounded-lg border border-black/[0.1] bg-white px-2.5 font-mono text-[12px] outline-none focus:border-[#161618]"
                          />
                          <button
                            type="button"
                            disabled={testingId === p.id}
                            onClick={() => handleTestProvider(p.id)}
                            className="flex h-8 shrink-0 cursor-pointer items-center gap-1 rounded-lg border border-black/[0.1] bg-white px-2.5 text-[11.5px] font-medium text-[#161618] hover:bg-[#f2f2f4] disabled:opacity-50"
                          >
                            {testingId === p.id ? <Loader2 className="size-3 animate-spin" /> : null}
                            {p.id === 'runninghub' ? '查余额' : '测连通'}
                          </button>
                        </div>
                      </div>

                      {tr && (
                        <div
                          className={`mt-2.5 flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-[11.5px] ${
                            tr.ok ? 'bg-emerald-50 text-emerald-700' : 'bg-red-50 text-red-700'
                          }`}
                        >
                          {tr.ok ? <CheckCircle2 className="size-3.5 shrink-0" /> : <XCircle className="size-3.5 shrink-0" />}
                          <span className="truncate">{tr.message}</span>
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
                  <label className="mb-2 block text-[12px] font-medium text-[#52525b]">默认口播写稿 / 全文改稿模型</label>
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

                <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
                  <div>
                    <label className="mb-1 block text-[12px] font-medium text-[#52525b]">审后导出目录</label>
                    <input
                      value={exportDir}
                      onChange={(e) => setExportDir(e.target.value)}
                      className="h-9 w-full rounded-xl border border-black/[0.1] bg-[#fafafa] px-3 font-mono text-[12.5px] outline-none focus:border-[#161618] focus:bg-white"
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-[12px] font-medium text-[#52525b]">单条成本上限（元）</label>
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
                  <div>
                    <label className="mb-1 block text-[12px] font-medium text-[#52525b]">云端并发出片数（1–4）</label>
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
              </div>
            </section>

            {/* Section 3: Current Global Subtitle & Audio Mix Defaults Summary */}
            <section className="xm-surface-card p-5">
              <div className="flex items-center gap-2 border-b border-black/[0.06] pb-3">
                <Sliders className="size-4 text-[#161618]" />
                <h2 className="text-[14.5px] font-semibold text-[#141416]">当前全局默认成片参数</h2>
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
                  <div className="mt-1 text-[11px] text-[#8a8a92]">可在任意成片预览页点「字幕」实时拖动并存为默认</div>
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
