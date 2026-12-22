import type { SessionInfo, StreamEvent, VideoInfo } from './types'

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms))

export async function mockUpload(file: File): Promise<VideoInfo> {
  await sleep(450)
  return {
    video_id: `mock-video-${Date.now()}`,
    filename: file.name,
    size_bytes: file.size,
    duration_ms: 92_400,
    width: 1920,
    height: 1080,
    fps: 30,
    codec: 'h264',
    status: 'ready',
    preview_url: URL.createObjectURL(file),
  }
}

export async function mockCreateSession(videoId: string): Promise<SessionInfo> {
  await sleep(180)
  return {
    session_id: `mock-session-${Date.now()}`,
    video_id: videoId,
    model: 'qwen2.5-vl-7b-instruct',
    worker_id: 'mock-worker-0',
    turn_count: 0,
    status: 'created',
  }
}

export async function* mockStreamTurn(
  sessionId: string,
  question: string,
  turnIndex: number,
  signal: AbortSignal,
): AsyncGenerator<StreamEvent> {
  const requestId = `${sessionId}:turn_${String(turnIndex + 1).padStart(4, '0')}`
  const answer = `这是第 ${turnIndex + 1} 轮 mock 回答。\n\n我已经收到你的问题：**${question}**\n\n当前页面正在验证视频上传、会话保持和 SSE 增量渲染。接入真实 Gateway 后，这段内容会替换为 Qwen2.5-VL 的实际回答。`
  yield { type: 'meta', data: { session_id: sessionId, turn_id: `turn_${String(turnIndex + 1).padStart(4, '0')}`, worker_id: 'mock-worker-0', request_id: requestId } }
  for (const token of answer.match(/.{1,3}/gs) ?? [answer]) {
    if (signal.aborted) throw new DOMException('Request cancelled', 'AbortError')
    await sleep(45)
    yield { type: 'token', data: { text: token } }
  }
  yield {
    type: 'metrics',
    data: {
      metrics: {
        request_id: requestId,
        timing: { ttft_ms: 36.7, queue_ms: 4.2, prefill_ms: 32.5, decode_ms: 410.1, total_ms: 451.4 },
        usage: { prompt_tokens: 32 + question.length, completion_tokens: answer.length },
        context: {
          prompt_tokens: 32 + question.length,
          estimated_prompt_tokens: 32 + question.length,
          max_tokens: 256,
          max_model_len: 8192,
          remaining_tokens: Math.max(0, 8192 - (32 + question.length) - 256),
          history_messages: turnIndex * 2,
          trimmed_messages: 0,
          trimmed_turns: 0,
          protected_video: true,
          status: 'ok',
        },
        cache: {
          prefix_cache_queries: turnIndex,
          prefix_hit_tokens: turnIndex ? 1280 : 0,
          prefix_hit_ratio: turnIndex ? 0.88 : 0,
          mm_cache_queries: turnIndex + 1,
          mm_cache_hits: turnIndex,
          mm_cache_hit_ratio: turnIndex ? 1 : 0,
          attribution: 'mock',
        },
      },
    },
  }
  yield { type: 'done', data: { turn_id: `turn_${String(turnIndex + 1).padStart(4, '0')}` } }
}
