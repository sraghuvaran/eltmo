import { useMemo } from 'react'
import ExploreChart from './ExploreChart'
import { belongTogether, formatter, plots, type ChartType, type Fields, type Result, type Spec } from './model'

/** Which chart shows a result: the one that was picked, or the one that fits. */
export function usePicture(result: Result | null, fields: Fields | null, picked: Spec['chart']) {
  const shown = useMemo(() => (result && fields ? plots(result, fields) : []), [result, fields])
  const first = result && fields ? [...result.spec.rows, ...result.spec.columns][0] : undefined
  const natural: ChartType = first && fields?.isTime(first.name) ? (shown[0]?.plot.x.length === 1 ? 'column' : 'line') : 'bar'
  const chart: ChartType = picked.type ?? natural
  const split = result ? result.spec.rows.length + result.spec.columns.length > 1 : false
  const mayJoin = shown.length > 1 && !split && chart !== 'stacked' && chart !== 'area' && chart !== 'bar'
  const together = mayJoin && !!fields && (picked.together ?? belongTogether(shown, fields))
  return { shown, chart, split, mayJoin, together }
}

export default function ExplorePicture({ pic, fields }: { pic: ReturnType<typeof usePicture>; fields: Fields }) {
  const { shown, chart, split, together } = pic
  if (chart === 'none' || !shown.length) return null
  return (
    <>
      {together
        ? <ExploreChart type={chart} label={shown.map((p) => fields.label(p.metric)).join(', ')} fmt={formatter(fields.metrics.get(shown[0].metric))} plot={{ ...shown[0].plot, series: shown.map((p) => ({ name: fields.label(p.metric), values: p.plot.series[0]?.values ?? [] })) }} />
        : shown.map((p) => {
          const m = fields.metrics.get(p.metric), adds = !!m?.additive && p.plot.series.length > 0
          // parts of an average do not add up: lines and columns side by side instead of a stack
          const type = chart === 'stacked' && !adds ? 'column' : chart === 'area' && split && !adds ? 'line' : chart
          return <figure key={p.metric}>{shown.length > 1 && <figcaption>{fields.label(p.metric)}</figcaption>}<ExploreChart plot={p.plot} type={type} apart={!adds} label={fields.label(p.metric)} fmt={formatter(m)} /></figure>
        })}
      {shown[0].plot.cut && <p className="hint">{shown[0].plot.cut}</p>}
    </>
  )
}

/** A result without any split: just the numbers. */
export const ExploreNumbers = ({ result, fields }: { result: Result; fields: Fields }) => (
  <div className="xp-numbers">{result.spec.values.map((m, i) => <div key={m}><div className="v">{formatter(fields.metrics.get(m))(result.rows[0]?.[i])}</div><div className="l">{fields.label(m)}</div></div>)}</div>
)
