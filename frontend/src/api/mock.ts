import { compareIntent, previousIntent, wholeVideo, keyOf } from '../turns'
import type { FocusClip, FocusMode, SessionInfo, StreamEvent, Turn, TurnMetrics, VideoInfo } from './types'

export const sample: VideoInfo = {
  video_id: 'pottery',
  filename: '陶碗拉坯的过程',
  duration_ms: 310000,
  width: 1182,
  height: 663,
  fps: 0,
  size_bytes: 0,
  codec: '静帧',
  status: 'ready',
  preview_url: '',
}

// Use browser metadata for a user's actual file. Never send it to the gateway in Mock mode.
export async function mockUpload(file: File): Promise<VideoInfo> {
  const src = URL.createObjectURL(file)
  const video = document.createElement('video')
  video.preload = 'metadata'
  try {
    await new Promise<void>((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error('读取视频超时，请换一个文件。')), 15000)
      video.onloadedmetadata = () => {
        clearTimeout(timer)
        resolve()
      }
      video.onerror = () => {
        clearTimeout(timer)
        reject(new Error('浏览器无法播放此视频，请使用兼容的 MP4 文件。'))
      }
      video.src = src
    })
    if (!Number.isFinite(video.duration) || video.duration <= 0 || !video.videoWidth)
      throw new Error('无法读取视频画面或时长。')
    if (video.duration > 600) throw new Error('视频超过 10 分钟，请先裁剪。')
    return {
      video_id: 'mock-' + Date.now(),
      filename: file.name,
      size_bytes: file.size,
      duration_ms: Math.round(video.duration * 1000),
      width: video.videoWidth,
      height: video.videoHeight,
      fps: 0,
      codec: '未探测',
      status: 'ready',
      preview_url: src,
    }
  } catch (e) {
    URL.revokeObjectURL(src)
    throw e
  } finally {
    video.removeAttribute('src')
    video.load()
  }
}

export function mockCreateSession(videoId: string): SessionInfo {
  return {
    session_id: 'mock-session-' + Date.now(),
    video_id: videoId,
    model: 'Qwen2.5-VL-7B-Instruct (Mock)',
    worker_id: 'mock-worker-0',
    turn_count: 0,
    status: 'created',
  }
}

export const pairQuestion = '比较这两段，陶坯发生了什么变化？'
export const demoQuestions = [
  '这个视频展示了什么？',
  '01:18 时，陶坯是什么形状？',
  '到 03:42 呢？',
  pairQuestion,
]
const demoAnswers = [
  '师傅在陶轮上拉坯，先把陶泥拉成直筒，再慢慢撑开碗口。',
  '陶坯像一个高而窄的圆筒，两侧几乎垂直。师傅正用双手扶住外壁，让坯身保持笔直。',
  '碗口已经明显向外张开，边沿圆润。师傅用手指托住内外两侧，慢慢修整碗口。',
  '陶坯从高而窄的直筒变成了低而宽的碗。最明显的变化在上半部，原本接近垂直的侧壁逐渐向外展开。',
]

export function mockTurn(
  video: VideoInfo,
  question: string,
  mode: FocusMode,
  recent: FocusClip[],
  id: string,
  active = true,
): Turn {
  const demo = video === sample
  const result = resolveMockClips(video, question, mode, recent, active)
  const { clips, reason } = result
  const pair = clips.length === 2
  const code = demoQuestions.indexOf(question)
  let answer =
    'Mock 模式已收到问题「' +
    question +
    '」。本地预览不会分析视频内容。可以指定时间定位画面，再选择两段进行比较。'
  if (demo && pair) {
    const later = clips.map((c) => (c.start_ms + c.end_ms) / 2 >= 150000)
    answer =
      later[0] === later[1]
        ? '这两处显示同一张示例静帧，请分别选择 01:18 和 03:42 观察变化。'
        : later[0]
          ? '第一段是碗口外张的陶碗，第二段是高而窄的直筒。'
          : demoAnswers[3]
  } else if (demo && code >= 0 && code !== 3) answer = demoAnswers[code]
  else if (demo && /手指/.test(question)) answer = '手指在内外两侧扶住陶坯，控制坯壁的形状。'
  else if (demo && /变化|关键步骤|全片|总结/.test(question)) answer = demoAnswers[0]
  else if (demo && clips.length === 1) answer = demoAnswers[clips[0].start_ms < 150000 ? 1 : 2]
  if (reason) answer = reason
  const prompt = clips.length ? 6144 : 4992
  const hit = pair ? 5504 : recent.length ? 4608 : 0
  const metrics: TurnMetrics = {
    request_id: id,
    focus_clips: clips,
    focus_source: result.source,
    timing: { ttft_ms: pair ? 528 : 712, queue_ms: 12, total_ms: pair ? 2310 : 2530 },
    usage: {
      prompt_tokens: prompt,
      global_video_tokens: 4608,
      local_video_tokens: clips.length ? 1152 : 0,
      video_tokens: clips.length ? 5760 : 4608,
    },
    context: {
      prompt_tokens: prompt,
      max_model_len: 8192,
      remaining_tokens: 8192 - prompt,
      max_tokens: 256,
      trimmed_messages: 0,
      count_source: 'estimate',
    },
    cache: {
      prefix_cache_queries: prompt,
      prefix_hit_tokens: hit,
      prefix_hit_ratio: hit / prompt,
      actual_prefill_tokens: prompt - hit,
      mm_cache_hit_ratio: hit ? 1 : 0,
      attribution: 'mock',
    },
  }
  return {
    question,
    answer,
    metrics,
    mode,
    turnId: id,
    worker: 'mock-worker-0',
    requestId: id,
    status: reason ? 'error' : 'complete',
    error: reason,
  }
}

