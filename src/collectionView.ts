export type CollectionJobStatus = 'queued' | 'fetching' | 'extracting' | 'indexed' | 'partial' | 'failed'

export function collectionStatusLabel(status: CollectionJobStatus) {
  switch (status) {
    case 'queued':
    case 'fetching':
    case 'extracting':
      return 'Extracting'
    case 'indexed':
      return 'Extracted'
    case 'partial':
      return 'Partial'
    case 'failed':
      return 'Failed'
    default:
      return status
  }
}

export function collectionHeading(count: number, query: string, isComplete: boolean) {
  const topic = query.trim()
  const suffix = topic ? ` for "${topic}"` : ''
  if (isComplete) return `${count} ${count === 1 ? 'video' : 'videos'}${suffix}`
  return `Extracting ${count} ${count === 1 ? 'video' : 'videos'}${suffix}...`
}

export function isCollectionComplete(statuses: CollectionJobStatus[]) {
  return statuses.length > 0 && statuses.every((status) => ['indexed', 'partial', 'failed'].includes(status))
}

export function collectionStatusSummary(statuses: CollectionJobStatus[]) {
  const extracted = statuses.filter((status) => status === 'indexed').length
  const partial = statuses.filter((status) => status === 'partial').length
  const failed = statuses.filter((status) => status === 'failed').length
  const extracting = statuses.filter((status) => ['queued', 'fetching', 'extracting'].includes(status)).length
  return [
    `${statuses.length} ${statuses.length === 1 ? 'video' : 'videos'}`,
    extracted ? `${extracted} extracted` : '',
    partial ? `${partial} partial` : '',
    failed ? `${failed} failed` : '',
    extracting ? `${extracting} extracting` : '',
  ].filter(Boolean).join(' • ')
}
