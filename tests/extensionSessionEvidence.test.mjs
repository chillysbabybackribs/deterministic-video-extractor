import assert from 'node:assert/strict'
import test from 'node:test'

import {
  assertNoForbiddenKeys,
  buildWatchEvidenceFromSnapshot,
  canonicalYouTubeWatchUrl,
  extractYouTubeVideoId,
  isSupportedYouTubeWatchUrl,
  sanitizeText,
  sanitizeUrl,
  timestampTextToSeconds,
} from '../extension/src/shared/sessionEvidence.mjs'

test('detects supported YouTube watch URLs', () => {
  assert.equal(extractYouTubeVideoId('https://www.youtube.com/watch?v=z4_oqTZJqCo'), 'z4_oqTZJqCo')
  assert.equal(extractYouTubeVideoId('https://youtube.com/watch?v=z4_oqTZJqCo'), 'z4_oqTZJqCo')
  assert.equal(extractYouTubeVideoId('https://youtu.be/z4_oqTZJqCo'), 'z4_oqTZJqCo')
  assert.equal(isSupportedYouTubeWatchUrl('https://www.youtube.com/@NetworkChuck'), false)
  assert.equal(isSupportedYouTubeWatchUrl('https://example.com/watch?v=z4_oqTZJqCo'), false)
  assert.equal(canonicalYouTubeWatchUrl('z4_oqTZJqCo'), 'https://www.youtube.com/watch?v=z4_oqTZJqCo')
})

test('sanitizes visible text and URLs', () => {
  assert.equal(sanitizeText('  hello\n\nworld  '), 'hello world')
  assert.equal(sanitizeText(''), null)
  assert.equal(sanitizeUrl('/watch?v=z4_oqTZJqCo'), 'https://www.youtube.com/watch?v=z4_oqTZJqCo')
  assert.equal(sanitizeUrl('javascript:alert(1)'), null)
  assert.equal(timestampTextToSeconds('1:23'), 83)
  assert.equal(timestampTextToSeconds('1:02:03'), 3723)
  assert.equal(timestampTextToSeconds('not time'), null)
})

test('builds minimal watch session evidence from a page snapshot', () => {
  const evidence = buildWatchEvidenceFromSnapshot({
    url: 'https://www.youtube.com/watch?v=z4_oqTZJqCo',
    collectedAt: '2026-04-29T08:00:00.000Z',
    extensionVersion: '0.1.0-test',
    title: 'Visible title',
    channelName: 'Visible channel',
    channelUrl: 'https://www.youtube.com/@visible',
    viewCountText: '123 views',
    publishedDateText: 'Apr 29, 2026',
    durationText: '12:34',
    descriptionText: 'Visible description',
    descriptionLinks: [{ text: 'Example', url: 'https://example.com' }],
    capabilities: {
      canViewTranscript: true,
      canExpandDescription: true,
      canViewMetadata: true,
      isAuthenticated: true,
    },
  })

  assert.equal(evidence.schema_version, 1)
  assert.equal(evidence.source, 'browser_extension')
  assert.equal(evidence.page_type, 'watch')
  assert.equal(evidence.video_id, 'z4_oqTZJqCo')
  assert.equal(evidence.watch.title.value, 'Visible title')
  assert.equal(evidence.watch.title.confidence, 'high')
  assert.equal(evidence.watch.view_count_text.confidence, 'medium')
  assert.equal(evidence.watch.duration_text.confidence, 'low')
  assert.deepEqual(evidence.watch.description_links, [
    { text: 'Example', url: 'https://example.com/', confidence: 'high' },
  ])
})

test('builds chapter and transcript evidence from visible page snapshot', () => {
  const evidence = buildWatchEvidenceFromSnapshot({
    url: 'https://www.youtube.com/watch?v=z4_oqTZJqCo',
    collectedAt: '2026-04-29T08:00:00.000Z',
    extensionVersion: '0.1.0-test',
    title: 'Visible title',
    chapters: [
      { title: 'Intro', startText: '0:00' },
      { title: 'Demo', startText: '1:23' },
    ],
    transcriptLanguage: 'English',
    transcriptSegments: [
      { startText: '0:00', text: 'Welcome to the video.' },
      { startText: '1:23', text: 'Here is the demo.' },
    ],
    capabilities: {
      canViewTranscript: true,
      canExpandDescription: false,
      canViewMetadata: true,
      isAuthenticated: null,
    },
  })

  assert.deepEqual(evidence.watch.chapters, [
    { title: 'Intro', start_text: '0:00', start_seconds: 0, confidence: 'high' },
    { title: 'Demo', start_text: '1:23', start_seconds: 83, confidence: 'high' },
  ])
  assert.equal(evidence.watch.transcript.language, 'English')
  assert.equal(evidence.watch.transcript.confidence, 'high')
  assert.deepEqual(evidence.watch.transcript.segments, [
    { start_text: '0:00', start_seconds: 0, text: 'Welcome to the video.', confidence: 'high' },
    { start_text: '1:23', start_seconds: 83, text: 'Here is the demo.', confidence: 'high' },
  ])
})

test('rejects forbidden evidence keys recursively', () => {
  assert.throws(
    () => assertNoForbiddenKeys({ watch: { nested: { cookies: 'secret' } } }),
    /Forbidden evidence key/,
  )
})

test('does not build evidence for unsupported pages', () => {
  assert.equal(buildWatchEvidenceFromSnapshot({ url: 'https://www.youtube.com/@NetworkChuck' }), null)
})
