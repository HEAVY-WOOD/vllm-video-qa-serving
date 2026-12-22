import { useEffect, useRef, useState } from 'react'
import type { FocusClip } from '../api/types'
import { keyOf, range, stamp } from '../turns'
import { Icon } from './Icon'

// Use a common offset, not absolute video time. Stop at the shorter boundary.
export function LinkedPair({
  url,
  clips,
  onSeek,
}: {
  url: string
  clips: FocusClip[]
  onSeek: (c: FocusClip) => void
}) {
  const refs = useRef<(HTMLVideoElement | null)[]>([])
  const [playing, setPlaying] = useState(false)
  const [elapsed, setElapsed] = useState(0)
  const [error, setError] = useState(false)
  const limit = Math.min(...clips.map((c) => c.end_ms - c.start_ms))
  const duration = clips.map((c) => c.end_ms - c.start_ms)
  const epoch = useRef(0)
  const ticker = useRef(0)

  function pause() {
    epoch.current++
    cancelAnimationFrame(ticker.current)
    refs.current.forEach((v) => v?.pause())
    setPlaying(false)
  }
  useEffect(() => {
    // Animation frames stop in background tabs while media can keep playing.
    const videos = refs.current.slice()
    const onVisibility = () => {
      if (document.hidden) pause()
    }
    document.addEventListener('visibilitychange', onVisibility)
    return () => {
      document.removeEventListener('visibilitychange', onVisibility)
      epoch.current++
      cancelAnimationFrame(ticker.current)
      videos.forEach((video) => video?.pause())
    }
  }, [])
  function scrub(ms: number) {
    pause()
    setElapsed(ms)
    refs.current.forEach((v, j) => {
      if (v) v.currentTime = (clips[j].start_ms + ms) / 1000
    })
  }
  async function toggle() {
    if (playing) {
      pause()
      return
    }
    const [a, b] = refs.current
    if (!a || !b) return
    scrub(elapsed >= limit - 40 ? 0 : elapsed)
    const ticket = epoch.current
    setError(false)
    setPlaying(true)
    try {
      await Promise.all([a.play(), b.play()])
      function step() {
        if (ticket !== epoch.current) return
        const now = Math.max(0, a!.currentTime * 1000 - clips[0].start_ms)
        const other = b!.currentTime * 1000 - clips[1].start_ms
        if (now >= limit - 20 || other >= limit - 20 || a!.ended || b!.ended) {
          scrub(Math.max(0, limit - 20))
          return
        }
        if (Math.abs(now - other) > 120 && !b!.seeking) b!.currentTime = (clips[1].start_ms + now) / 1000
        setElapsed(Math.round(now))
        ticker.current = requestAnimationFrame(step)
      }
      step()
    } catch {
      if (ticket === epoch.current) {
        pause()
        setError(true)
      }
    }
  }

  return (
    <>
      <div className="clips pair">
        {clips.map((clip, j) => (
          <div key={keyOf(clip)} className="compcard">
            <button
              className={'compare nativePair ' + (j ? 'b' : 'a')}
              onClick={() => onSeek(clip)}
              aria-label={'回看 ' + range(clip)}
            >
              <video
                ref={(el) => {
                  refs.current[j] = el
                }}
                muted
                playsInline
                preload="auto"
                src={url}
                onLoadedMetadata={(e) => {
                  e.currentTarget.currentTime = clip.start_ms / 1000
                }}
                onError={() => {
                  pause()
                  setError(true)
                }}
              />
              <span className="cover" />
              <span className="label">{j ? 'B' : 'A'}</span>
              <span className="playerctrl">
                <span>{stamp(clip.start_ms + elapsed)}</span>
                <Icon name="full" size={16} />
              </span>
            </button>
            <div className="line">
              <h3>{range(clip)}</h3>
              <button className="green gap" onClick={() => onSeek(clip)}>
                查看原片 <Icon name="chev" size={15} />
              </button>
            </div>
          </div>
        ))}
      </div>
      <div className="pairTransport">
        <button className="btn" onClick={toggle}>
          <Icon name={playing ? 'stop' : 'play'} size={14} />
          {playing ? '暂停对比' : '同步播放'}
        </button>
        <input
          aria-label="同步进度"
          type="range"
          value={elapsed}
          min={0}
          max={limit}
          step={10}
          onChange={(e) => scrub(+e.target.value)}
        />
        <span>
          {(elapsed / 1000).toFixed(1)} / {(limit / 1000).toFixed(1)} s
        </span>
      </div>
      {duration[0] !== duration[1] && <p className="subtle">按共同长度同步播放，较长片段可在原片看完。</p>}
      {error && (
        <p className="error" role="alert">
          同步播放失败，请回到原片检查视频。
        </p>
      )}
    </>
  )
}
