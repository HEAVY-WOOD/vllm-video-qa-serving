import { useEffect, useRef, useState } from 'react'
import { createSession, getHealth, streamTurn, uploadVideo } from './api/client'
import {
  initialExample,
  mockCreateSession,
  mockUpload,
  mockStreamTurn,
  mockTurn,
  pairQuestion,
  sample,
} from './api/mock'
import type { FocusClip, FocusMode, HealthInfo, SessionInfo, Turn, VideoInfo } from './api/types'
import {
  applyEvent,
  recentClips,
  keyOf,
  stamp,
  questionMode,
  scopedQuestion,
  clipsOf,
  type Seek,
} from './turns'
import { Header, Welcome } from './components/Welcome'
import { VideoPanel } from './components/VideoPanel'
import { Conversation } from './components/Conversation'
import { Inspector } from './components/Inspector'

const local = import.meta.env.VITE_USE_MOCK !== 'false'
type Workspace = { video: VideoInfo; session: SessionInfo }
const errorText = (e: unknown) => (e instanceof Error ? e.message : '请求失败，请稍后重试。')

export default function App() {
  const [current, setCurrent] = useState<Workspace | null>(null)
  const [health, setHealth] = useState<HealthInfo>({ status: 'unknown', component: 'gateway' })
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const opening = useRef(false)

  useEffect(() => {
    if (local) return
    getHealth()
      .then(setHealth)
      .catch((e) => setHealth({ status: 'unavailable', component: 'gateway', detail: errorText(e) }))
  }, [])

  useEffect(() => {
    const url = current?.video.preview_url
    return () => {
      if (url) URL.revokeObjectURL(url)
    }
  }, [current])

  async function open(file: File) {
    if (opening.current) return
    if (!file.type.startsWith('video/')) {
      setError('请选择视频文件，例如 MP4、WebM 或 MOV。')
      return
    }
    if (local && file.size > 512 * 1024 * 1024) {
      setError('视频超过 512 MiB，请压缩后再试。')
      return
    }
    opening.current = true
    setLoading(true)
    setError('')
    let video: VideoInfo | undefined
    try {
      video = await (local ? mockUpload(file) : uploadVideo(file))
      const session = local ? mockCreateSession(video.video_id) : await createSession(video.video_id)
      setCurrent({ video, session })
    } catch (e) {
      if (video) URL.revokeObjectURL(video.preview_url)
      setError(errorText(e))
    } finally {
      opening.current = false
      setLoading(false)
    }
  }

  function reset() {
    if (current && !local && current.video !== sample) {
      void fetch('/v1/sessions/' + encodeURIComponent(current.session.session_id), { method: 'DELETE' }).catch(
        () => {},
      )
    }
    setCurrent(null)
    setError('')
  }

  if (!current)
    return (
      <>
        <Header local={local} reset={reset} health={health} busy={loading} />
        <Welcome
          local={local}
          onFile={open}
          busy={loading}
          error={error}
          onSample={() => {
            if (!opening.current) setCurrent({ video: sample, session: mockCreateSession(sample.video_id) })
          }}
        />
      </>
    )
  return <Session {...current} health={health} reset={reset} />
}

