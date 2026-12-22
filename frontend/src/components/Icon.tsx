import mark from '../assets/mark.svg'

const paths = {
  plus: 'M12 5v14M5 12h14',
  book: 'M12 6Q7 3 2 5v15q5-2 10 1 5-3 10-1V5q-5-2-10 1v15',
  arrow: 'M5 12h14m-6-6 6 6-6 6',
  left: 'M19 12H5m6-6-6 6 6 6',
  up: 'M12 20V4m-7 7 7-7 7 7',
  chev: 'm9 6 6 6-6 6',
  down: 'm6 9 6 6 6-6',
  upload: 'M12 16V3M7 8l5-5 5 5M3 15v4q0 2 2 2h14q2 0 2-2v-4',
  video: 'M5 4H19Q22 4 22 7V17Q22 20 19 20H5Q2 20 2 17V7Q2 4 5 4ZM10 9l5 3-5 3z',
  compare: 'M4 4h5v16H4q-2 0-2-2V6q0-2 2-2Zm11 0h5q2 0 2 2v12q0 2-2 2h-5zM12 2v20',
  chat: 'M20 13a3 3 0 0 1-3 3H9l-5 4V6q0-2 2-2h12q2 0 2 2zM8 8h8M8 12h5',
  full: 'M8 3H3v5m13-5h5v5M3 16v5h5m8 0h5v-5',
  back: 'M3 10a9 9 0 1 1 1 7M3 4v6h6',
  copy: 'M10 8h9q2 0 2 2v9q0 2-2 2h-9q-2 0-2-2v-9q0-2 2-2ZM15 5V4q0-1-2-1H5Q3 3 3 5v9q0 2 2 2',
  pulse: 'M2 12h5l3-8 4 16 3-8h5',
  info: 'M12 21a9 9 0 1 0 0-18 9 9 0 1 0 0 18ZM12 11v5M12 7.8v.4',
  spark: 'M10 3Q9 12 2 13q7 1 8 9 1-8 8-9-7-1-8-10ZM19 2v6M16 5h6',
  pin: 'M12 2v4m0 12v4M2 12h4m12 0h4M12 20a8 8 0 1 0 0-16 8 8 0 0 0 0 16Zm0-6a2 2 0 1 0 0-4 2 2 0 0 0 0 4Z',
  film: 'M4 4h16q1 0 1 1v14q0 1-1 1H4q-1 0-1-1V5q0-1 1-1Zm3 0v16m10-16v16M3 8h4m10 0h4M3 12h18M3 16h4m10 0h4',
  link: 'M14 4h6v6m0-6L10 14M9 5H5q-2 0-2 2v12q0 2 2 2h12q2 0 2-2v-5',
  clock: 'M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18ZM12 7v5l3 2',
  play: 'M6 4Q6 2 8 3L21 11Q22.5 12 21 13L8 21Q6 22 6 20Z',
  stop: 'M6 6h12v12H6z',
  check: 'm4 12 5 5 11-11',
}

export function Icon({ name, size = 18 }: { name: keyof typeof paths; size?: number }) {
  const solid = name === 'play' || name === 'stop'
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill={solid ? 'currentColor' : 'none'}
      stroke={solid ? 'none' : 'currentColor'}
      strokeWidth="1.75"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d={paths[name]} />
    </svg>
  )
}

export function Logo({ size = 33 }: { size?: number }) {
  return <img src={mark} width={size} height={size} alt="" />
}
