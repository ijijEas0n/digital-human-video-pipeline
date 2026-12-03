import { useEffect, useState } from 'react'
import { ArrowRight, Loader2, Pickaxe } from 'lucide-react'
import { api } from '../api'
import type { MinedTopic } from '../types'

interface Props {
  onPushed: (runId: string) => void
}

export function TopicMinerView({ onPushed }: Props) {
  const [transcripts, setTranscripts] = useState<Array<{ path: string; label: string }>>([])
  const [selected, setSelected] = useState('')
  const [topics, setTopics] = useState<MinedTopic[]>([])
  const [sourcePath, setSourcePath] = useState('')
  const [mining, setMining] = useState(false)
  const [logs, setLogs] = useState<string[]>([])

  const load = () => {
    api
      .listTranscripts()
      .then((r) => {
        setTranscripts(r.transcripts)
        if (!selected && r.transcripts[0]) setSelected(r.transcripts[0].path)
        if (r.mined?.topics) {
          setTopics(r.mined.topics)
          setSourcePath(r.mined.source_transcript)
        }
        setMining(r.mine_job?.status === 'running')
        setLogs(r.mine_job?.logs || [])
      })
      .catch(() => {})
  }

  useEffect(load, [])
  useEffect(() => {
    if (!mining) return
    const t = setInterval(load, 2500)
    return () => clearInterval(t)
  }, [mining])

  const startMine = async () => {
    if (!selected) return
    setMining(true)
    await api.mineTopics(selected, 8)
    load()
  }

  const pushToPipeline = async (t: MinedTopic) => {
    const created = await api.createRun({
      topic_id: t.topic_id,
      title_line1: t.title_line1,
      title_line2: t.title_line2,
      topic_brief: `${t.hook}\n${t.core_points.join('\n')}`,
      transcript: sourcePath || selected,
      line_ranges: t.line_ranges,
    })
    onPushed(created.run_id)
  }

  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center justify-between gap-3 border-b border-black/[0.06] bg-white/80 px-6 py-3.5 backdrop-blur">
        <select
          value={selected}
          onChange={(e) => setSelected(e.target.value)}
          className="h-8 max-w-md flex-1 rounded-full border border-black/[0.1] bg-white px-3 text-[12px] outline-none"
        >
          {transcripts.map((t) => (
            <option key={t.path} value={t.path}>
              {t.label}
            </option>
          ))}
        </select>
        <button
          type="button"
          disabled={mining || !selected}
          onClick={startMine}
          className="flex h-8 items-center gap-1.5 rounded-full bg-[#161618] px-4 text-[12px] font-medium text-white hover:bg-[#2c2c30] disabled:opacity-50"
        >
          {mining ? <Loader2 className="size-3.5 animate-spin" /> : <Pickaxe className="size-3.5" />}
          挖掘选题
        </button>
      </div>

      {mining && logs.length > 0 && (
        <pre className="mx-6 mt-3 max-h-28 overflow-y-auto rounded-xl bg-[#161618] p-3 font-mono text-[11px] text-[#d4d4d8]">
          {logs.slice(-10).join('\n')}
        </pre>
      )}

      <div className="grid flex-1 grid-cols-1 gap-3 overflow-y-auto p-6 md:grid-cols-2">
        {topics.map((t) => (
          <div
            key={t.topic_id}
            className="flex flex-col justify-between rounded-[16px] border border-black/[0.08] bg-white p-4"
          >
            <div>
              <div className="flex items-center justify-between gap-2">
                <span className="font-mono text-[11px] font-semibold text-[#71717a]">{t.topic_id}</span>
                <span className="rounded-full bg-[#f2f2f4] px-2 py-0.5 text-[10.5px] text-[#52525b]">{t.audience}</span>
              </div>
              <div className="mt-1.5 text-[14.5px] font-semibold text-[#161618]">
                {t.title_line1} / {t.title_line2}
              </div>
              <div className="mt-1.5 text-[12px] text-[#3f3f46]">{t.hook}</div>
              <ul className="mt-2 space-y-1 text-[11.5px] text-[#71717a]">
                {t.core_points.map((cp, idx) => (
                  <li key={idx}>· {cp}</li>
                ))}
              </ul>
            </div>
            <div className="mt-3 flex items-center justify-between border-t border-black/[0.05] pt-2.5">
              <span className="font-mono text-[10.5px] text-[#9c9ca5]">{JSON.stringify(t.line_ranges)}</span>
              <button
                type="button"
                onClick={() => pushToPipeline(t)}
                className="flex h-7 items-center gap-1 rounded-full bg-[#161618] px-3 text-[11.5px] font-medium text-white hover:bg-[#2c2c30]"
              >
                入流水线
                <ArrowRight className="size-3" />
              </button>
            </div>
          </div>
        ))}
      </div>
    </div>
  )
}
