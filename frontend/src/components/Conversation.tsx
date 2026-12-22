import { useLayoutEffect, useRef, useState, type RefObject } from 'react'
import type { FocusMode, Turn, FocusClip } from '../api/types'
import {
  clipsOf,
  keyOf,
  range,
  stamp,
  suggestions,
  questionMode,
  appliesSelection,
  containsTime,
} from '../turns'
import { Icon, Logo } from './Icon'

type Props = {
  scopeError: string
  turns: Turn[]
  input: RefObject<HTMLTextAreaElement | null>
  hidden: boolean
  onInspect: (i: number) => void
  busy: boolean
  recent: FocusClip[]
  example: boolean
  active: boolean
  selected?: FocusClip
  position: number
  historical?: FocusClip[]
  askAt: () => void
  mode: FocusMode
  setMode: (mode: FocusMode) => void
  question: string
  setQuestion: (text: string) => void
  onSeek: (clip?: FocusClip) => void
  compare: (ask?: boolean, pair?: FocusClip[]) => void
  comparing: boolean
  send: (q?: string, mode?: FocusMode, retry?: Turn) => void
  stop: () => void
  mock: boolean
}

function CopyAnswer({ text }: { text: string }) {
  const [result, setResult] = useState('')
  return (
    <button
      className="gap"
      aria-label="复制回答"
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text)
          setResult('已复制')
        } catch {
          setResult('请手动复制')
        }
        setTimeout(() => setResult(''), 1800)
      }}
    >
      <Icon name={result === '已复制' ? 'check' : 'copy'} size={15} />
      {result}
    </button>
  )
}

