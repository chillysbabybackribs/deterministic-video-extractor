export const EXTENSION_VERSION = '0.1.0'

export const LIMITS = {
  descriptionChars: 10000,
  links: 50,
  chapters: 100,
  stringChars: 20000,
}

const FORBIDDEN_KEYS = new Set([
  'cookie',
  'cookies',
  'authorization',
  'auth',
  'token',
  'access_token',
  'refresh_token',
  'session',
  'sid',
  'csrf',
  'credential',
  'credentials',
  'password',
  'email',
  'header',
  'headers',
  'request',
  'request_body',
  'body',
  'localstorage',
  'sessionstorage',
  'dom',
  'html',
  'sapisid',
  'ssid',
  'hsid',
  'login_info',
])

export function extractYouTubeVideoId(value) {
  let url
  try {
    url = new URL(value)
  } catch {
    return null
  }
  const host = url.hostname.replace(/^www\./, '').toLowerCase()
  if (host === 'youtu.be') {
    const id = url.pathname.replace(/^\/+/, '').split('/')[0]
    return id || null
  }
  if (host !== 'youtube.com' && host !== 'm.youtube.com') return null
  if (url.pathname !== '/watch') return null
  return url.searchParams.get('v') || null
}

export function canonicalYouTubeWatchUrl(videoId) {
  return `https://www.youtube.com/watch?v=${videoId}`
}

export function isSupportedYouTubeWatchUrl(value) {
  return Boolean(extractYouTubeVideoId(value))
}

export function sanitizeText(value, maxLength = LIMITS.stringChars) {
  if (typeof value !== 'string') return null
  const normalized = value.replace(/\s+/g, ' ').trim()
  if (!normalized) return null
  return normalized.slice(0, maxLength)
}

export function sanitizeUrl(value) {
  if (typeof value !== 'string') return null
  try {
    const url = new URL(value, 'https://www.youtube.com')
    if (url.protocol !== 'https:' && url.protocol !== 'http:') return null
    url.hash = ''
    return url.toString()
  } catch {
    return null
  }
}

export function evidenceValue(value, confidence) {
  const text = sanitizeText(value)
  if (!text) return undefined
  return { value: text, confidence }
}

export function timestampTextToSeconds(value) {
  const text = sanitizeText(value, 80)
  if (!text || !/^\d{1,2}:\d{2}(?::\d{2})?$/.test(text)) return null
  const parts = text.split(':').map((part) => Number.parseInt(part, 10))
  if (parts.some((part) => !Number.isFinite(part))) return null
  if (parts.length === 2) return parts[0] * 60 + parts[1]
  return parts[0] * 3600 + parts[1] * 60 + parts[2]
}

export function assertNoForbiddenKeys(value, path = '$') {
  if (Array.isArray(value)) {
    value.forEach((item, index) => assertNoForbiddenKeys(item, `${path}[${index}]`))
    return
  }
  if (!value || typeof value !== 'object') return
  for (const [key, item] of Object.entries(value)) {
    const normalized = key.toLowerCase().replace(/[^a-z0-9_]/g, '')
    if (FORBIDDEN_KEYS.has(normalized)) {
      throw new Error(`Forbidden evidence key at ${path}.${key}`)
    }
    assertNoForbiddenKeys(item, `${path}.${key}`)
  }
}

export function buildWatchEvidenceFromSnapshot(snapshot) {
  const videoId = extractYouTubeVideoId(snapshot.url)
  if (!videoId) return null

  const links = Array.isArray(snapshot.descriptionLinks)
    ? snapshot.descriptionLinks
      .map((link) => ({
        text: sanitizeText(link.text, 500),
        url: sanitizeUrl(link.url),
        confidence: 'high',
      }))
      .filter((link) => link.url)
      .slice(0, LIMITS.links)
    : []
  const chapters = Array.isArray(snapshot.chapters)
    ? snapshot.chapters
      .map((chapter) => {
        const title = sanitizeText(chapter.title, 500)
        const startText = sanitizeText(chapter.startText, 80)
        if (!title || !startText) return null
        return {
          title,
          start_text: startText,
          start_seconds: typeof chapter.startSeconds === 'number'
            ? chapter.startSeconds
            : timestampTextToSeconds(startText),
          confidence: 'high',
        }
      })
      .filter(Boolean)
      .slice(0, LIMITS.chapters)
    : []
  const transcriptSegments = Array.isArray(snapshot.transcriptSegments)
    ? snapshot.transcriptSegments
      .map((segment) => {
        const startText = sanitizeText(segment.startText, 80)
        const text = sanitizeText(segment.text)
        if (!startText || !text) return null
        return {
          start_text: startText,
          start_seconds: typeof segment.startSeconds === 'number'
            ? segment.startSeconds
            : timestampTextToSeconds(startText),
          text,
          confidence: 'high',
        }
      })
      .filter(Boolean)
    : []

  const watch = {
    description_links: links,
    chapters,
  }
  const title = evidenceValue(snapshot.title, 'high')
  const channelName = evidenceValue(snapshot.channelName, 'high')
  const channelUrl = evidenceValue(snapshot.channelUrl, 'high')
  const viewCountText = evidenceValue(snapshot.viewCountText, 'medium')
  const publishedDateText = evidenceValue(snapshot.publishedDateText, 'medium')
  const durationText = evidenceValue(snapshot.durationText, 'low')
  const descriptionText = evidenceValue(snapshot.descriptionText, 'high')
  if (title) watch.title = title
  if (channelName) watch.channel_name = channelName
  if (channelUrl) watch.channel_url = channelUrl
  if (viewCountText) watch.view_count_text = viewCountText
  if (publishedDateText) watch.published_date_text = publishedDateText
  if (durationText) watch.duration_text = durationText
  if (descriptionText) {
    watch.description_text = {
      ...descriptionText,
      value: descriptionText.value.slice(0, LIMITS.descriptionChars),
    }
  }
  if (transcriptSegments.length) {
    watch.transcript = {
      language: sanitizeText(snapshot.transcriptLanguage, 80),
      confidence: 'high',
      segments: transcriptSegments,
    }
  }

  const evidence = {
    schema_version: 1,
    source: 'browser_extension',
    platform: 'youtube',
    page_type: 'watch',
    evidence_scope: 'single_page',
    url: canonicalYouTubeWatchUrl(videoId),
    canonical_url: canonicalYouTubeWatchUrl(videoId),
    video_id: videoId,
    collected_at: snapshot.collectedAt || new Date().toISOString(),
    extension_version: snapshot.extensionVersion || EXTENSION_VERSION,
    capabilities: {
      can_view_transcript: Boolean(snapshot.capabilities?.canViewTranscript),
      can_expand_description: Boolean(snapshot.capabilities?.canExpandDescription),
      can_view_metadata: Boolean(snapshot.capabilities?.canViewMetadata),
      is_authenticated: typeof snapshot.capabilities?.isAuthenticated === 'boolean'
        ? snapshot.capabilities.isAuthenticated
        : null,
    },
    watch,
    warnings: [],
  }
  assertNoForbiddenKeys(evidence)
  return evidence
}
