import { useEffect, useRef, useState } from 'react'
import type { FocusClip, SessionInfo, VideoInfo } from '../api/types'
import { sample } from '../api/mock'
import { Timeline } from './Timeline'
import { LinkedPair } from './Comparison'
import { keyOf, range, stamp, containsTime, type Seek } from '../turns'
import { Icon } from './Icon'

type Props = {
  video: VideoInfo
  session: SessionInfo
  recent: FocusClip[]
  busy: boolean
  comparing: boolean
  seek: Seek
  position: number
  onPosition: (ms: number) => void
  clearAnchor: (ms: number) => void
  onSeek: (clip?: FocusClip) => void
  compare: (ask?: boolean) => void
  askAt: (ms: number) => void
}

const middle = (c: FocusClip) => (c.start_ms + c.end_ms) / 2
const stage = (ms: number) => (ms < 150000 ? 'a' : 'b')
const nameOf = (video: VideoInfo, clip: FocusClip, index: number) => {
  if (video !== sample) return '片段 ' + (index ? 'B' : 'A')
  return stage(middle(clip)) === 'a' ? '拉高坯身' : '撑开碗口'
}

function Still({ time }: { time: number }) {
  return <span aria-hidden="true" className={'still pic ' + stage(time)} />
}

function Preview({ video, clip }: { video: VideoInfo; clip: FocusClip }) {
  return video === sample ? (
    <Still time={middle(clip)} />
  ) : (
    <video
      aria-hidden="true"
      muted
      playsInline
      preload="metadata"
      src={video.preview_url + '#t=' + middle(clip) / 1000}
    />
  )
}

function SamplePlayer({ ms, change }: { ms: number; change: (ms: number) => void }) {
  return (
    <div className="player" aria-label="陶艺双帧示例">
      <Still time={ms} />
      <span className="cover" />

      <div className="playerctrl">
        <div className="gap">
          <button className="gap" onClick={() => change(stage(ms) === 'a' ? 222000 : 78000)}>
            <Icon name="video" size={21} />
            {stage(ms) === 'a' ? '下一帧' : '上一帧'}
          </button>
          <span>{stamp(ms)}　/　05:10</span>
        </div>
        <span>示例静帧</span>
      </div>
    </div>
  )
}

function Comparison({ video, recent, onSeek }: Pick<Props, 'video' | 'recent' | 'onSeek'>) {
  const delta = Math.abs(recent[0].start_ms - recent[1].start_ms)
  return (
    <>
      {video !== sample ? (
        <LinkedPair key={recent.map(keyOf).join(',')} url={video.preview_url} clips={recent} onSeek={onSeek} />
      ) : (
        <div className="clips pair">
          {recent.map((clip, j) => (
            <div className="compcard" key={keyOf(clip)}>
              <button
                className={'compare ' + (j ? 'b' : 'a')}
                aria-label={'回看 ' + range(clip)}
                onClick={() => onSeek(clip)}
              >
                <Preview video={video} clip={clip} />
                <span className="cover" />
                <span className="label">{j ? 'B' : 'A'}</span>
                <span className="playerctrl">
                  <span className="gap">
                    <Icon name="play" size={16} />
                    {range(clip)}
                  </span>
                  <Icon name="full" size={16} />
                </span>
              </button>
              <div className="line">
                <h3>{nameOf(video, clip, j)}</h3>
                <button onClick={() => onSeek(clip)} className="green gap">
                  查看原片 <Icon name="chev" size={15} />
                </button>
              </div>
            </div>
          ))}
        </div>
      )}
      <div className="track">
        <div className="line">
          <h3>片段在原片中的位置</h3>
          <span className="subtle">起点相隔 {stamp(delta)}</span>
        </div>
        <Timeline duration={video.duration_ms} clips={recent} select={onSeek} />
        <div className="hint">
          <Icon name="info" size={15} />
          点击画面，回到原片查看前后过程。
        </div>
      </div>
    </>
  )
}

