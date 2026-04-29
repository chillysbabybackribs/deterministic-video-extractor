export const MAX_SEARCH_SELECTION = 5

export function toggleSearchSelection(current: string[], url: string, max = MAX_SEARCH_SELECTION) {
  if (current.includes(url)) return current.filter((item) => item !== url)
  if (current.length >= max) return current
  return [...current, url]
}

export function buildSelectedExtractionRequest<T extends { url: string }>(
  selectedCandidates: T[],
  context: {
    searchSessionId: string | null
    discoveryQuery: string
    discoverySource: 'youtube_search'
  },
) {
  return {
    url: selectedCandidates[0]?.url ?? '',
    urls: selectedCandidates.map((candidate) => candidate.url),
    goal: 'Extract structured data from these videos.',
    search_session_id: context.searchSessionId,
    discovery_query: context.discoveryQuery,
    discovery_source: context.discoverySource,
    selected_candidates: selectedCandidates,
  }
}