export function initialExample() {
  const turns: Turn[] = []
  for (const q of demoQuestions.slice(0, 3)) {
    const past = turns.flatMap((t) => t.metrics?.focus_clips ?? [])
    turns.push(mockTurn(sample, q, 'auto', past, 'sample-' + (turns.length + 1)))
  }
  return turns
}

export async function* mockStreamTurn(
  sessionId: string,
  turn: Turn,
  signal: AbortSignal,
): AsyncGenerator<StreamEvent> {
  const id = turn.requestId!
  yield { type: 'meta', data: { session_id: sessionId, turn_id: id, worker_id: turn.worker!, request_id: id } }
  if (turn.error) {
    yield { type: 'error', data: { code: 'invalid_time', message: turn.error } }
    return
  }
  for (const text of turn.answer.match(/.{1,2}/gs) ?? []) {
    await new Promise((resolve) => setTimeout(resolve, 42))
    signal.throwIfAborted()
    yield { type: 'token', data: { text } }
  }
  yield { type: 'metrics', data: { metrics: turn.metrics! } }
  yield { type: 'done', data: { turn_id: id } }
}

function resolveMockClips(
  video: VideoInfo,
  question: string,
  mode: FocusMode,
  recent: FocusClip[],
  active: boolean,
): { clips: FocusClip[]; source: TurnMetrics['focus_source']; reason?: string } {
  const global = { clips: [], source: 'global' as const }
  if (mode === 'global') return global
  const text = question
    .replace(/：/g, ':')
    .replace(/(\d+)分(\d{1,2})秒/g, (_, m, s) => m + ':' + s.padStart(2, '0'))
  const marks = [...text.matchAll(/(?:(\d+):)?(\d+):(\d{2})/g)]
  const at = marks.map(([, h, m, s]) =>
    +s >= 60 || (h && +m >= 60) ? -1 : (Number(h || 0) * 3600 + Number(m) * 60 + Number(s)) * 1000,
  )
  const bad = { ...global, reason: '请检查时间范围，结束时间应晚于开始时间且不超过视频时长。' }
  if (at.some((v) => v < 0 || v > video.duration_ms) || marks.length === 3 || marks.length > 4) return bad
  if (
    marks.length === 1 &&
    (/\d+:\d+\s*(?:到|至|[-–—~～]|to)\s*$/i.test(text.slice(0, marks[0].index)) ||
      /^\s*(?:到|至|[-–—~～]|to)\s*\d+:/i.test(text.slice(marks[0].index! + marks[0][0].length)))
  )
    return bad
  if (marks.length === 4) {
    const join = text.slice(marks[1].index! + marks[1][0].length, marks[2].index).trim()
    if (!/^(与|和|跟|、|以及|对比|and|vs\.?)$/i.test(join)) return bad
  }
  const chosen: FocusClip[] = []
  for (let j = 0; j < marks.length; j++) {
    const t = at[j]
    if (t >= video.duration_ms) return bad
    let start = Math.max(0, Math.min(t - 2000, video.duration_ms - 4000))
    let end = Math.min(start + 4000, video.duration_ms)
    if (j + 1 < marks.length) {
      const between = text.slice(marks[j].index! + marks[j][0].length, marks[j + 1].index).trim()
      if (/^(到|至|[-–—~～]|to)$/i.test(between)) {
        start = t
        end = at[++j]
        if (end <= start) return bad
      } else if (!/^(与|和|跟|、|以及|对比|and|vs\.?)$/i.test(between)) return bad
    }
    chosen.push({
      start_ms: start,
      end_ms: end,
      width: video.width,
      height: video.height,
      frames: 8,
      video_tokens: 1152,
      processing_ms: 32,
      cache_status: 'miss',
    })
  }
  const pair =
    mode === 'compare' ||
    (mode === 'auto' &&
      compareIntent(text) &&
      (!marks.length || (recent.length > 0 && /跟刚才|和刚才|与刚才|和上[个一]段|与上一段|相比/.test(text)))) ||
    chosen.length === 2
  if (chosen.length > 2) return bad
  if (!chosen.length && mode === 'auto' && wholeVideo(text)) return global
  if (pair) {
    if (!chosen.length && !recent.length && mode === 'auto') return global
    if (!chosen.length) chosen.push(...recent)
    else if (chosen.length === 1) {
      const other = recent
        .slice()
        .reverse()
        .find((c) => keyOf(c) !== keyOf(chosen[0]))
      if (other) chosen.unshift(other)
    }
    if (chosen.length !== 2 || keyOf(chosen[0]) === keyOf(chosen[1]))
      return { ...global, reason: '比较需要两个不同的片段。' }
  } else if (!chosen.length) {
    if (mode === 'last' && !recent.length) return { ...global, reason: '请先指定一个视频时间段。' }
    if (!recent.length || (!active && mode !== 'last')) return global
    if (mode === 'auto' && recent.length > 1 && previousIntent(text))
      return {
        clips: [{ ...recent[recent.length - 2], cache_status: 'hit', processing_ms: 0, video_tokens: 1152 }],
        source: 'previous',
      }
    chosen.push(recent[recent.length - 1])
  }
  const clips = chosen.map((c) => ({
    ...c,
    video_tokens: 1152 / chosen.length,
    ...(recent.some((v) => keyOf(c) === keyOf(v)) ? { cache_status: 'hit' as const, processing_ms: 0 } : {}),
  }))
  return { clips, source: pair ? 'compare' : marks.length ? 'timestamp' : 'followup' }
}
