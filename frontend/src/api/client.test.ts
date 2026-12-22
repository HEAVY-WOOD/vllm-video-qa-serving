import { afterEach, expect, it, vi } from 'vitest'
import { createSession, streamTurn, uploadVideo } from './client'

afterEach(() => vi.unstubAllGlobals())

it('uploads a video and opens a session with the returned ID', async () => {
  const post = vi
    .fn()
    .mockResolvedValueOnce(Response.json({ video_id: 'v1' }))
    .mockResolvedValueOnce(Response.json({ session_id: 's1' }))
  vi.stubGlobal('fetch', post)
  const file = new File(['clip'], 'clip.mp4', { type: 'video/mp4' })
  const video = await uploadVideo(file)
  URL.revokeObjectURL(video.preview_url)
  const session = await createSession(video.video_id)
  expect(post.mock.calls[0][0]).toBe('/v1/videos')
  expect(post.mock.calls[0][1].body.get('file').name).toBe(file.name)
  expect(JSON.parse(post.mock.calls[1][1].body)).toEqual({ video_id: 'v1' })
  expect(session.session_id).toBe('s1')
})

it('preserves split UTF-8 tokens, event boundaries and comparison mode', async () => {
  const bytes = new TextEncoder().encode(
    'event: token\r\ndata: {"text":"片段"}\r\n\r\nevent: done\ndata: {"turn_id":"t1"}\n\n',
  )
  const body = new ReadableStream({
    start(controller) {
      for (const byte of bytes) controller.enqueue(Uint8Array.of(byte))
      controller.close()
    },
  })
  const post = vi.fn().mockResolvedValue(new Response(body))
  vi.stubGlobal('fetch', post)
  const { signal } = new AbortController()
  const events = []
  for await (const event of streamTurn('s1', '比较', signal, 64, 'compare')) events.push(event)
  expect(post.mock.calls[0][0]).toBe('/v1/sessions/s1/turns')
  expect(post.mock.calls[0][1].signal).toBe(signal)
  expect(JSON.parse(post.mock.calls[0][1].body)).toEqual({
    question: '比较',
    max_tokens: 64,
    stream: true,
    focus_mode: 'compare',
  })
  expect(events).toEqual([
    { type: 'token', data: { text: '片段' } },
    { type: 'done', data: { turn_id: 't1' } },
  ])
  expect(body.locked).toBe(false)
})

it('surfaces the gateway error when a session cannot be served', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue(Response.json({ detail: 'worker unavailable' }, { status: 503 })),
  )
  await expect(streamTurn('s1', 'Q', new AbortController().signal).next()).rejects.toThrow('worker unavailable')
})

it('ignores extensions without carrying the event name to the next block', async () => {
  const body =
    'event: progress\ndata: {"ratio":0.5}\n\nevent: token\n\ndata: {"text":"wrong"}\n\nevent: done\ndata: {"turn_id":"t"}\n\n'
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(body)))
  const events = []
  for await (const item of streamTurn('s', 'q', new AbortController().signal)) events.push(item)
  expect(events).toEqual([{ type: 'done', data: { turn_id: 't' } }])
})

it('releases a successful response without cancelling the browser download', async () => {
  const cancel = vi.fn()
  const body = new ReadableStream({
    start(controller) {
      controller.enqueue(new TextEncoder().encode('event: done\ndata: {"turn_id":"t"}\n\n'))
    },
    cancel,
  })
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(body)))
  const stream = streamTurn('s', 'q', new AbortController().signal)
  expect((await stream.next()).value.type).toBe('done')
  await stream.return(undefined)
  expect(cancel).not.toHaveBeenCalled()
  expect(body.locked).toBe(false)
  await body.cancel()
})

it.each(['token', 'meta'])('cancels the reader on early return or foreign session (%s)', async (name) => {
  const cancel = vi.fn()
  const body = new ReadableStream({
    start(controller) {
      controller.enqueue(
        new TextEncoder().encode('event: ' + name + '\ndata: {"turn_id":"t","session_id":"foreign"}\n\n'),
      )
    },
    cancel,
  })
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(body)))
  const stream = streamTurn('s', 'q', new AbortController().signal)
  if (name === 'token') {
    expect((await stream.next()).value.type).toBe('token')
    await stream.return(undefined)
  } else await expect(stream.next()).rejects.toThrow(/会话标识/)
  expect(cancel).toHaveBeenCalledOnce()
  expect(body.locked).toBe(false)
})
