import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  AlertCircle,
  ArrowLeft,
  Check,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  CopyPlus,
  Eye,
  GitCompare,
  Loader2,
  Lock,
  RefreshCw,
  RotateCcw,
  Settings,
  ShieldCheck,
  Sparkles,
  Undo2,
  Unlock,
  X,
} from 'lucide-react'
import { AnimatePresence, motion, useReducedMotion } from 'motion/react'
import { ApiError, api } from '../api'
import { DerivativeModal } from './DerivativeModal'
import type {
  AIRewriteFullResult,
  AIRewriteSelectionResult,
  PreflightResult,
  RunDetail,
  ScriptDoc,
  SelectionRewriteSuggestion,
} from '../types'

function formatLocalRevisionTime(raw?: string | null): string {
  if (!raw) return ''
  const dt = new Date(raw)
  if (Number.isNaN(dt.getTime())) return raw
  const mm = String(dt.getMonth() + 1).padStart(2, '0')
  const dd = String(dt.getDate()).padStart(2, '0')
  const hh = String(dt.getHours()).padStart(2, '0')
  const mi = String(dt.getMinutes()).padStart(2, '0')
  return `${mm}-${dd} ${hh}:${mi}`
}

function humanizeRevisionNote(note: string): string {
  return (note || '').replace(/\bseg_0*(\d+)\b/gi, (_, num) => `第 ${Number(num)} 句`)
}

function extractErrorSegmentNumbers(msg: string | null): Set<number> {
  const out = new Set<number>()
  if (!msg) return out
  for (const m of msg.matchAll(/第\s*(\d+)\s*句/g)) {
    out.add(Number(m[1]))
  }
  for (const m of msg.matchAll(/\bseg_0*(\d+)\b/gi)) {
    out.add(Number(m[1]))
  }
  return out
}

const LEGACY_PARA_GROUPS = [
  [0, 1, 2],
  [3, 4, 5],
  [6, 7, 8],
  [9, 10, 11],
  [12, 13],
]

interface ScriptSectionGroup {
  chapterId: string | null
  chapterLabel: string | null
  chapterTitle: string | null
  paraGroups: number[][]
}

function buildDynamicSections(draft: ScriptDoc): ScriptSectionGroup[] {
  const segs = draft.segments || []
  const idxById = new Map<string, number>()
  segs.forEach((s, i) => idxById.set(s.id, i))

  const paras: Array<{ para_id: string; chapter_id?: string | null; indices: number[] }> = []
  if (draft.paragraphs && draft.paragraphs.length > 0) {
    for (const p of draft.paragraphs) {
      const indices = (p.seg_ids || [])
        .map((sid) => idxById.get(sid))
        .filter((v): v is number => typeof v === 'number')
      if (indices.length > 0) {
        paras.push({ para_id: p.para_id, chapter_id: p.chapter_id, indices })
      }
    }
  } else if (segs.length === 14) {
    LEGACY_PARA_GROUPS.forEach((indices, i) => {
      paras.push({ para_id: `para_0${i + 1}`, chapter_id: null, indices })
    })
  } else {
    for (let i = 0; i < segs.length; i += 3) {
      const chunk: number[] = []
      for (let k = i; k < Math.min(segs.length, i + 3); k++) chunk.push(k)
      paras.push({ para_id: `para_${String(paras.length + 1).padStart(2, '0')}`, chapter_id: segs[i]?.chapter_id || null, indices: chunk })
    }
  }

  if (draft.chapters && draft.chapters.length >= 2) {
    const sections: ScriptSectionGroup[] = []
    const paraById = new Map(paras.map((p) => [p.para_id, p]))
    const usedParaIds = new Set<string>()
    for (const ch of draft.chapters) {
      const chParas: number[][] = []
      const pids = ch.para_ids && ch.para_ids.length > 0
        ? ch.para_ids
        : paras.filter((p) => p.chapter_id === ch.chapter_id).map((p) => p.para_id)
      for (const pid of pids) {
        const p = paraById.get(pid)
        if (p && !usedParaIds.has(pid)) {
          chParas.push(p.indices)
          usedParaIds.add(pid)
        }
      }
      if (chParas.length > 0) {
        sections.push({
          chapterId: ch.chapter_id,
          chapterLabel: ch.label,
          chapterTitle: ch.title || ch.label,
          paraGroups: chParas,
        })
      }
    }
    const leftovers = paras.filter((p) => !usedParaIds.has(p.para_id)).map((p) => p.indices)
    if (leftovers.length > 0) {
      sections.push({ chapterId: 'ch_other', chapterLabel: '收尾', chapterTitle: '总结与收尾', paraGroups: leftovers })
    }
    if (sections.length > 0) return sections
  }

  return [
    {
      chapterId: null,
      chapterLabel: null,
      chapterTitle: null,
      paraGroups: paras.map((p) => p.indices),
    },
  ]
}

function visualBadgeStyle(vt: string): { label: string; cls: string } {
  switch (vt) {
    case 'avatar':
      return { label: '出镜', cls: 'bg-[#161618] text-white' }
    case 'avatar_pip':
      return { label: '画中画', cls: 'bg-indigo-600 text-white' }
    case 'info_card':
      return { label: '信息卡', cls: 'bg-amber-100 text-amber-900' }
    case 'cta':
      return { label: '关注页', cls: 'bg-emerald-100 text-emerald-800' }
    default:
      return { label: '画面', cls: 'bg-[#efeff2] text-[#71717a]' }
  }
}

interface InlineDiffToken {
  kind: 'eq' | 'del' | 'add'
  text: string
}

function computeInlineTextDiff(oldText: string, newText: string): {
  tokens: InlineDiffToken[]
  unchangedRatio: number
} {
  const a = Array.from(oldText)
  const b = Array.from(newText)
  const n = a.length
  const m = b.length
  if (n === 0 && m === 0) return { tokens: [], unchangedRatio: 1 }
  if (oldText === newText) return { tokens: [{ kind: 'eq', text: oldText }], unchangedRatio: 1 }

  // Trim shared prefix & suffix first for speed and cleaner boundaries
  let pre = 0
  while (pre < n && pre < m && a[pre] === b[pre]) pre++
  let suf = 0
  while (suf < n - pre && suf < m - pre && a[n - 1 - suf] === b[m - 1 - suf]) suf++

  const aMid = a.slice(pre, n - suf)
  const bMid = b.slice(pre, m - suf)
  const nm = aMid.length
  const mm = bMid.length

  const raw: InlineDiffToken[] = []
  if (pre > 0) raw.push({ kind: 'eq', text: a.slice(0, pre).join('') })

  if (nm === 0) {
    if (mm > 0) raw.push({ kind: 'add', text: bMid.join('') })
  } else if (mm === 0) {
    raw.push({ kind: 'del', text: aMid.join('') })
  } else {
    // Exact LCS DP on middle slice
    const dp: number[][] = Array.from({ length: nm + 1 }, () => new Array<number>(mm + 1).fill(0))
    for (let i = nm - 1; i >= 0; i--) {
      for (let j = mm - 1; j >= 0; j--) {
        dp[i][j] = aMid[i] === bMid[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1])
      }
    }
    let i = 0
    let j = 0
    while (i < nm && j < mm) {
      if (aMid[i] === bMid[j]) {
        raw.push({ kind: 'eq', text: aMid[i] })
        i++
        j++
      } else if (dp[i + 1][j] >= dp[i][j + 1]) {
        raw.push({ kind: 'del', text: aMid[i] })
        i++
      } else {
        raw.push({ kind: 'add', text: bMid[j] })
        j++
      }
    }
    while (i < nm) {
      raw.push({ kind: 'del', text: aMid[i++] })
    }
    while (j < mm) {
      raw.push({ kind: 'add', text: bMid[j++] })
    }
  }

  if (suf > 0) raw.push({ kind: 'eq', text: a.slice(n - suf).join('') })

  // Merge adjacent runs of the same kind
  const mergeRuns = (items: InlineDiffToken[]): InlineDiffToken[] => {
    const out: InlineDiffToken[] = []
    for (const item of items) {
      if (!item.text) continue
      const prev = out[out.length - 1]
      if (prev && prev.kind === item.kind) {
        prev.text += item.text
      } else {
        out.push({ ...item })
      }
    }
    return out
  }

  let merged = mergeRuns(raw)

  // Coalesce isolated 1-char equal islands sandwiched between changes on BOTH sides
  // so Chinese clause rewrites read smoothly instead of breaking on random shared chars like "的/了/是"
  const smoothed: InlineDiffToken[] = []
  for (let idx = 0; idx < merged.length; idx++) {
    const cur = merged[idx]
    const prev = merged[idx - 1]
    const next = merged[idx + 1]
    if (
      cur.kind === 'eq' &&
      Array.from(cur.text).length === 1 &&
      prev &&
      next &&
      prev.kind !== 'eq' &&
      next.kind !== 'eq'
    ) {
      smoothed.push({ kind: 'del', text: cur.text })
      smoothed.push({ kind: 'add', text: cur.text })
    } else {
      smoothed.push(cur)
    }
  }
  merged = mergeRuns(smoothed)

  // Reorder consecutive del/add pairs so del always precedes add cleanly
  const ordered: InlineDiffToken[] = []
  let k = 0
  while (k < merged.length) {
    if (merged[k].kind === 'eq') {
      ordered.push(merged[k])
      k++
      continue
    }
    let delBuf = ''
    let addBuf = ''
    while (k < merged.length && merged[k].kind !== 'eq') {
      if (merged[k].kind === 'del') delBuf += merged[k].text
      else addBuf += merged[k].text
      k++
    }
    if (delBuf) ordered.push({ kind: 'del', text: delBuf })
    if (addBuf) ordered.push({ kind: 'add', text: addBuf })
  }

  const eqChars = ordered.reduce((acc, t) => (t.kind === 'eq' ? acc + Array.from(t.text).length : acc), 0)
  const denom = Math.max(1, n, m)
  return { tokens: ordered, unchangedRatio: eqChars / denom }
}

