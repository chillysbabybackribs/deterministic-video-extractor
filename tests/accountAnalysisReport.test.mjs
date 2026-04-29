import assert from 'node:assert/strict'
import test from 'node:test'

import {
  deterministicAccountSummary,
  formatAccountAnalyzedCount,
  formatAccountProvenanceSummary,
  formatAccountStatus,
  formatCompletionRate,
  formatDurationLabel,
  formatTranscriptCoverage,
  formatViewCountLabel,
  hasAccountProvenanceSummary,
  hasAccountDurations,
  hasAccountViewCounts,
} from '../src/accountAnalysisReport.ts'

test('formats unavailable account views without implying zero', () => {
  assert.equal(formatViewCountLabel(null), 'views unavailable')
  assert.equal(formatViewCountLabel(undefined), 'views unavailable')
  assert.equal(hasAccountViewCounts({ engagement: { average_views: 0, highest_views: 0, lowest_views: 0, view_count_count: 0 } }), false)
})

test('formats real account views when present', () => {
  assert.equal(formatViewCountLabel(1250), '1.3K views')
  assert.equal(hasAccountViewCounts({ engagement: { average_views: 1250, highest_views: 2000, lowest_views: 500, view_count_count: 2 } }), true)
})

test('formats unavailable account durations without implying zero', () => {
  assert.equal(formatDurationLabel(null), 'duration unavailable')
  assert.equal(formatDurationLabel(undefined), 'duration unavailable')
  assert.equal(formatDurationLabel(0), 'duration unavailable')
  assert.equal(hasAccountDurations({ duration: { average_seconds: null, shortest_seconds: null, longest_seconds: null, duration_count: 0 } }), false)
})

test('formats real account durations when present', () => {
  assert.equal(formatDurationLabel(125), '2m 5s')
  assert.equal(hasAccountDurations({ duration: { average_seconds: 125, shortest_seconds: 60, longest_seconds: 180, duration_count: 2 } }), true)
})

test('generates deterministic account summary copy from metrics', () => {
  const summary = deterministicAccountSummary({
    video_count: 4,
    title_patterns: {
      common_terms: [{ term: 'security', count: 3 }],
      average_title_length: 20,
      uses_questions_count: 1,
      uses_caps_count: 2,
    },
    content_signals: {
      common_top_terms: [{ term: 'linux', count: 7 }, { term: 'server', count: 5 }],
      common_links: [{ url: 'https://example.com', count: 2 }],
      videos_with_transcripts: 3,
    },
  })

  assert.match(summary[0], /linux \(7\), server \(5\)/)
  assert.match(summary[1], /3 of 4 videos had transcripts/)
  assert.match(summary[2], /1 question-style titles and 2 titles with caps emphasis/)
})

test('formats account status and counts', () => {
  assert.equal(formatAccountStatus('extracting'), 'Extracting videos')
  assert.equal(formatCompletionRate({ video_count: 10, complete_count: 7 }), '70%')
  assert.equal(formatTranscriptCoverage({ video_count: 10, content_signals: { common_top_terms: [], common_links: [], videos_with_transcripts: 4 } }), '40%')
  assert.equal(formatAccountAnalyzedCount({ video_count: 10, complete_count: 7, partial_count: 2, failed_count: 1 }), '10 analyzed · 7 complete · 3 caveated')
})

test('formats account provenance summary when available', () => {
  const metrics = {
    provenance_summary: {
      total_videos: 5,
      videos_with_session_evidence: 2,
      videos_with_hybrid_result: 1,
      stale_evidence_count: 1,
      discrepancy_count: 3,
    },
  }

  assert.equal(hasAccountProvenanceSummary({}), false)
  assert.equal(hasAccountProvenanceSummary(metrics), true)
  assert.deepEqual(formatAccountProvenanceSummary(metrics), [
    'Session evidence: 2 videos',
    'Hybrid results: 1 videos',
    'Stale evidence: 1',
    'Discrepancies: 3',
  ])
})
