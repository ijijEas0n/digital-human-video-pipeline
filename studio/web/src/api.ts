import type { BrollItem, Phase0Samples, RunDetail, RunSummary, ScriptDoc } from './types'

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
  saveScript: (runId: string, script: ScriptDoc) =>
    req(`/api/video/runs/${encodeURIComponent(runId)}/script`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(script),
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
    }>('/api/video/transcripts'),
  getPhase0Samples: () => req<Phase0Samples>('/api/video/phase0-samples'),
  mediaUrl: (runId: string, relPath: string, bust?: string | number) =>
    `/api/video/runs/${encodeURIComponent(runId)}/media/${relPath}${bust ? `?t=${bust}` : ''}`,
}