function InlineDiffText({
  oldText,
  newText,
  inlineOnly = false,
}: {
  oldText: string
  newText: string
  inlineOnly?: boolean
}) {
  const { tokens, unchangedRatio } = useMemo(() => computeInlineTextDiff(oldText, newText), [oldText, newText])

  // If almost the entire sentence was rewritten from scratch (<25% shared), 2 clean lines read better than interleaved confetti
  if (!inlineOnly && unchangedRatio < 0.25) {
    return (
      <div className="space-y-1">
        <div className="text-[#9c9ca5] line-through decoration-rose-400/70">{oldText}</div>
        <div className="rounded-lg bg-emerald-50/90 px-2 py-1 font-medium text-[#161618]">{newText}</div>
      </div>
    )
  }

  return (
    <span className="text-[#161618]">
      {tokens.map((tok, i) => {
        if (tok.kind === 'eq') {
          return <span key={i}>{tok.text}</span>
        }
        if (tok.kind === 'del') {
          return (
            <span
              key={i}
              className="mx-[1px] rounded bg-rose-100/90 px-1 py-[1px] text-rose-700 line-through decoration-rose-400/85"
            >
              {tok.text}
            </span>
          )
        }
        return (
          <span
            key={i}
            className="mx-[1px] rounded bg-emerald-100/95 px-1 py-[1px] font-medium text-emerald-900"
          >
            {tok.text}
          </span>
        )
      })}
    </span>
  )
}

function buildLocalSelectionSuggestions(
  segIndex: number,
  segTotal: number,
  visualType: string,
  span: string
): SelectionRewriteSuggestion[] {
  const cleanLen = span.replace(/[^\u4e00-\u9fff0-9A-Za-z]/g, '').length
  const hasNum = /\d|[一二三四五六七八九十百千万两半]+[%％万千百个名所年天月]/.test(span)
  const opts: SelectionRewriteSuggestion[] = []

  if (segIndex === 0) {
    opts.push(
      {
        label: '改成反问开场',
        instruction: '把选中片段改成更有代入感的口语反问或直击痛点的开头，保留原事实不夸大',
        hint: '开篇第一句用反问更容易在前 3 秒留住观众',
      },
      {
        label: '直接抛核心结论',
        instruction: '去掉铺垫，把选中片段改成开门见山的干脆判断，让观众一眼抓到重点',
        hint: '开头把结论前置，减少前戏流失',
      },
      {
        label: '拉近学姐口吻',
        instruction: '把选中片段改成像跟学弟学妹当面聊天一样自然克制的口语，不端着',
        hint: '去掉书面味，听起来更真实可信',
      }
    )
    return opts
  }

  if (segIndex >= Math.max(0, segTotal - 1)) {
    opts.push(
      {
        label: '收尾更干脆自然',
        instruction: '把结尾选中片段收得更干净利落，不拖沓、不带推销腔',
        hint: '最后一句利落收口，观感更高级',
      },
      {
        label: '加强行动提醒',
        instruction: '在不违反平台规范的前提下，让结尾提醒更具体有画面感、更想点关注或收藏',
        hint: '给观众一个明确的下一步理由',
      },
      {
        label: '语气更克制稳重',
        instruction: '把结尾语气调得更平和笃定，像有经验的过来人随口提醒',
        hint: '避免推销感，保留信任感',
      }
    )
    return opts
  }

  if (visualType === 'info_card') {
    opts.push({
      label: '提炼信息卡短句',
      instruction: '把选中片段压缩成适合信息卡画面配合播报的短促清晰判断，重点一目了然',
      hint: '信息卡画面配短平快结论，听觉视觉更同步',
    })
  } else if (visualType === 'avatar') {
    opts.push({
      label: '突出出镜强调感',
      instruction: '这里是出镜口播重点句，把选中片段改得更有重音和停顿节奏，像面对面划重点',
      hint: '出镜句适合更有重音和停顿感的口播表达',
    })
  }

  if (hasNum) {
    opts.push({
      label: '放大数字对比感',
      instruction: '保留准确数字不变，调整语序突出数字带来的反差或直观感受，更好听懂',
      hint: '带数字的句子强调对比，观众一下就能记住',
    })
  }

  if (cleanLen >= 18) {
    opts.push({
      label: '拆短句更好喘气',
      instruction: '把这段较长的选中内容拆成节奏明快的短分句，保留全部核心信息，口播不绕口',
      hint: '选段偏长，拆短后数字人配音断句会更顺',
    })
  }

  opts.push(
    {
      label: '补直播原话细节',
      instruction: '对照直播原话摘录，把选中片段换成更有原话真实质感或更具体依据的表述（严禁编造原话外事实）',
      hint: '把原话里的具体信息揉进这句话，更有说服力',
    },
    {
      label: '突出反差重点',
      instruction: '在严格忠于原事实的前提下，强化选中片段里和常规认知不同的反差点，让重点更抓耳',
      hint: '点出反差，比平铺直叙更容易让人听进去',
    },
    {
      label: '去冗余更利落',
      instruction: '删掉选中片段里多余的虚词和重复修饰，字字落在核心信息上',
      hint: '压紧信息密度，口播节奏更干脆',
    }
  )

  return opts.slice(0, 3)
}

