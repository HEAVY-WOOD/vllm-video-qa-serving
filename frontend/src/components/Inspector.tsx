import { useEffect } from 'react'
import type { FocusClip, SessionInfo, Turn, TurnMetrics } from '../api/types'
import { clipsOf, keyOf, range, prefixObservation } from '../turns'
import { Icon } from './Icon'

type Value = number | null | undefined
const fmt = (n: Value, unit = '') =>
  n == null ? '—' : n.toLocaleString('en-US', { maximumFractionDigits: 2 }) + unit
const ratio = (n: Value) => (n == null ? '—' : (n * 100).toFixed(1) + '%')
const sourceNames = {
  global: '全片',
  timestamp: '指定时间',
  followup: '延续追问',
  previous: '回看前段',
  compare: '双片段比较',
}
const cacheNames = {
  hit: '命中',
  prefetch: '预生成命中',
  wait: '等待预生成',
  resize: '缓存缩放',
  miss: '原片提取',
  off: '临时提取',
}

function Context({ metrics: m }: { metrics: TurnMetrics }) {
  const c = m.context,
    u = m.usage
  const used = c?.prompt_tokens ?? u?.prompt_tokens ?? c?.estimated_prompt_tokens
  const max = c?.max_model_len
  const g = u?.global_video_tokens,
    l = u?.local_video_tokens
  const parts: [string, number, string][] = []
  if (used != null && max && used <= max) {
    if (g != null && l != null && g + l <= used) {
      parts.push(
        ['全片画面', g, '#236b51'],
        ['局部片段', l, '#8cba9e'],
        ['对话与模板', used - g - l, '#d99663'],
      )
    } else parts.push(['输入', used, '#236b51'])
    parts.push(['剩余空间', max - used, '#e6eae3'])
  }
  return (
    <>
      <div className="line">
        <h3>上下文占用</h3>
        <span className="byline">
          {c?.count_source === 'estimate' ? '估计 ' : ''}
          <b>{fmt(used)}</b> / {fmt(max)} tokens
        </span>
      </div>
      {parts.length > 0 && (
        <>
          <div className="bar">
            {parts.map(([label, n, color]) => (
              <div key={label} style={{ background: color, flex: n }} />
            ))}
          </div>
          <div className="legend">
            {parts.map(([label, n, color]) => (
              <div className="line" key={label}>
                <span className="gap">
                  <i style={{ background: color }} />
                  {label}
                </span>
                <b>{fmt(n)}</b>
              </div>
            ))}
          </div>
        </>
      )}
    </>
  )
}

function Rows({ items }: { items: [string, string | undefined | null][] }) {
  return (
    <div className="kv">
      {items.map(([label, value]) => (
        <div className="line" key={label}>
          <span>{label}</span>
          <b>{value ?? '—'}</b>
        </div>
      ))}
    </div>
  )
}

