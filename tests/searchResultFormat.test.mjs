import assert from 'node:assert/strict'
import test from 'node:test'

import { formatSearchResultMetadata } from '../src/searchResultFormat.ts'

const now = new Date(Date.UTC(2026, 3, 28, 12, 0, 0))

test('formats valid upload_date with relative and absolute date', () => {
  assert.deepEqual(
    formatSearchResultMetadata({
      channel: 'Julian Goldie SEO',
      duration: '12:04',
      upload_date: '20260425',
      timestamp: null,
      view_count: 31_000,
    }, now),
    ['Julian Goldie SEO', 'Uploaded 3 days ago • Apr 25, 2026 • 12:04 • 31K views'],
  )
})

test('prefers valid timestamp over upload_date', () => {
  assert.deepEqual(
    formatSearchResultMetadata({
      channel: 'Better Stack',
      duration: '18:31',
      upload_date: '20260101',
      timestamp: Date.UTC(2025, 7, 10) / 1000,
    }, now),
    ['Better Stack', 'Uploaded 8 months ago • Aug 10, 2025 • 18:31'],
  )
})

test('formats missing date with duration', () => {
  assert.deepEqual(
    formatSearchResultMetadata({
      channel: '',
      duration: '12:04',
      upload_date: null,
      timestamp: null,
    }, now),
    ['YouTube', 'Upload date unavailable • 12:04'],
  )
})

test('formats missing date without duration', () => {
  assert.deepEqual(
    formatSearchResultMetadata({
      channel: 'Example Channel',
      duration: '',
      upload_date: null,
      timestamp: null,
    }, now),
    ['Example Channel', 'Upload date unavailable'],
  )
})
