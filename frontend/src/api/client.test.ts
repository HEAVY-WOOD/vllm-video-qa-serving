import { afterEach, expect, it, vi } from 'vitest'
import { createSession, streamTurn, uploadVideo } from './client'

afterEach(() => vi.unstubAllGlobals())

it('uploads a video and opens a session with the returned ID', async () => {
  const post = vi.fn()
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
    question: '比较', max_tokens: 64, stream: true, focus_mode: 'compare',
  })
  expect(events).toEqual([
    { type: 'token', data: { text: '片段' } },
    { type: 'done', data: { turn_id: 't1' } },
  ])
  expect(body.locked).toBe(false)
})

it('surfaces the gateway error when a session cannot be served', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json(
    { detail: 'worker unavailable' }, { status: 503 },
  )))
  await expect(streamTurn('s1', 'Q', new AbortController().signal).next())
    .rejects.toThrow('worker unavailable')
})