function AutoTextarea({
  value,
  disabled,
  onChange,
  onSelect,
  className,
}: {
  value: string
  disabled?: boolean
  onChange: (val: string) => void
  onSelect: (e: React.SyntheticEvent<HTMLTextAreaElement>) => void
  className?: string
}) {
  const ref = useRef<HTMLTextAreaElement>(null)
  useEffect(() => {
    const el = ref.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${el.scrollHeight}px`
  }, [value])
  return (
    <textarea
      ref={ref}
      rows={1}
      value={value}
      disabled={disabled}
      onSelect={onSelect}
      onChange={(e) => onChange(e.target.value)}
      className={className}
    />
  )
}

interface Props {
  detail: RunDetail
  siblingIds: string[]
  onBack: () => void
  onOpenSettings?: (providerId?: string) => void
  onOpenBroll?: () => void
  onSwitchRun: (runId: string) => void
  onApprovedLaunch?: (payload: { runId: string; title: string; title2?: string; nextRunId: string | null }) => void
  onSaved: () => void
}

export function ScriptReviewPage({
  detail,
  siblingIds,
  onBack,
  onOpenSettings,
  onOpenBroll,
  onSwitchRun,
  onApprovedLaunch,
  onSaved,
}: Props) {
  const prefersReduced = useReducedMotion()
  const isReadOnly = detail.is_archived || detail.script_locked || ['producing', 'reworking', 'approved'].includes(detail.review_status)

  const [draft, setDraft] = useState<ScriptDoc | null>(null)
  const [scriptRev, setScriptRev] = useState<number>(detail.script_rev || 1)
  const [scriptHash, setScriptHash] = useState<string | null>(detail.script_hash || null)
  const [undoStack, setUndoStack] = useState<ScriptDoc[]>([])
  const [dirty, setDirty] = useState(false)
  const [saveState, setSaveState] = useState<'idle' | 'saving' | 'saved' | 'error'>('idle')
  const [saveErrorMsg, setSaveErrorMsg] = useState<string | null>(null)
  const [rightTab, setRightTab] = useState<'quotes' | 'history'>('quotes')
  const [expandedQuotes, setExpandedQuotes] = useState<Record<number, boolean>>({})
  const [toast, setToast] = useState<string | null>(null)

  // Real Full-Script AI Rewrite state
  const [aiBarOpen, setAiBarOpen] = useState(false)
  const [aiPrompt, setAiPrompt] = useState('')
  const [aiLoading, setAiLoading] = useState(false)
  const [fullCandidate, setFullCandidate] = useState<AIRewriteFullResult | null>(null)
  const [fullRejectedSegs, setFullRejectedSegs] = useState<Record<string, boolean>>({})
  const [fullViewMode, setFullViewMode] = useState<'diff' | 'clean'>('diff')

  // Real Exact-Offset Selection AI Rewrite state
  const [selection, setSelection] = useState<{
    segIndex: number
    segId: string
    startOffset: number
    endOffset: number
    span: string
    customPrompt: string
  } | null>(null)
  const [selLoading, setSelLoading] = useState(false)
  const [selCandidate, setSelCandidate] = useState<AIRewriteSelectionResult | null>(null)
  const [selSuggestions, setSelSuggestions] = useState<SelectionRewriteSuggestion[]>([])
  const [selSuggestLoading, setSelSuggestLoading] = useState(false)
  const [selSuggestSource, setSelSuggestSource] = useState<'local' | 'ai' | 'heuristic'>('local')
  const [hoveredSuggestion, setHoveredSuggestion] = useState<SelectionRewriteSuggestion | null>(null)

  const [approving, setApproving] = useState(false)
  const [checkingPreflight, setCheckingPreflight] = useState(false)
  const [preflightModal, setPreflightModal] = useState<PreflightResult | null>(null)
  const [unlocking, setUnlocking] = useState(false)
  const [rejecting, setRejecting] = useState(false)
  const [derivOpen, setDerivOpen] = useState(false)
  const [pauseAfterAudio, setPauseAfterAudio] = useState(false)
  const [collapsedChapters, setCollapsedChapters] = useState<Record<string, boolean>>({})

  const errorSegNums = useMemo(
    () => (saveState === 'error' ? extractErrorSegmentNumbers(saveErrorMsg) : new Set<number>()),
    [saveState, saveErrorMsg]
  )

  useEffect(() => {
    if (!preflightModal) return
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !approving) setPreflightModal(null)
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [preflightModal, approving])

  const saveTimerRef = useRef<number | null>(null)
  const savingPromiseRef = useRef<Promise<boolean> | null>(null)
  const mountedRunRef = useRef<string>(detail.run_id)
  const latestDraftRef = useRef<ScriptDoc | null>(null)
  const latestRevRef = useRef<number>(detail.script_rev || 1)
  const latestHashRef = useRef<string | null>(detail.script_hash || null)
  const suggestCacheRef = useRef<Map<string, SelectionRewriteSuggestion[]>>(new Map())
  const suggestReqSeqRef = useRef<number>(0)

  useEffect(() => {
    mountedRunRef.current = detail.run_id
    const cloned = detail.script ? structuredClone(detail.script) : null
    setDraft(cloned)
    latestDraftRef.current = cloned
    setScriptRev(detail.script_rev || 1)
    latestRevRef.current = detail.script_rev || 1
    setScriptHash(detail.script_hash || null)
    latestHashRef.current = detail.script_hash || null
    setUndoStack([])
    setDirty(false)
    setSaveState('idle')
    setSaveErrorMsg(null)
    setAiBarOpen(false)
    setFullCandidate(null)
    setFullRejectedSegs({})
    setSelection(null)
    setSelCandidate(null)
    setSelSuggestions([])
    setSelSuggestLoading(false)
    setHoveredSuggestion(null)
    suggestReqSeqRef.current += 1
    setExpandedQuotes({})
    setCollapsedChapters({})
    setPauseAfterAudio(Boolean(detail.estimate?.exceeds_single_cap))
  }, [detail.run_id])

  // Auto-populate draft as soon as background batch writing finishes generating script.json
  useEffect(() => {
    if (!draft && detail.script) {
      const cloned = structuredClone(detail.script)
      setDraft(cloned)
      latestDraftRef.current = cloned
      setScriptRev(detail.script_rev || 1)
      latestRevRef.current = detail.script_rev || 1
      setScriptHash(detail.script_hash || null)
      latestHashRef.current = detail.script_hash || null
    }
  }, [draft, detail.script, detail.script_rev, detail.script_hash])

  const flash = (msg: string) => {
    setToast(msg)
    setTimeout(() => setToast(null), 3200)
  }

  const performSave = useCallback(
    async (docToSave: ScriptDoc, note = '手动编辑'): Promise<boolean> => {
      if (isReadOnly) return true
      const runIdAtSave = detail.run_id
      setSaveState('saving')
      setSaveErrorMsg(null)
      const p = (async () => {
        try {
          const res = await api.saveScript(runIdAtSave, {
            script: docToSave,
            expected_rev: latestRevRef.current,
            expected_hash: latestHashRef.current,
            change_note: note,
          })
          if (mountedRunRef.current === runIdAtSave) {
            setScriptRev(res.script_rev)
            latestRevRef.current = res.script_rev
            setScriptHash(res.script_hash)
            latestHashRef.current = res.script_hash
            setDirty(false)
            setSaveState('saved')
            onSaved()
          }
          return true
        } catch (e) {
          if (mountedRunRef.current === runIdAtSave) {
            setSaveState('error')
            const msg = e instanceof Error ? e.message : '保存失败'
            setSaveErrorMsg(msg)
            if (e instanceof ApiError && e.status === 409) {
              flash('检测到版本更新冲突，已保护最新内容，请刷新确认')
            }
          }
          return false
        } finally {
          savingPromiseRef.current = null
        }
      })()
      savingPromiseRef.current = p
      return p
    },
    [detail.run_id, isReadOnly, onSaved]
  )

  const flushPendingSave = useCallback(async (): Promise<boolean> => {
    if (saveTimerRef.current) {
      window.clearTimeout(saveTimerRef.current)
      saveTimerRef.current = null
      if (latestDraftRef.current && dirty && !isReadOnly) {
        return performSave(latestDraftRef.current)
      }
    }
    if (savingPromiseRef.current) {
      return savingPromiseRef.current
    }
    if (dirty && latestDraftRef.current && !isReadOnly) {
      return performSave(latestDraftRef.current)
    }
    return true
  }, [dirty, isReadOnly, performSave])

  const scheduleAutoSave = (nextDoc: ScriptDoc) => {
    if (isReadOnly) return
    setDirty(true)
    setSaveState('saving')
    setSaveErrorMsg(null)
    if (saveTimerRef.current) window.clearTimeout(saveTimerRef.current)
    saveTimerRef.current = window.setTimeout(() => {
      saveTimerRef.current = null
      performSave(nextDoc)
    }, 650)
  }

  const mutateDraft = (updater: (cur: ScriptDoc) => ScriptDoc, saveImmediately = false, note = '手动编辑') => {
    if (!draft || isReadOnly) return
    setUndoStack((s) => [...s.slice(-15), structuredClone(draft)])
    const next = updater(structuredClone(draft))
    setDraft(next)
    latestDraftRef.current = next
    if (saveImmediately) {
      if (saveTimerRef.current) {
        window.clearTimeout(saveTimerRef.current)
        saveTimerRef.current = null
      }
      performSave(next, note)
    } else {
      scheduleAutoSave(next)
    }
  }

  const handleUndo = () => {
    if (!undoStack.length || isReadOnly) return
    const prev = undoStack[undoStack.length - 1]
    setUndoStack((s) => s.slice(0, -1))
    setDraft(prev)
    latestDraftRef.current = prev
    scheduleAutoSave(prev)
  }

  const safeNavigate = async (fn: () => void) => {
    if (dirty && !isReadOnly) {
      const ok = await flushPendingSave()
      if (!ok) {
        flash('当前修改尚未保存成功，已取消切换以防丢稿')
        return
      }
    }
    fn()
  }

  const curIdx = siblingIds.indexOf(detail.run_id)
  const totalChars = useMemo(() => {
    if (!draft) return 0
    return draft.segments.reduce((acc, s) => acc + s.text.replace(/[^\u4e00-\u9fff0-9A-Za-z]/g, '').length, 0)
  }, [draft])

  const fetchSelectionSuggestions = useCallback(
    async (
      sel: { segIndex: number; segId: string; startOffset: number; endOffset: number; span: string },
      opts?: { forceRefresh?: boolean; excludeLabels?: string[] }
    ) => {
      const curDraft = latestDraftRef.current
      if (!curDraft) return
      const seg = curDraft.segments[sel.segIndex]
      if (!seg) return
      const cacheKey = `${detail.run_id}::${sel.segId}::${sel.span}`

      if (!opts?.forceRefresh) {
        const cached = suggestCacheRef.current.get(cacheKey)
        if (cached && cached.length > 0) {
          setSelSuggestions(cached)
          setSelSuggestSource('ai')
          setSelSuggestLoading(false)
          return
        }
      }

      const seq = ++suggestReqSeqRef.current
      if (!opts?.forceRefresh) {
        setSelSuggestions(
          buildLocalSelectionSuggestions(sel.segIndex, curDraft.segments.length, seg.visual_type, sel.span)
        )
        setSelSuggestSource('local')
      }
      setSelSuggestLoading(true)

      try {
        const res = await api.suggestSelectionEdits(detail.run_id, {
          seg_id: sel.segId,
          start_offset: sel.startOffset,
          end_offset: sel.endOffset,
          expected_span: sel.span,
          current_seg_text: seg.text,
          exclude_labels: opts?.excludeLabels,
        })
        if (suggestReqSeqRef.current !== seq || mountedRunRef.current !== detail.run_id) return
        if (res.options && res.options.length > 0) {
          setSelSuggestions(res.options)
          setSelSuggestSource(res.source === 'ai' ? 'ai' : 'heuristic')
          if (res.source === 'ai') {
            suggestCacheRef.current.set(cacheKey, res.options)
          }
        }
      } catch {
        // Keep local sentence-aware suggestions silently
      } finally {
        if (suggestReqSeqRef.current === seq) {
          setSelSuggestLoading(false)
        }
      }
    },
    [detail.run_id]
  )

  useEffect(() => {
    setHoveredSuggestion(null)
    if (!selection || isReadOnly) {
      suggestReqSeqRef.current += 1
      setSelSuggestLoading(false)
      return
    }
    const curDraft = latestDraftRef.current
    const seg = curDraft?.segments[selection.segIndex]
    const cacheKey = `${detail.run_id}::${selection.segId}::${selection.span}`
    const cached = suggestCacheRef.current.get(cacheKey)
    if (cached && cached.length > 0) {
      setSelSuggestions(cached)
      setSelSuggestSource('ai')
      setSelSuggestLoading(false)
      return
    }
    if (curDraft && seg) {
      setSelSuggestions(
        buildLocalSelectionSuggestions(selection.segIndex, curDraft.segments.length, seg.visual_type, selection.span)
      )
      setSelSuggestSource('local')
    }
    setSelSuggestLoading(true)
    const timer = window.setTimeout(() => {
      void fetchSelectionSuggestions(selection)
    }, 160)
    return () => window.clearTimeout(timer)
  }, [
    detail.run_id,
    isReadOnly,
    selection?.segId,
    selection?.startOffset,
    selection?.endOffset,
    selection?.span,
    fetchSelectionSuggestions,
  ])

  const handleTextSelect = (segIndex: number, e: React.SyntheticEvent<HTMLTextAreaElement>) => {
    if (isReadOnly || !draft) return
    const el = e.currentTarget
    const start = el.selectionStart
    const end = el.selectionEnd
    if (end - start < 2) {
      if (selection?.segIndex === segIndex) setSelection(null)
      return
    }
    const span = el.value.slice(start, end)
    if (!span.trim()) return
    setSelection({
      segIndex,
      segId: draft.segments[segIndex].id,
      startOffset: start,
      endOffset: end,
      span,
      customPrompt: '',
    })
  }

  const runSelectionAI = async (instruction: string) => {
    if (!selection || isReadOnly) return
    const savedOk = await flushPendingSave()
    if (!savedOk) {
      flash('请先解决保存问题后再发起 AI 修改')
      return
    }
    setSelLoading(true)
    const reqRev = latestRevRef.current
    try {
      const res = await api.aiRewriteSelection(detail.run_id, {
        seg_id: selection.segId,
        start_offset: selection.startOffset,
        end_offset: selection.endOffset,
        expected_span: selection.span,
        instruction,
        expected_rev: reqRev,
      })
      if (mountedRunRef.current !== detail.run_id || latestRevRef.current !== reqRev) {
        flash('稿件在生成期间已发生新编辑，旧候选结果已自动丢弃')
        return
      }
      if (!res.ok) {
        flash(`改写未通过规范校验（已保留原稿）：${res.validation_errors.join('；')}`)
        return
      }
      setSelCandidate(res)
      setSelection(null)
    } catch (e) {
      flash(e instanceof Error ? e.message : '局部改写失败')
    } finally {
      setSelLoading(false)
    }
  }

  const adoptSelectionCandidate = () => {
    if (!selCandidate || !selCandidate.candidate_script) return
    if (selCandidate.base_script_rev !== latestRevRef.current) {
      flash('稿件已有新改动，该候选已过期，请重新划选生成')
      setSelCandidate(null)
      return
    }
    const nextScript = selCandidate.candidate_script
    mutateDraft(() => nextScript, true, `划词 AI 修改（${selCandidate.seg_id}）`)
    setSelCandidate(null)
    flash('已采用局部修改并保存')
  }

  const runFullAI = async () => {
    if (!aiPrompt.trim() || isReadOnly) {
      flash('请先输入想调整的方向')
      return
    }
    const savedOk = await flushPendingSave()
    if (!savedOk) {
      flash('请先解决保存问题后再发起全文修改')
      return
    }
    setAiLoading(true)
    const reqRev = latestRevRef.current
    try {
      const res = await api.aiRewriteFull(detail.run_id, {
        instruction: aiPrompt.trim(),
        expected_rev: reqRev,
      })
      if (mountedRunRef.current !== detail.run_id || latestRevRef.current !== reqRev) {
        flash('稿件在生成期间有新编辑，旧候选结果已自动丢弃')
        return
      }
      if (!res.ok || !res.candidate_script) {
        flash(`AI 生成未通过结构校验（已保留原稿）：${res.validation_errors.join('；')}`)
        return
      }
      setFullCandidate(res)
      setFullRejectedSegs({})
      setFullViewMode('diff')
      setAiBarOpen(false)
    } catch (e) {
      flash(e instanceof Error ? e.message : '全文改写失败')
    } finally {
      setAiLoading(false)
    }
  }

  const adoptFullCandidate = () => {
    if (!fullCandidate || !fullCandidate.candidate_script || !draft) return
    if (fullCandidate.base_script_rev !== latestRevRef.current) {
      flash('稿件已有新编辑，旧候选已失效，请重新生成')
      setFullCandidate(null)
      return
    }
    const merged = structuredClone(fullCandidate.candidate_script)
    merged.segments = merged.segments.map((seg, i) =>
      fullRejectedSegs[seg.id] && draft.segments[i] ? structuredClone(draft.segments[i]) : seg
    )
    mutateDraft(() => merged, true, `全文 AI 改写：${aiPrompt.trim().slice(0, 20)}`)
    setFullCandidate(null)
    setFullRejectedSegs({})
    flash('已采用全文修改并保存')
  }

  const handleOpenApproveConfirm = async () => {
    if (isReadOnly) return
    if (fullCandidate || selCandidate) {
      flash('请先处理当前未采用的 AI 修改候选，再点击通过')
      return
    }
    setCheckingPreflight(true)
    try {
      const savedOk = await flushPendingSave()
      if (!savedOk) {
        flash('最新改动保存失败，已阻止进入制作，请先修复保存错误')
        return
      }
      const pf = await api.runPreflight({
        task_kind: 'auto_produce',
        run_id: detail.run_id,
      })
      setPreflightModal(pf)
    } catch (e) {
      flash(e instanceof Error ? e.message : '制作前检查失败，请稍后重试')
    } finally {
      setCheckingPreflight(false)
    }
  }

  const executeApproveAndProduce = async () => {
    if (isReadOnly) return
    setApproving(true)
    try {
      const approveRes = await api.approveScript(detail.run_id, {
        expected_rev: latestRevRef.current,
        expected_hash: latestHashRef.current,
        pause_after_audio: pauseAfterAudio,
        budget_confirmed: !pauseAfterAudio,
      })
      setPreflightModal(null)
      if (approveRes.pause_reason) {
        flash(approveRes.pause_reason)
      }
      onSaved()
      // Show full-canvas animated production launch screen with live stage rail & explicit next-step buttons
      const nextSibling =
        siblingIds.find((id, i) => id !== detail.run_id && i > curIdx) ||
        siblingIds.find((id) => id !== detail.run_id) ||
        null
      const approvedTitle = latestDraftRef.current?.title_recommended?.line1 || detail.title_line1 || '当前文案'
      const approvedTitle2 = latestDraftRef.current?.title_recommended?.line2 || detail.title_line2 || ''
      if (onApprovedLaunch) {
        onApprovedLaunch({
          runId: detail.run_id,
          title: approvedTitle,
          title2: approvedTitle2,
          nextRunId: nextSibling,
        })
      } else if (nextSibling) {
        onSwitchRun(nextSibling)
      } else {
        onBack()
      }
    } catch (e) {
      if (e instanceof ApiError && e.detail && typeof e.detail === 'object' && 'preflight' in e.detail) {
        const pf = (e.detail as { preflight?: PreflightResult }).preflight
        if (pf) setPreflightModal(pf)
      }
      flash(e instanceof Error ? e.message : '启动制作失败')
    } finally {
      setApproving(false)
    }
  }

  const handleUnlockScript = async () => {
    setUnlocking(true)
    try {
      await api.unlockScript(detail.run_id)
      flash('已解锁文案，现在可以继续修改并重新提交制作')
      onSaved()
    } catch (e) {
      flash(e instanceof Error ? e.message : '解锁文案失败')
    } finally {
      setUnlocking(false)
    }
  }

  const handleReject = async () => {
    if (isReadOnly) return
    setRejecting(true)
    try {
      await api.rejectScript(detail.run_id)
      onSaved()
      const nextSibling = siblingIds.find((id, i) => id !== detail.run_id && i > curIdx) || siblingIds.find((id) => id !== detail.run_id)
      if (nextSibling) onSwitchRun(nextSibling)
      else onBack()
    } catch (e) {
      flash(e instanceof Error ? e.message : '操作失败')
    } finally {
      setRejecting(false)
    }
  }

  const readOnlyReason = detail.is_archived
    ? '历史归档样本（只读查看）'
    : detail.script_locked
      ? `已锁定版本 rev.${detail.approved_script_rev || scriptRev}（不可改稿）`
      : null

  return (
    <motion.div
      initial={prefersReduced ? false : { opacity: 0, y: 6 }}
      animate={{ opacity: 1, y: 0 }}
      exit={prefersReduced ? undefined : { opacity: 0 }}
      transition={{ duration: 0.18 }}
      className="flex h-full flex-col"
    >
      {/* Clean Review Header */}
      <header className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-black/[0.055] bg-white/85 px-6 py-3 backdrop-blur-md">
        <div className="flex items-center gap-3">
          <button
            type="button"
            onClick={() => safeNavigate(onBack)}
            className="xm-back-pill flex h-8 cursor-pointer items-center gap-1.5 rounded-full px-3 text-[12.5px] font-medium text-[#3f3f46]"
          >
            <ArrowLeft className="size-3.5" />
            返回列表
          </button>

          {siblingIds.length > 1 && (
            <div className="flex items-center gap-1 rounded-full border border-black/[0.08] bg-white px-1.5 py-0.5 text-[12px] text-[#52525b]">
              <button
                type="button"
                disabled={curIdx <= 0}
                onClick={() => safeNavigate(() => onSwitchRun(siblingIds[curIdx - 1]))}
                className="flex size-6 cursor-pointer items-center justify-center rounded-full hover:bg-[#f2f2f4] disabled:opacity-30"
              >
                <ChevronLeft className="size-3.5" />
              </button>
              <span className="px-1 font-mono text-[11.5px]">
                {curIdx + 1} / {siblingIds.length}
              </span>
              <button
                type="button"
                disabled={curIdx >= siblingIds.length - 1}
                onClick={() => safeNavigate(() => onSwitchRun(siblingIds[curIdx + 1]))}
                className="flex size-6 cursor-pointer items-center justify-center rounded-full hover:bg-[#f2f2f4] disabled:opacity-30"
              >
                <ChevronRight className="size-3.5" />
              </button>
            </div>
          )}

          {undoStack.length > 0 && !isReadOnly && (
            <button
              type="button"
              onClick={handleUndo}
              className="flex h-8 cursor-pointer items-center gap-1 rounded-full border border-black/[0.08] bg-white px-3 text-[12px] text-[#52525b] hover:text-[#161618]"
            >
              <Undo2 className="size-3.5" />
              撤销
            </button>
          )}

          {readOnlyReason && (
            <div className="flex items-center gap-1.5">
              <span className="inline-flex items-center gap-1 rounded-full bg-[#efeff2] px-2.5 py-1 text-[11.5px] font-medium text-[#52525b]">
                <Lock className="size-3" />
                {readOnlyReason}
              </span>
              {!detail.is_archived &&
                detail.script_locked &&
                (detail.review_status === 'failed' || detail.review_status === 'audio_review_pending') && (
                  <button
                    type="button"
                    disabled={unlocking}
                    onClick={handleUnlockScript}
                    className="inline-flex h-7 cursor-pointer items-center gap-1 rounded-full border border-black/[0.12] bg-white px-2.5 text-[11.5px] font-medium text-[#161618] hover:bg-[#f2f2f4] disabled:opacity-50"
                  >
                    {unlocking ? <Loader2 className="size-3 animate-spin" /> : <Unlock className="size-3" />}
                    解锁编辑
                  </button>
                )}
            </div>
          )}
        </div>

        <div className="flex items-center gap-2">
          {!detail.is_archived && detail.has_source_transcript && (
            <button
              type="button"
              onClick={() => setDerivOpen(true)}
              className="flex h-[34px] cursor-pointer items-center gap-1.5 rounded-full border border-black/[0.1] bg-white px-3.5 text-[12.5px] font-medium text-[#161618] transition hover:border-black/25 hover:bg-[#f6f6f7]"
            >
              <CopyPlus className="size-3.5" />
              二创 / 多创
            </button>
          )}

          {!isReadOnly && (
            <>
              <button
                type="button"
                disabled={rejecting}
                onClick={handleReject}
                className="h-[34px] cursor-pointer rounded-full px-3.5 text-[12.5px] font-medium text-[#71717a] transition hover:bg-black/[0.045] hover:text-[#161618] disabled:opacity-40"
              >
                不采用
              </button>

              <button
                type="button"
                onClick={() => setAiBarOpen((v) => !v)}
                className={`flex h-[34px] cursor-pointer items-center gap-1.5 rounded-full border px-3.5 text-[12.5px] font-medium transition ${
                  aiBarOpen
                    ? 'border-[#161618] bg-[#161618] text-white'
                    : 'border-black/[0.1] bg-white text-[#161618] hover:border-black/25'
                }`}
              >
                <Sparkles className="size-3.5" />
                AI 改全文
              </button>

              <label
                title="勾选后，配音完成后将暂停让你试听确认，确认无误再扣费做人物口型"
                className="flex cursor-pointer items-center gap-1.5 rounded-full border border-black/[0.08] bg-white px-2.5 py-1 text-[11.5px] text-[#52525b] hover:text-[#161618]"
              >
                <input
                  type="checkbox"
                  checked={pauseAfterAudio}
                  onChange={(e) => setPauseAfterAudio(e.target.checked)}
                  className="size-3 accent-[#161618]"
                />
                <span>先配音试听</span>
              </label>

              <button
                type="button"
                disabled={approving || checkingPreflight}
                onClick={handleOpenApproveConfirm}
                className="flex h-[34px] cursor-pointer items-center gap-1.5 rounded-full bg-[#161618] px-4 text-[12.5px] font-medium text-white shadow-[0_2px_8px_-2px_rgba(0,0,0,0.22)] transition hover:bg-[#2c2c30] active:scale-[0.98] disabled:opacity-50"
              >
                {approving || checkingPreflight ? (
                  <Loader2 className="size-3.5 animate-spin" />
                ) : (
                  <Check className="size-3.5" />
                )}
                <span>{checkingPreflight ? '检查就绪…' : '通过并制作'}</span>
                {detail.estimate && (
                  <span className="rounded-full bg-white/15 px-1.5 py-0.5 font-mono text-[10.5px] text-white/90">
                    ~¥{detail.estimate.est_total_cny.toFixed(1)}
                  </span>
                )}
              </button>
            </>
          )}
        </div>
      </header>

      {/* Toast & Save Error Alert */}
      <AnimatePresence>
        {(toast || saveState === 'error') && (
          <motion.div
            initial={{ opacity: 0, y: -8 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -8 }}
            className={`mx-6 mt-3 flex items-center justify-between gap-3 rounded-xl px-4 py-2.5 text-[12.5px] ${
              saveState === 'error' ? 'bg-red-600 text-white' : 'bg-[#161618] text-white'
            }`}
          >
            <div className="flex items-center gap-2">
              {saveState === 'error' && <AlertCircle className="size-4 shrink-0" />}
              <span>{saveState === 'error' ? `保存失败：${saveErrorMsg || '请检查文案规范'}` : toast}</span>
            </div>
            <div className="flex items-center gap-2">
              {saveState === 'error' && draft && (
                <button
                  type="button"
                  onClick={() => performSave(draft)}
                  className="cursor-pointer rounded-full bg-white/20 px-2.5 py-0.5 text-[11.5px] hover:bg-white/30"
                >
                  重试保存
                </button>
              )}
              <button
                type="button"
                onClick={() => {
                  setToast(null)
                  if (saveState === 'error') setSaveState('idle')
                }}
                className="text-white/70 hover:text-white"
              >
                <X className="size-3.5" />
              </button>
            </div>
    </motion.div>
        )}
      </AnimatePresence>

      {/* Slide-down Real Full-Script AI Rewrite Bar */}
      <AnimatePresence>
        {aiBarOpen && !isReadOnly && (
          <motion.div
            initial={{ opacity: 0, height: 0 }}
            animate={{ opacity: 1, height: 'auto' }}
            exit={{ opacity: 0, height: 0 }}
            className="overflow-hidden border-b border-black/[0.06] bg-white/95"
          >
            <div className="mx-auto flex max-w-[1180px] flex-wrap items-center gap-2 px-6 py-3">
              <input
                value={aiPrompt}
                onChange={(e) => setAiPrompt(e.target.value)}
                onKeyDown={(e) => e.key === 'Enter' && !aiLoading && runFullAI()}
                placeholder="输入修改方向，如：更偏家长视角、开头更有代入感、节奏再紧凑一点…"
                className="h-9 min-w-[260px] flex-1 rounded-full border border-black/[0.1] bg-[#f8f8f9] px-4 text-[13px] outline-none focus:border-[#161618] focus:bg-white"
              />
              <button
                type="button"
                disabled={aiLoading || !aiPrompt.trim()}
                onClick={runFullAI}
                className="flex h-9 cursor-pointer items-center gap-1.5 rounded-full bg-[#161618] px-4 text-[12.5px] font-medium text-white hover:bg-[#2c2c30] disabled:opacity-50"
              >
                {aiLoading ? <Loader2 className="size-3.5 animate-spin" /> : <Sparkles className="size-3.5" />}
                {aiLoading ? '生成中…' : '生成候选版'}
              </button>
            </div>
    </motion.div>
        )}
      </AnimatePresence>

      {/* Full Candidate Action Banner (Direct Clean Read vs Line-by-Line Diff) */}
      <AnimatePresence>
        {fullCandidate && fullCandidate.candidate_script && (
          <motion.div
            initial={{ opacity: 0, y: -6 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -6 }}
            className="border-b border-black/[0.07] bg-[#f2f2f4] px-6 py-2.5"
          >
            <div className="mx-auto flex max-w-[1180px] flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-2 text-[12.5px] font-medium text-[#161618]">
                <span className="rounded-full bg-[#161618] px-2.5 py-0.5 text-[11px] text-white">
                  AI 候选稿 · 改了{' '}
                  {draft
                    ? draft.segments.filter((s, idx) => {
                        const c = fullCandidate.candidate_script?.segments[idx]
                        return Boolean(c && c.text.trim() !== s.text.trim() && !fullRejectedSegs[s.id])
                      }).length
                    : fullCandidate.changed_seg_ids.length}{' '}
                  句
                </span>
                {fullViewMode === 'diff' && (
                  <span className="hidden items-center gap-1.5 text-[11px] text-[#71717a] sm:inline-flex">
                    <span className="rounded bg-rose-100/90 px-1.5 py-0.5 text-rose-700 line-through">删去</span>
                    <span className="rounded bg-emerald-100/95 px-1.5 py-0.5 font-medium text-emerald-900">改为</span>
                    <span>未改字样不变</span>
                  </span>
                )}
                <span className="text-[#3f3f46]">
                  新标题：{fullCandidate.candidate_script.title_recommended.line1} /{' '}
                  {fullCandidate.candidate_script.title_recommended.line2}
                </span>
              </div>

              <div className="flex items-center gap-2">
                <div className="flex items-center gap-0.5 rounded-full border border-black/[0.08] bg-white p-0.5 text-[11.5px]">
                  <button
                    type="button"
                    onClick={() => setFullViewMode('clean')}
                    className={`flex cursor-pointer items-center gap-1 rounded-full px-2.5 py-1 font-medium ${
                      fullViewMode === 'clean' ? 'bg-[#161618] text-white' : 'text-[#52525b]'
                    }`}
                  >
                    <Eye className="size-3" />
                    直接读新版
                  </button>
                  <button
                    type="button"
                    onClick={() => setFullViewMode('diff')}
                    className={`flex cursor-pointer items-center gap-1 rounded-full px-2.5 py-1 font-medium ${
                      fullViewMode === 'diff' ? 'bg-[#161618] text-white' : 'text-[#52525b]'
                    }`}
                  >
                    <GitCompare className="size-3" />
                    查看改动
                  </button>
                </div>

                <button
                  type="button"
                  onClick={() => {
                    setFullCandidate(null)
                    setFullRejectedSegs({})
                  }}
                  className="h-8 cursor-pointer rounded-full border border-black/[0.1] bg-white px-3 text-[12px] text-[#52525b] hover:text-[#161618]"
                >
                  取消
                </button>
                <button
                  type="button"
                  onClick={adoptFullCandidate}
                  className="h-8 cursor-pointer rounded-full bg-[#161618] px-3.5 text-[12px] font-medium text-white hover:bg-[#2c2c30]"
                >
                  全部采用
                </button>
              </div>
            </div>
    </motion.div>
        )}
      </AnimatePresence>

      {/* Main Two-Column Review Workspace (Retains 「出镜 / 画面」 Labels & Left-Right Split) */}
      <div className="flex-1 overflow-y-auto px-6 py-5">
        <div className="mx-auto grid max-w-[1180px] grid-cols-1 gap-5 md:grid-cols-[minmax(0,1fr)_316px] lg:grid-cols-[minmax(0,1fr)_346px]">
          {/* Left: Clean Craft Manuscript Surface */}
          <section className="xm-surface-card relative flex flex-col p-6 sm:p-7">
            {draft ? (
              <>
                {/* Editable Title Block */}
                <div className="border-b border-black/[0.055] pb-4">
                  <input
                    value={
                      fullCandidate?.candidate_script && fullViewMode === 'clean'
                        ? fullCandidate.candidate_script.title_recommended.line1
                        : draft.title_recommended.line1
                    }
                    disabled={isReadOnly || Boolean(fullCandidate)}
                    onChange={(e) =>
                      mutateDraft((cur) => ({
                        ...cur,
                        title_recommended: { ...cur.title_recommended, line1: e.target.value },
                      }))
                    }
                    placeholder="主标题"
                    className="w-full bg-transparent text-[22px] font-semibold tracking-[-0.02em] text-[#161618] outline-none disabled:opacity-90"
                  />
                  <input
                    value={
                      fullCandidate?.candidate_script && fullViewMode === 'clean'
                        ? fullCandidate.candidate_script.title_recommended.line2
                        : draft.title_recommended.line2
                    }
                    disabled={isReadOnly || Boolean(fullCandidate)}
                    onChange={(e) =>
                      mutateDraft((cur) => ({
                        ...cur,
                        title_recommended: { ...cur.title_recommended, line2: e.target.value },
                      }))
                    }
                    placeholder="副标题"
                    className="mt-1.5 w-full bg-transparent text-[15px] text-[#71717a] outline-none focus:text-[#3f3f46]"
                  />
                </div>

                {/* Floating Exact-Offset Selection AI Bar (Dynamic Per-Sentence Contextual Chips) */}
                <AnimatePresence>
                  {selection && !isReadOnly && (
                    <motion.div
                      initial={{ opacity: 0, y: 6 }}
                      animate={{ opacity: 1, y: 0 }}
                      exit={{ opacity: 0, y: 4 }}
                      transition={prefersReduced ? { duration: 0.1 } : { type: 'spring', stiffness: 460, damping: 32 }}
                      className="sticky top-2 z-20 mt-4 rounded-2xl bg-[#161618] px-3.5 py-2 text-white shadow-[0_12px_28px_-10px_rgba(0,0,0,0.35)]"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex min-w-0 flex-wrap items-center gap-1.5">
                          <span className="max-w-[168px] truncate rounded bg-white/15 px-2 py-0.5 text-[11.5px]">
                            「{selection.span}」
                          </span>
                          <span
                            title={selSuggestLoading ? '正在结合本句与直播原话定制改法…' : selSuggestSource === 'ai' ? '已根据本句语境动态生成' : '句位智能推荐'}
                            className="inline-flex items-center text-white/55"
                          >
                            <Sparkles className={`size-3 ${selSuggestLoading ? 'animate-pulse text-amber-300' : selSuggestSource === 'ai' ? 'text-amber-300/90' : 'text-white/45'}`} />
                          </span>
                          <AnimatePresence mode="wait">
                            <motion.div
                              key={`${selSuggestSource}:${selSuggestions.map((o) => o.label).join('|')}`}
                              initial={prefersReduced ? false : { opacity: 0, y: 3 }}
                              animate={{ opacity: 1, y: 0 }}
                              exit={prefersReduced ? undefined : { opacity: 0, y: -3 }}
                              transition={{ duration: 0.16 }}
                              className="flex flex-wrap items-center gap-1.5"
                            >
                              {selSuggestions.map((opt, idx) => (
                                <motion.button
                                  key={opt.label}
                                  type="button"
                                  disabled={selLoading}
                                  initial={prefersReduced ? false : { opacity: 0, scale: 0.96 }}
                                  animate={{ opacity: 1, scale: 1 }}
                                  transition={{ duration: 0.15, delay: idx * 0.03 }}
                                  onMouseEnter={() => setHoveredSuggestion(opt)}
                                  onMouseLeave={() => setHoveredSuggestion((cur) => (cur?.label === opt.label ? null : cur))}
                                  onFocus={() => setHoveredSuggestion(opt)}
                                  onBlur={() => setHoveredSuggestion((cur) => (cur?.label === opt.label ? null : cur))}
                                  onClick={() => runSelectionAI(opt.instruction)}
                                  title={opt.hint ? `${opt.hint}\n指令：${opt.instruction}` : opt.instruction}
                                  className={`cursor-pointer rounded-full px-2.5 py-0.5 text-[11.5px] transition disabled:opacity-40 ${
                                    selSuggestLoading
                                      ? 'bg-white/10 text-white/75 hover:bg-white/20'
                                      : 'bg-white/14 text-white hover:bg-white/24'
                                  }`}
                                >
                                  {opt.label}
                                </motion.button>
                              ))}
                            </motion.div>
                          </AnimatePresence>
                          <button
                            type="button"
                            disabled={selLoading || selSuggestLoading}
                            onClick={() =>
                              void fetchSelectionSuggestions(selection, {
                                forceRefresh: true,
                                excludeLabels: selSuggestions.map((o) => o.label),
                              })
                            }
                            title="针对这句话换 3 个新改法方向"
                            className="inline-flex size-6 cursor-pointer items-center justify-center rounded-full text-white/55 transition hover:bg-white/12 hover:text-white disabled:opacity-35"
                          >
                            <RefreshCw className={`size-3 ${selSuggestLoading ? 'animate-spin' : ''}`} />
                          </button>
                        </div>
                        <div className="flex items-center gap-1.5">
                          <input
                            value={selection.customPrompt}
                            onChange={(e) => setSelection({ ...selection, customPrompt: e.target.value })}
                            onKeyDown={(e) => e.key === 'Enter' && selection.customPrompt.trim() && runSelectionAI(selection.customPrompt)}
                            placeholder="自定义改法…"
                            className="h-7 w-36 rounded-full bg-white/12 px-2.5 text-[11.5px] text-white placeholder:text-white/50 outline-none focus:bg-white/18"
                          />
                          <button
                            type="button"
                            disabled={selLoading}
                            onClick={() => runSelectionAI(selection.customPrompt.trim() || '更自然顺口')}
                            className="flex h-7 cursor-pointer items-center gap-1 rounded-full bg-white px-3 text-[11.5px] font-medium text-[#161618] disabled:opacity-50"
                          >
                            {selLoading && <Loader2 className="size-3 animate-spin" />}
                            改写
                          </button>
                          <button
                            type="button"
                            onClick={() => setSelection(null)}
                            className="p-1 text-white/60 hover:text-white"
                          >
                            <X className="size-3.5" />
                          </button>
                        </div>
                      </div>
                      <AnimatePresence>
                        {(hoveredSuggestion?.hint || selSuggestLoading) && (
                          <motion.div
                            initial={{ opacity: 0, height: 0 }}
                            animate={{ opacity: 1, height: 'auto' }}
                            exit={{ opacity: 0, height: 0 }}
                            transition={{ duration: 0.14 }}
                            className="overflow-hidden"
                          >
                            <div className="mt-1.5 flex items-center gap-1.5 border-t border-white/10 pt-1.5 text-[11px] text-white/70">
                              {hoveredSuggestion?.hint ? (
                                <>
                                  <span className="shrink-0 rounded bg-white/12 px-1.5 py-0.5 text-[10px] text-amber-200">
                                    {hoveredSuggestion.label}
                                  </span>
                                  <span className="truncate">{hoveredSuggestion.hint}</span>
                                </>
                              ) : (
                                <span className="text-white/55">正在结合上下文与直播原话定制这句话的 3 个专属改法…</span>
                              )}
                            </div>
                          </motion.div>
                        )}
                      </AnimatePresence>
                    </motion.div>
                  )}
                </AnimatePresence>

                {/* Dynamic Chaptered / Paragraph Document Flow supporting short, medium, and long tiers */}
                <div className="mt-5 space-y-5">
                  {buildDynamicSections(draft).map((sec, sIdx) => {
                    const chKey = sec.chapterId || `sec_${sIdx}`
                    const isCollapsed = Boolean(sec.chapterId && collapsedChapters[chKey])
                    const segCountInSec = sec.paraGroups.reduce((acc, g) => acc + g.length, 0)
                    return (
                      <div key={chKey} className={sec.chapterId ? 'rounded-2xl border border-black/[0.06] bg-[#fafafb]/70 p-3.5' : ''}>
                        {sec.chapterId && (
                          <button
                            type="button"
                            onClick={() => setCollapsedChapters((prev) => ({ ...prev, [chKey]: !prev[chKey] }))}
                            className="mb-2.5 flex w-full cursor-pointer items-center justify-between gap-2 text-left"
                          >
                            <div className="flex items-center gap-2">
                              <span className="rounded-full bg-[#161618] px-2 py-0.5 font-mono text-[10.5px] font-medium text-white">
                                0{sIdx + 1} · {sec.chapterLabel}
                              </span>
                              <span className="text-[13px] font-semibold text-[#161618]">{sec.chapterTitle}</span>
                              <span className="text-[11px] text-[#71717a]">{segCountInSec} 句</span>
                            </div>
                            <ChevronDown className={`size-4 text-[#71717a] transition-transform ${isCollapsed ? '-rotate-90' : ''}`} />
                          </button>
                        )}
                        {!isCollapsed && (
                          <div className="space-y-4">
                            {sec.paraGroups.map((indices, pIdx) => (
                              <div key={`${chKey}-p${pIdx}`} className="space-y-0.5">
                                {indices.map((segIdx) => {
                                  const seg = draft.segments[segIdx]
                                  if (!seg) return null
                                  const candSeg = fullCandidate?.candidate_script?.segments[segIdx]
                                  const isRejected = Boolean(fullRejectedSegs[seg.id])
                                  const hasFullChange = Boolean(
                                    candSeg && candSeg.text.trim() !== seg.text.trim() && !isRejected
                                  )
                                  const hasSelDiff = selCandidate?.seg_idx === segIdx
                                  const badge = visualBadgeStyle(seg.visual_type)
                                  const hasSegErr = errorSegNums.has(segIdx + 1)

                                  return (
                                    <div
                                      key={seg.id}
                                      className={`group relative flex items-start gap-3 rounded-xl px-2 py-1 transition ${
                                        hasSegErr
                                          ? 'bg-red-50/75 ring-1 ring-red-400/80'
                                          : 'hover:bg-[#f8f8f9]'
                                      }`}
                                    >
                                      <div className="mt-1.5 flex w-11 shrink-0 items-center justify-end">
                                        <span className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${badge.cls}`}>
                                          {badge.label}
                                        </span>
                                      </div>

                                      <div className="min-w-0 flex-1">
                                        {hasSelDiff && selCandidate ? (
                                          <div className="rounded-xl border border-black/[0.1] bg-[#f8f8f9] p-3 text-[15px] leading-[1.8]">
                                            <div className="mb-1.5 flex items-center justify-between gap-2">
                                              <span className="text-[11.5px] text-[#52525b]">
                                                局部改写候选{selCandidate.reason ? ` · ${selCandidate.reason}` : ''}
                                              </span>
                                              <div className="flex items-center gap-1.5">
                                                <button
                                                  type="button"
                                                  onClick={() => setSelCandidate(null)}
                                                  className="cursor-pointer rounded-full border border-black/[0.1] bg-white px-2.5 py-0.5 text-[11px] text-[#52525b]"
                                                >
                                                  取消
                                                </button>
                                                <button
                                                  type="button"
                                                  onClick={adoptSelectionCandidate}
                                                  className="cursor-pointer rounded-full bg-[#161618] px-2.5 py-0.5 text-[11px] text-white"
                                                >
                                                  采用
                                                </button>
                                              </div>
                                            </div>
                                            <p>
                                              {seg.text.slice(0, selCandidate.start_offset)}
                                              <InlineDiffText
                                                oldText={selCandidate.original_span}
                                                newText={selCandidate.replacement_span}
                                                inlineOnly
                                              />
                                              {seg.text.slice(selCandidate.end_offset)}
                                            </p>
                                          </div>
                                        ) : hasFullChange && candSeg ? (
                                          fullViewMode === 'clean' ? (
                                            <div className="rounded-xl bg-[#f4f4f6]/80 px-2.5 py-1.5 text-[15px] leading-[1.8] text-[#161618]">
                                              {candSeg.text}
                                            </div>
                                          ) : (
                                            <div className="rounded-xl border border-black/[0.08] bg-[#f8f8f9] px-3 py-2.5 text-[15px] leading-[1.8]">
                                              <InlineDiffText oldText={seg.text} newText={candSeg.text} />
                                              <div className="mt-2 flex items-center gap-2">
                                                <button
                                                  type="button"
                                                  onClick={() =>
                                                    setFullRejectedSegs((prev) => ({ ...prev, [seg.id]: true }))
                                                  }
                                                  className="inline-flex cursor-pointer items-center gap-1 rounded-full border border-black/[0.1] bg-white px-2.5 py-0.5 text-[11px] text-[#52525b] hover:text-[#161618]"
                                                >
                                                  <RotateCcw className="size-3" />
                                                  保留原句
                                                </button>
                                              </div>
                                            </div>
                                          )
                                        ) : (
                                          <>
                                            <AutoTextarea
                                              value={seg.text}
                                              disabled={isReadOnly}
                                              onSelect={(e) => handleTextSelect(segIdx, e)}
                                              onChange={(val) => {
                                                mutateDraft((cur) => {
                                                  cur.segments[segIdx].text = val
                                                  return cur
                                                })
                                              }}
                                              className="block w-full resize-none overflow-hidden bg-transparent py-0.5 text-[15px] leading-[1.8] text-[#161618] outline-none disabled:cursor-default"
                                            />
                                            {seg.visual_type === 'info_card' && seg.card_spec && (
                                              <div className="mt-1 mb-1.5 rounded-xl border border-amber-200/80 bg-amber-50/55 px-3 py-2 text-[11.5px] text-[#52525b]">
                                                <div className="flex flex-wrap items-center gap-2">
                                                  <span className="rounded bg-amber-200/70 px-1.5 py-0.5 font-mono text-[10px] font-medium text-amber-900">
                                                    {seg.card_spec.template}
                                                  </span>
                                                  <input
                                                    value={seg.card_spec.heading || ''}
                                                    disabled={isReadOnly}
                                                    onChange={(e) =>
                                                      mutateDraft((cur) => {
                                                        const cs = cur.segments[segIdx].card_spec
                                                        if (cs) cs.heading = e.target.value
                                                        return cur
                                                      })
                                                    }
                                                    placeholder="信息卡标题"
                                                    className="min-w-[160px] flex-1 bg-transparent font-medium text-[#161618] outline-none"
                                                  />
                                                </div>
                                                {seg.card_spec.items && seg.card_spec.items.length > 0 && (
                                                  <div className="mt-1 flex flex-wrap gap-1.5 text-[11px] text-[#71717a]">
                                                    {seg.card_spec.items.map((it, ii) => (
                                                      <span key={ii} className="rounded-md bg-white/80 px-2 py-0.5">
                                                        {ii + 1}. {it}
                                                      </span>
                                                    ))}
                                                  </div>
                                                )}
                                              </div>
                                            )}
                                          </>
                                        )}
                                      </div>
                                    </div>
                                  )
                                })}
                              </div>
                            ))}
                          </div>
                        )}
                      </div>
                    )
                  })}
                </div>

                {/* Quiet Document Footer */}
                <div className="mt-6 flex flex-wrap items-center justify-between gap-2 border-t border-black/[0.055] pt-4 text-[12px] text-[#71717a]">
                  <div className="flex flex-wrap items-center gap-2.5">
                    <span>{totalChars} 字</span>
                    <span className="text-black/20">·</span>
                    <span>约 {Math.round(totalChars / 5.7)} 秒</span>
                    <span className="text-black/20">·</span>
                    <span>{draft.segments.length} 句</span>
                    {detail.estimate && (
                      <>
                        <span className="text-black/20">·</span>
                        <span>预估费用 ¥{detail.estimate.est_total_cny.toFixed(2)}（约 {detail.estimate.est_wall_min} 分钟）</span>
                      </>
                    )}
                    <span className="text-black/20">·</span>
                    <span className="font-mono">v{scriptRev}</span>
                  </div>
                  <span>
                    {isReadOnly
                      ? '只读模式'
                      : saveState === 'saving'
                        ? '保存中…'
                        : saveState === 'saved'
                          ? '已自动保存'
                          : saveState === 'error'
                            ? '保存失败'
                            : '划选句中文字可局部 AI 改写'}
                  </span>
                </div>
              </>
            ) : detail.nodes?.script?.status === 'running' || detail.nodes?.script?.status === 'pending' ? (
              <div className="flex flex-col items-center justify-center py-20 text-center">
                <div className="flex size-10 items-center justify-center rounded-2xl bg-[#161618] text-white shadow-sm">
                  <Loader2 className="size-4 animate-spin" />
                </div>
                <p className="mt-3.5 text-[14px] font-semibold text-[#141416]">AI 正在基于右侧直播原话撰写口播稿…</p>
                <p className="mt-1 text-[12px] text-[#71717a]">写完通过质检后会自动刷新展示在这里，无需手动刷新</p>
              </div>
            ) : (
              <div className="py-16 text-center text-[13px] text-[#9c9ca5]">暂无文案</div>
            )}
          </section>

          {/* Right: Topic Direction + Expandable Livestream Source Quotes / Revision History */}
          <aside className="flex flex-col gap-3.5 self-start">
            {(detail.topic?.topic_brief || detail.topic?.hook || detail.topic?.core_points?.length) && (
              <div className="xm-surface-card p-4">
                <div className="text-[11.5px] font-medium text-[#71717a]">选题方向</div>
                <div className="mt-1.5 text-[13.5px] font-semibold leading-[1.5] text-[#161618]">
                  {detail.topic.title_line1 || detail.title_line1}
                </div>
                {detail.topic.hook && (
                  <p className="mt-1.5 text-[12.5px] leading-[1.65] text-[#52525b]">{detail.topic.hook}</p>
                )}
                {detail.topic.core_points?.length ? (
                  <ul className="mt-2.5 space-y-1.5 border-t border-black/[0.055] pt-2.5">
                    {detail.topic.core_points.slice(0, 3).map((pt, idx) => (
                      <li key={idx} className="flex items-start gap-2 text-[12px] leading-[1.55] text-[#3f3f46]">
                        <span className="mt-1.5 size-1 shrink-0 rounded-full bg-[#161618]/50" />
                        <span>{pt}</span>
                      </li>
                    ))}
                  </ul>
                ) : detail.topic.topic_brief ? (
                  <p className="mt-1.5 text-[12.5px] leading-[1.65] text-[#52525b]">{detail.topic.topic_brief}</p>
                ) : null}
              </div>
            )}

            <div className="xm-surface-card flex flex-col p-4">
              <div className="flex items-center gap-1 rounded-full bg-[#efeff2] p-1">
                {[
                  { id: 'quotes' as const, label: '原文依据' },
                  { id: 'history' as const, label: '修改记录' },
                ].map((t) => (
                  <button
                    key={t.id}
                    type="button"
                    onClick={() => setRightTab(t.id)}
                    className={`flex-1 cursor-pointer rounded-full py-1 text-[12px] font-medium transition ${
                      rightTab === t.id ? 'bg-white text-[#161618] shadow-xs' : 'text-[#71717a]'
                    }`}
                  >
                    {t.label}
                  </button>
                ))}
              </div>

              {rightTab === 'quotes' ? (
                <div className="mt-4 space-y-3">
                  <div className="flex items-center justify-between text-[12px] text-[#71717a]">
                    <span className="font-medium text-[#161618]">{detail.source_quotes?.live_name || detail.live_name}</span>
                    <span>{detail.source_quotes?.excerpts?.length || 0} 处摘录</span>
                  </div>
                  {detail.source_quotes?.excerpts?.length ? (
                    detail.source_quotes.excerpts.map((ex, i) => {
                      const isExp = Boolean(expandedQuotes[i])
                      const content = isExp ? ex.full_text || ex.text : ex.text
                      const canExpand = Boolean(ex.full_text && ex.full_text.length > ex.text.length) || ex.text.length > 140
                      return (
                        <div
                          key={i}
                          className="rounded-xl border border-black/[0.06] bg-[#f8f8f9] p-3 text-[12.5px] leading-[1.72] text-[#3f3f46]"
                        >
                          <div className="mb-1 flex items-center justify-between font-mono text-[10.5px] text-[#9c9ca5]">
                            <span>
                              第 {ex.line_start}–{ex.line_end} 行
                            </span>
                            {canExpand && (
                              <button
                                type="button"
                                onClick={() => setExpandedQuotes((prev) => ({ ...prev, [i]: !prev[i] }))}
                                className="cursor-pointer font-sans text-[11px] text-[#52525b] hover:text-[#161618]"
                              >
                                {isExp ? '收起' : '展开'}
                              </button>
                            )}
                          </div>
                          <p className={isExp ? 'whitespace-pre-wrap' : 'line-clamp-5'}>{content}</p>
                        </div>
                      )
                    })
                  ) : (
                    <div className="py-8 text-center text-[12px] text-[#9c9ca5]">暂无关联直播原文</div>
                  )}
                </div>
              ) : (
                <div className="mt-4 space-y-2 text-[12px] text-[#71717a]">
                  {detail.script_revisions?.length ? (
                    [...detail.script_revisions].reverse().map((r) => (
                      <div key={r.rev} className="rounded-xl bg-[#f8f8f9] p-3">
                        <div className="flex items-center justify-between font-medium text-[#161618]">
                          <span>
                            v{r.rev} · {humanizeRevisionNote(r.note)}
                          </span>
                        </div>
                        <div className="mt-0.5 font-mono text-[10.5px] text-[#9c9ca5]">
                          {formatLocalRevisionTime(r.saved_at)}
                        </div>
                      </div>
                    ))
                  ) : (
                    <div className="rounded-xl bg-[#f8f8f9] p-3">
                      <div className="font-medium text-[#161618]">当前版本 v{scriptRev}</div>
                      <div className="mt-0.5 text-[11.5px]">本次会话可撤销步数：{undoStack.length}</div>
                    </div>
                  )}
                </div>
              )}
            </div>
          </aside>
        </div>
      </div>

      <DerivativeModal
        open={derivOpen}
        runId={detail.run_id}
        title={detail.mother_title || detail.title_line1}
        liveName={detail.live_name}
        existingCount={detail.mother_existing_count || 1}
        onClose={() => setDerivOpen(false)}
        onSubmitted={(n) => {
          flash(`已开始生成 ${n} 篇不同角度衍生文案，返回列表即可逐条审稿`)
          onSaved()
        }}
      />

      {/* Pre-Production Preflight & Cost Confirmation Modal (UX-05) */}
      <AnimatePresence>
        {preflightModal && (
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            onClick={() => !approving && setPreflightModal(null)}
            className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 p-4 backdrop-blur-[2px]"
          >
            <motion.div
              initial={{ opacity: 0, scale: 0.96, y: 8 }}
              animate={{ opacity: 1, scale: 1, y: 0 }}
              exit={{ opacity: 0, scale: 0.96, y: 8 }}
              transition={{ duration: 0.16 }}
              onClick={(e) => e.stopPropagation()}
              className="w-full max-w-[520px] rounded-[22px] border border-black/[0.08] bg-white p-6 shadow-[0_24px_60px_-20px_rgba(0,0,0,0.28)]"
            >
              <div className="flex items-start justify-between gap-3">
                <div className="flex items-center gap-2.5">
                  <div
                    className={`flex size-9 shrink-0 items-center justify-center rounded-xl ${
                      preflightModal.ready ? 'bg-emerald-50 text-emerald-700' : 'bg-red-50 text-red-600'
                    }`}
                  >
                    {preflightModal.ready ? <ShieldCheck className="size-5" /> : <AlertCircle className="size-5" />}
                  </div>
                  <div>
                    <h3 className="text-[15.5px] font-semibold text-[#141416]">
                      {preflightModal.ready ? '确认制作参数并启动' : '制作前检查未通过（尚未锁定或扣费）'}
                    </h3>
                    <p className="text-[12px] text-[#71717a]">{preflightModal.summary_zh}</p>
                  </div>
                </div>
                <button
                  type="button"
                  disabled={approving}
                  onClick={() => setPreflightModal(null)}
                  className="flex size-8 cursor-pointer items-center justify-center rounded-full text-[#71717a] hover:bg-[#f2f2f4]"
                >
                  <X className="size-4" />
                </button>
              </div>

              {/* Production Cost & Engine Summary */}
              {(() => {
                const est = preflightModal.estimate || detail.estimate
                const lsName = preflightModal.lipsync_provider === 'runninghub' ? 'RunningHub' : 'WaveSpeedAI'
                return (
                  <div className="mt-4 rounded-2xl border border-black/[0.07] bg-[#fafafa] p-3.5 text-[12px] text-[#3f3f46]">
                    <div className="grid grid-cols-2 gap-2.5">
                      <div>
                        <span className="text-[#71717a]">人物口型引擎：</span>
                        <span className="font-semibold text-[#141416]">{lsName}</span>
                      </div>
                      {est && (
                        <>
                          <div>
                            <span className="text-[#71717a]">成片规格：</span>
                            <span className="font-semibold text-[#141416]">
                              {est.tier_label} · 约 {Math.round(est.est_duration_sec)} 秒
                            </span>
                          </div>
                          <div>
                            <span className="text-[#71717a]">预估总费用：</span>
                            <span className="font-mono font-semibold text-[#141416]">
                              约 ¥{est.est_total_cny.toFixed(2)}
                            </span>
                          </div>
                          <div>
                            <span className="text-[#71717a]">预计耗时：</span>
                            <span className="font-mono font-medium text-[#141416]">约 {est.est_wall_min} 分钟</span>
                          </div>
                        </>
                      )}
                    </div>
                  </div>
                )
              })()}

              {/* Blocking Items (if any) */}
              {preflightModal.blocking.length > 0 && (
                <div className="mt-3.5 space-y-2">
                  {preflightModal.blocking.map((b) => (
                    <div key={b.code} className="rounded-xl border border-red-200 bg-red-50/85 p-3 text-[12px]">
                      <div className="font-semibold text-red-800">{b.title}</div>
                      <div className="mt-0.5 text-red-700/90">{b.detail}</div>
                    </div>
                  ))}
                </div>
              )}

              {/* Non-Blocking Warnings */}
              {preflightModal.warnings.length > 0 && (
                <div className="mt-3 space-y-1.5">
                  {preflightModal.warnings.map((w) => (
                    <div key={w.code} className="rounded-xl border border-amber-200/80 bg-amber-50/75 px-3 py-2 text-[11.5px] text-amber-900">
                      <span className="font-semibold">{w.title}：</span>
                      {w.detail}
                    </div>
                  ))}
                </div>
              )}

              {/* Pause-after-audio option inside confirmation */}
              {preflightModal.ready && (
                <label className="mt-3.5 flex cursor-pointer items-start gap-2 rounded-xl border border-black/[0.07] bg-white px-3 py-2.5 text-[12px] text-[#3f3f46]">
                  <input
                    type="checkbox"
                    checked={pauseAfterAudio}
                    onChange={(e) => setPauseAfterAudio(e.target.checked)}
                    className="mt-0.5 size-3.5 accent-[#161618]"
                  />
                  <span>
                    <strong className="font-medium text-[#141416]">先配音试听再做口型</strong>
                    <span className="block text-[11px] text-[#71717a]">
                      勾选后将在 MiniMax 配音完成后暂停，等你试听确认无误再扣费做人物口型。
                    </span>
                  </span>
                </label>
              )}

              <div className="mt-5 flex flex-wrap items-center justify-end gap-2">
                <button
                  type="button"
                  disabled={approving}
                  onClick={() => setPreflightModal(null)}
                  className="h-9 cursor-pointer rounded-full px-4 text-[12.5px] font-medium text-[#52525b] hover:bg-[#f2f2f4]"
                >
                  取消
                </button>
                {!preflightModal.ready ? (
                  <>
                    {preflightModal.blocking.some((b) => b.action === 'broll') && onOpenBroll && (
                      <button
                        type="button"
                        onClick={() => {
                          setPreflightModal(null)
                          onOpenBroll()
                        }}
                        className="flex h-9 cursor-pointer items-center gap-1.5 rounded-full border border-black/[0.12] bg-white px-4 text-[12.5px] font-medium text-[#161618] hover:bg-[#f2f2f4]"
                      >
                        前往素材库
                      </button>
                    )}
                    {onOpenSettings && (
                      <button
                        type="button"
                        onClick={() => {
                          const firstPid = preflightModal.blocking.find((b) => b.provider_id)?.provider_id
                          setPreflightModal(null)
                          onOpenSettings(firstPid)
                        }}
                        className="flex h-9 cursor-pointer items-center gap-1.5 rounded-full bg-[#161618] px-5 text-[12.5px] font-medium text-white hover:bg-[#2c2c30]"
                      >
                        <Settings className="size-3.5" />
                        前往设置补齐配置
                      </button>
                    )}
                  </>
                ) : (
                  <button
                    type="button"
                    disabled={approving}
                    onClick={executeApproveAndProduce}
                    className="flex h-9 cursor-pointer items-center gap-1.5 rounded-full bg-[#161618] px-5 text-[12.5px] font-medium text-white hover:bg-[#2c2c30] disabled:opacity-50"
                  >
                    {approving ? <Loader2 className="size-3.5 animate-spin" /> : <Check className="size-3.5" />}
                    {approving ? '正在启动…' : '确认并开始制作'}
                  </button>
                )}
              </div>
            </motion.div>
          </motion.div>
        )}
      </AnimatePresence>
    </motion.div>
  )
}
