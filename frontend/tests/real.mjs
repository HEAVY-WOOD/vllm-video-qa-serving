import assert from 'node:assert/strict'
import { chromium } from 'playwright-core'
import { mkdirSync, writeFileSync } from 'node:fs'
import { join, resolve } from 'node:path'

const base = new URL(process.env.VIDEOQA_URL || 'http://127.0.0.1:18096')
assert.ok(
  base.protocol === 'http:' && base.hostname === '127.0.0.1',
  'Use a loopback gateway or an SSH forward',
)
const input = process.env.VIDEOQA_VIDEO
assert.ok(input, 'Set VIDEOQA_VIDEO to a real MP4')
assert.ok(process.env.VIDEOQA_REPORT, 'Set VIDEOQA_REPORT to a private directory for captures and metrics')
const out = resolve(process.env.VIDEOQA_REPORT)
mkdirSync(out, { recursive: true, mode: 0o700 })
const A = Number(process.env.VIDEOQA_A || 10),
  B = Number(process.env.VIDEOQA_B || 28)
const stamp = (s) => String(Math.floor(s / 60)).padStart(2, '0') + ':' + String(s % 60).padStart(2, '0')
assert.ok(
  [A, B].every((t) => Number.isInteger(t) && t >= 2) && A !== B,
  'Choose two distinct whole-second timestamps',
)
const windowOf = (t) => [(t - 2) * 1000, (t + 2) * 1000]
const ready = await (await fetch(new URL('/readyz', base))).json()
assert.equal(ready.status, 'ok')
assert.match(ready.detail, /worker_mode=real;/)
const browser = await chromium.launch({
  executablePath: process.env.CHROME_BIN || '/usr/bin/google-chrome',
  headless: true,
})
const p = await browser.newPage({ viewport: { width: 1500, height: 990 }, locale: 'zh-CN' })
p.setDefaultTimeout(12000)
const btn = (name) => p.getByRole('button', { name, exact: true })
const box = p.getByRole('textbox')
const shot = (name) => p.screenshot({ path: join(out, name + '.png'), fullPage: true })
const errors = []
p.on('pageerror', (e) => errors.push(e.message))
const report = { ready, turns: [] }
const save = () => writeFileSync(join(out, 'run.json'), JSON.stringify(report, null, 2), { mode: 0o600 })
const preview = p.locator('video.player')
const seek = async (ms) =>
  p.waitForFunction((ms) => {
    const v = document.querySelector('video.player')
    return (
      v &&
      !v.seeking &&
      v.readyState >= 2 &&
      Math.abs(v.currentTime * 1000 - ms) < 20 &&
      Math.abs(Number(document.querySelector('.timeRail input').value) - ms) <= 50
    )
  }, ms)
