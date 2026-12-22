import type { FocusMode, FocusClip, StreamEvent, Turn, TurnMetrics } from './api/types'

export function stamp(ms: number) {
  const s = Math.floor(ms / 1000)
  return [Math.floor(s / 60), s % 60].map((n) => String(n).padStart(2, '0')).join(':')
}

export const range = (c: FocusClip) => stamp(c.start_ms) + ' – ' + stamp(c.end_ms)
export const keyOf = (c: FocusClip) => c.start_ms + '-' + c.end_ms
export const clipsOf = (m?: TurnMetrics) => (m?.focus_clips?.length ? m.focus_clips : m?.focus ? [m.focus] : [])

export function recentClips(turns: Turn[]) {
  const clips = new Map<string, FocusClip>()
  for (const turn of turns) {
    if (turn.status !== 'complete') continue
    for (const clip of clipsOf(turn.metrics)) {
      const key = keyOf(clip)
      clips.delete(key)
      clips.set(key, clip)
    }
  }
  return [...clips.values()].slice(-2)
}

export function applyEvent(turn: Turn, event: StreamEvent): Turn {
  switch (event.type) {
    case 'meta':
      if (turn.status === 'streaming' && turn.turnId) throw new Error('本轮重复收到请求信息，请重试。')
      return {
        ...turn,
        turnId: event.data.turn_id,
        worker: event.data.worker_id,
        requestId: event.data.request_id,
      }
    case 'token':
      return { ...turn, answer: turn.answer + event.data.text }
    case 'metrics':
      if (turn.requestId && event.data.metrics.request_id && turn.requestId !== event.data.metrics.request_id) {
        throw new Error('本轮请求标识不匹配，已忽略指标。')
      }
      return { ...turn, metrics: event.data.metrics }
    case 'error':
      throw new Error(event.data.message)
    case 'done':
      if (turn.turnId && turn.turnId !== event.data.turn_id) throw new Error('问答轮次不匹配，请重试。')
      return { ...turn, turnId: event.data.turn_id, status: 'complete' }
  }
}

export const containsTime = (clip: FocusClip, ms: number) => ms >= clip.start_ms && ms < clip.end_ms
export const timestamped = (text: string) => /\d+[:：]\d{2}|\d+分\d+秒/.test(text)
export const wholeVideo = (text: string) =>
  /全片|整个视频|整段视频|全视频|从头到尾|总体|整体|总结一下[。！？?]?$|总结视频|按.*先后顺序排列|whole video|entire video/i.test(
    text,
  )
export const compareIntent = (text: string) =>
  /比较(?=一下|刚才|之前|这|上|\s*\d+:)|对比|两[段组处]|两个(?:片段|时间段|画面|镜头)|这俩|跟刚才|和刚才|与刚才|和上一段|与上一段|相比|哪一?[段组].{0,8}(?:更|多|少)|compare|both clips/i.test(
    text,
  )
export const previousIntent = (text: string) =>
  /前一段|倒数第二段|第一段|第一组|earlier clip|first clip/i.test(text)
export const appliesSelection = (text: string) =>
  !timestamped(text) && !wholeVideo(text) && !compareIntent(text) && !previousIntent(text)
export function questionMode(text: string, mode: FocusMode): FocusMode {
  if (mode === 'global' || !text.trim()) return mode
  if (timestamped(text)) return 'auto'
  if (mode === 'compare' && wholeVideo(text)) return 'auto'
  return mode
}
export type Seek = { ms: number; clip?: FocusClip; passive?: boolean }

// A selected reference can have fallen out of the gateway's two-window memory.
// Put explicit ranges in its existing question grammar, never send file paths.
export function scopedQuestion(text: string, mode: FocusMode, selected?: FocusClip, comparison?: FocusClip[]) {
  if (mode === 'global' || mode === 'last' || timestamped(text)) return text
  const windows = mode === 'compare' ? comparison : selected && appliesSelection(text) ? [selected] : undefined
  if (!windows?.length) return text
  // The gateway accepts two points or two ranges, never three timestamps.
  // A non-integer boundary comes from clamping a point to the end of the file.
  const points = windows.some((c) => c.end_ms % 1000 !== 0 || c.start_ms % 1000 !== 0)
  if (points && windows.length === 2 && windows.some((c) => c.end_ms - c.start_ms !== 4000)) {
    throw new Error('这组历史片段无法用整秒时间戳精确复现，请重新选择两个时间点。')
  }
  const prefix = windows
    .map((c) =>
      points
        ? stamp(c.start_ms === 0 ? 0 : Math.ceil((c.start_ms + 2000) / 1000) * 1000)
        : stamp(c.start_ms) + ' 到 ' + stamp(c.end_ms),
    )
    .join(' 与 ')
  return prefix + ' ' + text
}

export function suggestions(mode: FocusMode, count: number, active: boolean, example: boolean) {
  if (mode === 'compare') return ['两个片段有哪些不同？', '哪些细节保持不变？']
  if (mode === 'global') return ['概括全片的主要内容', '按时间梳理关键步骤']
  if (active || mode === 'last') return [example ? '手指在做什么？' : '详细描述这个画面', '回到全片']
  if (count) return ['继续问最近一段', '按时间梳理关键步骤']
  return ['总结这个视频的主要内容', '视频中出现了哪些人物或物体？', '按照时间顺序描述关键事件']
}

// Counter snapshots cover a worker, so other clients may affect the delta.
// Never show an inconsistent delta as a measurement for this request.
export function prefixObservation(m: TurnMetrics) {
  const k = m.cache
  const delta = k?.attribution === 'worker_counter_delta_single_concurrency'
  const native = k?.attribution === 'vllm_request_usage'
  const prompt = m.usage?.prompt_tokens ?? m.context?.prompt_tokens
  const hit = k?.prefix_hit_tokens
  const queries = k?.prefix_cache_queries
  const mismatch =
    delta &&
    ((queries != null && prompt != null && queries !== prompt) ||
      (hit != null && queries != null && hit > queries))
  const usable =
    !mismatch &&
    (native || delta) &&
    prompt != null &&
    hit != null &&
    hit >= 0 &&
    hit <= prompt &&
    (!delta || queries === prompt)
  return {
    delta,
    mismatch,
    source: delta
      ? 'Worker 计数器差分'
      : native
        ? 'vLLM 请求用量'
        : k?.attribution === 'unavailable'
          ? '不可用'
          : k?.attribution,
    ratio: mismatch ? null : k?.prefix_hit_ratio,
    hits: mismatch ? null : hit,
    prefill: mismatch ? null : (k?.actual_prefill_tokens ?? (usable ? prompt - hit : null)),
  }
}
