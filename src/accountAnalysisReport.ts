export type AccountAnalysisStatus = 'queued' | 'collecting' | 'extracting' | 'analyzing' | 'complete' | 'partial' | 'failed'

export type AccountMetricTerm = {
  term: string
  count: number
}

export type AccountMetricLink = {
  url: string
  count: number
}

export type AccountProvenanceSummary = {
  total_videos: number
  videos_with_session_evidence: number
  videos_with_hybrid_result: number
  stale_evidence_count: number
  discrepancy_count: number
}

export type AccountMetrics = {
  video_count?: number
  complete_count?: number
  partial_count?: number
  failed_count?: number
  date_range?: {
    oldest: string | null
    newest: string | null
  }
  duration?: {
    average_seconds: number | null
    shortest_seconds: number | null
    longest_seconds: number | null
    duration_count?: number
  }
  engagement?: {
    average_views: number | null
    highest_views: number | null
    lowest_views: number | null
    view_count_count?: number
  }
  title_patterns?: {
    common_terms: AccountMetricTerm[]
    average_title_length: number
    uses_questions_count: number
    uses_caps_count: number
  }
  content_signals?: {
    common_top_terms: AccountMetricTerm[]
    common_links: AccountMetricLink[]
    videos_with_transcripts: number
  }
  provenance_summary?: AccountProvenanceSummary
}

export function formatCompactCount(value: number | null | undefined) {
  if (typeof value !== 'number' || !Number.isFinite(value)) return 'unavailable'
  return new Intl.NumberFormat('en', { notation: 'compact', maximumFractionDigits: 1 }).format(value)
}

export function formatViewCountLabel(value: number | null | undefined) {
  if (typeof value !== 'number' || !Number.isFinite(value)) return 'views unavailable'
  return `${formatCompactCount(value)} ${value === 1 ? 'view' : 'views'}`
}

export function hasAccountViewCounts(metrics: AccountMetrics, candidates: Array<{ view_count?: number | null }> = []) {
  if ((metrics.engagement?.view_count_count ?? 0) > 0) return true
  return candidates.some((candidate) => typeof candidate.view_count === 'number' && Number.isFinite(candidate.view_count))
}

export function hasAccountDurations(metrics: AccountMetrics, candidates: Array<{ duration_seconds?: number | null }> = []) {
  if ((metrics.duration?.duration_count ?? 0) > 0) return true
  return candidates.some((candidate) => typeof candidate.duration_seconds === 'number' && Number.isFinite(candidate.duration_seconds))
}

export function formatDurationLabel(value: number | null | undefined) {
  if (typeof value !== 'number' || !Number.isFinite(value)) return 'duration unavailable'
  const total = Math.round(value)
  if (total <= 0) return 'duration unavailable'
  const minutes = Math.floor(total / 60)
  const seconds = total % 60
  if (minutes >= 60) {
    const hours = Math.floor(minutes / 60)
    const remainingMinutes = minutes % 60
    return `${hours}h ${remainingMinutes}m`
  }
  return `${minutes}m ${seconds}s`
}

export function formatCompletionRate(metrics: AccountMetrics) {
  const total = metrics.video_count ?? 0
  if (total <= 0) return 'unavailable'
  const complete = metrics.complete_count ?? 0
  return `${Math.round((complete / total) * 100)}%`
}

export function formatTranscriptCoverage(metrics: AccountMetrics) {
  const total = metrics.video_count ?? 0
  if (total <= 0) return 'unavailable'
  const transcripts = metrics.content_signals?.videos_with_transcripts ?? 0
  return `${Math.round((transcripts / total) * 100)}%`
}

export function formatAccountStatus(status: AccountAnalysisStatus) {
  switch (status) {
    case 'queued':
      return 'Queued'
    case 'collecting':
      return 'Collecting videos'
    case 'extracting':
      return 'Extracting videos'
    case 'analyzing':
      return 'Analyzing account'
    case 'complete':
      return 'Complete'
    case 'partial':
      return 'Partial'
    case 'failed':
      return 'Failed'
    default:
      return status
  }
}

export function formatAccountAnalyzedCount(metrics: AccountMetrics, fallbackCandidateCount = 0) {
  const analyzed = metrics.video_count ?? fallbackCandidateCount
  const complete = metrics.complete_count ?? 0
  const partial = metrics.partial_count ?? 0
  const failed = metrics.failed_count ?? 0
  return `${formatCompactCount(analyzed)} analyzed · ${formatCompactCount(complete)} complete · ${formatCompactCount(partial + failed)} caveated`
}

export function hasAccountProvenanceSummary(metrics: AccountMetrics) {
  const summary = metrics.provenance_summary
  if (!summary) return false
  return [
    summary.videos_with_session_evidence,
    summary.videos_with_hybrid_result,
    summary.stale_evidence_count,
    summary.discrepancy_count,
  ].some((value) => typeof value === 'number' && value > 0)
}

export function formatAccountProvenanceSummary(metrics: AccountMetrics) {
  const summary = metrics.provenance_summary
  if (!summary) return []
  return [
    `Session evidence: ${formatCompactCount(summary.videos_with_session_evidence)} videos`,
    `Hybrid results: ${formatCompactCount(summary.videos_with_hybrid_result)} videos`,
    `Stale evidence: ${formatCompactCount(summary.stale_evidence_count)}`,
    `Discrepancies: ${formatCompactCount(summary.discrepancy_count)}`,
  ]
}

export function deterministicAccountSummary(metrics: AccountMetrics) {
  const sentences: string[] = []
  const titleTerms = metrics.title_patterns?.common_terms ?? []
  const contentTerms = metrics.content_signals?.common_top_terms ?? []
  const questionCount = metrics.title_patterns?.uses_questions_count ?? 0
  const capsCount = metrics.title_patterns?.uses_caps_count ?? 0
  const links = metrics.content_signals?.common_links ?? []
  const transcriptCount = metrics.content_signals?.videos_with_transcripts ?? 0
  const total = metrics.video_count ?? 0

  const repeatedTerms = contentTerms.length ? contentTerms : titleTerms
  if (repeatedTerms.length) {
    sentences.push(`This audit found repeated terms around ${formatTermSeries(repeatedTerms.slice(0, 3))} across the analyzed uploads.`)
  } else {
    sentences.push('This audit did not find enough repeated terms to identify a deterministic content pattern.')
  }

  if (total > 0) {
    sentences.push(`${formatCompactCount(transcriptCount)} of ${formatCompactCount(total)} videos had transcripts available, so transcript-derived themes may be incomplete.`)
  } else {
    sentences.push('No analyzed videos were available for deterministic summary metrics.')
  }

  if (questionCount || capsCount) {
    sentences.push(`Title signals include ${formatCompactCount(questionCount)} question-style titles and ${formatCompactCount(capsCount)} titles with caps emphasis.`)
  }

  if (links.length) {
    sentences.push(`The most repeated outbound link was ${links[0].url}, seen ${formatCompactCount(links[0].count)} times.`)
  }

  return sentences
}

function formatTermSeries(terms: AccountMetricTerm[]) {
  return terms.map((term) => `${term.term} (${formatCompactCount(term.count)})`).join(', ')
}
