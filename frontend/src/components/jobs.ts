const DOW = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday']

/** A short, readable version of common cron schedules; the raw expression otherwise. */
export function describeCron(cron: string | null, tz?: string): string {
  if (!cron) return 'Not scheduled'
  const parts = cron.trim().split(/\s+/)
  const zone = tz && tz !== 'UTC' ? ` (${tz})` : ' UTC'
  if (parts.length !== 5) return cron
  const [min, hour, dom, mon, dow] = parts
  const time = /^\d+$/.test(min) && /^\d+$/.test(hour) ? `${hour.padStart(2, '0')}:${min.padStart(2, '0')}` : null
  if (min.startsWith('*/') && hour === '*' && dom === '*' && mon === '*' && dow === '*') return `Every ${min.slice(2)} minutes`
  if (/^\d+$/.test(min) && hour === '*' && dom === '*' && mon === '*' && dow === '*') return `Hourly at :${min.padStart(2, '0')}`
  if (time && dom === '*' && mon === '*' && dow === '*') return `Daily at ${time}${zone}`
  if (time && dom === '*' && mon === '*' && dow === '1-5') return `Weekdays at ${time}${zone}`
  if (time && dom === '*' && mon === '*' && /^\d$/.test(dow)) return `${DOW[Number(dow) % 7]}s at ${time}${zone}`
  if (time && /^\d+$/.test(dom) && mon === '*' && dow === '*') return `Monthly on day ${dom} at ${time}${zone}`
  return `${cron}${zone}`
}

export const CRON_PRESETS: [string, string][] = [
  ['', 'Not scheduled (run by hand, by API or after other jobs)'],
  ['0 6 * * *', 'Daily at 06:00'],
  ['0 6 * * 1-5', 'Weekdays at 06:00'],
  ['0 * * * *', 'Hourly'],
  ['*/15 * * * *', 'Every 15 minutes'],
  ['0 6 * * 1', 'Mondays at 06:00'],
  ['0 6 1 * *', 'Monthly on the 1st'],
]

export const TRIGGER_LABEL: Record<string, string> = {
  manual: 'by hand', schedule: 'on schedule', upstream: 'after upstream job', api: 'by API', resume: 'to resume after a failure', merge: 'on merge',
}
