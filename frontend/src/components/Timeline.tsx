import type { FocusClip } from '../api/types'
import { containsTime, keyOf, range, stamp } from '../turns'

export function Timeline({
  duration,
  clips,
  ms,
  seek,
  select,
}: {
  duration: number
  clips: FocusClip[]
  ms?: number
  seek?: (ms: number) => void
  select: (clip: FocusClip) => void
}) {
  const pct = (value: number) => 100 * Math.min(1, Math.max(0, value / duration)) + '%'
  return (
    <div className="timeline">
      <div
        className={
          'timeRail' +
          (clips.length === 2 && Math.abs(clips[0].start_ms - clips[1].start_ms) < duration * 0.15
            ? ' stacked'
            : '')
        }
      >
        <div className="timeTrack">
          {clips.map((c, j) => (
            <span
              key={keyOf(c)}
              className={j ? 'spanB' : 'spanA'}
              style={{ left: pct(c.start_ms), width: pct(c.end_ms - c.start_ms) }}
            />
          ))}
        </div>
        {ms != null && <span className="needle" style={{ left: pct(ms) }} />}
        {seek && ms != null && (
          <input
            aria-label="定位原片时间"
            type="range"
            min={0}
            max={duration}
            step={100}
            value={ms}
            aria-valuetext={stamp(ms)}
            onChange={(e) => seek(+e.target.value)}
          />
        )}
        {clips.map((c, j) => {
          const label = clips.length === 1 ? '片段' : j ? 'B' : 'A'
          const near = clips.length === 2 && Math.abs(clips[0].start_ms - clips[1].start_ms) < duration * 0.15
          return (
            <button
              key={keyOf(c)}
              className={'marker ' + (j ? 'second' : '') + (near && j ? ' low' : '')}
              onClick={() => select(c)}
              title={range(c)}
              aria-label={'定位 ' + label + ' ' + range(c)}
              aria-pressed={ms != null && containsTime(c, ms)}
              style={{ left: 'clamp(20px,' + pct((c.start_ms + c.end_ms) / 2) + ',100% - 20px)' }}
            >
              {label}
            </button>
          )
        })}
      </div>
      <div className="ticks">
        {Array.from({ length: duration < 5000 ? 2 : 6 }, (_, j) => (
          <span key={j}>{stamp((duration * j) / (duration < 5000 ? 1 : 5))}</span>
        ))}
      </div>
    </div>
  )
}
