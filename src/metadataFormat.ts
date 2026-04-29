import { formatSearchResultMetadata } from './searchResultFormat'
import type { BackendJob, ExtractionObject, SearchResult } from './types'

export function getMetadataString(metadata: Record<string, unknown> | null, key: string) {
  const value = metadata?.[key]
  return typeof value === 'string' && value.trim() ? value : ''
}

export function getMetadataNumber(metadata: Record<string, unknown> | null, key: string) {
  const value = metadata?.[key]
  return typeof value === 'number' ? value : null
}

export function formatCount(value: number | null) {
  if (value === null) return '—'
  return new Intl.NumberFormat('en', { notation: 'compact', maximumFractionDigits: 1 }).format(value)
}

export function formatUploadDate(value: string) {
  if (!/^\d{8}$/.test(value)) return value
  return `${value.slice(0, 4)}-${value.slice(4, 6)}-${value.slice(6)}`
}

export function collectionUploadDate(
  result: ExtractionObject | undefined,
  metadata: Record<string, unknown> | null,
  candidate: SearchResult | null | undefined,
) {
  const resultDate = result?.timestamps.uploaded_at
  const compactResultDate = resultDate?.match(/^\d{4}-\d{2}-\d{2}$/)
    ? resultDate.replaceAll('-', '')
    : null
  const uploadDate = compactResultDate || getMetadataString(metadata, 'upload_date') || candidate?.upload_date || null
  const timestamp = getMetadataNumber(metadata, 'timestamp') ?? candidate?.timestamp ?? null
  const [, details] = formatSearchResultMetadata({
    channel: '',
    duration: '',
    upload_date: uploadDate,
    timestamp,
  })
  return details === 'Upload date unavailable' ? '' : details
}

export function captionWarningLabel(warnings: Array<{ code: string; message: string; severity: string }>) {
  if (warnings.some((warning) => warning.code === 'AUTOMATIC_CAPTIONS_USED')) return 'Automatic captions'
  return 'Warnings'
}

export function formatStatus(status: BackendJob['status']) {
  switch (status) {
    case 'queued':
      return 'Queued'
    case 'fetching':
      return 'Fetching'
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
