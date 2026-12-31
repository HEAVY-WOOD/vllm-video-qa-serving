import { chromium } from 'playwright-core'
import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { build } from 'vite'

const dir = mkdtempSync(join(tmpdir(), 'framewise-ui-'))
const video = join(dir, 'motion.mp4')
const origin = 'http://framewise.invalid'
let browser
try {
  execFileSync('ffmpeg', [
    '-v',
    'error',
    '-f',
    'lavfi',
    '-i',
    'testsrc2=s=320x240:r=12:d=12',
    '-c:v',
    'libx264',
    '-threads',
    '2',
    video,
  ])
  browser = await chromium.launch({
    executablePath: process.env.CHROME_BIN || '/usr/bin/google-chrome',
    headless: true,
  })
  await run(true)
  await run(false)
} finally {
  await browser?.close()
  rmSync(dir, { recursive: true, force: true })
}

async function run(local) {
  const outDir = join(dir, local ? 'mock' : 'adapter')
  process.env.VITE_USE_MOCK = String(local)
  await build({ logLevel: 'error', build: { outDir } })
  const p = await browser.newPage({ viewport: { width: 1440, height: 928 }, serviceWorkers: 'block' })
  p.setDefaultTimeout(7000)
  const errors = [],
    log = [],
    requests = []
  p.on('pageerror', (e) => errors.push(e.message))
  let turn = 0
  await p.route('**/*', (route) => {
    const req = route.request(),
      url = new URL(req.url()),
      path = url.pathname
    function unexpected() {
      errors.push(req.url())
      return route.abort()
    }
    if (url.origin !== origin) return unexpected()
    if (path === '/') return route.fulfill({ path: join(outDir, 'index.html'), contentType: 'text/html' })
    if (/^\/assets\/[\w.-]+$/.test(path)) return route.fulfill({ path: outDir + path })
    if (local) return unexpected()
    const respond = (json) => route.fulfill({ json })
    log.push(req.method() + ' ' + path)
    if (path === '/readyz')
      return respond({ status: 'ok', component: 'gateway', detail: 'worker_mode=mock; ready_workers=mock-0' })
    if (path === '/v1/videos')
      return respond({
        video_id: 'a',
        filename: 'fixture.mp4',
        duration_ms: 12000,
        width: 320,
        height: 240,
        codec: 'h264',
        size_bytes: 445,
        fps: 5,
      })
    if (path === '/v1/sessions')
      return respond({
        session_id: 's',
        video_id: 'a',
        model: 'mock-model',
        worker_id: 'stub',
        turn_count: 0,
        status: 'created',
      })
    if (path === '/v1/sessions/s' && req.method() === 'DELETE') return respond({ ok: true })
    if (path === '/v1/sessions/s/turns') {
      requests.push(req.postDataJSON())
      const id = ++turn,
        worker = 'stub-' + id
      const events = [
        ['meta', { worker_id: worker, turn_id: String(id), request_id: 'q' + id, session_id: 's' }],
        ['token', { text: '模拟流 ' + id }],
      ]
      if (id === 4) {
        events.push(['error', { code: 'worker_error', message: 'Worker did not return a complete answer. Please retry.' }])
      } else if (id !== 2) {
        events.push(
          [
            'metrics',
            {
              metrics: {
                request_id: 'q' + id,
                worker_response_id: 'engine-' + id,
                focus_clips: [
                  { start_ms: 2000, end_ms: 6000, width: 320, height: 240, frames: 8, processing_ms: 10 },
                ],
                cache: { prefix_hit_ratio: null },
                timing: { ttft_ms: id * 123 },
                usage: {},
              },
            },
          ],
          ['done', { turn_id: String(id) }],
        )
      }
      return route.fulfill({
        contentType: 'text/event-stream',
        body: events.map(([n, d]) => 'event: ' + n + '\ndata: ' + JSON.stringify(d) + '\n\n').join(''),
      })
    }

    return unexpected()
  })
  await p.goto(origin)
  if (local) await mockWorkspace(p)
  else await gateway(p, requests, log)
  assert.deepEqual(errors, [])
  await p.close()
}

