export type VideoNavigationState = {
  ids: string[]
  index: number
  total: number
  previousId: string | null
  nextId: string | null
}

export function getVideoNavigationState(jobIds: string[], currentJobId: string): VideoNavigationState | null {
  if (jobIds.length <= 1) return null
  const index = jobIds.indexOf(currentJobId)
  if (index === -1) return null
  return {
    ids: jobIds,
    index,
    total: jobIds.length,
    previousId: index > 0 ? jobIds[index - 1] : null,
    nextId: index < jobIds.length - 1 ? jobIds[index + 1] : null,
  }
}
