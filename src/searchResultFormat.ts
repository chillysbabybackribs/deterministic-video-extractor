export type SearchResultTiming = {
  channel: string
  duration: string
  upload_date: string | null
  timestamp: number | null
  view_count?: number | null
}

const absoluteDateFormatter = new Intl.DateTimeFormat('en-US', {
  month: 'short',
  day: 'numeric',
  year: 'numeric',
  timeZone: 'UTC',
})

export function formatSearchResultMetadata(result: SearchResultTiming, now = new Date()) {
  const uploadedAt = searchResultUploadDate(result)
  const duration = result.duration.trim()
  const channel = result.channel.trim() || 'YouTube'
  if (!uploadedAt) {
    return [channel, ['Upload date unavailable', duration, formatViewCount(result.view_count)].filter(Boolean).join(' • ')]
  }

  return [
    channel,
    [
      `Uploaded ${formatRelativeUploadDate(uploadedAt, now)}`,
      absoluteDateFormatter.format(uploadedAt),
      duration,
      formatViewCount(result.view_count),
    ].filter(Boolean).join(' • '),
  ]
}

function formatViewCount(value: number | null | undefined) {
  if (typeof value !== 'number' || !Number.isFinite(value)) return ''
  if (value >= 1_000_000) return `${formatCompact(value / 1_000_000)}M views`
  if (value >= 1_000) return `${formatCompact(value / 1_000)}K views`
  return `${value} ${value === 1 ? 'view' : 'views'}`
}

function formatCompact(value: number) {
  return value >= 10 || Number.isInteger(value) ? `${Math.round(value)}` : value.toFixed(1)
}

export function searchResultUploadDate(result: SearchResultTiming) {
  if (typeof result.timestamp === 'number' && Number.isFinite(result.timestamp) && result.timestamp > 0) {
    return new Date(result.timestamp * 1000)
  }

  const value = result.upload_date
  if (!value || !/^\d{8}$/.test(value)) return null
  const year = Number(value.slice(0, 4))
  const month = Number(value.slice(4, 6)) - 1
  const day = Number(value.slice(6, 8))
  return new Date(Date.UTC(year, month, day))
}

function formatRelativeUploadDate(uploadedAt: Date, now: Date) {
  const days = Math.max(0, Math.floor((utcDay(now).getTime() - utcDay(uploadedAt).getTime()) / 86_400_000))
  if (days === 0) return 'today'
  if (days === 1) return 'yesterday'
  if (days < 14) return `${days} days ago`
  if (days < 60) {
    const weeks = Math.floor(days / 7)
    return `${weeks} ${weeks === 1 ? 'week' : 'weeks'} ago`
  }

  const months = elapsedMonths(uploadedAt, now)
  if (months < 12) return `${months} ${months === 1 ? 'month' : 'months'} ago`

  const years = Math.floor(months / 12)
  return `${years} ${years === 1 ? 'year' : 'years'} ago`
}

function elapsedMonths(from: Date, to: Date) {
  let months = (to.getUTCFullYear() - from.getUTCFullYear()) * 12 + to.getUTCMonth() - from.getUTCMonth()
  if (to.getUTCDate() < from.getUTCDate()) months -= 1
  return Math.max(1, months)
}

function utcDay(date: Date) {
  return new Date(Date.UTC(date.getUTCFullYear(), date.getUTCMonth(), date.getUTCDate()))
}