async function mockWorkspace(p) {
  const btn = (name) => p.getByRole('button', { name, exact: true })
  const box = p.getByRole('textbox')
  const rail = p.getByRole('slider', { name: '定位原片时间' })
  const ask = async (q) => {
    const n = await p.locator('article').count()
    await box.fill(q)
    await box.press('Enter')
    await p.locator('article').nth(n).getByText('推理详情').waitFor()
  }
  const detail = () => p.locator('article').last().getByText('推理详情').click()
  const scope = p.locator('.scopeLine')
  await p.locator('.sample').click()
  await p.locator('.marker').first().click()
  await p.waitForFunction((ms) => document.querySelector('.timeRail input')?.value === ms, '76000')
  assert.match(await scope.innerText(), /01:16/)
  await p.locator('.cliptitle button').click()
  await p.locator('article').nth(3).getByText('推理详情').waitFor()
  await detail()
  await p.getByText('89.6%').waitFor()
  assert.ok(await btn('下一轮详情').isDisabled())
  await btn('上一轮详情').click()
  await p.getByText('第 3 轮').waitFor()
  await p.locator('summary').click()
  assert.match(await p.locator('details').innerText(), /sample-3/)
  await btn('下一轮详情').click()
  await p.locator('.references .stamp').first().click()
  await p.keyboard.press('Escape')
  await p.waitForFunction((ms) => document.querySelector('.timeRail input')?.value === ms, '76000')
  await btn('手指在做什么？').click()
  assert.equal(await box.inputValue(), '手指在做什么？')
  await ask(await box.inputValue())
  await detail()
  await p.locator('summary').click()
  assert.match(await p.locator('details').innerText(), /01:16 到 01:20 手指/)
  await btn('返回问答').click()
  await btn('回到全片').click()
  await ask(await box.inputValue())
  assert.equal(await p.locator('article').last().locator('.stamp').count(), 0)
  await btn('清除指定范围').click()
  await btn('继续问最近一段').click()
  assert.equal(await p.getByRole('combobox').inputValue(), 'last')
  await ask('00:33 呢？')
  await p.locator('article').nth(3).getByText('复看对比').click()
  assert.match(await scope.innerText(), /01:16.*03:40/)
  await ask('两段的区别？')
  assert.match(await p.locator('article').last().innerText(), /01:16[\s\S]*03:40/)
  await ask('01:00 呢？')
  await p.waitForFunction((ms) => document.querySelector('.timeRail input')?.value === ms, '58000')
  console.log('PASS timeline, context, historical comparisons and per-turn details')
  for (const width of [360, 390, 768, 861, 1024, 1366]) {
    await p.setViewportSize({ width, height: 810 })
    await btn('双片段比较').click()
    await detail()
    assert.equal(await p.evaluate(() => document.documentElement.scrollWidth), width)
    await p.keyboard.press('Escape')
    await btn('原片').click()
    assert.equal(await p.evaluate(() => document.documentElement.scrollWidth), width)
  }
  console.log('PASS responsive layouts')
  await btn('新建').click()
  const upload = p.locator('input[type=file]')
  await upload.setInputFiles({ name: 'test.txt', mimeType: 'text/plain', buffer: Buffer.from('invalid') })
  await p.getByRole('alert').waitFor()
  await upload.setInputFiles(video)
  const original = p.locator('video.player')
  await original.waitFor()
  await rail.press('Home')
  await rail.press('ArrowRight')
  await p.waitForFunction(() => Math.abs(document.querySelector('video.player').currentTime - 0.1) < 0.01)
  await btn('询问当前画面').click()
  assert.match(await box.inputValue(), /^00:00/)
  await box.fill('00:01 到 00:03')
  await box.press('Enter')
  await btn('停止生成').click()
  await p.getByText('已停止生成').waitFor()
  await btn('重试').click()
  await btn('循环此段').click()
  await p.waitForFunction(() => !document.querySelector('video.player').paused)
  await original.evaluate((v) => {
    v.currentTime = 3.1
  })
  await p.waitForFunction(() => {
    const v = document.querySelector('video.player')
    return !v.seeking && v.currentTime >= 1 && v.currentTime < 2 && !v.paused
  })
  await btn('停止循环').click()
  await ask('00:08 画面')
  await p.locator('article').last().locator('.stamp').click()
  await p.waitForFunction(() => document.querySelector('video.player').currentTime === 6)
  await btn('双片段比较').click()
  const linked = p.getByRole('slider', { name: '同步进度' })
  assert.equal(await linked.getAttribute('max'), '2000')
  const times = () => p.locator('.nativePair video').evaluateAll((vs) => vs.map((v) => v.currentTime))
  await p.waitForFunction(() =>
    Array.from(document.querySelectorAll('.nativePair video')).every((v) => v.readyState >= 2),
  )
  await linked.press('Home')
  await linked.press('ArrowRight')
  assert.deepEqual(await times(), [1.01, 6.01])
  await btn('同步播放').click()
  await p.waitForFunction(() => document.querySelector('.nativePair video').currentTime > 1.25)
  await p.evaluate(() => {
    Object.defineProperty(document, 'hidden', { configurable: true, value: true })
    try {
      document.dispatchEvent(new Event('visibilitychange'))
    } finally {
      Reflect.deleteProperty(document, 'hidden')
    }
  })
  await btn('同步播放').waitFor()
  assert.ok(await p.locator('.nativePair video').evaluateAll((vs) => vs.every((v) => v.paused)))
  await btn('同步播放').click()
  await btn('暂停对比').click()
  const [a, b] = await times()
  assert.ok(Math.abs(b - a - 5) < 0.2)
  await btn('同步播放').click()
  await btn('同步播放').waitFor()
  const [endA, endB] = await times()
  assert.ok(endA >= 2.9 && endA <= 3 && endB >= 7.9 && endB <= 8)
  assert.ok(await p.locator('.nativePair video').evaluateAll((vs) => vs.every((v) => v.paused)))
  await p.locator('.marker').last().click()
  await p.waitForFunction(() => document.querySelector('video.player').currentTime === 6)
  await btn('新建').click()
  await p.locator('.sample').waitFor()
  console.log('PASS local MP4, cancel/retry, loop, synchronized seek, play, pause and shorter boundary')
}

