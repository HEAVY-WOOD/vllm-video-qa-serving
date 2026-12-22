import type { FocusMode, HealthInfo, SessionInfo, StreamEvent, VideoInfo } from './types'

const jsonHeaders = { 'Content-Type': 'application/json' }

async function parseError(response: Response): Promise<never> {
  let detail = `${response.status} ${response.statusText}`
  try {
    const body = await response.json() as { detail?: string }
    if (body.detail) detail = body.detail
  } catch {
    // Keep the HTTP status when the server did not return JSON.
  }
  throw new Error(detail)
}

export async function uploadVideo(file: File): Promise<VideoInfo> {
  const form = new FormData()
  form.append('file', file)
  const response = await fetch('/v1/videos', { method: 'POST', body: form })
  if (!response.ok) return parseError(response)
  const data = await response.json() as Omit<VideoInfo, 'preview_url'>
  return { ...data, preview_url: URL.createObjectURL(file) }
}

export async function createSession(videoId: string): Promise<SessionInfo> {
  const response = await fetch('/v1/sessions', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({ video_id: videoId }),
  })
  if (!response.ok) return parseError(response)
  return response.json() as Promise<SessionInfo>
}

export async function getHealth(): Promise<HealthInfo> {
  const response = await fetch('/readyz', { cache: 'no-store' })
  if (!response.ok) return parseError(response)
  return response.json() as Promise<HealthInfo>
}

export async function* streamTurn(
  sessionId: string,
  question: string,
  signal: AbortSignal,
  maxTokens = 256,
  focusMode: FocusMode = 'auto',
): AsyncGenerator<StreamEvent> {
  const response = await fetch(`/v1/sessions/${sessionId}/turns`, {
    method: 'POST',
    headers: { ...jsonHeaders, Accept: 'text/event-stream' },
    body: JSON.stringify({ question, max_tokens: maxTokens, stream: true, ...(focusMode === 'auto' ? {} : {focus_mode: focusMode}) }),
    signal,
  })
  if (!response.ok) {
    await parseError(response)
    return
  }
  if (!response.body) throw new Error('Gateway returned an empty stream')

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let eventName = ''

  try {
    while (true) {
      const { value, done } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      const parts = buffer.split(/\r?\n\r?\n/)
      buffer = parts.pop() ?? ''
      for (const block of parts) {
        let data = ''
        for (const line of block.split(/\r?\n/)) {
          if (line.startsWith('event:')) eventName = line.slice(6).trim()
          if (line.startsWith('data:')) data += line.slice(5).trim()
        }
        if (!eventName || !data) continue
        yield { type: eventName as StreamEvent['type'], data: JSON.parse(data) } as StreamEvent
        eventName = ''
      }
    }
  } finally {
    reader.releaseLock()
  }
}
