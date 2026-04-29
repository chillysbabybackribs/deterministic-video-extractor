import type {
  ArtifactPayload,
  ExtractionObject,
  JobBatchResponse,
  Preanalysis,
} from './types'

export function normalizeArtifactPayload(fileName: string, data: unknown): ArtifactPayload {
  if (fileName === 'transcript.json' && isTranscriptPayload(data)) {
    return { type: 'transcript', ...data }
  }
  if (data && typeof data === 'object') {
    return { type: 'metadata', data: data as Record<string, unknown> }
  }
  return { type: 'metadata', data: { value: data } }
}

export function isTranscriptPayload(data: unknown): data is Omit<Extract<ArtifactPayload, { type: 'transcript' }>, 'type'> {
  if (!data || typeof data !== 'object') return false
  const payload = data as Record<string, unknown>
  return Array.isArray(payload.segments)
}

export function isExtractionObject(data: unknown): data is ExtractionObject {
  if (!isRecord(data)) return false
  return data.platform === 'youtube' && data.source_type === 'video' && isRecord(data.transcript)
}

export function isJobBatchResponse(data: unknown): data is JobBatchResponse {
  if (!isRecord(data)) return false
  return Array.isArray(data.job_ids) && data.job_ids.every((item) => typeof item === 'string')
}

export function resultToTranscript(result: ExtractionObject): Extract<ArtifactPayload, { type: 'transcript' }> | null {
  if (!result.transcript.available) return null
  return {
    type: 'transcript',
    language: result.transcript.language ?? 'unknown',
    source: result.transcript.source,
    format: result.transcript.format ?? 'vtt',
    segments: result.transcript.segments,
    sections: result.sections,
  }
}

export function resultToPreanalysis(result: ExtractionObject): Preanalysis {
  const classification = result.signals.classification ?? {}
  return {
    stats: result.signals.stats,
    extraction_quality: result.transcript.extraction_quality,
    top_terms: result.signals.top_terms ?? [],
    important_terms: result.signals.important_terms ?? result.signals.top_terms ?? [],
    frequent_filler: result.signals.frequent_filler ?? [],
    candidate_claims: result.signals.candidate_claims ?? [],
    evidence: result.signals.evidence,
    signalScoring: result.signals.signalScoring,
    timeROIHeuristics: result.signals.timeROIHeuristics,
    links: result.signals.links ?? [],
    chunks: result.sections.map((section) => ({
      start: section.start,
      end: section.end,
      text: section.segments.map((segment) => segment.text).join(' '),
    })),
    ...classification,
  } as Preanalysis
}

export function resultToMetadata(
  result: ExtractionObject,
  fallback: Record<string, unknown> | null,
): Record<string, unknown> {
  const classification = result.signals.classification ?? {}
  return {
    ...(fallback ?? {}),
    id: result.source_id,
    title: result.title,
    description: result.description,
    uploader: result.author.name,
    channel: result.author.channel ?? result.author.name,
    channel_id: result.author.channel_id,
    channel_url: result.author.channel_url,
    uploader_id: result.author.uploader_id,
    uploader_url: result.author.uploader_url,
    duration: result.duration.seconds,
    duration_string: result.duration.display,
    view_count: result.engagement.views,
    like_count: result.engagement.likes,
    comment_count: result.engagement.comments,
    upload_date: result.timestamps.uploaded_at,
    webpage_url: result.canonical_url,
    thumbnail: result.thumbnails[0]?.url,
    platform: result.platform,
    tags: classification.tags ?? [],
    categories: classification.categories ?? [],
    caption_languages: classification.caption_languages ?? [],
    automatic_caption_languages: classification.automatic_caption_languages ?? [],
  }
}

export function isRecord(data: unknown): data is Record<string, unknown> {
  return Boolean(data && typeof data === 'object' && !Array.isArray(data))
}