export function Conversation({
  scopeError,
  turns,
  input,
  hidden,
  onInspect,
  busy,
  recent,
  active,
  example,
  selected,
  position,
  historical,
  askAt,
  mode,
  setMode,
  question,
  setQuestion,
  onSeek,
  compare,
  comparing,
  send,
  stop,
  mock,
}: Props) {
  const list = useRef<HTMLDivElement>(null)
  const stick = useRef(true)
  const previous = useRef(0)
  const scroll = useRef(0)
  useLayoutEffect(() => {
    const el = list.current
    if (!el || hidden) return
    if (previous.current !== turns.length) stick.current = true
    el.scrollTop = stick.current ? el.scrollHeight : scroll.current
    previous.current = turns.length
  }, [turns, hidden])

  const suggest = (text: string) => {
    setQuestion(text)
    input.current?.focus()
  }
  const pair = historical ?? recent
  const count = recent.length
  const choices = suggestions(mode, count, Boolean(selected) || active, example)
  const choose = (text: string) => {
    if (text === '回到全片') {
      setMode('global')
      suggest('总结这个视频的主要内容')
      return
    }
    if (text === '继续问最近一段') {
      setMode('last')
      suggest('详细描述这个画面')
      return
    }
    suggest(text)
  }
  const effective = questionMode(question, mode)
  const target =
    effective === 'compare'
      ? pair.map(range).join(' 与 ')
      : mode === 'global'
        ? '全片'
        : effective === 'last' && count
          ? range(recent[count - 1])
          : selected && appliesSelection(question)
            ? range(selected)
            : null
  return (
    <section className="panel chat" hidden={hidden}>
      <div className="line panelhead">
        <div className="gap">
          <Icon name="chat" size={21} />
          <h2>视频问答</h2>
        </div>
        <span className="small">{turns.length ? '第 ' + turns.length + ' 轮' : '新会话'}</span>
      </div>
      <div
        className="conversation"
        ref={list}
        role="region"
        tabIndex={0}
        aria-label="聊天记录"
        onScroll={(e) => {
          const pane = e.currentTarget
          if (!hidden) {
            scroll.current = pane.scrollTop
            stick.current = pane.scrollHeight - pane.clientHeight - pane.scrollTop < 32
          }
        }}
      >
        {!turns.length && (
          <div className="empty">
            <Logo size={44} />
            <h3>视频已经准备好</h3>
            <p>从全片开始，或指定一个时刻。</p>
            {['总结这个视频的主要内容', '视频中出现了哪些人物或物体？', '按照时间顺序描述关键事件'].map((t) => (
              <button className="chip" onClick={() => suggest(t)} key={t}>
                {t}
              </button>
            ))}
          </div>
        )}
        {turns.map((t, index) => {
          const clips = clipsOf(t.metrics)
          return (
            <article key={index}>
              <div className="bubble">{t.question}</div>
              <div className="answer">
                <div className="gap who">
                  <Logo size={25} />
                  Framewise
                </div>
                <p>
                  {t.answer}
                  {t.status === 'streaming' && <span className="typing">{t.answer ? '▍' : '正在生成…'}</span>}
                </p>
                {t.status === 'complete' && clips.length > 0 && (
                  <div className="stamps">
                    {clips.map((clip, j) => {
                      const slot = clips.length === 2 ? j : pair.findIndex((c) => keyOf(c) === keyOf(clip))
                      return (
                        <button
                          className={'stamp' + (slot === 1 ? ' b' : '')}
                          key={keyOf(clip)}
                          aria-pressed={!comparing && containsTime(clip, position)}
                          onClick={() => onSeek(clip)}
                          title={[
                            clip.width + ' × ' + clip.height,
                            clip.frames + ' 帧',
                            clip.video_tokens != null ? clip.video_tokens + ' tokens' : '',
                          ].join(' · ')}
                        >
                          <Icon name="play" size={13} />
                          {slot < 0 ? '' : slot ? 'B' : 'A'} {range(clip)}
                        </button>
                      )
                    })}
                  </div>
                )}
                {t.error && (
                  <p className={t.status === 'error' ? 'error' : 'subtle'} role="status">
                    {t.error}{' '}
                    <button className="green" disabled={busy} onClick={() => send(t.question, t.mode, t)}>
                      重试
                    </button>
                  </p>
                )}
                {t.status !== 'streaming' && (
                  <div className="answerOpts">
                    {clips.length === 2 && t.status === 'complete' && (
                      <button className="gap" disabled={busy} onClick={() => compare(false, clips)}>
                        <Icon name="compare" size={15} />
                        复看对比
                      </button>
                    )}
                    {t.metrics && (
                      <>
                        <button className="gap" onClick={() => onInspect(index)}>
                          <Icon name="pulse" size={16} />
                          推理详情
                          <Icon name="chev" size={14} />
                        </button>
                        <span className="vline" />
                      </>
                    )}
                    {t.answer && <CopyAnswer text={t.answer} />}
                  </div>
                )}
              </div>
            </article>
          )
        })}
      </div>
      <form
        className="composer"
        onSubmit={(e) => {
          e.preventDefault()
          send()
        }}
      >
        {turns.length > 0 && !busy && !question.trim() && (
          <div className="suggest">
            {comparing ? (
              <button type="button" className="chip" onClick={() => onSeek()}>
                <Icon name="back" size={15} />
                回到原片
              </button>
            ) : count === 2 ? (
              <button type="button" className="chip" onClick={() => compare(true)}>
                <Icon name="compare" size={15} />
                比较这两段
              </button>
            ) : (
              <button type="button" className="chip" onClick={askAt}>
                <Icon name="pin" size={14} />问 {stamp(position)}
              </button>
            )}
            {choices.map((text) => (
              <button key={text} type="button" className="chip" onClick={() => choose(text)}>
                {text}
              </button>
            ))}
          </div>
        )}
        {target && (
          <div className="scopeLine">
            <span>
              {mode === 'compare' ? '对比' : mode === 'global' ? '范围' : '追问'} · {target}
            </span>
            <button type="button" disabled={busy} onClick={() => setMode('auto')} aria-label="清除指定范围">
              ×
            </button>
          </div>
        )}
        {scopeError && (
          <p className="error" role="alert">
            {scopeError}
          </p>
        )}
        <div className="entry">
          <textarea
            ref={input}
            aria-label="视频问题"
            maxLength={16384}
            placeholder={
              mode === 'compare'
                ? '继续问这两段画面…'
                : mode === 'last'
                  ? '围绕最近一段提问…'
                  : mode === 'global'
                    ? '根据整段视频提问…'
                    : '输入问题，或指定时间，如 03:42…'
            }
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            disabled={busy}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing && e.keyCode !== 229) {
                e.preventDefault()
                e.currentTarget.form?.requestSubmit()
              }
            }}
          />
          <div className="line">
            <label className="chip">
              <Icon name={mode === 'compare' ? 'compare' : 'spark'} size={15} />
              <select
                aria-label="视频范围"
                value={mode}
                disabled={busy}
                onChange={(e) => {
                  const v = e.target.value as FocusMode
                  if (v === 'compare') compare()
                  else setMode(v)
                }}
              >
                <option value="auto">自动选择范围</option>
                <option value="last" disabled={!count}>
                  最近一段
                </option>
                <option value="compare" disabled={count < 2}>
                  比较 A 和 B
                </option>
                <option value="global">全片</option>
              </select>
              <Icon name="down" size={14} />
            </label>
            {busy ? (
              <button className="send" type="button" onClick={stop} aria-label="停止生成">
                <Icon name="stop" size={20} />
              </button>
            ) : (
              <button
                className="send"
                type="submit"
                aria-label="发送问题"
                title="Enter 发送 · Shift + Enter 换行"
                disabled={!question.trim()}
              >
                <Icon name="up" size={21} />
              </button>
            )}
          </div>
        </div>
        <div className="hint">
          {mock ? 'Mock 模式 · 回答与指标均为模拟数据' : '回答仅供参考，请结合原片核对'}
        </div>
      </form>
    </section>
  )
}
