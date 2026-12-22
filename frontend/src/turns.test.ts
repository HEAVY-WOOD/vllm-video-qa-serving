import { expect, it } from 'vitest'
import { initialExample, mockTurn, mockStreamTurn, sample, pairQuestion } from './api/mock'
import {
  applyEvent,
  prefixObservation,
  recentClips,
  stamp,
  containsTime,
  scopedQuestion,
  questionMode,
  suggestions,
  clipsOf,
} from './turns'
import type { Turn } from './api/types'

it('keeps only two distinct committed windows in question order', () => {
  const turns = initialExample()
  const [a, b] = recentClips(turns)
  expect([a.start_ms, b.start_ms]).toEqual([76000, 220000])
  expect(stamp(b.start_ms)).toEqual('03:40')
  const repeated = [...turns, turns[1]]
  expect(recentClips(repeated)).toEqual([b, a])
  expect(recentClips([...turns, { ...turns[1], status: 'stopped' }])).toEqual([a, b])
  expect(recentClips([...turns, { ...turns[1], status: 'error' }])).toEqual([a, b])
})

it('distinguishes full video, follow-up, comparison and out-of-range requests', () => {
  const recent = recentClips(initialExample())
  expect(mockTurn(sample, '总结', 'global', recent, '1').metrics?.focus_clips).toEqual([])
  expect(mockTurn(sample, '继续', 'last', recent, '2').metrics?.focus_clips?.[0].start_ms).toBe(220000)
  expect(mockTurn(sample, '06:12', 'auto', recent, '3').metrics?.focus_clips).toEqual([])
  const both = mockTurn(sample, pairQuestion, 'compare', recent, '4')
  expect(both.metrics?.focus_clips).toHaveLength(2)
  expect(both.metrics?.cache?.attribution).toBe('mock')
  expect(both.metrics?.cache?.prefix_hit_ratio).toBeCloseTo(0.896, 3)
})

it('retains request identity and metrics on their own turn', async () => {
  const turns = initialExample()
  const mock = mockTurn(sample, pairQuestion, 'compare', recentClips(turns), '4')
  let result: Turn = { question: pairQuestion, answer: '', mode: 'compare', status: 'streaming' }
  for await (const event of mockStreamTurn('s', mock, new AbortController().signal))
    result = applyEvent(result, event)
  expect(result).toEqual(mock)
  expect(turns[0].metrics?.cache?.prefix_hit_tokens).toBe(0)
  const next = applyEvent(result, {
    type: 'meta',
    data: { session_id: 's', turn_id: 't', worker_id: 'worker-2', request_id: 'abc' },
  })
  expect(next.worker).toBe('worker-2')
  expect(result.worker).toBe('mock-worker-0')
})

it('does not finish an aborted stream', async () => {
  const c = new AbortController()
  const stream = mockStreamTurn('s', initialExample()[0], c.signal)
  await stream.next()
  c.abort()
  await expect(stream.next()).rejects.toMatchObject({ name: 'AbortError' })
})

const pair = recentClips(initialExample())
const ask = (q: string, mode: Turn['mode'] = 'auto', active = true) =>
  mockTurn(sample, q, mode, pair, 'q', active)
const windows = (t: Turn) => clipsOf(t.metrics).map((c) => [c.start_ms, c.end_ms])

