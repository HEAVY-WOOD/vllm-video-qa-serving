import { useRef, useState } from 'react'
import type { HealthInfo } from '../api/types'
import folder from '../assets/upload.svg'
import { Icon, Logo } from './Icon'

const repo = 'https://github.com/HEAVY-WOOD/vllm-video-qa-serving'
export function Header({
  title,
  local,
  health,
  reset,
  busy,
}: {
  title?: string
  local: boolean
  health: HealthInfo
  reset: () => void
  busy: boolean
}) {
  const status = local
    ? 'Mock 模式'
    : health.status === 'unknown'
      ? '连接中'
      : health.status !== 'ok'
        ? '网关不可用'
        : health.detail?.includes('worker_mode=mock')
          ? '模拟网关'
          : health.detail?.includes('worker_mode=real')
            ? '真实推理'
            : '网关在线'
  return (
    <header>
      <div className="gap identity">
        <span className="brand">
          <Logo />
          Framewise
        </span>
        {title && (
          <span title={title} className="crumb">
            {title}
          </span>
        )}
      </div>
      <div className="headtools">
        {(title || !local) && (
          <span className="tag" title={local ? '浏览器本地模拟，无真实推理' : (health.detail ?? undefined)}>
            <Icon name={local ? 'back' : 'pulse'} size={14} />
            {status}
          </span>
        )}
        {title ? (
          <>
            <button className="gap" disabled={busy} onClick={reset}>
              <Icon name="plus" />
              新建
            </button>
            <span className="vline" />
          </>
        ) : (
          <a className="gap guide" href={repo + '/blob/main/README.md'} target="_blank" rel="noreferrer">
            <Icon name="book" />
            使用指南
          </a>
        )}
        <a className="gap github" href={repo} target="_blank" rel="noreferrer">
          GitHub <Icon name="link" size={15} />
        </a>
      </div>
    </header>
  )
}

const features = [
  ['pin', '定位画面', '点击时间标签，回看对应的几秒'],
  ['chat', '连续追问', '沿用刚才的片段，接着问细节'],
  ['compare', '比较片段', '并排查看两个时刻，找出变化'],
] as const

function Contours() {
  return (
    <svg
      aria-hidden="true"
      className="ripple"
      width="100%"
      viewBox="0 0 1440 852"
      fill="none"
      strokeWidth=".85"
    >
      {Array.from({ length: 20 }, (_, j) => (
        <g key={j}>
          <path
            d={`M-100 ${100 + j * 14} Q${103 + j * 9} ${55 + j * 11} ${157 + j * 7} ${180 + j * 11}T${476 + j * 6} ${328 + j * 8}`}
            stroke="#bbceba"
            opacity=".52"
          />
          <path
            d={`M1500 ${218 - j * 9}C${1180 - j * 5} ${33 - j * 5} ${1360 - j * 13} ${362 - j * 7} ${975 - j * 4} ${359 - j * 5}`}
            stroke="#b0c8af"
            opacity=".45"
          />
        </g>
      ))}
    </svg>
  )
}

export function Welcome({
  onFile,
  onSample,
  busy,
  error,
  local,
}: {
  onFile: (file: File) => void
  onSample: () => void
  busy: boolean
  error: string
  local: boolean
}) {
  const input = useRef<HTMLInputElement>(null)
  const [over, setOver] = useState(false)
  return (
    <main className="hero">
      <Contours />
      <div className="intro">
        <h1>
          看懂视频，
          <em>
            从提问开始
            <svg aria-hidden="true" viewBox="0 0 237 15">
              <path d="M3 12Q98 -3 233 6Q130 3 3 14Z" fill="#9cc5a3" />
            </svg>
          </em>
        </h1>
        <p>先看全片，再追问细节。把两个时刻并排放在一起，看看发生了什么变化。</p>
      </div>
      <div className="twoup">
        <div
          className={'upload' + (over ? ' over' : '')}
          onDragOver={(e) => {
            e.preventDefault()
            setOver(true)
          }}
          onDragLeave={() => setOver(false)}
          onDrop={(e) => {
            e.preventDefault()
            setOver(false)
            const file = e.dataTransfer.files[0]
            if (file && !busy) onFile(file)
          }}
        >
          <img width="114" height="91" src={folder} alt="" />
          <h2 aria-live="polite">
            {busy ? (local ? '正在读取视频…' : '正在上传并准备视频…') : '把视频拖到这里'}
          </h2>
          <p>推荐 MP4 · 最长 10 分钟 · 最大 512 MiB</p>
          <input
            type="file"
            aria-label="本地视频"
            hidden
            ref={input}
            accept="video/*"
            onChange={(e) => {
              const file = e.target.files?.[0]
              e.target.value = ''
              if (file) onFile(file)
            }}
          />
          <button className="btn" disabled={busy} onClick={() => input.current?.click()}>
            <Icon name="upload" />
            选择视频
          </button>
        </div>
        <button className="sample pic b" onClick={onSample} disabled={busy}>
          <span className="cover" />
          <span className="label">
            <Icon name="back" size={15} />
            体验示例
          </span>
          <span className="line">
            <span>
              <strong>一只陶碗是怎样成形的？</strong>
              <span>双帧演示　·　模拟问答　·　无需上传</span>
            </span>
            <span className="roundplay">
              <Icon name="play" size={24} />
            </span>
          </span>
        </button>
      </div>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <div className="benefits">
        {features.map(([name, title, text]) => (
          <div className="gap" key={name}>
            <div className="icon">
              <Icon name={name} size={24} />
            </div>
            <div>
              <h3>{title}</h3>
              <p>{text}</p>
            </div>
          </div>
        ))}
      </div>
      <footer className="foot">
        <div className="gap">
          Powered by <b>vLLM</b>
        </div>
        <span>{local ? 'Mock 模式 · 视频仅在本机预览' : 'Gateway 模式 · 所选文件会上传至网关'}</span>
      </footer>
    </main>
  )
}
