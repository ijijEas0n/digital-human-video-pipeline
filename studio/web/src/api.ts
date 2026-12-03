import type { BrollItem, MinedTopic, RunDetail, RunSummary, ScriptDoc } from './types'

async function req<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, init)
  if (!res.ok) {
    const txt = await res.text()
    throw new Error(txt || `HTTP ${res.status}`)
  }
  return res.json() as Promise<T>
}

export const api = {
  listRuns: () => req<{ runs: RunSummary[] }>('/api/video/runs'),
  getRun: (runId: string) => req<RunDetail>(`/api/video/runs/${encodeURIComponent(runId)}`),
  createRun: (body: {
    topic_id?: string
    title_line1: string
    title_line2?: string
    topic_brief?: string
    transcript?: string
    line_ranges?: number[][]
  }) =>
    req<RunSummary>('/api/video/runs', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  importBatchMd: () => req<{ imported: RunSummary[] }>('/api/video/runs/import-batch-md', { method: 'POST' }),
  updateTopic: (runId: string, payload: Record<string, unknown>) =>
    req(`/api/video/runs/${encodeURIComponent(runId)}/topic`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),
  saveScript: (runId: string, script: ScriptDoc) =>
    req(`/api/video/runs/${encodeURIComponent(runId)}/script`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(script),
    }),
  swapBroll: (runId: string, shotIdx: number, assetId: string) =>
    req(`/api/video/runs/${encodeURIComponent(runId)}/broll/${shotIdx}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ asset_id: assetId }),
    }),
  runAction: (runId: string, action: string, body: Record<string, unknown> = {}) =>
    req(`/api/video/runs/${encodeURIComponent(runId)}/actions/${action}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  listBroll: (kind = 'all', q = '') =>
    req<{ total: number; items: BrollItem[] }>(
      `/api/video/broll?kind=${encodeURIComponent(kind)}&q=${encodeURIComponent(q)}`
    ),
  visionIngestBroll: async (file: File) => {
    const fd = new FormData()
    fd.append('file', file)
    return req<{ approved: boolean; ingested: boolean; qc: Record<string, unknown> }>(
      '/api/video/broll/vision-ingest',
      { method: 'POST', body: fd }
    )
  },
  listTranscripts: () =>
    req<{
      transcripts: Array<{ path: string; label: string }>
      mined: { source_transcript: string; est_cost_cny: number; topics: MinedTopic[] } | null
      mine_job: { status: string; logs: string[] } | null
    }>('/api/video/transcripts'),
  mineTopics: (transcript: string, numTopics = 8) =>
    req('/api/video/topics/mine', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ transcript, num_topics: numTopics }),
    }),
  mediaUrl: (runId: string, relPath: string, bust?: string | number) =>
    `/api/video/runs/${encodeURIComponent(runId)}/media/${relPath}${bust ? `?t=${bust}` : ''}`,
}
