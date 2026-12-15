import { useEffect, useRef, useState } from 'react'
import { AlertCircle, Film, Image as ImageIcon, Loader2, Play, RefreshCw, Search, Upload, X } from 'lucide-react'
import { AnimatePresence, motion } from 'motion/react'
import { api } from '../api'
import type { BrollCategory, BrollItem } from '../types'

export function BrollLibraryView() {
  const [kind, setKind] = useState<'all' | 'video' | 'photo'>('all')
  const [category, setCategory] = useState<string>('all')
  const [q, setQ] = useState('')
  const [items, setItems] = useState<BrollItem[]>([])
  const [categories, setCategories] = useState<BrollCategory[]>([])
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [uploading, setUploading] = useState(false)
  const [msg, setMsg] = useState<string | null>(null)
  const [previewItem, setPreviewItem] = useState<BrollItem | null>(null)
  const fileRef = useRef<HTMLInputElement>(null)

  const load = () => {
    setLoading(true)
    setLoadError(null)
    api
      .listBroll(kind, q, category)
      .then((r) => {
        setItems(r.items || [])
        setCategories(r.categories || [])
      })
      .catch((e) => {
        setLoadError(e instanceof Error ? e.message : '加载素材库失败，请检查后端服务是否正常')
      })
      .finally(() => setLoading(false))
  }

  useEffect(load, [kind, q, category])

  useEffect(() => {
    if (!previewItem) return
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setPreviewItem(null)
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [previewItem])

  const totalAcrossCats = categories.reduce((sum, c) => sum + c.count, 0)
  const hasActiveFilter = kind !== 'all' || category !== 'all' || q.trim().length > 0

  const handleUpload = async (file: File) => {
    setUploading(true)
    setMsg(null)
    try {
      const res = await api.visionIngestBroll(file)
      setMsg(
        res.approved
          ? `已入库：${(res.qc?.description as string) || file.name}`
          : `已拦截：${(res.qc?.reject_reason as string) || '不合规范'}`
      )
      load()
    } catch (e) {
      setMsg(e instanceof Error ? e.message : '入库失败')
    } finally {
      setUploading(false)
    }
  }

  return (
    <div className="flex h-full flex-col">
      {/* Top Bar: Type Filter + Search + Upload */}
      <header className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-black/[0.06] bg-white/85 px-6 py-3.5 backdrop-blur-md">
        <div className="flex items-center gap-3">
          <h1 className="text-[16px] font-semibold tracking-[-0.02em] text-[#141416]">素材库</h1>
          <div className="flex items-center gap-1 rounded-full bg-[#efeff2] p-0.5">
            {(
              [
                { id: 'all', label: '全部' },
                { id: 'video', label: '实拍视频' },
                { id: 'photo', label: '高校实拍图' },
              ] as const
            ).map((opt) => (
              <button
                key={opt.id}
                type="button"
                onClick={() => {
                  setKind(opt.id)
                  setCategory('all')
                }}
                className={`cursor-pointer rounded-full px-3 py-1 text-[12px] font-medium transition ${
                  kind === opt.id ? 'bg-white text-[#161618] shadow-xs' : 'text-[#62626a] hover:text-[#161618]'
                }`}
              >
                {opt.label}
              </button>
            ))}
          </div>
          <span className="font-mono text-[12px] text-[#71717a]">{items.length} 条</span>
        </div>

        <div className="flex items-center gap-2">
          <div className="relative">
            <Search className="pointer-events-none absolute top-2.5 left-3 size-3.5 text-[#9c9ca5]" />
            <input
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder="搜索标签 / 学校 / 场景..."
              className="h-9 w-56 rounded-full border border-black/[0.1] bg-white pr-8 pl-8.5 text-[12.5px] outline-none focus:border-[#161618]"
            />
            {q && (
              <button
                type="button"
                aria-label="清空搜索词"
                onClick={() => setQ('')}
                className="absolute top-2 right-2.5 flex size-5 cursor-pointer items-center justify-center rounded-full text-[#9c9ca5] hover:bg-black/[0.06] hover:text-[#141416]"
              >
                <X className="size-3" />
              </button>
            )}
          </div>
          <input
            ref={fileRef}
            type="file"
            accept="video/*,image/*"
            className="hidden"
            onChange={(e) => {
              const f = e.target.files?.[0]
              if (f) handleUpload(f)
              e.target.value = ''
            }}
          />
          <button
            type="button"
            disabled={uploading}
            title="上传本地 .mp4/.mov 实拍视频或 .jpg/.png 高校实拍图，自动 AI 质检打标入库"
            onClick={() => fileRef.current?.click()}
            className="flex h-9 cursor-pointer items-center gap-1.5 rounded-full bg-[#161618] px-4 text-[12.5px] font-medium text-white shadow-[0_2px_8px_-2px_rgba(0,0,0,0.22)] transition hover:bg-[#2c2c30] disabled:opacity-50"
          >
            {uploading ? <Loader2 className="size-3.5 animate-spin" /> : <Upload className="size-3.5" />}
            上传入库
          </button>
        </div>
      </header>

      {/* Secondary Row: Scene Category Filter Strip */}
      <div className="flex shrink-0 items-center gap-1.5 overflow-x-auto border-b border-black/[0.05] bg-white/60 px-6 py-2.5">
        <button
          type="button"
          onClick={() => setCategory('all')}
          className={`flex shrink-0 cursor-pointer items-center gap-1.5 rounded-full border px-3 py-1 text-[12px] font-medium transition ${
            category === 'all'
              ? 'border-[#161618] bg-[#161618] text-white'
              : 'border-black/[0.08] bg-white text-[#52525b] hover:border-black/25 hover:text-[#161618]'
          }`}
        >
          <span>全部场景</span>
          <span className={`font-mono text-[11px] ${category === 'all' ? 'text-white/75' : 'text-[#9c9ca5]'}`}>
            {totalAcrossCats}
          </span>
        </button>
        {categories.map((cat) => (
          <button
            key={cat.name}
            type="button"
            onClick={() => setCategory(cat.name)}
            className={`flex shrink-0 cursor-pointer items-center gap-1.5 rounded-full border px-3 py-1 text-[12px] font-medium transition ${
              category === cat.name
                ? 'border-[#161618] bg-[#161618] text-white'
                : 'border-black/[0.08] bg-white text-[#52525b] hover:border-black/25 hover:text-[#161618]'
            }`}
          >
            <span>{cat.name}</span>
            <span className={`font-mono text-[11px] ${category === cat.name ? 'text-white/75' : 'text-[#9c9ca5]'}`}>
              {cat.count}
            </span>
          </button>
        ))}
      </div>

      {msg && (
        <div className="mx-6 mt-3 flex items-center justify-between rounded-xl bg-[#161618] px-4 py-2 text-[12.5px] text-white">
          <span>{msg}</span>
          <button type="button" onClick={() => setMsg(null)} className="text-white/65 hover:text-white">
            <X className="size-3.5" />
          </button>
        </div>
      )}

      {/* Uniform Responsive Grid */}
      <div className="flex-1 overflow-y-auto px-6 py-5">
        {loading && items.length === 0 ? (
          <div className="flex items-center justify-center py-24 text-[13px] text-[#9c9ca5]">
            <Loader2 className="mr-2 size-4 animate-spin" />
            正在加载素材库…
          </div>
        ) : loadError ? (
          <div className="xm-surface-card mx-auto flex max-w-[460px] flex-col items-center justify-center px-6 py-16 text-center">
            <AlertCircle className="size-8 text-red-500" />
            <div className="mt-3 text-[14px] font-semibold text-[#161618]">加载素材库失败</div>
            <p className="mt-1 text-[12.5px] text-[#71717a]">{loadError}</p>
            <button
              type="button"
              onClick={load}
              className="mt-4 flex h-8 cursor-pointer items-center gap-1.5 rounded-full bg-[#161618] px-4 text-[12px] font-medium text-white hover:bg-[#2c2c30]"
            >
              <RefreshCw className="size-3.5" />
              重试加载
            </button>
          </div>
        ) : items.length === 0 ? (
          <div className="xm-surface-card mx-auto flex max-w-[480px] flex-col items-center justify-center px-6 py-16 text-center">
            <ImageIcon className="size-8 text-[#a1a1aa]" />
            <div className="mt-3 text-[14px] font-semibold text-[#161618]">
              {hasActiveFilter ? '当前筛选下暂无匹配素材' : '素材库还没有空镜素材'}
            </div>
            <p className="mt-1 text-[12.5px] leading-relaxed text-[#71717a]">
              {hasActiveFilter
                ? '可以切换场景分类或清空搜索词重新查看全部素材'
                : '请先导入交付方提供的授权素材包（含空镜与数字人底片），或点击右上角「上传入库」添加实拍视频 / 图片'}
            </p>
            <div className="mt-4 flex items-center gap-2">
              {hasActiveFilter ? (
                <button
                  type="button"
                  onClick={() => {
                    setKind('all')
                    setCategory('all')
                    setQ('')
                  }}
                  className="flex h-8 cursor-pointer items-center rounded-full bg-[#161618] px-4 text-[12px] font-medium text-white hover:bg-[#2c2c30]"
                >
                  清空筛选
                </button>
              ) : (
                <button
                  type="button"
                  disabled={uploading}
                  onClick={() => fileRef.current?.click()}
                  className="flex h-8 cursor-pointer items-center gap-1.5 rounded-full bg-[#161618] px-4 text-[12px] font-medium text-white hover:bg-[#2c2c30]"
                >
                  <Upload className="size-3.5" />
                  上传第一条素材
                </button>
              )}
            </div>
          </div>
        ) : (
          <div className="mx-auto grid max-w-[1280px] grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5">
            {items.map((item) => (
              <button
                key={item.id}
                type="button"
                onClick={() => setPreviewItem(item)}
                className="xm-card-outer group cursor-pointer text-left transition hover:-translate-y-0.5"
              >
                <div className="xm-card-inner overflow-hidden">
                  <div className="relative aspect-[4/5] bg-[#efeff2]">
                    <img
                      src={item.thumb_url}
                      loading="lazy"
                      alt={item.description || item.id}
                      className="h-full w-full object-cover transition duration-300 group-hover:scale-[1.03]"
                    />
                    <span className="absolute top-2 left-2 inline-flex items-center gap-1 rounded-full bg-black/72 px-2 py-0.5 text-[10px] font-medium text-white backdrop-blur-sm">
                      {item.type === 'video' ? <Film className="size-2.5" /> : <ImageIcon className="size-2.5" />}
                      {item.type === 'video' ? `视频${item.duration_sec ? ` ${Math.round(item.duration_sec)}s` : ''}` : '实拍图'}
                    </span>
                    {item.type === 'video' && (
                      <span className="absolute right-2 bottom-2 flex size-7 items-center justify-center rounded-full bg-black/65 text-white opacity-90 transition group-hover:scale-110">
                        <Play className="size-3.5 fill-current" />
                      </span>
                    )}
                    {item.school && (
                      <span className="absolute bottom-2 left-2 max-w-[75%] truncate rounded-md bg-black/65 px-2 py-0.5 text-[10.5px] font-medium text-white backdrop-blur-sm">
                        {item.school}
                      </span>
                    )}
                  </div>
                  <div className="p-3">
                    <div className="line-clamp-1 text-[12.5px] font-semibold text-[#141416]">
                      {item.description || item.id}
                    </div>
                    <div className="mt-1.5 flex flex-wrap items-center gap-1">
                      {item.category && (
                        <span className="rounded-md bg-[#161618]/6 px-1.5 py-0.5 text-[10px] font-medium text-[#3f3f46]">
                          {item.category}
                        </span>
                      )}
                      {item.tags.slice(0, 2).map((t) => (
                        <span key={t} className="rounded-md bg-[#f2f2f4] px-1.5 py-0.5 text-[10px] text-[#71717a]">
                          {t}
                        </span>
                      ))}
                    </div>
                  </div>
                </div>
              </button>
            ))}
          </div>
        )}
      </div>

      {/* High-Res Asset Preview Lightbox */}
      <AnimatePresence>
        {previewItem && (
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            onClick={() => setPreviewItem(null)}
            className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-6 backdrop-blur-sm"
          >
            <motion.div
              initial={{ opacity: 0, scale: 0.96, y: 8 }}
              animate={{ opacity: 1, scale: 1, y: 0 }}
              exit={{ opacity: 0, scale: 0.96, y: 8 }}
              onClick={(e) => e.stopPropagation()}
              className="flex max-h-[88vh] w-full max-w-[760px] flex-col overflow-hidden rounded-[22px] bg-white shadow-2xl"
            >
              <div className="flex items-center justify-between border-b border-black/[0.06] px-5 py-3.5">
                <div className="min-w-0">
                  <div className="truncate text-[14px] font-semibold text-[#141416]">
                    {previewItem.description || previewItem.id}
                  </div>
                  <div className="mt-0.5 flex items-center gap-2 text-[11.5px] text-[#71717a]">
                    <span>{previewItem.category}</span>
                    {previewItem.school && (
                      <>
                        <span>·</span>
                        <span>{previewItem.school}</span>
                      </>
                    )}
                    {previewItem.resolution && (
                      <>
                        <span>·</span>
                        <span className="font-mono">{previewItem.resolution}</span>
                      </>
                    )}
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => setPreviewItem(null)}
                  className="flex size-8 cursor-pointer items-center justify-center rounded-full text-[#71717a] hover:bg-[#f2f2f4] hover:text-[#141416]"
                >
                  <X className="size-4" />
                </button>
              </div>
              <div className="flex min-h-[320px] flex-1 items-center justify-center bg-[#111113] p-4">
                {previewItem.type === 'video' && previewItem.media_url ? (
                  <video
                    src={previewItem.media_url}
                    poster={previewItem.thumb_url}
                    controls
                    autoPlay
                    loop
                    className="max-h-[58vh] max-w-full rounded-xl"
                  />
                ) : (
                  <img
                    src={previewItem.media_url || previewItem.thumb_url}
                    alt={previewItem.description}
                    className="max-h-[58vh] max-w-full rounded-xl object-contain"
                  />
                )}
              </div>
              <div className="flex flex-wrap items-center gap-1.5 border-t border-black/[0.06] bg-[#fafafa] px-5 py-3">
                {previewItem.tags.map((t) => (
                  <span key={t} className="rounded-full border border-black/[0.08] bg-white px-2.5 py-0.5 text-[11px] text-[#3f3f46]">
                    #{t}
                  </span>
                ))}
              </div>
            </motion.div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  )
}