export function VideoPanel({
  video,
  session,
  recent,
  busy,
  comparing,
  seek,
  onSeek,
  compare,
  askAt,
  position: ms,
  onPosition: setMs,
  clearAnchor,
}: Props) {
  const player = useRef<HTMLVideoElement>(null)
  const [loop, setLoop] = useState(false)
  const highlight = seek.clip ?? recent.find((c) => containsTime(c, ms))
  function scrub(value: number) {
    setLoop(false)
    clearAnchor(value)
    if (player.current) {
      player.current.pause()
      player.current.currentTime = value / 1000
    }
    setMs(value)
  }
  function updateTime(v: HTMLVideoElement) {
    const t = Math.round(v.currentTime * 1000)
    if (loop && seek.clip && (t >= seek.clip.end_ms || t < seek.clip.start_ms - 5)) {
      const ended = v.ended
      v.currentTime = seek.clip.start_ms / 1000
      if (ended) void v.play().catch(() => setLoop(false))
      return
    }
    if (
      !loop &&
      seek.clip &&
      !v.seeking &&
      !containsTime(seek.clip, t) &&
      Math.abs(t - seek.clip.start_ms) > 10
    )
      clearAnchor(t)
    setMs(t)
  }
  function toggleLoop() {
    const v = player.current
    if (!v || !seek.clip) return
    if (loop) {
      setLoop(false)
      v.pause()
      return
    }
    v.currentTime = seek.clip.start_ms / 1000
    setLoop(true)
    void v.play().catch(() => setLoop(false))
  }
  const [failed, setFailed] = useState(false)
  const [info, setInfo] = useState(false)
  const panel = useRef<HTMLElement>(null)
  const sampleMode = video === sample
  useEffect(() => {
    setLoop(false)
    if (seek.passive) return
    setMs(seek.ms)
    if (player.current) {
      player.current.pause()
      player.current.currentTime = seek.ms / 1000
    }
    if (window.matchMedia('(max-width: 860px)').matches) panel.current?.scrollIntoView({ block: 'nearest' })
  }, [seek, setMs])
  useEffect(() => {
    if (comparing) {
      player.current?.pause()
      setLoop(false)
    }
  }, [comparing])

  return (
    <section className="left" ref={panel} aria-label="视频与会话">
      <div className="line videobar">
        <div className="tabs">
          <button className="tab" aria-pressed={!comparing} onClick={() => onSeek()}>
            <Icon name="video" />
            原片
          </button>
          <button
            className="tab"
            aria-pressed={comparing}
            disabled={busy || recent.length < 2}
            title={recent.length < 2 ? '先询问两个不同的时间点' : '并排查看'}
            onClick={() => compare()}
          >
            <Icon name="compare" />
            双片段比较
          </button>
        </div>
        <button className="small" onClick={() => setInfo(true)} aria-label="视频与会话信息">
          <Icon name="film" size={16} />
          {stamp(video.duration_ms)}
          <span>
            {' '}
            ·{' '}
            {sampleMode
              ? '双帧示例'
              : video.height +
                'p · ' +
                (video.filename.match(/\.([a-z0-9]{1,5})$/i)?.[1].toUpperCase() || '视频')}
          </span>
          <Icon name="info" size={15} />
        </button>
      </div>
      <div hidden={comparing}>
        {sampleMode ? (
          <SamplePlayer ms={ms} change={scrub} />
        ) : (
          <video
            className="player"
            src={video.preview_url}
            controls
            playsInline
            ref={player}
            onError={() => setFailed(true)}
            onTimeUpdate={(e) => updateTime(e.currentTarget)}
            onEnded={(e) => updateTime(e.currentTarget)}
            onSeeked={(e) => updateTime(e.currentTarget)}
          />
        )}
        {failed && (
          <p className="error" role="alert">
            浏览器无法预览该编码，仍可输入时间戳提问。
          </p>
        )}
        <Timeline
          duration={video.duration_ms}
          clips={seek.clip && !recent.some((c) => keyOf(c) === keyOf(seek.clip!)) ? [seek.clip] : recent}
          ms={ms}
          seek={scrub}
          select={onSeek}
        />
        <div className="tools">
          <div className="gap">
            <Icon name="clock" size={16} />
            当前画面　<b className="green">{stamp(ms)}</b>
          </div>
          <div className="gap actions">
            {!sampleMode && highlight && (
              <button
                className="green gap"
                aria-pressed={loop}
                onClick={() => {
                  if (!seek.clip) onSeek(highlight)
                  else toggleLoop()
                }}
              >
                <Icon name="back" size={14} />
                {loop ? '停止循环' : seek.clip ? '循环此段' : '选中片段'}
              </button>
            )}
            <button
              className="btn outline"
              disabled={busy || failed}
              onClick={() => {
                player.current?.pause()
                setLoop(false)
                askAt(
                  Math.min(
                    player.current ? Math.round(player.current.currentTime * 1000) : ms,
                    video.duration_ms - 1,
                  ),
                )
              }}
            >
              <Icon name="pin" size={16} />
              询问当前画面
            </button>
          </div>
        </div>
        <div className="line cliptitle">
          <h3>最近问过的片段</h3>
          {recent.length === 2 && (
            <button className="green gap" disabled={busy} onClick={() => compare(true)}>
              比较这两段 <Icon name="arrow" size={17} />
            </button>
          )}
        </div>
        <div className="clips">
          {recent.map((clip, j) => {
            const selected = containsTime(clip, ms)
            return (
              <button
                key={keyOf(clip)}
                className={'clip' + (selected ? ' sel' : '')}
                onClick={() => onSeek(clip)}
                aria-pressed={selected}
              >
                <span className={'thumb ' + (j ? 'b' : 'a')}>
                  <Preview clip={clip} video={video} />
                  <span className="label">{j ? 'B' : 'A'}</span>
                </span>
                <span>
                  <strong>{nameOf(video, clip, j)}</strong>
                  <span className="small">{range(clip)}</span>
                </span>
                <span className="icon">
                  <Icon name={selected ? 'pulse' : 'play'} size={16} />
                </span>
              </button>
            )
          })}
        </div>
        <div className="under">
          <Icon name="info" size={14} />
          {recent.length
            ? '按提问顺序保留最近两个片段。'
            : '提问时加上时间，或选择「询问当前画面」来定位片段。'}
        </div>
      </div>
      {comparing && <Comparison video={video} recent={recent} onSeek={onSeek} />}
      {info && <MediaDetails video={video} session={session} close={() => setInfo(false)} />}
    </section>
  )
}

function MediaDetails({
  video,
  session,
  close,
}: {
  video: VideoInfo
  session: SessionInfo
  close: () => void
}) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    ref.current?.showModal()
  }, [])
  const sampling = video.sampling
  return (
    <dialog ref={ref} onClose={close} aria-label="视频与会话信息">
      <h3>{video.filename}</h3>
      <p>
        {video === sample
          ? 'AI 生成的两张示例画面，时间轴仅供演示。'
          : [
              video.width + ' × ' + video.height,
              (video.size_bytes / 1048576).toFixed(2) + ' MiB',
              video.codec,
              video.fps ? video.fps + ' fps' : '',
            ]
              .filter(Boolean)
              .join(' · ')}
      </p>
      {sampling && (
        <p>
          推理副本 {sampling.width} × {sampling.height} · 采样 {sampling.frames} 帧
        </p>
      )}
      <p>会话 ID　{session.session_id}</p>
      <p>模型　{session.model}</p>
      <button className="btn" onClick={() => ref.current?.close()}>
        关闭
      </button>
    </dialog>
  )
}