it('matches Chinese time points, HH:MM:SS and half-open ranges at both edges', () => {
  expect(windows(ask('1分8秒'))).toEqual([[66000, 70000]])
  expect(windows(ask('00:05:09'))).toEqual([[306000, 310000]])
  expect(windows(ask('00：00'))).toEqual([[0, 4000]])
  expect(windows(ask('05:09 至 05:10'))).toEqual([[309000, 310000]])
  expect(containsTime(pair[0], 76000)).toBe(true)
  expect(containsTime(pair[0], 80000)).toBe(false)
  expect(windows(mockTurn({ ...sample, duration_ms: 1250 }, '00:01', 'auto', [], 's'))).toEqual([[0, 1250]])
})
it.each([
  '05:10',
  '05:11',
  '01:60',
  '01:18 - 01:10',
  '01:18 到 01:2',
  '00:00 和 00:01',
  '01:12 和 01:13 与 01:14',
  '00:01 到 00:04 到 00:06 到 00:10',
])('rejects invalid or duplicate windows %s without updating history', (q) => {
  const bad = ask(q)
  expect(bad.status).toBe('error')
  expect(recentClips([...initialExample(), bad])).toEqual(pair)
})
it('preserves historical windows in reverse order when the current memory has changed', () => {
  const q = scopedQuestion('有什么不同？', 'compare', undefined, [pair[1], pair[0]])
  expect(q).toBe('03:40 到 03:44 与 01:16 到 01:20 有什么不同？')
  expect(windows(mockTurn(sample, q, 'compare', [], 'history'))).toEqual([
    [220000, 224000],
    [76000, 80000],
  ])
  expect(windows(ask('03:42 与 01:18'))).toEqual([
    [220000, 224000],
    [76000, 80000],
  ])
  expect(windows(ask('00:30 和刚才相比呢'))).toEqual([
    [220000, 224000],
    [28000, 32000],
  ])
})
it('switches context after a summary, with explicit recovery, timestamps and comparisons', () => {
  expect(windows(ask('继续', 'auto', false))).toEqual([])
  expect(windows(ask('继续', 'last', false))).toEqual([[220000, 224000]])
  expect(ask('前一段呢').metrics?.focus_source).toBe('previous')
  expect(windows(ask('前一段呢'))).toEqual([[76000, 80000]])
  expect(ask('整个视频').metrics?.focus_source).toBe('global')
  expect(windows(ask('比较这两段'))).toHaveLength(2)
  expect(suggestions('auto', 2, false, false)).toContain('继续问最近一段')
  expect(suggestions('auto', 2, true, true)).toContain('回到全片')
  expect(questionMode('00:30', 'compare')).toBe('auto')
  expect(questionMode('00:30', 'global')).toBe('global')
})
it('adds a selected window only for a contextual question', () => {
  expect(scopedQuestion('看这里', 'auto', pair[0])).toBe('01:16 到 01:20 看这里')
  for (const q of ['全片', '对比一下', '前一段呢', '00：03', '1分2秒']) {
    expect(scopedQuestion(q, 'auto', pair[0])).toBe(q)
  }
  expect(scopedQuestion('继续', 'global', pair[0])).toBe('继续')
})
it('replays a fractional end-of-file window with point syntax, never mixed timestamps', () => {
  const video = { ...sample, duration_ms: 12345 }
  const clips = clipsOf(mockTurn(video, '00:03 与 00:12', 'auto', [], 'a').metrics)
  const q = scopedQuestion('对比', 'compare', undefined, clips)
  expect(q).toBe('00:03 与 00:11 对比')
  expect(windows(mockTurn(video, q, 'compare', [], 'b'))).toEqual([
    [1000, 5000],
    [8345, 12345],
  ])
  expect(() => scopedQuestion('对比', 'compare', undefined, [{ ...clips[0], end_ms: 3000 }, clips[1]])).toThrow(
    /整秒/,
  )
})
it('rejects metrics and terminal events from another request', () => {
  const t: Turn = {
    question: 'q',
    answer: '',
    status: 'streaming',
    mode: 'auto',
    turnId: '1',
    requestId: 'req',
  }
  expect(() => applyEvent(t, { type: 'metrics', data: { metrics: { request_id: 'other' } } })).toThrow(/标识/)
  expect(() => applyEvent(t, { type: 'done', data: { turn_id: '2' } })).toThrow(/轮次/)
  expect(applyEvent(t, { type: 'metrics', data: { metrics: {} } }).metrics).toEqual({})
  expect(t.status).toBe('streaming')
})

it('separates worker estimates from native request usage and missing data', () => {
  const usage = { prompt_tokens: 100 }
  const cache = {
    attribution: 'worker_counter_delta_single_concurrency',
    prefix_cache_queries: 100,
    prefix_hit_tokens: 64,
    prefix_hit_ratio: 0.64,
  }
  expect(prefixObservation({ usage, cache })).toMatchObject({ delta: true, mismatch: false, prefill: 36 })
  expect(prefixObservation({ usage, cache: { ...cache, prefix_cache_queries: 200 } })).toMatchObject({
    mismatch: true,
    ratio: null,
    hits: null,
    prefill: null,
  })
  expect(prefixObservation({ usage, cache: { ...cache, prefix_hit_tokens: 120 } }).mismatch).toBe(true)
  expect(
    prefixObservation({ usage, cache: { attribution: 'vllm_request_usage', prefix_hit_tokens: 0 } }),
  ).toMatchObject({ delta: false, prefill: 100 })
  expect(prefixObservation({ usage }).prefill).toBeNull()
})

it('keeps the first streaming request identity when a second meta event arrives', () => {
  const pending: Turn = {
    question: 'q',
    answer: '',
    mode: 'auto',
    status: 'streaming',
    turnId: '1',
    requestId: 'a',
  }
  expect(() =>
    applyEvent(pending, {
      type: 'meta',
      data: { session_id: 's', worker_id: 'w', turn_id: '2', request_id: 'b' },
    }),
  ).toThrow(/重复/)
  expect(pending.requestId).toBe('a')
})