export function Inspector({
  turn,
  number,
  session,
  mock,
  close,
  turns,
  onInspect,
  onSeek,
  onCompare,
  busy,
}: {
  turn: Turn
  number: number
  session: SessionInfo
  mock: boolean
  close: () => void
  turns: Turn[]
  onInspect: (i: number) => void
  onSeek: (clip: FocusClip) => void
  onCompare: (pair: FocusClip[]) => void
  busy: boolean
}) {
  const metrics = turn.metrics ?? {}
  const lastIndex = turns
    .slice(0, number - 1)
    .map((t) => Boolean(t.metrics))
    .lastIndexOf(true)
  const nextIndex = turns.findIndex((t, i) => i >= number && t.metrics != null)
  const { timing: t, context: c, cache: k, usage: u } = metrics
  const clips = clipsOf(metrics)
  const apc = prefixObservation(metrics)
  const simulated = mock || k?.attribution === 'mock'
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') close()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [close])
  return (
    <section className="panel inspector" aria-label="推理详情">
      <div className="line panelhead">
        <div className="x">
          <button className="sq" aria-label="返回问答" autoFocus onClick={close}>
            <Icon name="left" size={21} />
          </button>
          <h2>推理详情</h2>
          <div className="turnNav">
            <button aria-label="上一轮详情" disabled={lastIndex < 0} onClick={() => onInspect(lastIndex)}>
              <Icon name="chev" size={15} />
            </button>
            <span className="subtle">第 {number} 轮</span>
            <button aria-label="下一轮详情" disabled={nextIndex < 0} onClick={() => onInspect(nextIndex)}>
              <Icon name="chev" size={15} />
            </button>
          </div>
        </div>
        {simulated && <span className="tag">模拟数据</span>}
      </div>
      <div className="body">
        <h3>{turn.question}</h3>
        <p className="byline">
          {session.model}　·　{turn.worker ?? '—'}
        </p>
        {clips.length > 0 && (
          <div className="references">
            {clips.map((c, j) => (
              <button key={keyOf(c)} className={'stamp ' + (j ? 'b' : '')} onClick={() => onSeek(c)}>
                <Icon name="play" size={12} />
                {range(c)}
              </button>
            ))}
            {clips.length === 2 && (
              <button className="green" disabled={busy} onClick={() => onCompare(clips)}>
                复看对比
              </button>
            )}
          </div>
        )}
        <div className="sep" />
        <div className="line">
          {[
            ['首字延迟', fmt(t?.ttft_ms), 'ms'],
            ['完整耗时', fmt(t?.total_ms == null ? null : t.total_ms / 1000), 's'],
            ['网关排队', fmt(t?.queue_ms), 'ms'],
          ].map(([l, n, unit]) => (
            <div key={l} className="measure">
              <div>{l}</div>
              <b>{n}</b>
              {n !== '—' && <small>{unit}</small>}
            </div>
          ))}
        </div>
        <div className="sep" />
        <Context metrics={metrics} />
        <div className="sep" />
        <div className="line">
          <h3>前缀缓存命中率{apc.delta && !apc.mismatch ? '（估算）' : ''}</h3>
          <span className="ratio">{ratio(apc.ratio)}</span>
        </div>
        {apc.ratio != null && (
          <div className="bar prefix">
            <div style={{ width: apc.ratio * 100 + '%' }} />
          </div>
        )}
        <div className="line byline">
          <span>命中 {fmt(apc.hits, ' tokens')}</span>
          <span>补算 {fmt(apc.prefill, ' tokens')}</span>
        </div>
        <div className="sep" />
        <div className="line">
          <h3>请求信息</h3>
          <Icon name="pulse" size={17} />
        </div>
        <Rows
          items={[
            ['画面范围', metrics.focus_source && sourceNames[metrics.focus_source]],
            [
              '片段缓存',
              clips.length
                ? clips
                    .map(
                      (v, j) =>
                        (clips.length === 2 ? (j ? 'B ' : 'A ') : '') + cacheNames[v.cache_status ?? 'off'],
                    )
                    .join(' · ')
                : '—',
            ],
            ['前缀指标来源', simulated ? 'Mock 示例' : apc.source],
          ]}
        />
        {!simulated && apc.delta && (
          <div className="info">
            <Icon name="info" size={17} />
            {apc.mismatch
              ? '计数器与本轮输入不一致，已隐藏本轮前缀估算。'
              : '按单并发 Worker 的计数器变化估算。其他客户端的请求可能影响结果。'}
          </div>
        )}
        {simulated && (
          <div className="info">
            <Icon name="info" size={17} />
            这里的数字用于演示界面，不代表模型实测性能。
          </div>
        )}
        <details>
          <summary>技术详情</summary>
          <Rows
            items={[
              ['请求 ID', turn.requestId ?? metrics.request_id],
              ['轮次 ID', turn.turnId],
              ['引擎响应 ID', metrics.worker_response_id],
              ['实际提问', turn.submitted ?? turn.question],
              ['会话 ID', session.session_id],
              ['回答状态', turn.status],
              ['前缀归因', k?.attribution],
              ['前缀查询', fmt(k?.prefix_cache_queries, ' tokens')],
              ['多模态缓存命中率', ratio(k?.mm_cache_hit_ratio)],
              ['输入 Tokens', fmt(u?.prompt_tokens)],
              ['视频 Tokens', fmt(u?.video_tokens)],
              ['全局 / 局部', fmt(u?.global_video_tokens) + ' / ' + fmt(u?.local_video_tokens)],
              [
                '片段准备',
                clips.length
                  ? fmt(
                      clips.reduce((sum, v) => sum + v.processing_ms, 0),
                      ' ms',
                    )
                  : '—',
              ],
              ...clips.map((clip, j): [string, string] => [
                clips.length === 2 ? '片段 ' + (j ? 'B' : 'A') : '本轮片段',
                range(clip) +
                  ' · ' +
                  clip.width +
                  ' × ' +
                  clip.height +
                  ' · ' +
                  clip.frames +
                  ' 帧 · ' +
                  fmt(clip.video_tokens, ' tokens'),
              ]),
              ['输出上限', fmt(c?.max_tokens)],
              ['剩余上下文', fmt(c?.remaining_tokens)],
              ['已裁剪消息', c?.stripped_protected_text ? '含首轮文字' : fmt(c?.trimmed_messages)],
              ['裁剪前输入', fmt(c?.original_prompt_tokens)],
              ['计数方式', c?.count_source],
              ['预检 / 输入预算', fmt(c?.preflight_prompt_tokens) + ' / ' + fmt(c?.prompt_budget)],
              ['会话排队', fmt(t?.session_queue_ms, ' ms')],
              ['引擎排队', fmt(t?.engine_queue_ms, ' ms')],
              ['前台总排队', fmt(t?.foreground_queue_ms, ' ms')],
              ['预填充', fmt(t?.prefill_ms, ' ms')],
              ['解码', fmt(t?.decode_ms, ' ms')],
              ['每个输出 Token', fmt(t?.tpot_ms, ' ms')],
              ['输出 Tokens', fmt(u?.completion_tokens)],
              ['预计命中', fmt(k?.predicted_cached_tokens)],
              ['预测来源', k?.prediction_source],
              ['补算预测误差', fmt(k?.prediction_error_tokens)],
              ['准入等待', fmt(t?.admission_wait_ms, ' ms')],
              ['准入原因', t?.admission_reason],
              ['预计补算', fmt(k?.predicted_prefill_tokens)],
              ['快速通道', k?.fast_path == null ? '—' : k.fast_path ? '是' : '否'],
            ]}
          />
        </details>
      </div>
    </section>
  )
}
