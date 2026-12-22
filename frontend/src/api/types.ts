export type VideoInfo = {
  video_id: string
  filename: string
  size_bytes: number
  duration_ms: number
  width: number
  height: number
  fps: number
  codec: string
  status: string
  preview_url: string
  sampling?: {
    width: number
    height: number
    frames: number
    visual_budget: number
    estimated_video_tokens: number
    processing_ms: number
  } | null
}

export type SessionInfo = {
  session_id: string
  video_id: string
  model: string
  worker_id?: string | null
  turn_count: number
  status: string
}

export type FocusMode = 'auto' | 'last' | 'compare' | 'global'
export type FocusClip = {
  start_ms: number
  end_ms: number
  width: number
  height: number
  frames: number
  processing_ms: number
  cache_status?: 'miss' | 'hit' | 'prefetch' | 'wait' | 'resize' | 'off'
  video_tokens?: number | null
}

export type TurnMetrics = {
  worker_response_id?: string | null
  request_id?: string | null
  timing?: {
    admission_wait_ms?: number | null
    admission_reason?: string | null
    session_queue_ms?: number | null
    foreground_queue_ms?: number | null
    engine_queue_ms?: number | null
    tpot_ms?: number | null
    ttft_ms?: number | null
    queue_ms?: number | null
    prefill_ms?: number | null
    decode_ms?: number | null
    total_ms?: number | null
  }
  cache?: {
    fast_path?: boolean | null
    predicted_cached_tokens?: number | null
    prediction_source?: string | null
    prediction_error_tokens?: number | null
    predicted_prefill_tokens?: number | null
    actual_prefill_tokens?: number | null
    prefix_cache_queries?: number | null
    prefix_hit_tokens?: number | null
    prefix_hit_ratio?: number | null
    mm_cache_queries?: number | null
    mm_cache_hits?: number | null
    mm_cache_hit_ratio?: number | null
    attribution?: string | null
    encoder_recompute?: boolean | null
  }
  context?: {
    prompt_tokens?: number | null
    estimated_prompt_tokens?: number | null
    count_source?: 'vllm_tokenize' | 'estimate'
    original_prompt_tokens?: number | null
    preflight_prompt_tokens?: number | null
    prompt_budget?: number | null
    stripped_protected_text?: boolean
    max_tokens?: number | null
    max_model_len?: number | null
    remaining_tokens?: number | null
    history_messages?: number | null
    trimmed_messages?: number | null
    trimmed_turns?: number | null
    protected_video?: boolean
    status?: 'ok' | 'trimmed' | 'overflow' | string
  }
  focus?: FocusClip | null
  focus_clips?: FocusClip[]
  focus_source?: 'global' | 'timestamp' | 'followup' | 'previous' | 'compare' | null
  usage?: {
    prompt_tokens?: number | null
    completion_tokens?: number | null
    video_tokens?: number | null
    global_video_tokens?: number | null
    local_video_tokens?: number | null
  }
}

export type Turn = {
  question: string
  answer: string
  mode: FocusMode
  status: 'streaming' | 'complete' | 'error' | 'stopped'
  error?: string
  metrics?: TurnMetrics
  worker?: string
  requestId?: string
  turnId?: string
  submitted?: string
}

export type StreamEvent =
  | { type: 'meta'; data: { session_id: string; turn_id: string; worker_id: string; request_id: string } }
  | { type: 'token'; data: { text: string } }
  | { type: 'metrics'; data: { metrics: TurnMetrics } }
  | { type: 'done'; data: { turn_id: string } }
  | { type: 'error'; data: { code: string; message: string } }

export type HealthInfo = {
  status: string
  component: string
  detail?: string | null
}