async function gateway(p, requests, log) {
  await p.getByText('模拟网关').waitFor()
  await p.locator('input[type=file]').setInputFiles(video)
  const box = p.getByRole('textbox')
  await box.fill('全片')
  await box.press('Enter')
  await p.getByText('推理详情').click()
  await p.getByText('mock-model　·　stub-1').waitFor()
  await p.keyboard.press('Escape')
  await box.fill('模拟流中断')
  await box.press('Enter')
  await p.getByText(/连接提前结束/).waitFor()
  await p.getByText('重试').click()
  await p.locator('.answerOpts').last().getByText('推理详情').click()
  await p.getByText('mock-model　·　stub-3').waitFor()
  assert.equal(await p.locator('.ratio').innerText(), '—')
  await p.locator('summary').click()
  assert.match(await p.locator('details').innerText(), /engine-3/)
  assert.equal(requests[1].question, '00:02 到 00:06 模拟流中断')
  assert.deepEqual(requests[2], requests[1])
  await p.getByRole('button', { name: '上一轮详情' }).click()
  await p.getByText('第 1 轮').waitFor()
  await p.getByText('mock-model　·　stub-1').waitFor()
  await p.keyboard.press('Escape')
  await box.fill('上游显式报错')
  await box.press('Enter')
  const failed = p.locator('article').filter({ hasText: '上游显式报错' }).last()
  await failed.getByText(/Worker did not return a complete answer/).waitFor()
  assert.equal(await failed.locator('.stamp').count(), 0)
  assert.equal(await failed.getByText('推理详情').count(), 0)
  await failed.getByText('重试').click()
  await p.locator('.answerOpts').last().getByText('推理详情').click()
  await p.getByText('mock-model　·　stub-5').waitFor()
  assert.deepEqual(requests[4], requests[3])
  assert.equal(requests.length, 5)
  console.log('PASS explicit SSE error, no committed clip, retry with the original payload')
  await Promise.all([p.waitForRequest((r) => r.method() === 'DELETE'), p.getByText('新建').click()])
  await p.locator('.sample').waitFor()
  assert.equal(log.at(-1), 'DELETE /v1/sessions/s')

  console.log('PASS intercepted gateway upload, SSE interruption, identical retry and turn attribution')
}
