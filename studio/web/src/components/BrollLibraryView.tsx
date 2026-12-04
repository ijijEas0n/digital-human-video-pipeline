import { useEffect, useRef, useState } from 'react'
import { Loader2, Search, Upload } from 'lucide-react'
import { api } from '../api'
import type { BrollItem } from '../types'

export function BrollLibraryView() {
  const [kind, setKind] = useState<'all' | 'video' | 'photo'>('all')
  const [q, setQ] = useState('')
  const [items, setItems] = useState<BrollItem[]>([])
  const [uploading, setUploading] = useState(false)
  const [msg, setMsg] = useState<string | null>(null)
  const fileRef = useRef<HTMLInputElement>(null)

  const load = () => {
    api.listBroll(kind, q).then((r) => setItems(r.items)).catch(() => {})
  }

  useEffect(load, [kind, q])

  const handleUpload = async (file: File) => {
    setUploading(true)
    setMsg(null)
    try {
      const res = await api.visionIngestBroll(file)
      setMsg(res.approved ? `已入库：${(res.qc?.description as string) || file.name}` : `已拦截：${(res.qc?.reject_reason as string) || '不合规范'}`)
      load()
    } catch (e) {
      setMsg(e instanceof Error ? e.message : '入库失败')
    } finally {
      setUploading(false)
    }
  }

  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center justify-between gap-3 border-b border-black/[0.06] bg-white/80 px-6 py-3.5 backdrop-blur">
        <div className="flex items-center gap-2">
          {(['all', 'video', 'photo'] as const).map((k) => (
            <button
              key={k}
              type="button"
              onClick={() => setKind(k)}
              className={`rounded-full px-3 py-1 text-[12px] font-medium ${
                kind === k ? 'bg-[#161618] text-white' : 'bg-[#efeff2] text-[#62626a] hover:text-[#161618]'
              }`}
            >
              {k === 'all' ? '全部' : k === 'video' ? '实拍视频' : '高校实拍图'}
            </button>
          ))}
          <span className="ml-1 font-mono text-[12px] text-[#71717a]">{items.length}</span>
        </div>

        <div className="flex items-center gap-2">
          <div className="relative">
            <Search className="pointer-events-none absolute top-2.5 left-2.5 size-3.5 text-[#9c9ca5]" />
            <input
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder="搜索标签 / 学校..."
              className="h-8 w-52 rounded-full border border-black/[0.1] bg-white pr-3 pl-8 text-[12px] outline-none focus:border-[#161618]"
            />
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
            onClick={() => fileRef.current?.click()}
            className="flex h-8 items-center gap-1.5 rounded-full bg-[#161618] px-3.5 text-[12px] font-medium text-white hover:bg-[#2c2c30] disabled:opacity-50"
          >
            {uploading ? <Loader2 className="size-3.5 animate-spin" /> : <Upload className="size-3.5" />}
            上传素材
          </button>
        </div>
      </div>

      {msg && (
        <div className="mx-6 mt-3 rounded-lg bg-[#161618] px-3 py-1.5 text-[12px] text-white">{msg}</div>
      )}

      <div className="grid flex-1 grid-cols-2 gap-3.5 overflow-y-auto p-6 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5">
        {items.map((item) => (
          <div key={item.id} className="xm-card-outer">
            <div className="xm-card-inner overflow-hidden">
              <div className="relative aspect-[4/5] bg-[#efeff2]">
                <img src={item.thumb_url} loading="lazy" className="h-full w-full object-cover" />
                <span className="absolute top-2 left-2 rounded-full bg-black/70 px-2 py-0.5 text-[10px] font-medium text-white backdrop-blur-sm">
                  {item.type === 'video' ? `视频 ${item.duration_sec ? `${item.duration_sec}s` : ''}` : '实拍图'}
                </span>
              </div>
              <div className="p-2.5">
                <div className="line-clamp-1 text-[12px] font-medium text-[#141416]">{item.description || item.id}</div>
                <div className="mt-1.5 flex flex-wrap gap-1">
                  {item.tags.slice(0, 3).map((t) => (
                    <span key={t} className="rounded-full bg-[#f2f2f4] px-2 py-0.5 text-[10px] text-[#52525b]">
                      {t}
                    </span>
                  ))}
                </div>
              </div>
            </div>
          </div>
        ))}
      </div>
    </div>
  )
}