async function ask(q, windows, action) {
  const start = performance.now()
  const response = p.waitForResponse((r) => r.url().endsWith('/turns'), { timeout: 190000 })
  if (action) await action()
  else {
    await box.fill(q)
    await box.press('Enter')
  }
  const r = await response
  const wire = r.request().postDataJSON()
  const raw = await r.text()
  assert.equal(r.status(), 200, raw.slice(0, 300))
  const events = raw
    .trim()
    .split(/\r?\n\r?\n/)
    .map((chunk) => {
      const [name, json] = chunk.split(/\r?\n/)
      return [name.slice(7), JSON.parse(json.slice(6))]
    })
  const { meta, done, metrics, error } = Object.fromEntries(events)
  assert.ok(!error, JSON.stringify(error))
  const m = metrics.metrics
  const answer = events
    .filter((e) => e[0] === 'token')
    .map((e) => e[1].text)
    .join('')
  const row = { wire, meta, answer, metrics: m, elapsed: Math.round(performance.now() - start) }
  report.turns.push(row)
  save()
  console.log(
    report.turns.length,
    wire.question,
    answer.slice(0, 230),
    m.focus_source,
    m.timing.ttft_ms,
    m.cache.prefix_hit_ratio,
    m.cache.attribution,
  )
  assert.equal(done.turn_id, meta.turn_id)
  assert.equal(m.request_id, meta.request_id)
  assert.equal(meta.session_id, report.session.session_id)
  assert.equal(meta.worker_id, report.session.worker_id)
  assert.ok(m.worker_response_id && m.cache.attribution !== 'mock')
  assert.equal(m.focus_source, ['global', 'timestamp', 'compare'][windows.length])
  assert.equal(m.usage.global_video_tokens + m.usage.local_video_tokens, m.usage.video_tokens)
  assert.ok(m.usage.video_tokens > 0)
  assert.ok(m.usage.prompt_tokens + m.context.max_tokens <= m.context.max_model_len)
  assert.equal(new Set(report.turns.map((t) => t.meta.request_id)).size, report.turns.length)
  assert.ok(events.filter(([name]) => name === 'token').length > 0)
  assert.equal(events.at(-1)[0], 'done')
  assert.ok(answer.trim() && m.usage.prompt_tokens > 0 && m.usage.completion_tokens > 0)
  assert.ok(m.timing.total_ms >= m.timing.ttft_ms && m.timing.ttft_ms > 0)
  assert.deepEqual(
    m.focus_clips.map((c) => [c.start_ms, c.end_ms]),
    windows,
  )
  const article = p.locator('article').nth(report.turns.length - 1)
  await article.getByText('推理详情').waitFor()
  assert.equal(await article.locator('.answer p').first().textContent(), answer)
  if (windows.length === 1) await seek(windows[0][0])
}
try {
  await p.goto(base.href)
  const upload = p.waitForResponse((r) => r.url().endsWith('/v1/videos'), { timeout: 190000 })
  const session = p.waitForResponse((r) => r.url().endsWith('/v1/sessions'), { timeout: 200000 })
  await p.locator('input[type=file]').setInputFiles(resolve(input))
  const video = await upload
  assert.equal(video.status(), 201, (await video.text()).slice(0, 180))
  const { path: serverPath, ...metadata } = await video.json()
  report.video = metadata
  console.log('upload', report.video)
  report.session = await (await session).json()
  save()
  console.log(report.session)
  await p.getByText('真实推理', { exact: true }).waitFor()
  await preview.waitFor()
  await p.waitForFunction(() => document.querySelector('video.player')?.readyState >= 2)
  assert.ok(Math.max(A, B) + 2 < report.video.duration_ms / 1000 && Math.min(A, B) >= 2 && A !== B)
  await ask('用一句中文概括整段视频的主题。', [])
  await preview.evaluate((v, t) => {
    v.currentTime = t
  }, A)
  await seek(A * 1000)
  await btn('询问当前画面').click()
  assert.equal((await box.inputValue()).trim(), stamp(A))
  await ask(
    (await box.inputValue()) +
      (process.env.VIDEOQA_QUESTION_A || '这个画面里最显眼的物体和动作是什么？用一句中文回答。'),
    [windowOf(A)],
  )
  await ask(
    stamp(B) + ' ' + (process.env.VIDEOQA_QUESTION_B || '画面中最显眼的主体和背景分别是什么？用一句中文回答。'),
    [windowOf(B)],
  )
  await p.locator('.marker').first().click()
  await seek(windowOf(A)[0])
  await p.locator('article').nth(2).locator('.stamp').click()
  await seek(windowOf(B)[0])
  await shot('workspace')
  await ask(null, [windowOf(A), windowOf(B)], () => p.locator('.cliptitle button').click())
  await p.waitForFunction(() => {
    const vs = [...document.querySelectorAll('.nativePair video')]
    return vs.length === 2 && vs.every((v) => v.readyState >= 2 && !v.seeking)
  })
  await btn('同步播放').click()
  await p.waitForFunction((t) => document.querySelector('.nativePair video').currentTime > t, A - 1.5)
  await btn('暂停对比').click()
  report.pair = await p.locator('.nativePair video').evaluateAll((vs) => vs.map((v) => v.currentTime))
  assert.ok(Math.abs(report.pair[1] - report.pair[0] - (B - A)) < 0.2)
  await shot('compare')
  await p.locator('article').last().getByText('推理详情').click()
  await shot('inspector')
  await btn('返回问答').click()
  await p.locator('.nativePair').first().click()
  await seek(windowOf(A)[0])
  await ask('再描述一下这段中主体的动作，限一句话。', [windowOf(A)])
  await p.getByRole('combobox').selectOption('global')
  await ask('回到全片，概括主要场景，限一句话。', [])
  await p.locator('article').last().getByText('推理详情').click()
  for (let i = report.turns.length - 1; i >= 0; i--) {
    const { meta, metrics: m } = report.turns[i]
    const panel = p.locator('.inspector')
    await panel.getByText('第 ' + (i + 1) + ' 轮').waitFor()
    await panel.locator('summary').click()
    const content = await panel.innerText()
    assert.ok(
      content.includes(meta.request_id) &&
        content.includes(meta.worker_id) &&
        content.includes(m.worker_response_id),
    )
    const format = (x) => x.toLocaleString('en-US', { maximumFractionDigits: 2 })
    assert.deepEqual(await panel.locator('.measure b').allTextContents(), [
      format(m.timing.ttft_ms),
      format(m.timing.total_ms / 1000),
      format(m.timing.queue_ms),
    ])
    assert.equal(await panel.locator('.references .stamp').count(), m.focus_clips.length)
    assert.ok(content.includes(format(m.usage.prompt_tokens)))
    if (m.cache.attribution === 'worker_counter_delta_single_concurrency') {
      assert.ok(content.includes('计数器差分'))
      assert.equal(
        m.cache.prefix_cache_queries,
        m.usage.prompt_tokens,
        'Concurrent worker traffic makes attribution ambiguous',
      )
    }
    assert.equal(
      await panel.locator('.ratio').innerText(),
      m.cache.prefix_hit_ratio == null ? '—' : (100 * m.cache.prefix_hit_ratio).toFixed(1) + '%',
    )
    if (i) await btn('上一轮详情').click()
  }
  await btn('返回问答').click()
  await p.locator('article').nth(3).getByText('复看对比').click()
  await p.locator('.nativePair').last().click()
  await seek(windowOf(B)[0])
  assert.deepEqual(errors, [])
  report.passed = true
  save()
  console.log('PASS', out)
} catch (e) {
  await shot('failure').catch(() => {})
  console.error(errors, await p.locator('.error').allTextContents())
  throw e
} finally {
  if (report.session?.session_id)
    await p.request
      .delete(new URL('/v1/sessions/' + report.session.session_id, base).href)
      .catch((e) => console.warn(e.message))
  await browser.close()
}
