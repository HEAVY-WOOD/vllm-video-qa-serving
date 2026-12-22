import { type FormEvent, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { createSession, getHealth, streamTurn, uploadVideo } from './api/client'
import { mockCreateSession, mockStreamTurn, mockUpload } from './api/mock'
import type { ChatMessage, FocusMode, HealthInfo, SessionInfo, TurnMetrics, VideoInfo } from './api/types'

type RequestStatus = 'idle' | 'uploading' | 'ready' | 'streaming' | 'error'
const useMock = import.meta.env.VITE_USE_MOCK !== 'false'

function formatBytes(value: number) {
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`
  return `${(value / 1024 / 1024).toFixed(1)} MB`
}

function formatDuration(ms: number) {
  const seconds = Math.round(ms / 1000)
  return `${Math.floor(seconds / 60)}m ${String(seconds % 60).padStart(2, '0')}s`
}

function formatTimestamp(ms: number) {
  const seconds = Math.floor(ms / 1000)
  return [Math.floor(seconds / 60), seconds % 60].map(n => String(n).padStart(2, '0')).join(':')
}

function formatMetric(value: number | null | undefined, suffix = '') {
  return value == null ? '—' : `${value.toFixed(1)}${suffix}`
}

function formatInteger(value: number | null | undefined) {
  return value == null ? '—' : Math.round(value).toLocaleString()
}

const sourceNames = {global: '全片', timestamp: '指定时间', followup: '延续追问', previous: '回看前段', compare: '双片段比较'}
const cacheNames = {hit: '缓存命中', prefetch: '预生成命中', wait: '等待预生成', resize: '缓存缩放', miss: '原片提取', off: '临时提取'}

function clipsOf(metrics?: TurnMetrics | null) {
  return metrics?.focus_clips?.length ? metrics.focus_clips : metrics?.focus ? [metrics.focus] : []
}

export default function App() {
  const [focusMode, setFocusMode] = useState<FocusMode>('auto')
  const [video, setVideo] = useState<VideoInfo | null>(null)
  const [session, setSession] = useState<SessionInfo | null>(null)
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [question, setQuestion] = useState('')
  const [status, setStatus] = useState<RequestStatus>('idle')
  const [health, setHealth] = useState<HealthInfo>({ status: 'unknown', component: 'gateway' })
  const [error, setError] = useState<string | null>(null)
  const [activeMetrics, setActiveMetrics] = useState<TurnMetrics | null>(null)
  const [workerId, setWorkerId] = useState<string>('—')
  const playerRef = useRef<HTMLVideoElement | null>(null)
  const abortRef = useRef<AbortController | null>(null)
  const conversationRef = useRef<HTMLDivElement | null>(null)
  const followLatest = useRef(true)
  const context = activeMetrics?.context
  const clips = clipsOf(activeMetrics)
  const recent = useMemo(() => {
    const unique = new Map<string, ReturnType<typeof clipsOf>[number]>()
    for (const message of messages) {
      for (const clip of clipsOf(message.metrics)) {
        const key = clip.start_ms + '-' + clip.end_ms
        unique.delete(key)
        unique.set(key, clip)
      }
    }
    return [...unique.values()].slice(-2)
  }, [messages])

  function seekTo(ms: number) {
    if (playerRef.current) {
      playerRef.current.pause()
      playerRef.current.currentTime = ms / 1000
    }
  }

  useEffect(() => {
    if (useMock) {
      setHealth({ status: 'ok', component: 'mock gateway', detail: 'VITE_USE_MOCK=true' })
      return
    }
    getHealth().then(setHealth).catch((reason: unknown) => {
      setHealth({ status: 'unavailable', component: 'gateway', detail: reason instanceof Error ? reason.message : 'request failed' })
    })
  }, [])

  useLayoutEffect(() => {
    const pane = conversationRef.current
    if (pane && followLatest.current) pane.scrollTop = pane.scrollHeight
  }, [messages])

  const lastAssistant = useMemo(
    () => [...messages].reverse().find((message) => message.role === 'assistant'),
    [messages],
  )

  async function handleFile(file: File) {
    if (!file.type.startsWith('video/')) {
      setError('请选择视频文件，例如 MP4、WebM 或 MOV。')
      return
    }
    setError(null)
    setStatus('uploading')
    setMessages([])
    setFocusMode('auto')
    setSession(null)
    setActiveMetrics(null)
    try {
      const uploaded = useMock ? await mockUpload(file) : await uploadVideo(file)
      const created = useMock ? await mockCreateSession(uploaded.video_id) : await createSession(uploaded.video_id)
      setVideo(uploaded)
      setSession(created)
      setWorkerId(created.worker_id ?? '—')
      setStatus('ready')
    } catch (reason: unknown) {
      setStatus('error')
      setError(reason instanceof Error ? reason.message : '视频上传失败')
    }
  }

  async function handleSubmit(event: FormEvent) {
    event.preventDefault()
    const trimmed = question.trim()
    if (!trimmed || !session || status === 'streaming') return
    setQuestion('')
    setError(null)
    followLatest.current = true
    setStatus('streaming')
    const turnIndex = messages.filter((message) => message.role === 'user').length
    const userMessage: ChatMessage = {
      id: `user-${Date.now()}`,
      role: 'user',
      content: trimmed,
      turnIndex,
      createdAt: new Date().toISOString(),
      status: 'complete',
    }
    const assistantId = `assistant-${Date.now()}`
    const assistantMessage: ChatMessage = {
      id: assistantId,
      role: 'assistant',
      content: '',
      turnIndex,
      createdAt: new Date().toISOString(),
      status: 'streaming',
    }
    setMessages((current) => [...current, userMessage, assistantMessage])

    const controller = new AbortController()
    abortRef.current = controller
    try {
      const stream = useMock
        ? mockStreamTurn(session.session_id, trimmed, turnIndex, controller.signal)
        : streamTurn(session.session_id, trimmed, controller.signal, 256, focusMode)
      for await (const event of stream) {
        if (event.type === 'meta') {
          setWorkerId(event.data.worker_id)
        } else if (event.type === 'token') {
          setMessages((current) => current.map((message) => message.id === assistantId
            ? { ...message, content: message.content + event.data.text }
            : message))
        } else if (event.type === 'metrics') {
          setActiveMetrics(event.data.metrics)
          setMessages((current) => current.map((message) => message.id === assistantId
            ? { ...message, metrics: event.data.metrics }
            : message))
        } else if (event.type === 'error') {
          throw new Error(event.data.message)
        } else if (event.type === 'done') {
          setMessages((current) => current.map((message) => message.id === assistantId
            ? { ...message, status: 'complete' }
            : message))
        }
      }
      setSession((current) => current ? { ...current, turn_count: current.turn_count + 1, status: 'active' } : current)
      setStatus('ready')
    } catch (reason: unknown) {
      const cancelled = reason instanceof DOMException && reason.name === 'AbortError'
      setMessages((current) => current.map((message) => message.id === assistantId
        ? { ...message, status: 'error', content: message.content || (cancelled ? '已停止生成。' : '生成失败。') }
        : message))
      setStatus(cancelled ? 'ready' : 'error')
      if (!cancelled) setError(reason instanceof Error ? reason.message : '问答请求失败')
    } finally {
      abortRef.current = null
    }
  }

  function stopGeneration() {
    abortRef.current?.abort()
  }

  function reset() {
    if (video?.preview_url) URL.revokeObjectURL(video.preview_url)
    abortRef.current?.abort()
    setVideo(null)
    if (session && !useMock) {
      void fetch('/v1/sessions/' + session.session_id, {method: 'DELETE'}).catch(() => {})
    }
    setFocusMode('auto')
    setSession(null)
    setMessages([])
    setQuestion('')
    setActiveMetrics(null)
    setWorkerId('—')
    setStatus('idle')
    setError(null)
  }

  return (
    <main className="app-shell">
      <header className="topbar">
        <div>
          <p className="eyebrow">vLLM VIDEO QA SERVING</p>
          <h1>Video QA Console</h1>
        </div>
        <div className="topbar-status">
          <span className={`status-dot ${health.status === 'ok' ? 'online' : 'offline'}`} />
          <span>{health.status === 'ok' ? 'Gateway ready' : 'Gateway unavailable'}</span>
          <span className="mode-badge">{useMock ? 'MOCK MODE' : 'REAL GATEWAY'}</span>
        </div>
      </header>

      <section className="workspace">
        <aside className="side-panel video-panel">
          <div className="panel-heading">
            <div>
              <p className="section-kicker">01 / VIDEO</p>
              <h2>视频与会话</h2>
            </div>
            {video && <button className="text-button" disabled={status === 'streaming'} onClick={reset}>新建</button>}
          </div>

          {!video ? (
            <label
              className="upload-dropzone"
              onDragOver={(event) => event.preventDefault()}
              onDrop={(event) => {
                event.preventDefault()
                const file = event.dataTransfer.files[0]
                if (file) void handleFile(file)
              }}
            >
              <input
                type="file"
                accept="video/*"
                onChange={(event) => event.target.files?.[0] && void handleFile(event.target.files[0])}
              />
              <span className="upload-icon">＋</span>
              <strong>{status === 'uploading' ? '正在准备视频…' : '上传一个视频'}</strong>
              <small>点击选择或拖放文件到这里</small>
              <small>推荐 MP4 · 最长 10 分钟 · 上限 512 MiB</small>
            </label>
          ) : (
            <div className="video-content">
              <video ref={playerRef} className="video-preview" src={video.preview_url} controls />
              <div className="file-title">
                <span className="file-chip">MP4</span>
                <strong title={video.filename}>{video.filename}</strong>
              </div>
              <dl className="metadata-grid">
                <div><dt>时长</dt><dd>{formatDuration(video.duration_ms)}</dd></div>
                <div><dt>分辨率</dt><dd>{video.width} × {video.height}</dd></div>
                <div><dt>大小</dt><dd>{formatBytes(video.size_bytes)}</dd></div>
                <div><dt>编码</dt><dd>{video.codec}</dd></div>
                {video.sampling && <>
                  <div><dt>推理副本</dt><dd>{video.sampling.width} × {video.sampling.height}</dd></div>
                  <div><dt>自动采样</dt><dd>{video.sampling.frames} 帧</dd></div>
                </>}
              </dl>
              {recent.length > 0 && (
                <div className="recent-clips">
                  <span>最近片段 · 按提问顺序</span>
                  {recent.map((clip, index) => (
                    <button className="memory-link" key={clip.start_ms + '-' + clip.end_ms} onClick={() => seekTo(clip.start_ms)}>
                      第 {index + 1} 段　{formatTimestamp(clip.start_ms)}–{formatTimestamp(clip.end_ms)}　▷
                    </button>
                  ))}
                </div>
              )}
              <div className="session-card">
                <span className="session-label">当前会话</span>
                <strong>{session?.session_id ?? '正在创建…'}</strong>
                <span>{session?.model ?? '—'}</span>
              </div>
            </div>
          )}
          {status === 'uploading' && <div className="inline-status">正在上传并准备视频，长视频会自动采样…</div>}
          {error && <div className="error-box">{error}</div>}
        </aside>

        <section className="chat-panel">
          <div className="panel-heading chat-heading">
            <div>
              <p className="section-kicker">02 / CONVERSATION</p>
              <h2>多轮问答</h2>
            </div>
            <span className="turn-counter">已提问 {messages.filter((message) => message.role === 'user').length} 次</span>
          </div>

          <div
            className="conversation"
            ref={conversationRef}
            role="region"
            aria-label="聊天记录"
            tabIndex={0}
            onScroll={({ currentTarget: pane }) => {
              followLatest.current = pane.scrollHeight - pane.clientHeight - pane.scrollTop < 32
            }}
          >
            {!video && (
              <div className="empty-conversation">
                <span className="empty-orb">◌</span>
                <h3>先上传一个视频</h3>
                <p>上传完成后，你可以围绕同一个视频连续提问。</p>
              </div>
            )}
            {video && messages.length === 0 && (
              <div className="empty-conversation compact">
                <span className="empty-orb">✦</span>
                <h3>视频已经准备好</h3>
                <p>可以指定时间段，接着直接追问，或比较最近两段画面。</p>
                <div className="suggestion-list">
                  {['总结这个视频的主要内容', '视频中出现了哪些人物或物体', '按照时间顺序描述关键事件'].map((item) => (
                    <button key={item} onClick={() => setQuestion(item)}>{item}</button>
                  ))}
                </div>
              </div>
            )}
            {messages.map((message) => (
              <article className={`message ${message.role}`} key={message.id}>
                <div className="message-label">{message.role === 'user' ? 'YOU' : 'QWEN2.5-VL'}</div>
                <div className="message-body">
                  <p>{message.content || (message.status === 'streaming' ? '正在生成…' : '')}</p>
                  {message.status === 'streaming' && <span className="typing-cursor" />}
                  {clipsOf(message.metrics).map((clip, index) => (
                    <button
                      key={index}
                      className="focus-link"
                      title={clip.width + ' × ' + clip.height + ' · ' + clip.frames + ' 帧 · 点击定位原片'}
                      onClick={() => seekTo(clip.start_ms)}
                    >
                      ▷ {formatTimestamp(clip.start_ms)}–{formatTimestamp(clip.end_ms)}
                      {clip.cache_status ? ' · ' + cacheNames[clip.cache_status] : ''}
                      {clip.video_tokens != null ? ' · ' + formatInteger(clip.video_tokens) + ' tokens' : ''}
                    </button>
                  ))}
                  {message.metrics && (
                    <div className="message-metrics">TTFT {formatMetric(message.metrics.timing?.ttft_ms, ' ms')} · total {formatMetric(message.metrics.timing?.total_ms, ' ms')}</div>
                  )}
                </div>
              </article>
            ))}
          </div>

          <form className="composer" onSubmit={handleSubmit}>
            {!useMock && video && (
              <div className="focus-controls" role="group" aria-label="视频范围">
                {([['auto', '自动'], ['last', '最近一段'], ['compare', '比较两段'], ['global', '全片']] as const).map(([value, label]) => (
                  <button key={value} type="button" aria-pressed={focusMode === value}
                    disabled={status === 'streaming' || (value === 'last' && recent.length < 1) || (value === 'compare' && recent.length < 2)}
                    onClick={() => setFocusMode(value)}>{label}</button>
                ))}
              </div>
            )}
            <textarea
              value={question}
              onChange={(event) => setQuestion(event.target.value)}
              placeholder={!video ? '上传视频后开始提问…' : focusMode === 'global' ? '根据整段视频提问…' : focusMode === 'compare' ? '按提问顺序比较最近两个片段…' : '输入问题或时间段，如 00:02 到 00:06…'}
              disabled={!video || status === 'streaming'}
              rows={2}
              onKeyDown={(event) => {
                if (event.key === 'Enter' && !event.shiftKey) {
                  event.preventDefault()
                  event.currentTarget.form?.requestSubmit()
                }
              }}
            />
            <div className="composer-footer">
              <span>Enter 发送 · Shift + Enter 换行</span>
              {status === 'streaming' ? (
                <button type="button" className="stop-button" onClick={stopGeneration}>停止</button>
              ) : (
                <button type="submit" className="send-button" disabled={!video || !question.trim()}>发送问题 <span>↗</span></button>
              )}
            </div>
          </form>
        </section>

        <aside className="side-panel telemetry-panel">
          <div className="panel-heading">
            <div>
              <p className="section-kicker">03 / OBSERVABILITY</p>
              <h2>请求观测</h2>
            </div>
            <span className={`live-indicator ${status === 'streaming' ? 'active' : ''}`}>LIVE</span>
          </div>
          <div className="service-card">
            <div className="service-row"><span>Gateway</span><strong className={health.status === 'ok' ? 'green' : 'red'}>{health.status === 'ok' ? 'READY' : 'OFFLINE'}</strong></div>
            <div className="service-row"><span>Worker</span><strong>{workerId}</strong></div>
            <div className="service-row"><span>Model</span><strong>Qwen2.5-VL-7B</strong></div>
          </div>
          <div className="metric-list">
            <Metric label="TTFT" value={formatMetric(activeMetrics?.timing?.ttft_ms, ' ms')} />
            <Metric label="Total time" value={formatMetric(activeMetrics?.timing?.total_ms, ' ms')} />
            <Metric label="Queue wait" value={formatMetric(activeMetrics?.timing?.queue_ms, ' ms')} />
            <Metric label="APC hit" value={formatRatio(activeMetrics?.cache?.prefix_hit_ratio)} />
            <Metric label="MM cache" value={formatRatio(activeMetrics?.cache?.mm_cache_hit_ratio)} />
            <Metric label="Prompt tokens" value={formatInteger(context?.prompt_tokens ?? activeMetrics?.usage?.prompt_tokens)} />
            <Metric label="Video tokens" value={formatInteger(activeMetrics?.usage?.video_tokens)} />
            {activeMetrics?.usage?.global_video_tokens != null && (
              <Metric label="全局 / 局部" value={formatInteger(activeMetrics.usage.global_video_tokens) + ' / ' + formatInteger(activeMetrics.usage.local_video_tokens)} />
            )}
            {activeMetrics?.focus_source && <Metric label="画面范围" value={sourceNames[activeMetrics.focus_source]} />}
            {clips.length > 0 && <>
              <Metric label="片段缓存" value={clips.map(clip => cacheNames[clip.cache_status ?? 'off']).join(' / ')} />
              <Metric label="片段准备" value={formatMetric(clips.reduce((sum, clip) => sum + clip.processing_ms, 0), ' ms')} />
            </>}
            <Metric label="Max tokens" value={formatInteger(context?.max_tokens)} />
            <Metric label="Remaining context" value={formatInteger(context?.remaining_tokens)} />
            <Metric label="Trimmed history" value={context?.trimmed_messages ? `${context.trimmed_messages} msgs` : context?.stripped_protected_text ? '首轮文字' : context ? '0' : '—'} />
            <Metric label="Last answer" value={lastAssistant?.status === 'complete' ? 'COMPLETE' : '—'} />
          </div>
          {context?.count_source === 'vllm_tokenize' && context.prompt_budget ? (
            <div className="budget-summary">
              <div className="budget-heading">
                <span>输入预算</span>
                <strong>{formatInteger(context.preflight_prompt_tokens)} / {formatInteger(context.prompt_budget)}</strong>
              </div>
              <meter
                aria-label="本轮输入预算使用量"
                min={0}
                max={context.prompt_budget}
                value={context.preflight_prompt_tokens ?? 0}
              />
              <div className="telemetry-note">
                vLLM /tokenize 计数 · 已预留输出和安全余量
              </div>
              {context.status === 'trimmed' && (
                <div className="trim-note">
                  裁剪前 {formatInteger(context.original_prompt_tokens)} tokens，已保留视频引用。
                </div>
              )}
            </div>
          ) : (
            <div className="telemetry-note">{useMock || context?.count_source === 'estimate' ? '当前为模拟预算。' : '发送问题后显示本轮输入预算。'}</div>
          )}
        </aside>
      </section>
    </main>
  )
}

function Metric({ label, value }: { label: string; value: string }) {
  return <div className="metric-row"><span>{label}</span><strong>{value}</strong></div>
}

function formatRatio(value: number | null | undefined) {
  return value == null ? '—' : `${(value * 100).toFixed(1)}%`
}