function Session({ video, session, health, reset }: Workspace & { health: HealthInfo; reset: () => void }) {
  const example = video === sample
  const simulated = example || local
  const [turns, setTurns] = useState<Turn[]>(() => (example ? initialExample() : []))
  const [mode, setMode] = useState<FocusMode>('auto')
  const [question, setQuestion] = useState('')
  const [scopeError, setScopeError] = useState('')

  const [inspect, setInspect] = useState<number | null>(null)
  const [seek, setSeek] = useState<Seek>({ ms: example ? 222000 : 0 })
  const [historical, setHistorical] = useState<FocusClip[]>()
  const [position, setPosition] = useState(seek.ms)
  useEffect(() => setScopeError(''), [question, mode, historical, seek])
  const last = turns
    .slice()
    .reverse()
    .find((t) => t.status === 'complete')
  const active = clipsOf(last?.metrics).length > 0
  const [comparing, setComparing] = useState(false)
  const input = useRef<HTMLTextAreaElement>(null)
  const controller = useRef<AbortController | null>(null)
  const recent = recentClips(turns)
  const busy = turns[turns.length - 1]?.status === 'streaming'
  const workerMock = simulated || health.detail?.includes('worker_mode=mock') === true
  useEffect(() => () => controller.current?.abort(), [])

  async function send(text = question, scope = mode, retry?: Turn) {
    const q = text.trim()
    if (!q || controller.current) return
    if (!retry) scope = questionMode(q, scope)
    let submitted = retry?.submitted ?? q
    const samePair = historical?.every((clip, i) => recent[i] && keyOf(clip) === keyOf(recent[i]))
    if (!retry) {
      try {
        submitted = scopedQuestion(q, scope, seek.clip, samePair ? undefined : historical)
      } catch (e) {
        setScopeError(errorText(e))
        return
      }
    }
    setScopeError('')
    if (!retry) setQuestion('')
    setInspect(null)
    const control = new AbortController()
    controller.current = control
    let turn: Turn = {
      question: q,
      submitted,
      mode: scope,
      status: 'streaming',
      answer: '',
      worker: session.worker_id ?? undefined,
    }
    const update = (next: Turn) => {
      turn = next
      setTurns((prev) => [...prev.slice(0, -1), next])
    }
    const first = turn
    setTurns((prev) => [...prev, first])
    try {
      const stream = simulated
        ? mockStreamTurn(
            session.session_id,
            mockTurn(video, submitted, scope, recent, session.session_id + '-' + (turns.length + 1), active),
            control.signal,
          )
        : streamTurn(session.session_id, submitted, control.signal, 256, scope)
      for await (const event of stream) {
        control.signal.throwIfAborted()
        update(applyEvent(turn, event))
        if (event.type === 'done') break
      }
      if (turn.status !== 'complete') throw new Error('连接提前结束，请重试。')
      const used = clipsOf(turn.metrics)
      setHistorical(undefined)
      if (used.length === 2) {
        setComparing(true)
        setSeek((prev) => (prev.clip ? { ms: position, passive: true } : prev))
        setMode('compare')
      } else if (used.length === 1) {
        setComparing(false)
        setMode(scope === 'last' ? 'last' : 'auto')
        setSeek((prev) => (prev === seek ? { ms: used[0].start_ms, clip: used[0] } : prev))
      } else {
        setMode(scope === 'global' ? 'global' : 'auto')
        setComparing(false)
        setSeek((prev) => (prev === seek ? { ms: position, passive: true } : prev))
      }
    } catch (e) {
      update({
        ...turn,
        status: control.signal.aborted ? 'stopped' : 'error',
        error: control.signal.aborted ? '已停止生成' : errorText(e),
      })
    } finally {
      controller.current = null
    }
  }

  function showOriginal(clip?: FocusClip) {
    setComparing(false)
    setHistorical(undefined)
    if (clip) {
      setMode('auto')
      setSeek({ ms: clip.start_ms, clip })
    } else if (mode === 'compare') setMode('auto')
  }
  function changeMode(next: FocusMode) {
    setMode(next)
    setComparing(next === 'compare')
    setHistorical(undefined)
    setSeek((prev) => (prev.clip ? { ms: position, passive: true } : prev))
  }
  function compare(ask = false, pair?: FocusClip[]) {
    if ((pair ?? recent).length !== 2 || busy) return
    setComparing(true)
    setMode('compare')
    setHistorical(pair)
    setSeek((prev) => (prev.clip ? { ms: position, passive: true } : prev))
    if (ask) {
      const prompt = example
        ? pairQuestion
        : '比较这两段，A 和 B 画面中心分别能看到什么？只描述可见的颜色和动作，不猜测用途。'
      if (!question.trim()) void send(prompt, 'compare')
      else input.current?.focus()
    }
  }

  function askAt(ms: number) {
    if (busy) return
    setInspect(null)
    changeMode('auto')
    setQuestion((prev) => stamp(ms) + ' ' + prev.replace(/^\d+:\d+\s*/, ''))
    requestAnimationFrame(() => input.current?.focus())
  }

  return (
    <>
      <Header title={video.filename} local={simulated} health={health} reset={reset} busy={busy} />
      <main className="app">
        <VideoPanel
          video={video}
          session={session}
          recent={comparing && historical ? historical : recent}
          busy={busy}
          position={position}
          onPosition={setPosition}
          clearAnchor={(ms) => setSeek({ ms, passive: true })}
          comparing={comparing && recent.length === 2}
          seek={seek}
          onSeek={showOriginal}
          compare={compare}
          askAt={askAt}
        />
        <Conversation
          scopeError={scopeError}
          turns={turns}
          input={input}
          hidden={inspect !== null}
          onInspect={setInspect}
          busy={busy}
          recent={recent}
          example={example}
          active={active}
          selected={seek.clip}
          position={position}
          historical={historical}
          askAt={() => askAt(Math.min(position, video.duration_ms - 1))}
          mode={mode}
          setMode={changeMode}
          question={question}
          setQuestion={setQuestion}
          onSeek={showOriginal}
          compare={compare}
          comparing={comparing}
          send={send}
          stop={() => controller.current?.abort()}
          mock={workerMock}
        />
        {inspect !== null && (
          <Inspector
            key={inspect}
            turn={turns[inspect]}
            number={inspect + 1}
            turns={turns}
            onInspect={setInspect}
            onSeek={showOriginal}
            onCompare={(pair) => compare(false, pair)}
            busy={busy}
            session={session}
            mock={workerMock}
            close={() => setInspect(null)}
          />
        )}
      </main>
    </>
  )
}
