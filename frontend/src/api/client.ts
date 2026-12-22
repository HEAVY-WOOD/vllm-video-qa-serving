import type { FocusMode, HealthInfo, SessionInfo, StreamEvent, VideoInfo } from './types'

const jsonHeaders = { 'Content-Type': 'application/json' }

async function parseError(response: Response): Promise<never> {
  let detail = `${response.status} ${response.statusText}`
  try {
    const body = (await response.json()) as { detail?: string }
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
  const data = (await response.json()) as Omit<VideoInfo, 'preview_url'>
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
    body: JSON.stringify({
      question,
      max_tokens: maxTokens,
      stream: true,
      ...(focusMode === 'auto' ? {} : { focus_mode: focusMode }),
    }),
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
  let completed = false

  try {
    while (true) {
      const { value, done } = await reader.read()
      if (done) {
        completed = true
        break
      }
      buffer += decoder.decode(value, { stream: true })
      const parts = buffer.split(/\r?\n\r?\n/)
      buffer = parts.pop() ?? ''
      for (const block of parts) {
        let eventName = ''
        let data = ''
        for (const line of block.split(/\r?\n/)) {
          if (line.startsWith('event:')) eventName = line.slice(6).trim()
          if (line.startsWith('data:')) data += line.slice(5).trim()
        }
        // SSE comments and future event types must not change the current turn.
        if (!data || !['meta', 'token', 'metrics', 'error', 'done'].includes(eventName)) continue
        const payload = JSON.parse(data)
        if (eventName === 'meta' && payload.session_id !== sessionId)
          throw new Error('会话标识不匹配，请重试。')
        if (eventName === 'done') completed = true
        yield { type: eventName, data: payload } as StreamEvent
      }
    }
  } finally {
    // Cancel interrupted reads only. The gateway closes completed responses after done.
    if (!completed) await reader.cancel().catch(() => {})
    reader.releaseLock()
  }
}
